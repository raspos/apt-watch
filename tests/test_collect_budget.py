import unittest
from unittest.mock import Mock, patch

import collect_naver as collector


class ExpansionBudgetTest(unittest.TestCase):
    def test_slow_expansion_fails_whole_attempt_instead_of_returning_partial_rows(self):
        page = Mock()
        first, later = Mock(), Mock()
        page.locator.return_value.all.return_value = [first, later]
        with patch.object(collector.time, 'monotonic', side_effect=[0, 6]):
            with self.assertRaisesRegex(TimeoutError, 'Timeout:.*budget exhausted'):
                collector.expand_listing_groups(page, deadline=5)
        first.click.assert_called_once_with(timeout=5000)
        later.click.assert_not_called()

    def test_removed_button_does_not_cost_default_thirty_second_wait(self):
        page = Mock()
        removed, available = Mock(), Mock()
        removed.click.side_effect = RuntimeError('button removed during render')
        page.locator.return_value.all.return_value = [removed, available]
        with patch.object(collector.time, 'monotonic', return_value=1):
            collector.expand_listing_groups(page, deadline=300)
        removed.click.assert_called_once_with(timeout=5000)
        available.click.assert_called_once_with(timeout=5000)
