"""Persist Naver 429s separately from market observations and share them across workers."""
import argparse
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from contextlib import closing, contextmanager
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
        self.pending = Counter()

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

    @staticmethod
    def _reviewed(db):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='resumptions'").fetchone():
            return 0
        return db.execute("SELECT COALESCE(MAX(throughRow),0) FROM resumptions").fetchone()[0]

    def _state(self, db, now, default=None):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='limits'").fetchone():
            return default
        db.row_factory = sqlite3.Row
        reviewed = self._reviewed(db)
        runs = db.execute('SELECT COUNT(DISTINCT run) FROM limits WHERE rowid>?', (reviewed,)).fetchone()[0]
        # Count collection attempts, never an individual page's subrequests.
        # Repeated limits persist past the calendar gate. A new limit after a
        # deliberate resumption also requires review.
        manual = runs >= 2 or (reviewed > 0 and runs > 0)
        row = db.execute("""SELECT * FROM limits WHERE run=? OR
            (rowid>? AND (? OR nextEligibleAt IS NULL OR nextEligibleAt>?))
            ORDER BY nextEligibleAt IS NULL DESC, nextEligibleAt DESC, observedAt DESC LIMIT 1""",
            (self.run, reviewed, manual, now.isoformat())).fetchone()
        if not row:
            return default
        basis = 'Retry-After' if row['sourceRetryAt'] else 'next scheduled 06:00 KST'
        if row['nextEligibleAt'] is None:
            basis = 'Retry-After outside supported date range'
        info = dict(row) | {'httpStatus': 429, 'reason': 'Naver HTTP 429', 'eligibilityBasis': basis,
                            'manualResumeRequired': manual, 'limitedRuns': runs,
                            'retryNotBefore': row['nextEligibleAt']}
        if manual:
            info.update(nextEligibleAt=None, eligibilityBasis='source permission and explicit operator resume')
        return info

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
            return self._state(db, now, unknown)

    def resume(self, *, confirmed=False):
        """Record one local operator decision; never launch a browser or alter source history."""
        if not confirmed or not self.path.exists():
            raise ValueError('Explicit source permission confirmation and an existing hold are required')
        with self.collection_slot() as exclusive:
            if not exclusive:
                raise BlockingIOError('Another collector is active')
            with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                now = datetime.now(timezone.utc)
                held = self._state(db, now)
                if not held or not held.get('manualResumeRequired'):
                    raise ValueError('No repeated limit is awaiting review')
                deadline = held['retryNotBefore']
                if not deadline or datetime.fromisoformat(deadline) > now:
                    raise ValueError('The source or local waiting period has not elapsed')
                db.execute("""CREATE TABLE IF NOT EXISTS resumptions (
                    throughRow INTEGER PRIMARY KEY, confirmedAt TEXT NOT NULL,
                    sourcePermission INTEGER NOT NULL CHECK(sourcePermission=1))""")
                db.execute('INSERT INTO resumptions SELECT MAX(rowid),?,1 FROM limits', (now.isoformat(),))

    @contextmanager
    def collection_slot(self, *, pool=False, child=False):
        """One OS-owned lock across standalone, staged and recovery executions.

        Only a coordinator's direct children can join that coordinator's run.
        The scheduler's higher-level job lock is separate and remains unchanged.
        """
        lock = self.path.with_suffix('.collector.lock')
        if child and not lock.exists():
            yield False
            return
        lock.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(lock, os.O_RDWR | os.O_CREAT, 0o600), 'r+b', buffering=0) as f:
            f.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                f.seek(1)
                owner = f.read(256) if child else None
                yield bool(child and owner == f'{os.getppid()}:{self.run}'.encode())
                return
            if child:  # the coordinator exited before this child started
                yield False
                return
            f.seek(1)
            f.truncate()
            if pool:
                f.write(f'{os.getpid()}:{self.run}'.encode())
            f.flush()
            yield True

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
            if self._reviewed(db) and db.execute(
                    'SELECT 1 FROM resumptions WHERE confirmedAt>? LIMIT 1',
                    ((now - timedelta(days=1)).isoformat(),)).fetchone():
                return True
            return db.execute("""SELECT 1 FROM limits
                WHERE run<>? AND nextEligibleAt>? AND nextEligibleAt<=? LIMIT 1""",
                (self.run, (now - timedelta(days=1)).isoformat(), now.isoformat())).fetchone() is not None

    def _count(self, request, event):
        # Only coarse labels. No origin path, query, headers, account, complex,
        # request content, response content or persistent browser identifiers.
        kind = getattr(request, 'resource_type', None)
        method = getattr(request, 'method', None)
        kind = kind if kind in ('document', 'fetch', 'xhr', 'image', 'stylesheet', 'script', 'font') else 'other'
        method = method if method in ('GET', 'POST', 'OPTIONS', 'HEAD') else 'other'
        self.pending[(kind, method, event)] += 1
        if sum(self.pending.values()) >= 100:
            self.flush_counts()

    def flush_counts(self):
        if not self.pending:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS request_counts (
                    run TEXT, kind TEXT, method TEXT, event TEXT, total INTEGER,
                    PRIMARY KEY(run,kind,method,event))""")
                db.executemany("""INSERT INTO request_counts VALUES (?,?,?,?,?)
                    ON CONFLICT(run,kind,method,event) DO UPDATE SET total=total+excluded.total""",
                    [(self.run, *key, count) for key, count in self.pending.items()])
            self.pending.clear()
        except (OSError, sqlite3.Error) as exc:
            self.persistence_error = type(exc).__name__

    def counts(self):
        if not self.path.exists():
            return []
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=15)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='request_counts'").fetchone():
                return []
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(
                "SELECT kind,method,event,total FROM request_counts WHERE run=? ORDER BY kind,method,event", (self.run,))]

    def observe(self, response):
        if not ORIGIN.match(response.url):
            return
        status = response.status
        event = 'response429' if status == 429 else 'response403' if status == 403 else f'response{status // 100}xx'
        self._count(response.request, event)
        if status == 429:
            try:
                self.record(response.headers.get('retry-after'))
            except (OSError, sqlite3.Error) as exc:
                self.persistence_error = type(exc).__name__
            self.flush_counts()
            print('Naver HTTP 429: collection paused', flush=True)

    def guard_request(self, route):
        if self.active():
            self._count(route.request, 'blocked')
            route.abort()
        else:
            self._count(route.request, 'allowed')
            route.continue_()


def main(argv=None):
    parser = argparse.ArgumentParser(description='Inspect or explicitly release a repeated Naver 429 hold')
    parser.add_argument('command', choices=('status', 'resume'))
    parser.add_argument('--confirm-source-permission', action='store_true',
                        help='The operator has verified permission for this collection method')
    args = parser.parse_args(argv)
    limit = SourceLimit()
    try:
        if args.command == 'resume':
            limit.resume(confirmed=args.confirm_source_permission)
        held = limit.active()
        print(json.dumps({'blocked': bool(held), 'sourceLimit': held}, ensure_ascii=False))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except BlockingIOError:
        print('A collector is active', file=sys.stderr)
        return 4
    except (OSError, sqlite3.Error) as exc:
        print(type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
