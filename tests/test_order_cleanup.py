import unittest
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
            cancel_orders_from_previous_run(store, client, "live")

        store.transition_order.assert_not_called()


if __name__ == "__main__":
    unittest.main()
