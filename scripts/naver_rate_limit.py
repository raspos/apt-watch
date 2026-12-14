"""Persist Naver 429s separately from market observations and share them across workers."""
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo


EXIT_RATE_LIMITED = 76  # distinct from the older collector's 403 exit (75)
STATE = Path(__file__).resolve().parents[1] / 'data/logs/naver_rate_limits.sqlite3'
ORIGIN = re.compile(r'^https://(?:fin|m)\.land\.naver\.com/')


def retry_at(header, received):
    if not header:
        return None
    if re.fullmatch(r'[0-9]+', header):
        try:
            return received + timedelta(seconds=int(header))
        except (OverflowError, ValueError):
            return None
    try:
        date = parsedate_to_datetime(header)
        if date.tzinfo:
            return date.astimezone(timezone.utc)
        if re.fullmatch(r'[A-Za-z]{3} [A-Za-z]{3} [ 0-9]\d \d\d:\d\d:\d\d \d{4}', header):
            return date.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    return None


class SourceLimit:
    def __init__(self, run=None, path=None):
        self.run = run or uuid4().hex
        self.path = (path or STATE).resolve()
        self.persistence_error = None

    def record(self, header, received=None):
        received = (received or datetime.now(timezone.utc)).astimezone(timezone.utc)
        header = header.strip() if header else None
        source_time = retry_at(header, received)
        local = received.astimezone(ZoneInfo('Asia/Seoul'))
        scheduled = local.replace(hour=6, minute=0, second=0, microsecond=0)
        if scheduled <= local:
            scheduled += timedelta(days=1)
        eligible = source_time or scheduled
        if source_time is None and header and re.fullmatch(r'[0-9]+', header):
            eligible = None  # a valid delay beyond datetime's range requires operator review
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS limits (
                run TEXT, observedAt TEXT, retryAfter TEXT, sourceRetryAt TEXT, nextEligibleAt TEXT)""")
            db.execute('INSERT INTO limits VALUES (?,?,?,?,?)', (
                self.run, received.isoformat(), header, source_time.isoformat() if source_time else None,
                eligible.astimezone(timezone.utc).isoformat() if eligible else None))

    def active(self, now=None, exit_code=None):
        unknown = None
        if exit_code == EXIT_RATE_LIMITED or self.persistence_error:
            unknown = {'httpStatus': 429, 'reason': 'Naver HTTP 429', 'sourceRetryAt': None,
                       'nextEligibleAt': None, 'eligibilityBasis': 'unknown'}
        if self.persistence_error:
            return dict(unknown, persistenceError=self.persistence_error)
        if not self.path.exists():
            return unknown
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=15)) as db:
            # A peer can have created the empty file but not committed its first DDL yet.
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='limits'").fetchone():
                return unknown
            db.row_factory = sqlite3.Row
            row = db.execute("""SELECT * FROM limits WHERE run=? OR nextEligibleAt IS NULL OR nextEligibleAt>?
                ORDER BY nextEligibleAt IS NULL DESC, nextEligibleAt DESC, observedAt DESC LIMIT 1""",
                (self.run, now.isoformat())).fetchone()
        if row:
            basis = 'Retry-After' if row['sourceRetryAt'] else 'next scheduled 06:00 KST'
            if row['nextEligibleAt'] is None:
                basis = 'Retry-After outside supported date range'
            return dict(row) | {'httpStatus': 429, 'reason': 'Naver HTTP 429',
                                'eligibilityBasis': basis}
        return unknown

    def recovering(self, now=None):
        """Reduce concurrent starts for one daily cycle after a previous 429 expires.

        This only limits fan-out. active() still guards the pool, each worker,
        and each request, including later deadlines and holds without a deadline.
        """
        if not self.path.exists():
            return False
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=15)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='limits'").fetchone():
                return False
            return db.execute("""SELECT 1 FROM limits
                WHERE run<>? AND nextEligibleAt>? AND nextEligibleAt<=? LIMIT 1""",
                (self.run, (now - timedelta(days=1)).isoformat(), now.isoformat())).fetchone() is not None

    def observe(self, response):
        if response.status == 429 and ORIGIN.match(response.url):
            try:
                self.record(response.headers.get('retry-after'))
            except (OSError, sqlite3.Error) as exc:
                self.persistence_error = str(exc)
            print(f'Naver HTTP 429: {self.active()}', flush=True)

    def guard_request(self, route):
        if self.active():
            route.abort()
        else:
            route.continue_()
