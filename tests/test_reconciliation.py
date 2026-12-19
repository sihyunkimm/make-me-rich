import unittest
from datetime import datetime, timezone
from unittest.mock import Mock

from make_me_rich.reconciliation import reconcile_paper_orders


class ReconciliationTests(unittest.TestCase):
    def test_matching_execution_updates_internal_order(self):
        store = Mock()
        store.quarantine_stale_submitting_orders.return_value = []
        store.orders_in_states.return_value = [
            {
                "id": 3,
                "state": "SUBMITTED",
                "submitted_at": "2026-07-03T01:00:00+00:00",
                "broker_order_number": "0009",
                "symbol": "005930",
                "market": "KRX",
                "quantity": 2,
            }
        ]
        store.reconcile_order.return_value = {
            "id": 3,
            "state": "PARTIALLY_FILLED",
            "filled_quantity": 1,
            "quantity": 2,
        }
        client = Mock()
        client.get_order_history.return_value = [
            {
                "broker_order_number": "9",
                "symbol": "005930",
                "filled_quantity": 1,
                "average_fill_price": "70100",
                "canceled": False,
                "rejected": False,
            }
        ]

        result = reconcile_paper_orders(
            store,
            client,
            now=datetime(2026, 7, 3, 3, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(1, result["matched_order_count"])
        store.reconcile_order.assert_called_once_with(
            3,
            "SUBMITTED",
            "PARTIALLY_FILLED",
            filled_quantity=1,
            average_fill_price="70100",
        )
        self.assertEqual("KRX", client.get_order_history.call_args.args[0])

    def test_no_active_orders_does_not_call_kis(self):
        store = Mock()
        store.quarantine_stale_submitting_orders.return_value = []
        store.orders_in_states.return_value = []
        client = Mock()

        result = reconcile_paper_orders(store, client)

        self.assertEqual(0, result["active_order_count"])
        client.get_order_history.assert_not_called()

    def test_pending_cancel_is_kept_until_broker_confirms_terminal_state(self):
        store = Mock()
        store.quarantine_stale_submitting_orders.return_value = []
        store.orders_in_states.return_value = [
            {
                "id": 4,
                "state": "CANCEL_REQUESTED",
                "submitted_at": "2026-07-03T14:00:00+00:00",
                "broker_order_number": "10",
                "symbol": "AAPL",
                "market": "NASD",
                "quantity": 2,
            }
        ]
        store.reconcile_order.return_value = {
            "id": 4,
            "state": "CANCEL_REQUESTED",
        }
        client = Mock()
        client.get_order_history.return_value = [
            {
                "broker_order_number": "10",
                "symbol": "AAPL",
                "filled_quantity": 1,
                "average_fill_price": "200",
                "canceled": False,
                "rejected": False,
            }
        ]

        reconcile_paper_orders(
            store,
            client,
            now=datetime(2026, 7, 3, 15, 0, tzinfo=timezone.utc),
        )

        store.reconcile_order.assert_called_once_with(
            4,
            "CANCEL_REQUESTED",
            "CANCEL_REQUESTED",
            filled_quantity=1,
            average_fill_price="200",
        )

    def test_cancel_record_is_matched_through_original_order_number(self):
        store = Mock()
        store.quarantine_stale_submitting_orders.return_value = []
        store.orders_in_states.return_value = [
            {
                "id": 4,
                "state": "CANCEL_REQUESTED",
                "submitted_at": "2026-07-24T20:00:00+00:00",
                "broker_order_number": "53410",
                "symbol": "AAPL",
                "market": "NASD",
                "quantity": 600,
            }
        ]
        store.reconcile_order.return_value = {"id": 4, "state": "CANCELED"}
        client = Mock()
        client.get_order_history.return_value = [
            {
                "broker_order_number": "53410",
                "original_order_number": "0",
                "symbol": "AAPL",
                "filled_quantity": 0,
                "average_fill_price": "0",
                "canceled": False,
                "rejected": False,
            },
            {
                "broker_order_number": "53411",
                "original_order_number": "53410",
                "symbol": "AAPL",
                "filled_quantity": 0,
                "average_fill_price": "0",
                "canceled": True,
                "rejected": False,
            },
        ]

        result = reconcile_paper_orders(
            store,
            client,
            now=datetime(2026, 7, 24, 20, 1, tzinfo=timezone.utc),
        )

        self.assertEqual(1, result["matched_order_count"])
        store.reconcile_order.assert_called_once_with(
            4,
            "CANCEL_REQUESTED",
            "CANCELED",
            filled_quantity=0,
            average_fill_price="0",
        )

    def test_previous_session_unfilled_order_is_expired_locally(self):
        store = Mock()
        store.quarantine_stale_submitting_orders.return_value = []
        store.orders_in_states.return_value = [
            {
                "id": 5,
                "state": "SUBMITTED",
                "submitted_at": "2026-07-10T15:22:54+00:00",
                "broker_order_number": "0000041152",
                "symbol": "AAPL",
                "market": "NASD",
                "quantity": 1,
                "filled_quantity": 0,
                "average_fill_price": "0",
            }
        ]
        store.reconcile_order.return_value = {"id": 5, "state": "CANCELED"}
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

        result = reconcile_paper_orders(
            store,
            client,
            now=datetime(2026, 7, 18, 8, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(1, result["matched_order_count"])
        self.assertEqual(1, result["expired_order_count"])
        store.reconcile_order.assert_called_once_with(
            5,
            "SUBMITTED",
            "CANCELED",
            filled_quantity=0,
            average_fill_price="0",
        )

    def test_previous_session_missing_from_history_is_expired_locally(self):
        store = Mock()
        store.quarantine_stale_submitting_orders.return_value = []
        store.orders_in_states.return_value = [
            {
                "id": 6,
                "state": "PARTIALLY_FILLED",
                "submitted_at": "2026-07-10T15:22:54+00:00",
                "broker_order_number": "0000041153",
                "symbol": "AAPL",
                "market": "NASD",
                "quantity": 2,
                "filled_quantity": 1,
                "average_fill_price": "210.50",
            }
        ]
        store.reconcile_order.return_value = {"id": 6, "state": "CANCELED"}
        client = Mock()
        client.get_order_history.return_value = []

        result = reconcile_paper_orders(
            store,
            client,
            now=datetime(2026, 7, 18, 8, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(0, result["matched_order_count"])
        self.assertEqual(1, result["expired_order_count"])
        store.reconcile_order.assert_called_once_with(
            6,
            "PARTIALLY_FILLED",
            "CANCELED",
            filled_quantity=1,
            average_fill_price="210.50",
        )

    def test_order_is_expired_after_same_day_market_close(self):
        store = Mock()
        store.quarantine_stale_submitting_orders.return_value = []
        store.orders_in_states.return_value = [
            {
                "id": 7,
                "state": "SUBMITTED",
                "submitted_at": "2026-07-17T19:00:00+00:00",
                "broker_order_number": "0000041154",
                "symbol": "AAPL",
                "market": "NASD",
                "quantity": 1,
                "filled_quantity": 0,
                "average_fill_price": "0",
            }
        ]
        store.reconcile_order.return_value = {"id": 7, "state": "CANCELED"}
        client = Mock()
        client.get_order_history.return_value = []

        result = reconcile_paper_orders(
            store,
            client,
            now=datetime(2026, 7, 17, 20, 1, tzinfo=timezone.utc),
        )

        self.assertEqual(1, result["expired_order_count"])
        store.reconcile_order.assert_called_once_with(
            7,
            "SUBMITTED",
            "CANCELED",
            filled_quantity=0,
            average_fill_price="0",
        )


    def _unknown_store(self, history=()):
        """A store holding one interrupted submission and nothing else open."""
        store = Mock()
        store.quarantine_stale_submitting_orders.return_value = []
        store.orders_in_states.return_value = [
            {
                "id": 38,
                "state": "UNKNOWN",
                "submitted_at": None,
                "submission_started_at": "2026-08-20T15:43:48+00:00",
                "broker_order_number": None,
                "symbol": "GOOGL",
                "market": "NASD",
                "quantity": 1,
            }
        ]
        store.order_history.return_value = list(history)
        store.reconcile_order.side_effect = lambda order_id, before, after, **kw: {
            "id": order_id, "state": after, **kw
        }
        return store

    def test_interrupted_submission_the_broker_never_saw_is_closed(self):
        # Nothing to reconcile against means the order never landed, which is
        # what unblocks the next approval.
        store = self._unknown_store()
        client = Mock()
        client.get_order_history.return_value = []

        result = reconcile_paper_orders(
            store, client, now=datetime(2026, 8, 21, 2, 0, tzinfo=timezone.utc)
        )

        self.assertEqual(1, result["settled_unknown_count"])
        # The caller has to be able to tell "never landed" from "was live".
        self.assertEqual(1, result["closed_unknown_count"])
        self.assertEqual(0, result["adopted_unknown_count"])
        store.reconcile_order.assert_called_once_with(
            38, "UNKNOWN", "CANCELED", filled_quantity=0, average_fill_price=None
        )

    def test_interrupted_submission_that_did_land_is_adopted_not_dropped(self):
        # The dangerous outcome is calling a live order dead, so an execution
        # the app cannot already account for has to win.
        store = self._unknown_store()
        client = Mock()
        client.get_order_history.return_value = [
            {
                "broker_order_number": "77",
                "symbol": "GOOGL",
                "ordered_quantity": 1,
                "filled_quantity": 1,
                "average_fill_price": "339.05",
                "canceled": False,
                "rejected": False,
            }
        ]

        result = reconcile_paper_orders(
            store, client, now=datetime(2026, 8, 21, 2, 0, tzinfo=timezone.utc)
        )

        self.assertEqual(1, result["settled_unknown_count"])
        self.assertEqual(0, result["closed_unknown_count"])
        self.assertEqual(1, result["adopted_unknown_count"])
        store.reconcile_order.assert_called_once_with(
            38,
            "UNKNOWN",
            "FILLED",
            filled_quantity=1,
            average_fill_price="339.05",
            broker_order_number="77",
        )

    def test_another_orders_execution_is_not_mistaken_for_the_missing_one(self):
        # Same symbol and size, but this fill already belongs to a known order.
        store = self._unknown_store(
            history=[{"id": 30, "broker_order_number": "0077"}]
        )
        client = Mock()
        client.get_order_history.return_value = [
            {
                "broker_order_number": "77",
                "symbol": "GOOGL",
                "ordered_quantity": 1,
                "filled_quantity": 1,
                "average_fill_price": "339.05",
                "canceled": False,
                "rejected": False,
            }
        ]

        reconcile_paper_orders(
            store, client, now=datetime(2026, 8, 21, 2, 0, tzinfo=timezone.utc)
        )

        store.reconcile_order.assert_called_once_with(
            38, "UNKNOWN", "CANCELED", filled_quantity=0, average_fill_price=None
        )

    def test_a_just_interrupted_submission_is_left_to_settle(self):
        # The broker's own history takes a moment to appear; an empty result
        # seconds after the failure proves nothing.
        store = self._unknown_store()
        client = Mock()
        client.get_order_history.return_value = []

        result = reconcile_paper_orders(
            store, client, now=datetime(2026, 8, 20, 15, 45, tzinfo=timezone.utc)
        )

        self.assertEqual(0, result["settled_unknown_count"])
        store.reconcile_order.assert_not_called()


if __name__ == "__main__":
    unittest.main()
