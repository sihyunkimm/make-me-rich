import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, call, patch

from make_me_rich.kis import KisApiError
from make_me_rich.order_cleanup import (
    cancel_active_orders,
    reconcile_and_clear_in_flight_orders,
)


class CancelActiveOrdersTests(unittest.TestCase):
    def _store(self, approved, active):
        store = Mock()
        store.orders_in_state.return_value = approved
        store.orders_in_states.return_value = active
        store.transition_order.side_effect = lambda order_id, _from, to: {
            "id": order_id,
            "state": to,
        }
        return store

    def test_cancels_only_the_requested_orders(self):
        approved = [
            {"id": 1, "state": "RISK_APPROVED"},
            {"id": 2, "state": "RISK_APPROVED"},
        ]
        submitted = {"id": 3, "state": "SUBMITTED", "symbol": "AAPL"}
        store = self._store(approved, [submitted])
        client = Mock()

        result = cancel_active_orders(store, client, "paper", [2, 3])

        client.cancel_order.assert_called_once_with(submitted)
        self.assertEqual([2], [o["id"] for o in result["discarded_orders"]])
        self.assertEqual([3], [o["id"] for o in result["cancel_requested_orders"]])

    def test_cancels_everything_when_no_ids_given(self):
        approved = [{"id": 1, "state": "RISK_APPROVED"}]
        submitted = {"id": 2, "state": "PARTIALLY_FILLED", "symbol": "AAPL"}
        store = self._store(approved, [submitted])

        result = cancel_active_orders(store, Mock(), "paper", None)

        self.assertEqual(1, result["discarded_order_count"])
        self.assertEqual(1, result["cancel_requested_order_count"])

    def test_one_rejected_cancel_does_not_strand_the_rest(self):
        first = {"id": 1, "state": "SUBMITTED", "symbol": "AAPL"}
        second = {"id": 2, "state": "SUBMITTED", "symbol": "NVDA"}
        store = self._store([], [first, second])
        client = Mock()
        client.cancel_order.side_effect = [KisApiError("이미 체결됨"), None]

        result = cancel_active_orders(store, client, "paper", None)

        self.assertEqual([1], [f["order_id"] for f in result["failed_orders"]])
        self.assertEqual([2], [o["id"] for o in result["cancel_requested_orders"]])

    def test_live_orders_are_never_cancelled_here(self):
        submitted = {"id": 1, "state": "SUBMITTED", "symbol": "AAPL"}
        store = self._store([], [submitted])
        client = Mock()

        result = cancel_active_orders(store, client, "live", None)

        client.cancel_order.assert_not_called()
        self.assertEqual(1, result["skipped_live_order_count"])

    def test_reports_ids_that_were_not_cancellable(self):
        store = self._store([], [])

        result = cancel_active_orders(store, Mock(), "paper", [99])

        self.assertEqual([99], result["not_cancellable_order_ids"])


class OrderCleanupTests(unittest.TestCase):
    def test_keeps_orders_waiting_for_their_market_and_clears_broker_orders(self):
        # Running the app once a day means an order approved while its exchange
        # was closed has to survive until the next launch. Discarding it here
        # silently threw away every overseas order approved during KRX hours.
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
            result = reconcile_and_clear_in_flight_orders(store, client, "paper")

        reconcile.assert_called_once_with(store, client)
        client.cancel_order.assert_called_once_with(submitted)
        self.assertEqual(
            [call(2, "SUBMITTED", "CANCEL_REQUESTED")],
            store.transition_order.call_args_list,
        )
        self.assertEqual(0, result["discarded_order_count"])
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
            reconcile_and_clear_in_flight_orders(store, client, "paper")

        store.transition_order.assert_not_called()

    def test_live_environment_never_requests_broker_cancellation(self):
        store = Mock()
        submitted = {
            "id": 2,
            "state": "SUBMITTED",
            "submitted_at": "2026-07-18T14:00:00+00:00",
            "symbol": "AAPL",
            "market": "NASD",
        }
        store.orders_in_state.return_value = []
        store.orders_in_states.return_value = [submitted]
        client = Mock()

        with patch(
            "make_me_rich.order_cleanup.reconcile_paper_orders"
        ) as reconcile:
            result = reconcile_and_clear_in_flight_orders(store, client, "live")

        reconcile.assert_not_called()
        client.get_order_history.assert_not_called()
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
            result = reconcile_and_clear_in_flight_orders(store, client, "paper")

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
