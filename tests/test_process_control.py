import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
from process_control import run_streamed
from run_lock import run_lock, pid_is_alive


class ProcessControlTest(unittest.TestCase):
    def test_timeout_stops_child_and_grandchild(self):
        with tempfile.TemporaryDirectory() as d:
            pid_file = Path(d) / 'pid'
            code = ('import subprocess,sys,time,pathlib; '
                    'p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"]); '
                    f'pathlib.Path({str(pid_file)!r}).write_text(str(p.pid)); '
                    'print("started",flush=True); time.sleep(60)')
            result = run_streamed([sys.executable, '-c', code], timeout=2)
            self.assertEqual(result.returncode, 124)
            self.assertIn('started', result.stdout)
            self.assertFalse(pid_is_alive(int(pid_file.read_text())))

    def test_lock_rejects_overlap_and_releases_after_exception(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'run.lock'
            with self.assertRaises(ValueError):
                with run_lock(path):
                    with self.assertRaises(RuntimeError):
                        with run_lock(path):
                            self.fail('overlapping lock acquired')
                    raise ValueError('crash')
            with run_lock(path):
                pass
