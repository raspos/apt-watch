import json
import sqlite3
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'scripts'))
import observation_quality as oq  # noqa: E402
import apply_publication_hold as aph  # noqa: E402
import divergence_dynamics as dd  # noqa: E402


def make_db():
    db = sqlite3.connect(':memory:')
    db.execute("CREATE TABLE batches(day, complex, observed, success)")
    db.execute("CREATE TABLE listings(day, complex, id, price, payload)")
    return db


def add(db, day, cx, ids_prices, ok=1, name='A단지'):
    db.execute("INSERT OR REPLACE INTO batches VALUES (?,?,?,?)", (day, cx, day + 'T00:00:00Z', ok))
    for i, p in ids_prices:
        db.execute("INSERT INTO listings VALUES (?,?,?,?,?)",
                   (day, cx, str(i), p, json.dumps({'complex_name': name, 'exclusive_area_m2': 84.0, 'asking_price_manwon': p})))


class QualityJudgeTest(unittest.TestCase):
    def test_missing_planned_complex_is_invalid_without_fabricating_a_batch(self):
        db = make_db()
        add(db, '2026-12-07', 'one', [('a', 100000)])
        result = oq.assess_day(db, '2026-12-07', [{'complex': 'one'}, {'complex': 'missing'}])
        self.assertEqual(result['planned'], 2)
        self.assertEqual(result['valid'], 1)
        self.assertEqual(result['invalid'], 1)
        self.assertEqual(db.execute("SELECT kind,status FROM observation_quality WHERE complex='missing'").fetchone(),
                         ('NOT_ATTEMPTED', 'INVALID'))
        self.assertEqual(db.execute('SELECT COUNT(*) FROM batches').fetchone()[0], 1)
        db.close()


    def test_small_reference_dropping_to_zero_is_suspect(self):
        db = make_db()
        add(db, '2026-01-01', 'c1', [(i, 100000) for i in range(7)])
        add(db, '2026-01-02', 'c1', [])
        oq.assess_day(db, '2026-01-01')
        s = oq.assess_day(db, '2026-01-02')
        self.assertEqual((s['valid'], s['suspect']), (0, 1))

    def test_zero_after_zero_stays_valid(self):
        db = make_db()
        add(db, '2026-01-01', 'c1', [(1, 100000)])
        add(db, '2026-01-02', 'c1', [])
        add(db, '2026-01-03', 'c1', [])
        for d in ('2026-01-01', '2026-01-02'):
            oq.assess_day(db, d)
        db.execute("UPDATE observation_quality SET status='VALID' WHERE day='2026-01-02'")   # reference confirmed at 0
        self.assertEqual(oq.assess_day(db, '2026-01-03')['valid'], 1)
    def test_baseline_then_consistent_day_is_valid(self):
        db = make_db()
        add(db, '2026-01-01', 'c1', [(i, 100000 + i) for i in range(30)])
        add(db, '2026-01-02', 'c1', [(i, 100000 + i) for i in range(5, 35)])
        oq.assess_day(db, '2026-01-01')
        s = oq.assess_day(db, '2026-01-02')
        self.assertEqual(s['valid'], 1)

    def test_silent_zero_after_large_reference_is_suspect(self):
        db = make_db()
        add(db, '2026-01-01', 'c1', [(i, 100000) for i in range(40)])
        add(db, '2026-01-02', 'c1', [])
        oq.assess_day(db, '2026-01-01')
        oq.assess_day(db, '2026-01-02')
        st = db.execute("SELECT status, kind FROM observation_quality WHERE day='2026-01-02'").fetchone()
        self.assertEqual(st, ('SUSPECT', 'ZERO_LISTINGS'))

    def test_price_level_shift_is_not_valid(self):
        db = make_db()
        add(db, '2026-01-01', 'c1', [(i, 170000) for i in range(100)])
        add(db, '2026-01-02', 'c1', [(1000 + i, 23000) for i in range(5)])   # different ids, 1/7 price level
        oq.assess_day(db, '2026-01-01')
        oq.assess_day(db, '2026-01-02')
        self.assertNotEqual(db.execute("SELECT status FROM observation_quality WHERE day='2026-01-02'").fetchone()[0], 'VALID')

    def test_failed_batch_is_invalid_and_excluded(self):
        db = make_db()
        add(db, '2026-01-01', 'c1', [], ok=0)
        oq.assess_day(db, '2026-01-01')
        self.assertEqual(db.execute("SELECT kind, status FROM observation_quality").fetchone(), ('FAILED', 'INVALID'))
        self.assertEqual(oq.valid_complexes(db, '2026-01-01'), set())

    def test_retry_store_rejected_when_inconsistent(self):
        main = make_db()
        add(main, '2026-01-01', 'c1', [(i, 170000) for i in range(100)])
        add(main, '2026-01-02', 'c1', [], ok=0)
        oq.assess_day(main, '2026-01-01')
        retry = make_db()
        add(retry, '2026-01-02', 'c1', [(5000 + i, 23000) for i in range(5)])
        verdicts = oq.validate_retry_store(main, retry, '2026-01-02', [{'complex': 'c1', 'name': 'A단지'}])
        self.assertFalse(verdicts['c1'][0])

    def test_retry_store_accepted_when_consistent(self):
        main = make_db()
        add(main, '2026-01-01', 'c1', [(i, 100000) for i in range(40)])
        oq.assess_day(main, '2026-01-01')
        retry = make_db()
        add(retry, '2026-01-02', 'c1', [(i, 100000) for i in range(3, 43)])
        verdicts = oq.validate_retry_store(main, retry, '2026-01-02', [{'complex': 'c1', 'name': 'A단지'}])
        self.assertTrue(verdicts['c1'][0])


