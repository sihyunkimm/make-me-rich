import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, call, patch

from make_me_rich.order_cleanup import cancel_orders_from_previous_run


class OrderCleanupTests(unittest.TestCase):
    def test_discards_unsubmitted_and_requests_broker_cancellation(self):
        store = Mock()
        store.orders_in_state.return_value = [{"id": 1, "state": "RISK_APPROVED"}]
        submitted = {
            "id": 2,
            "state": "SUBMITTED",
            "symbol": "AAPL",
            "quantity": 2,
            "filled_quantity": 0,
        }
        store.orders_in_states.return_value = [submitted]
        client = Mock()
        with patch(
            "make_me_rich.order_cleanup.reconcile_paper_orders",
            return_value={"updates": []},
        ) as reconcile:
            result = cancel_orders_from_previous_run(store, client, "paper")

        reconcile.assert_called_once_with(store, client)
        client.cancel_order.assert_called_once_with(submitted)
        self.assertEqual(
            [
                call(1, "RISK_APPROVED", "CANCELED"),
                call(2, "SUBMITTED", "CANCEL_REQUESTED"),
            ],
            store.transition_order.call_args_list,
        )
        self.assertEqual(1, result["discarded_order_count"])
        self.assertEqual(1, result["cancel_requested_order_count"])

    def test_cancel_failure_does_not_remove_submitted_order(self):
        store = Mock()
        store.orders_in_state.return_value = []
        submitted = {"id": 2, "state": "SUBMITTED", "symbol": "AAPL"}
        store.orders_in_states.return_value = [submitted]
        client = Mock()
        client.cancel_order.side_effect = RuntimeError("취소 실패")

        with (
            patch(
                "make_me_rich.order_cleanup.reconcile_paper_orders",
                return_value={"updates": []},
            ),
            self.assertRaisesRegex(RuntimeError, "취소 실패"),
        ):
            cancel_orders_from_previous_run(store, client, "paper")

        store.transition_order.assert_not_called()

    def test_live_environment_never_requests_broker_cancellation(self):
        store = Mock()
        store.quarantine_stale_submitting_orders.return_value = []
        submitted = {
            "id": 2,
            "state": "SUBMITTED",
            "submitted_at": "2026-07-18T14:00:00+00:00",
            "symbol": "AAPL",
            "market": "NASD",
        }
        store.orders_in_state.return_value = []
        store.orders_in_states.side_effect = [[submitted], [submitted]]
        client = Mock()
        client.get_order_history.return_value = []

        with patch(
            "make_me_rich.reconciliation.datetime"
        ) as mocked_datetime:
            mocked_datetime.now.return_value = datetime(
                2026, 7, 18, 15, 0, tzinfo=timezone.utc
            )
            mocked_datetime.fromisoformat.side_effect = datetime.fromisoformat
            result = cancel_orders_from_previous_run(store, client, "live")

        client.cancel_order.assert_not_called()
        store.transition_order.assert_not_called()
        self.assertEqual(1, result["skipped_live_order_count"])

    def test_previous_session_order_is_expired_without_cancel_request(self):
        old_order = {
            "id": 3,
            "state": "SUBMITTED",
            "submitted_at": "2026-07-10T15:22:54+00:00",
            "broker_order_number": "0000041152",
            "symbol": "AAPL",
            "market": "NASD",
            "quantity": 1,
            "filled_quantity": 0,
            "average_fill_price": "0",
        }
        store = Mock()
        store.quarantine_stale_submitting_orders.return_value = []
        store.orders_in_states.side_effect = [[old_order], []]
        store.orders_in_state.return_value = []
        store.reconcile_order.return_value = {
            **old_order,
            "state": "CANCELED",
        }
        client = Mock()
        client.get_order_history.return_value = [
            {
                "broker_order_number": "41152",
                "symbol": "AAPL",
                "filled_quantity": 0,
                "average_fill_price": "0",
                "canceled": False,
                "rejected": False,
            }
        ]

        with patch(
            "make_me_rich.reconciliation.datetime"
        ) as mocked_datetime:
            mocked_datetime.now.return_value = datetime(
                2026, 7, 18, 8, 0, tzinfo=timezone.utc
            )
            mocked_datetime.fromisoformat.side_effect = datetime.fromisoformat
            result = cancel_orders_from_previous_run(store, client, "paper")

        client.cancel_order.assert_not_called()
        store.reconcile_order.assert_called_once_with(
            3,
            "SUBMITTED",
            "CANCELED",
            filled_quantity=0,
            average_fill_price="0",
        )
        self.assertEqual(1, result["reconciliation"]["expired_order_count"])
        self.assertEqual(0, result["cancel_requested_order_count"])


if __name__ == "__main__":
    unittest.main()
