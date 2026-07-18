import unittest
from unittest.mock import Mock, patch

from make_me_rich.monitor import run_monitor_cycle


class MonitorTests(unittest.TestCase):
    def test_cycle_without_orders_does_not_create_monitor_operation(self):
        store = Mock()
        store.orders_in_states.return_value = []
        client = Mock()

        result = run_monitor_cycle(store, client, "paper")

        self.assertIsNone(result["operation_id"])
        self.assertEqual("감시할 승인·제출 주문이 없습니다.", result["skipped_reason"])
        store.start_operation.assert_not_called()
        client.assert_not_called()

    def test_paper_cycle_reconciles_orders_without_snapshot(self):
        store = Mock()
        store.orders_in_states.return_value = [{"state": "SUBMITTED"}]
        store.start_operation.return_value = 4
        client = Mock()
        reconciliation = {"active_order_count": 0, "matched_order_count": 0}
        with (
            patch("make_me_rich.monitor.collect_account_snapshot") as collect,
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

        self.assertIsNone(result["snapshot_id"])
        collect.assert_not_called()
        store.save_balance.assert_not_called()
        reconcile.assert_called_once_with(store, client)
        submit.assert_called_once_with(store, client, "paper")
        self.assertEqual([], result["submission"]["submitted_orders"])
        store.complete_operation.assert_called_once_with(4)

    def test_terminal_order_update_saves_one_snapshot(self):
        store = Mock()
        store.orders_in_states.return_value = [{"state": "SUBMITTED"}]
        store.start_operation.return_value = 4
        store.save_balance.return_value = 8
        client = Mock()
        balance = {"positions": [], "summary": [], "overseas_summary": []}
        reconciliation = {
            "active_order_count": 1,
            "matched_order_count": 1,
            "updates": [{"state": "FILLED"}],
        }
        with (
            patch(
                "make_me_rich.monitor.collect_account_snapshot",
                return_value=balance,
            ) as collect,
            patch(
                "make_me_rich.monitor.reconcile_paper_orders",
                return_value=reconciliation,
            ),
            patch(
                "make_me_rich.monitor.submit_ready_orders",
                return_value={
                    "submitted_orders": [],
                    "waiting_orders": [],
                    "skipped_reason": None,
                },
            ),
        ):
            result = run_monitor_cycle(store, client, "paper")

        self.assertEqual(8, result["snapshot_id"])
        collect.assert_called_once_with(client, "paper")
        store.save_balance.assert_called_once_with(balance, "paper")
        store.complete_operation.assert_called_once_with(4, snapshot_id=8)

    def test_live_cycle_passes_environment_to_submission_guard(self):
        store = Mock()
        store.orders_in_states.return_value = [{"state": "RISK_APPROVED"}]
        store.start_operation.return_value = 4
        client = Mock()
        submission = {
            "submitted_orders": [],
            "waiting_orders": [],
            "skipped_reason": "실계좌 주문은 지원하지 않아 제출을 건너뜁니다.",
        }
        with (
            patch(
                "make_me_rich.monitor.collect_account_snapshot",
            ) as collect,
            patch(
                "make_me_rich.monitor.reconcile_paper_orders",
                return_value={"updates": []},
            ) as reconcile,
            patch(
                "make_me_rich.monitor.submit_ready_orders",
                return_value=submission,
            ) as submit,
        ):
            result = run_monitor_cycle(store, client, "live")

        reconcile.assert_called_once_with(store, client)
        collect.assert_not_called()
        submit.assert_called_once_with(store, client, "live")
        self.assertEqual(submission, result["submission"])

    def test_failed_cycle_records_operation_failure(self):
        store = Mock()
        store.orders_in_states.return_value = [{"state": "SUBMITTED"}]
        store.start_operation.return_value = 4
        client = Mock()
        with (
            patch(
                "make_me_rich.monitor.reconcile_paper_orders",
                return_value={"updates": []},
            ),
            patch(
                "make_me_rich.monitor.submit_ready_orders",
                side_effect=RuntimeError("주문 감시 실패"),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "주문 감시 실패"):
                run_monitor_cycle(store, client, "paper")

        store.fail_operation.assert_called_once_with(4, "주문 감시 실패")


if __name__ == "__main__":
    unittest.main()
