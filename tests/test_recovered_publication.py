"""Partial recovered days cannot silently enter public asking comparisons."""
import json
import sqlite3
import unittest
from pathlib import Path

from apt_watch import events
from market_metrics import complete_complexes, quality_eligible, market_window
from scripts.recheck_nonvalid import recheck_targets


class RecoveredPublicationTest(unittest.TestCase):
    def test_retry_includes_unattempted_and_failed_targets_but_preserves_valid_ones(self):
        db = sqlite3.connect(':memory:')
        db.executescript('CREATE TABLE batches(day,complex,success); '
                         'CREATE TABLE observation_quality(day,complex,status);')
        day = '2026-12-07'
        db.executemany('INSERT INTO batches VALUES (?,?,?)', [(day, 'v', 1), (day, 'f', 0), (day, 's', 1)])
        db.executemany('INSERT INTO observation_quality VALUES (?,?,?)', [(day, 'v', 'VALID'), (day, 's', 'SUSPECT')])
        manifest = [{'complex': cx} for cx in ('v', 'f', 's', 'missing')]
        self.assertEqual([c['complex'] for c in recheck_targets(db, manifest, day)], ['f', 's', 'missing'])
        self.assertEqual(db.execute('SELECT COUNT(*) FROM batches').fetchone()[0], 3)
        db.close()

    def test_successful_partial_day_is_excluded_and_raw_rows_survive(self):
        db = sqlite3.connect(':memory:')
        db.executescript('CREATE TABLE batches(day,complex,observed,success); '
                         'CREATE TABLE listings(day,complex,id,price,payload); '
                         'CREATE TABLE observation_quality(day,complex,status);')
        panel = Path(__file__).resolve().parent.parent / 'data/fixed-110-panel.json'
        ids = [str(c['complex']) for c in json.loads(panel.read_text(encoding='utf-8-sig'))] if panel.exists() else [str(i) for i in range(110)]
        for day, count, price in [('2026-12-04', 110, 100), ('2026-12-05', 2, 50),
                                  ('2026-12-06', 44, 90), ('2026-12-07', 105, 110)]:
            for number in range(count):
                cx = ids[number]
                db.execute('INSERT INTO batches VALUES (?,?,?,1)', (day, cx, day))
                db.execute('INSERT INTO observation_quality VALUES (?,?,?)', (day, cx, 'VALID'))
                db.execute('INSERT INTO listings VALUES (?,?,?,?,?)', (day, cx, 'one', price, '{}'))
        approved = quality_eligible(db)
        self.assertEqual(set(approved), {'2026-12-04', '2026-12-07'})
        public_events = events(db)
        self.assertFalse(any(e['day'] in ('2026-12-05', '2026-12-06') for e in public_events))
        current = next(e for e in public_events if e['day'] == '2026-12-07')
        self.assertEqual(current['before'], 100)
        self.assertEqual(complete_complexes(db, '2026-12-07', 1), set())
        db.execute('CREATE TABLE listing_roster(day,complex)')
        for day in ('2026-12-06', '2026-12-07'):
            db.execute('INSERT INTO listing_roster VALUES (?,?)', (day, ids[0]))
        targets = {ids[0]: {'tradeCrosswalkVerified': True,
                            'tradeComplex': ['11110', 'D', '1', 'C']}}
        coverage = {('11110', '202612'): ('2026-12-07', 1)}
        # A complete single-complex district cannot make a globally failed day
        # look like a valid inventory denominator for transaction vitality.
        held = market_window(db, targets, '2026-12-06', 1, coverage, [], require_mature=False)
        valid = market_window(db, targets, '2026-12-07', 1, coverage, [], require_mature=False)
        self.assertIsNone(held['percent'])
        self.assertEqual(valid['percent'], 0)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM listings WHERE day='2026-12-06'").fetchone()[0], 44)
        db.close()
