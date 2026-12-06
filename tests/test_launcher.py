import unittest

from ops.launch_apt_watch import task_exit_code


class SchedulerOutcomeTest(unittest.TestCase):
    def test_quality_hold_and_duplicate_do_not_restart_collection(self):
        self.assertEqual(task_exit_code(1), 0)
        self.assertEqual(task_exit_code(4), 0)

    def test_infrastructure_failure_is_still_a_scheduler_failure(self):
        for code in (2, 3, 1073807364):
            self.assertEqual(task_exit_code(code), code)