class StabilityGuardTest(unittest.TestCase):
    def _strata(self, spreads):
        return {('d', 'x', str(i), 'n', 84, 1): {'spreadPct': v, 'askMedian': 1.0, 'tradeMedian': 1.0,
                                                'tradeDaysList': [], 'listingCount': 1} for i, v in enumerate(spreads)}

    def test_single_group_outlier_withholds_change(self):
        prev = self._strata([5.0] * 40)
        curr = self._strata([5.0] * 39 + [-45.0])
        res = dd.decompose_with_stability_guard(curr, prev, {}, {})
        self.assertEqual(res['status'], 'WITHHELD_STABILITY')
        self.assertIsNone(res['deltaPctPoint'])

    def test_too_few_groups_withholds_change(self):
        prev = self._strata([5.0] * 10)
        curr = self._strata([5.1] * 10)
        res = dd.decompose_with_stability_guard(curr, prev, {}, {})
        self.assertEqual(res['status'], 'WITHHELD_STABILITY')


class PublicationGateTest(unittest.TestCase):
    def test_failed_reference_holds_district_even_if_seoul_change_is_already_empty(self):
        site = self._ledger_site('2026-12-07')
        site['negoIndex'].update(currentNegoLevel=3.2, decomposition={'contribAskPctPoint': 9},
                                 seriesB_FixedSamplePanel=[{'percent': 9}], changes={
            '1d': {'deltaPctPoint': None, 'referenceDay': '2026-12-06', 'referenceTradeLevelFirstSeenVerified': True},
            '7d': {'deltaPctPoint': 0.3, 'referenceDay': '2026-11-30', 'referenceTradeLevelFirstSeenVerified': True}})
        district = {'percent': 4.3, 'changes': {'1d': {'deltaPctPoint': 0.8}, '7d': {'deltaPctPoint': 0.5}},
                    'decomposition': {'contribAskPctPoint': 0.8}}
        site['market']['spreadDynamics']['districts'] = {'11110': district}
        with patch.object(aph, '_quality', side_effect=lambda day, planned: {
                'valid': 44 if day == '2026-12-06' else 110, 'planned': planned,
                'rate': 0.4 if day == '2026-12-06' else 1.0}):
            level, reasons = aph.evaluate_gate(site, {'holdDays': []})
        self.assertEqual(level, [])
        self.assertEqual(set(reasons), {'1d'})
        aph.hold_changes_only(site, set(reasons), reasons)
        self.assertIsNone(district['changes']['1d']['deltaPctPoint'])
        self.assertEqual(district['changes']['7d']['deltaPctPoint'], 0.5)
        self.assertEqual(district['percent'], 4.3)
        self.assertEqual(site['negoIndex']['currentNegoLevel'], 3.2)
        self.assertEqual(site['negoIndex']['seriesB_FixedSamplePanel'], [])
        self.assertEqual(site['negoIndex']['decomposition']['status'], aph.HELD_CODE)
        self.assertEqual(district['decomposition']['status'], aph.HELD_CODE)

    def test_published_site_exposes_no_numbers_for_held_day(self):
        site = json.loads((ROOT / 'site' / 'data.json').read_text(encoding='utf-8'))
        hold = aph.load_holds()
        n = site['negoIndex']
        if n.get('asOf') in hold['holdDays']:
            self.assertEqual(n['status'], 'HELD_VERIFICATION')
            self.assertIsNone(n['currentNegoLevel'])
            for h in ('1d', '7d', '28d'):
                self.assertIsNone(n['changes'][h]['deltaPctPoint'])
            self.assertEqual(site['market']['spreadDynamics']['seoulOverall']['seriesB_FixedSamplePanel'], [])

    def test_unverified_trade_vintage_is_held_by_gate(self):
        site = {'negoIndex': {'asOf': '2099-01-02', 'changes': {}},
                'market': {'spreadDynamics': {'qualityCounts': {'pointInTimeVintageAudit': {
                    'targetDay': '2099-01-02', 'isContemporaneousLiveVintage': False}}}}}
        level, _ = aph.evaluate_gate(site, {'holdDays': []})
        self.assertTrue(any('ledger' in r for r in level))

    def test_snapshot_only_vintage_is_held_by_gate(self):
        site = {'negoIndex': {'asOf': '2099-01-03', 'changes': {}},
                'market': {'spreadDynamics': {'qualityCounts': {'pointInTimeVintageAudit': {
                    'targetDay': '2099-01-03', 'isContemporaneousLiveVintage': True}}}}}
        level, _ = aph.evaluate_gate(site, {'holdDays': []})
        self.assertTrue(any('ledger' in r for r in level))

    def _ledger_site(self, day, **over):
        ledger = {'tradeLevelFirstSeenVerified': True, 'cutoff': f'{day}T23:59:59+09:00', 'districts': 25,
                  'districtMonthsMissing': [], 'evidenceProblems': []}
        ledger.update(over.pop('ledger', {}))
        v = {'targetDay': day, 'isContemporaneousLiveVintage': False, 'benchmarkSource': 'APT_WATCH_TRADE_LEDGER',
             'tradeLevelFirstSeenVerified': True, 'tradeLedger': ledger}
        v.update(over)
        return {'negoIndex': {'asOf': day, 'changes': {}},
                'market': {'spreadDynamics': {'qualityCounts': {'pointInTimeVintageAudit': v}}}}

    def test_verified_ledger_is_not_blocked_by_legacy_snapshot_flag(self):
        level, _ = aph.evaluate_gate(self._ledger_site('2099-02-01'), {'holdDays': []})
        self.assertFalse(any('ledger' in r for r in level), level)
        self.assertTrue(any('quality assessment' in r for r in level))   # other gates still apply

    def test_ledger_missing_districts_or_evidence_is_held(self):
        for over in ({'ledger': {'districts': 24}}, {'ledger': {'districtMonthsMissing': ['11110-202611']}},
                     {'ledger': {'evidenceProblems': ['x']}}, {'benchmarkSource': 'TRACKER'},
                     {'tradeLevelFirstSeenVerified': False}, {'ledger': {'cutoff': '2099-01-31T23:59:59+09:00'}}):
            level, _ = aph.evaluate_gate(self._ledger_site('2099-02-01', **dict(over)), {'holdDays': []})
            self.assertTrue(any('ledger' in r for r in level), over)

    def test_unassessed_day_is_held_by_gate(self):
        site = {'negoIndex': {'asOf': '2099-01-01', 'changes': {}}, 'market': {}}
        level, _ = aph.evaluate_gate(site, {'holdDays': []})
        self.assertTrue(level)


if __name__ == '__main__':
    unittest.main()
