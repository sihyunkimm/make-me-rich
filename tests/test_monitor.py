import unittest
from unittest.mock import Mock, patch

from make_me_rich.monitor import run_monitor_cycle


class MonitorTests(unittest.TestCase):
    def test_paper_cycle_saves_snapshot_and_reconciles_orders(self):
        store = Mock()
        store.start_operation.return_value = 4
        store.save_balance.return_value = 8
        client = Mock()
        balance = {"positions": [], "summary": [], "overseas_summary": []}
        reconciliation = {"active_order_count": 0, "matched_order_count": 0}
        with (
            patch(
                "make_me_rich.monitor.collect_account_snapshot",
                return_value=balance,
            ) as collect,
            patch(
                "make_me_rich.monitor.reconcile_paper_orders",
                return_value=reconciliation,
            ) as reconcile,
            patch(
                "make_me_rich.monitor.submit_ready_orders",
                return_value={
                    "submitted_orders": [],
                    "waiting_orders": [],
                    "skipped_reason": None,
                },
            ) as submit,
        ):
            result = run_monitor_cycle(store, client, "paper")

        self.assertEqual(8, result["snapshot_id"])
        collect.assert_called_once_with(client, "paper")
        store.save_balance.assert_called_once_with(balance, "paper")
        reconcile.assert_called_once_with(store, client)
        submit.assert_called_once_with(store, client, "paper")
        self.assertEqual([], result["submission"]["submitted_orders"])
        store.complete_operation.assert_called_once_with(4, snapshot_id=8)

    def test_live_cycle_submits_ready_orders_without_paper_reconciliation(self):
        store = Mock()
        store.start_operation.return_value = 4
        store.save_balance.return_value = 8
        client = Mock()
        balance = {"positions": [], "summary": [], "overseas_summary": []}
        submission = {
            "submitted_orders": [],
            "waiting_orders": [{"market": "NASD"}],
            "skipped_reason": None,
        }
        with (
            patch(
                "make_me_rich.monitor.collect_account_snapshot",
                return_value=balance,
            ),
            patch("make_me_rich.monitor.reconcile_paper_orders") as reconcile,
            patch(
                "make_me_rich.monitor.submit_ready_orders",
                return_value=submission,
            ) as submit,
        ):
            result = run_monitor_cycle(store, client, "live")

        reconcile.assert_not_called()
        submit.assert_called_once_with(store, client, "live")
        self.assertEqual(submission, result["submission"])

    def test_failed_cycle_records_operation_failure(self):
        store = Mock()
        store.start_operation.return_value = 4
        client = Mock()
        with patch(
            "make_me_rich.monitor.collect_account_snapshot",
            side_effect=RuntimeError("조회 실패"),
        ):
            with self.assertRaisesRegex(RuntimeError, "조회 실패"):
                run_monitor_cycle(store, client, "paper")

        store.fail_operation.assert_called_once_with(4, "조회 실패")


if __name__ == "__main__":
    unittest.main()
