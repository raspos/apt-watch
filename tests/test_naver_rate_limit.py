import io
import os
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import collect_naver as collector
from ops import launch_apt_watch as launcher
from scripts import daily_operation as daily, parallel_collector as pool
from scripts import run_daily_unattended as unattended
import recheck_nonvalid as recheck
from scripts.naver_rate_limit import EXIT_RATE_LIMITED, SourceLimit


class NaverLimitTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / 'data'
        (self.data / 'logs').mkdir(parents=True)
        (self.data / 'staging').mkdir()
        self.limit = SourceLimit('pipeline', self.data / 'limits.sqlite3')
        self.day = datetime.now(ZoneInfo('Asia/Seoul')).date().isoformat()
        self.manifest = self.data / 'panel.json'
        self.targets = [dict(complex=str(i), name=str(i), district='11680') for i in range(110)]
        self.manifest.write_text(json.dumps(self.targets), encoding='utf-8')
        self.history = self.data / 'history.sqlite3'
        with closing(collector.store(self.history)) as db:
            pool.ensure_tables(db)
            db.execute('INSERT INTO batches VALUES (?,?,?,1)', (self.day, '0', 'original'))
            db.execute('INSERT INTO listings VALUES (?,?,?,?,?)',
                       (self.day, '0', 'original', 10000, '{"exclusive_area_m2": 42}'))
            db.commit()

    def test_legacy_rows_distinct_runs_require_review_across_days_and_keep_history(self):
        when = datetime.now(timezone.utc) - timedelta(days=3)
        self.limit.record('5', when)
        self.limit.record('5', when)
        other = SourceLimit('second', self.limit.path)
        self.assertIsNone(other.active())
        other.record(None, when + timedelta(hours=1))
        future = SourceLimit('later', self.limit.path)
        held = future.active(datetime.now(timezone.utc) + timedelta(days=365))
        self.assertTrue(held['manualResumeRequired'])
        self.assertEqual(held['limitedRuns'], 2)
        self.assertIsNone(held['nextEligibleAt'])
        self.assertIsNotNone(held['retryNotBefore'])
        with self.assertRaises(ValueError):
            future.resume()
        with self.limit.collection_slot() as owner:
            self.assertTrue(owner)
            with self.assertRaises(BlockingIOError):
                future.resume(confirmed=True)
        future.resume(confirmed=True)
        self.assertIsNone(future.active())
        self.assertTrue(future.recovering())
        self.assertTrue(other.active())  # a held old worker cannot restart
        with closing(sqlite3.connect(self.limit.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM limits").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT throughRow,sourcePermission FROM resumptions").fetchall(), [(3, 1)])
        with self.assertRaises(ValueError):
            future.resume(confirmed=True)
        future.record("0")
        self.assertTrue(SourceLimit('after', self.limit.path).active()['manualResumeRequired'])

    def test_no_permission_can_shorten_retry_after_or_activate_network(self):
        self.limit.record('1200')
        SourceLimit('child', self.limit.path).record('3')
        future = SourceLimit('later', self.limit.path)
        with self.assertRaises(ValueError):
            future.resume(confirmed=True)
        self.assertEqual(future.active()['retryAfter'], '1200')
        with (patch('sys.argv', ['collect_naver', '--manifest', str(self.manifest), '--day', self.day]),
             patch.object(collector, 'SourceLimit', return_value=future),
             patch.object(pool, 'SourceLimit', return_value=future),
             patch('playwright.sync_api.sync_playwright') as driver,
             patch.object(pool.subprocess, 'Popen') as spawn):
            self.assertEqual(collector.main(), EXIT_RATE_LIMITED)
            self.assertEqual(pool.run_worker_pool(self.targets, self.day, self.history)[0], EXIT_RATE_LIMITED)
            driver.assert_not_called()
            spawn.assert_not_called()

    def test_slot_blocks_parallel_leaders_and_detached_children(self):
        peer = SourceLimit('other', self.limit.path)
        with self.limit.collection_slot(pool=True) as owner:
            self.assertTrue(owner)
            with peer.collection_slot() as acquired:
                self.assertFalse(acquired)
            with patch('scripts.naver_rate_limit.os.getppid', return_value=os.getpid()):
                with peer.collection_slot(child=True) as acquired:
                    self.assertFalse(acquired)
                with self.limit.collection_slot(child=True) as acquired:
                    self.assertTrue(acquired)
        with self.limit.collection_slot(child=True) as acquired:
            self.assertFalse(acquired)
        with peer.collection_slot() as acquired:
            self.assertTrue(acquired)

    def test_request_counts_distinguish_issued_blocked_and_responses_without_raw_urls(self):
        request = Mock(method='GET', resource_type='xhr')
        route = Mock(request=request)
        url = 'https://fin.land.naver.com/private?secret=never-store'
        self.limit.guard_request(route)
        route.continue_.assert_called_once()
        self.limit.observe(Mock(request=request, url=url, status=200))
        self.limit.observe(Mock(request=request, url='https://elsewhere.invalid/', status=429))
        self.assertIsNone(self.limit.active())
        self.limit.observe(Mock(request=request, url=url, status=429, headers={'retry-after':'60'}))
        self.limit.guard_request(route)
        route.abort.assert_called_once()
        self.limit.flush_counts()
        self.limit.flush_counts()
        rows = self.limit.counts()
        self.assertEqual({x['event']:x['total'] for x in rows},
                         {'allowed':1, 'response2xx':1, 'response429':1, 'blocked':1})
        self.assertTrue(all(x['kind']=='xhr' and x['method']=='GET' for x in rows))
        self.assertNotIn(b'never-store', self.limit.path.read_bytes())

    def test_server_date_seconds_and_shared_deadlines(self):
        at = datetime(2026, 12, 8, 0, tzinfo=timezone.utc)
        peer = SourceLimit('new-run', self.limit.path)
        self.limit.record('Wed, 09 Dec 2026 07:10:00 GMT', at)
        self.limit.record('1', at)
        info = peer.active(at + timedelta(days=1))
        self.assertEqual(info['retryAfter'], 'Wed, 09 Dec 2026 07:10:00 GMT')
        self.assertEqual(info['sourceRetryAt'], '2026-12-09T07:10:00+00:00')
        self.assertIsNone(peer.active(at + timedelta(days=2)))
        self.assertIsNotNone(self.limit.active(at + timedelta(days=2)))
        peer.record('120', at + timedelta(days=3))
        self.assertEqual(peer.active(at + timedelta(days=3))['sourceRetryAt'], '2026-12-11T00:02:00+00:00')

    def test_missing_or_invalid_header_has_only_a_local_next_opportunity(self):
        at = datetime(2026, 12, 8, 1, tzinfo=timezone.utc)
        self.limit.record(None, at)
        self.limit.record('unknown', at)
        other = SourceLimit('next', self.limit.path)
        result = other.active(at)
        self.assertIsNone(result['sourceRetryAt'])
        self.assertEqual(result['nextEligibleAt'], '2026-12-08T21:00:00+00:00')
        self.assertEqual(result['eligibilityBasis'], 'next scheduled 06:00 KST')
        self.assertIsNone(other.active(datetime(2026, 12, 8, 21, tzinfo=timezone.utc)))

    def test_mock_browser_429_blocks_peer_and_fresh_run_resumes_after_deadline(self):
        cli = ['collect_naver', '--manifest', str(self.manifest), '--store', str(self.history),
               '--day', self.day, '--resume']
        self.manifest.write_text(json.dumps(self.targets[:2]), encoding='utf-8')
        browser = Mock()
        context = browser.new_context.return_value
        page = context.new_page.return_value
        peer_route = Mock()

        def receive_limit(*_):
            observer = context.on.call_args.args[1]
            observer(Mock(status=429, url='https://fin.land.naver.com/complexes/1', headers={'retry-after': '0'}))
            SourceLimit(self.limit.run, self.limit.path).guard_request(peer_route)
            return [], 0, collector.ZERO_CONFIRMED  # cached DOM must not turn a 429 into a zero batch

        with patch('sys.argv', cli), patch('playwright.sync_api.sync_playwright') as driver, \
             patch.object(collector, 'SourceLimit', return_value=self.limit), \
             patch.object(collector, 'store', side_effect=lambda p: closing(sqlite3.connect(p))), \
             patch.object(collector, 'collect', side_effect=receive_limit) as collect:
            driver.return_value.__enter__.return_value.chromium.launch.return_value = browser
            self.assertEqual(collector.main(), EXIT_RATE_LIMITED)
            self.assertEqual(collect.call_count, 1)
            peer_route.abort.assert_called_once()
            peer_route.continue_.assert_not_called()
            context.route.assert_called_once()
            browser.close.assert_called_once()
            driver.reset_mock()
            self.assertEqual(collector.main(), EXIT_RATE_LIMITED)
            driver.assert_not_called()
        with closing(sqlite3.connect(self.history)) as db:
            self.assertEqual(db.execute('SELECT complex,observed FROM batches').fetchall(), [('0', 'original')])
            self.assertEqual(db.execute('SELECT id FROM listings').fetchall(), [('original',)])
        after = SourceLimit('fresh', self.limit.path)
        with patch('sys.argv', cli), patch('playwright.sync_api.sync_playwright') as driver, \
             patch.object(collector, 'SourceLimit', return_value=after), \
             patch.object(collector, 'store', side_effect=lambda p: closing(sqlite3.connect(p))), \
             patch.object(collector.time, 'sleep'), \
             patch.object(collector, 'collect', return_value=([], 0, collector.ZERO_CONFIRMED)) as collect:
            self.assertIsNone(collector.main())
            self.assertEqual(collect.call_count, 1)
        with closing(sqlite3.connect(self.history)) as db:
            self.assertEqual(db.execute('SELECT complex,success FROM batches ORDER BY complex').fetchall(),
                             [('0', 1), ('1', 1)])

    def test_next_daily_cycle_limits_parallelism_only_after_deadline(self):
        at = datetime(2026, 12, 14, 0, tzinfo=timezone.utc)
        self.limit.record(None, at)
        next_run = SourceLimit('next', self.limit.path)
        deadline = at + timedelta(hours=21)
        self.assertTrue(next_run.active(deadline - timedelta(seconds=1)))
        self.assertFalse(next_run.recovering(deadline - timedelta(seconds=1)))
        self.assertIsNone(next_run.active(deadline))
        self.assertTrue(next_run.recovering(deadline))
        self.assertTrue(next_run.recovering(at + timedelta(days=1)))
        self.assertFalse(next_run.recovering(deadline + timedelta(days=1)))
        self.assertTrue(self.limit.active(deadline + timedelta(days=1)))

    def test_expired_hold_starts_one_staged_worker_and_stops_on_renewed_limit(self):
        previous = SourceLimit('previous', self.limit.path)
        previous.record('60', datetime.now(timezone.utc) - timedelta(hours=1))
        def spawn(cmd, **kwargs):
            shard = json.loads(Path(cmd[cmd.index('--manifest') + 1]).read_text(encoding='utf-8'))
            self.assertEqual(sorted(str(row['complex']) for row in shard), ['1', '2'])
            store = Path(cmd[cmd.index('--store') + 1])
            self.assertNotEqual(store, self.history)
            with closing(sqlite3.connect(store)) as db:
                pool.ensure_tables(db)
                db.commit()
            self.limit.record('120')
            child = Mock(pid=10, returncode=EXIT_RATE_LIMITED)
            child.poll.return_value = EXIT_RATE_LIMITED
            return child
        with patch.object(pool, 'ROOT', self.root), patch.object(pool, 'SourceLimit', return_value=self.limit), \
             patch.object(pool.subprocess, 'Popen', side_effect=spawn) as start, patch.object(pool, 'stop_tree'):
            code, result = pool.run_worker_pool(self.targets[:3], self.day, self.history, num_workers=2)
            self.assertEqual(code, EXIT_RATE_LIMITED)
            self.assertEqual(result['sourceLimit']['retryAfter'], '120')
            self.assertEqual(start.call_count, 1)
            code, _ = pool.run_worker_pool(self.targets[:3], self.day, self.history, num_workers=2)
            self.assertEqual(code, EXIT_RATE_LIMITED)
            self.assertEqual(start.call_count, 1)

    def test_pool_stops_its_peer_merges_committed_rows_and_returns_hold(self):
        children = []

        def spawn(cmd, **kwargs):
            self.assertEqual(cmd[cmd.index('--source-run') + 1], self.limit.run)
            child = Mock(pid=10 + len(children), returncode=None)
            child.poll.side_effect = lambda: child.returncode
            children.append(child)
            if len(children) == 2:
                store = Path(cmd[cmd.index('--store') + 1])
                with closing(sqlite3.connect(store)) as db:
                    pool.ensure_tables(db)
                    db.execute('DROP TABLE collection_telemetry')
                    db.execute('INSERT INTO batches VALUES (?,?,?,1)', (self.day, '2', 'before-limit'))
                    db.commit()
                self.limit.record('60')
                child.returncode = EXIT_RATE_LIMITED
            return child

        with patch.object(pool, 'ROOT', self.root), patch.object(pool, 'SourceLimit', return_value=self.limit), \
             patch.object(pool.subprocess, 'Popen', side_effect=spawn), \
             patch.object(pool, 'stop_tree', side_effect=lambda p: setattr(p, 'returncode', p.returncode or -9)):
            code, result = pool.run_worker_pool(self.targets[:3], self.day, self.history, num_workers=2)
        self.assertEqual(code, EXIT_RATE_LIMITED)
        self.assertEqual(result['sourceLimit']['retryAfter'], '60')
        self.assertEqual([c.returncode for c in children], [-9, EXIT_RATE_LIMITED])
        with closing(sqlite3.connect(self.history)) as db:
            self.assertEqual(db.execute('SELECT complex,observed FROM batches ORDER BY complex').fetchall(),
                             [('0', 'original'), ('2', 'before-limit')])

    def run_limited_pipeline(self, limited_stage):
        requests = []

        def child(cmd, **kwargs):
            self.assertEqual(cmd[cmd.index('--source-run') + 1], self.limit.run)
            requests.append(cmd)
            if len(requests) == limited_stage:
                self.limit.record('120')
                return subprocess.CompletedProcess(cmd, EXIT_RATE_LIMITED, '', '')
            return subprocess.CompletedProcess(cmd, 1, '', '')

        with patch.object(daily, 'ROOT', self.root), patch.object(daily, 'SourceLimit', return_value=self.limit), \
             patch.object(daily, 'run_streamed', side_effect=child), patch.object(recheck, 'ROOT', self.root), \
             patch.object(recheck, 'SourceLimit', return_value=self.limit), \
             patch.object(recheck, 'run_streamed', side_effect=child), patch.object(daily, 'run_step') as analytics:
            with io.StringIO() as log, redirect_stdout(log):
                code = daily.run_daily_operation(self.day, self.manifest, workers=2)
                output = log.getvalue()
            self.assertEqual(code, EXIT_RATE_LIMITED)
            self.assertEqual(len(requests), limited_stage)
            analytics.assert_not_called()
            self.assertEqual(daily.run_daily_operation(self.day, self.manifest), EXIT_RATE_LIMITED)
            self.assertEqual(len(requests), limited_stage)
        s = unattended.Summary(self.root / 'test.summary.json', {})
        tracker = unattended.TeeTracker(io.StringIO(), s)
        for line in output.splitlines():
            tracker.feed(line)
        self.assertEqual(s.data['sourceLimit']['retryAfter'], '120')
        self.assertEqual(s.data['stages']['collection'], 'SOURCE_RATE_LIMITED')
        self.assertEqual(s.data['stages']['publicationApproval'], 'WITHHELD')
        self.assertEqual(unattended.classify(code, s.data['stages']), 'SOURCE_RATE_LIMITED')
        self.assertEqual(launcher.task_exit_code(code), 0)
        self.assertEqual(s.data['gateStatus'], 'CORE_QUALITY_BREACH')
        quality = json.loads((self.data / 'logs' / f'quality_{self.day}.json').read_bytes())
        self.assertEqual((quality['valid'], quality['planned'], quality['validListings']), (1, 110, 1))

    def test_pool_limit_skips_fallback_and_recheck(self):
        self.run_limited_pipeline(1)

    def test_limit_first_seen_in_fallback_skips_recheck(self):
        self.run_limited_pipeline(2)

    def test_limit_first_seen_in_recheck_reaches_parent(self):
        self.run_limited_pipeline(3)

    def test_quality_boundary_stays_at_105_and_source_hold_still_withholds(self):
        self.assertEqual(daily.evaluate_quality_gate(110, 104)[0], 'PARTIAL_SUCCESS')
        self.assertEqual(daily.evaluate_quality_gate(110, 105)[0], 'FULL_SUCCESS')
        with closing(sqlite3.connect(self.history)) as db:
            for target in self.targets[1:105]:
                key = target['complex']
                db.execute('INSERT INTO batches VALUES (?,?,?,1)', (self.day, key, 'original'))
                db.execute('INSERT INTO listings VALUES (?,?,?,?,?)',
                           (self.day, key, key, 10000, '{"exclusive_area_m2": 42}'))
            db.commit()
        def limited(cmd, **kwargs):
            self.limit.record('120')
            return subprocess.CompletedProcess(cmd, EXIT_RATE_LIMITED, '', '')
        with patch.object(daily, 'ROOT', self.root), patch.object(daily, 'SourceLimit', return_value=self.limit), \
             patch.object(daily, 'run_streamed', side_effect=limited) as request, patch.object(daily, 'run_step') as analysis:
            with io.StringIO() as log, redirect_stdout(log):
                self.assertEqual(daily.run_daily_operation(self.day, self.manifest), EXIT_RATE_LIMITED)
                self.assertIn('FULL_SUCCESS', log.getvalue())
            self.assertEqual(request.call_count, 1)
            analysis.assert_not_called()

    def test_persisted_hold_skips_launcher_probe_and_scheduler_restarts(self):
        self.limit.record('86400')
        with patch('sys.argv', ['launch_apt_watch.py']), patch.object(launcher, 'PROJECT', self.root), \
             patch.object(launcher.sys, 'path', list(sys.path)), patch.object(launcher, 'HERE', self.root), \
             patch.object(launcher, 'wait_files', return_value=True), patch.object(launcher, 'wait_network') as probe, \
             patch.object(launcher, 'keep_awake'), patch.object(launcher, 'notify'), patch.object(launcher, 'hb'), \
             patch('naver_rate_limit.SourceLimit', return_value=self.limit), \
             patch.object(launcher.subprocess, 'Popen') as process, patch.object(launcher.subprocess, 'run') as reconcile, \
             patch.object(launcher.subprocess, 'CREATE_NO_WINDOW', 0, create=True):
            process.return_value.wait.return_value = EXIT_RATE_LIMITED
            self.assertEqual(launcher.main(), 0)
            probe.assert_not_called()
            reconcile.assert_not_called()
            process.assert_called_once()
