"""Second collection pass for complexes the quality check did not accept (SUSPECT / INVALID).

A partially rendered page or an unconfirmed zero is re-collected once into a separate staging store.
The retry is merged only if observation_quality.validate_retry_store judges it VALID against the latest
valid earlier observation. Rows it replaces are first copied to `superseded_listings` (originals kept),
then the day is re-assessed by the caller.

usage (manual): python scripts/recheck_nonvalid.py --day 2026-11-17
"""
import argparse
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
import observation_quality as oq  # noqa: E402
from process_control import run_streamed
from naver_rate_limit import EXIT_RATE_LIMITED, SourceLimit

SUPERSEDED_DDL = """
CREATE TABLE IF NOT EXISTS superseded_listings (
    day TEXT, complex TEXT, id TEXT, price REAL, payload TEXT, superseded_at TEXT, reason TEXT
)"""


def recheck_targets(db, manifest, day):
    bad = {str(r[0]) for r in db.execute(
        "SELECT complex FROM observation_quality WHERE day=? AND status IN ('SUSPECT','INVALID')", (day,))}
    observed = {str(cx): ok for cx, ok in db.execute('SELECT complex,success FROM batches WHERE day=?', (day,))}
    bad.update(cx for cx, ok in observed.items() if not ok)
    bad.update(str(c['complex']) for c in manifest if str(c['complex']) not in observed)
    targets = [c for c in manifest if str(c['complex']) in set(bad)]
    return targets


def recheck(db_file, manifest, day, timeout_per_complex=90, source_run=None):
    db_file = Path(db_file)
    limit = SourceLimit(source_run)
    held = limit.active()
    if held:
        return {'rechecked': 0, 'accepted': [], 'rejected': {}, 'sourceLimit': held}
    with closing(sqlite3.connect(db_file)) as db:
        targets = recheck_targets(db, manifest, day)
    if not targets:
        return {'rechecked': 0, 'accepted': [], 'rejected': {}}
    stamp = datetime.now().strftime('%H%M%S')
    mf = ROOT / 'data' / 'staging' / f'recheck_{day}_{stamp}_manifest.json'
    store = ROOT / 'data' / 'staging' / f'recheck_{day}_{stamp}.sqlite3'
    mf.write_text(json.dumps(targets, ensure_ascii=False, indent=2), encoding='utf-8')
    cmd = [sys.executable, '-u', str(ROOT / 'collect_naver.py'), '--manifest', str(mf), '--store', str(store),
           '--day', day, '--source-run', limit.run]
    try:
        result = run_streamed(cmd, timeout=max(600, timeout_per_complex * len(targets)), cwd=str(ROOT))
        held = limit.active(exit_code=result.returncode)
    except subprocess.TimeoutExpired:
        pass
    if not store.exists():
        rejected = {} if held else {c['complex']: 'no recheck store' for c in targets}
        return {'rechecked': 0, 'sourceLimit': held, 'accepted': [], 'rejected': rejected}
    now = datetime.now(timezone.utc).isoformat(timespec='seconds')
    with closing(sqlite3.connect(store)) as rdb, closing(sqlite3.connect(db_file)) as mdb, mdb:
        verdicts = oq.validate_retry_store(mdb, rdb, day, targets)
        accepted = [cx for cx, (ok, _) in verdicts.items() if ok]
        mdb.execute(SUPERSEDED_DDL)
        for cx in accepted:
            mdb.execute("INSERT INTO superseded_listings SELECT day, complex, id, price, payload, ?, ? FROM listings WHERE day=? AND complex=?",
                        (now, f'replaced by recheck {store.name}', day, cx))
            mdb.execute("DELETE FROM listings WHERE day=? AND complex=?", (day, cx))
            mdb.executemany("INSERT OR REPLACE INTO batches VALUES (?, ?, ?, ?)",
                            rdb.execute("SELECT day, complex, observed, success FROM batches WHERE complex=?", (cx,)).fetchall())
            mdb.executemany("INSERT OR REPLACE INTO listings VALUES (?, ?, ?, ?, ?)",
                            rdb.execute("SELECT day, complex, id, price, payload FROM listings WHERE complex=?", (cx,)).fetchall())
            try:
                mdb.executemany("INSERT OR REPLACE INTO collection_telemetry VALUES (?,?,?,?,?,?,?,?,?,?)",
                                rdb.execute("SELECT * FROM collection_telemetry WHERE complex=?", (cx,)).fetchall())
            except sqlite3.OperationalError:
                pass
        mdb.commit()
    return {'rechecked': len(verdicts), 'store': store.name, 'accepted': accepted, 'sourceLimit': held,
            'rejected': {cx: why for cx, (ok, why) in verdicts.items() if not ok}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--day', required=True)
    a = ap.parse_args()
    manifest = json.loads((ROOT / 'data' / 'fixed-110-panel.json').read_text(encoding='utf-8-sig'))
    db_file = ROOT / 'data' / 'history.sqlite3'
    res = recheck(db_file, manifest, a.day)
    with closing(sqlite3.connect(db_file)) as db, db:
        q = oq.assess_day(db, a.day, manifest)
    print(json.dumps({'recheck': res, 'quality': q}, ensure_ascii=False, indent=1))
    return EXIT_RATE_LIMITED if res.get('sourceLimit') else 0


if __name__ == '__main__':
    sys.exit(main())
