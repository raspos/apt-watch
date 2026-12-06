import unittest
from unittest.mock import Mock, patch

import collect_naver as collector


class ExpansionBudgetTest(unittest.TestCase):
    def test_loading_zero_placeholder_is_not_an_empty_result(self):
        self.assertFalse(collector._empty_state('매물 0개\n도움말 보기\n로딩중'))
        self.assertFalse(collector._empty_state('매물 0개'))
        self.assertTrue(collector._empty_state('등록된 매물이 없습니다'))

    def test_loading_rental_links_cannot_confirm_zero_sale(self):
        with self.assertRaisesRegex(RuntimeError, 'still loading'):
            collector.zero_sale_note([], 3, '매매 0\n전세 3\n로딩중')
        self.assertIn('ZERO_CONFIRMED', collector.zero_sale_note([], 3, '매매 0\n전세 3'))

    def test_incomplete_sale_cards_are_not_mislabeled_as_no_sale(self):
        with self.assertRaisesRegex(RuntimeError, 'sale cards lack required'):
            collector.zero_sale_note([{'articleNo': 'sale', 'area2': None}], 1, '매매 4억')

    def test_result_wait_is_bounded_by_remaining_attempt_budget(self):
        page = Mock()
        with patch.object(collector.time, 'monotonic', return_value=10):
            collector.wait_for_listing_result(page, deadline=30)
        self.assertEqual(page.wait_for_function.call_args.kwargs['timeout'], 20000)

    def test_slow_expansion_fails_whole_attempt_instead_of_returning_partial_rows(self):
        page = Mock()
        first, later = Mock(), Mock()
        page.locator.return_value.element_handles.return_value = [first, later]
        with patch.object(collector.time, 'monotonic', side_effect=[0, 6]):
            with self.assertRaisesRegex(TimeoutError, 'Timeout:.*budget exhausted'):
                collector.expand_listing_groups(page, deadline=5)
        first.click.assert_called_once_with(timeout=5000)
        later.click.assert_not_called()

    def test_removed_button_does_not_cost_default_thirty_second_wait(self):
        page = Mock()
        removed, available = Mock(), Mock()
        removed.click.side_effect = RuntimeError('button removed during render')
        page.locator.return_value.element_handles.return_value = [removed, available]
        with patch.object(collector.time, 'monotonic', return_value=1):
            collector.expand_listing_groups(page, deadline=300)
        removed.click.assert_called_once_with(timeout=5000)
        available.click.assert_called_once_with(timeout=5000)

    def test_detached_or_hidden_button_is_skipped_without_waiting_on_a_shifted_index(self):
        page = Mock()
        hidden, available = Mock(), Mock()
        hidden.is_visible.return_value = False
        page.locator.return_value.element_handles.return_value = [hidden, available]
        with patch.object(collector.time, 'monotonic', return_value=1):
            collector.expand_listing_groups(page, deadline=300)
        hidden.click.assert_not_called()
        available.click.assert_called_once_with(timeout=5000)
