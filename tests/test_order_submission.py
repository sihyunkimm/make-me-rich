import unittest
from unittest.mock import Mock, patch

from make_me_rich.kis import KisApiError
from make_me_rich.order_submission import submit_ready_orders


class OrderSubmissionTests(unittest.TestCase):
    def test_live_environment_never_reaches_order_submission(self):
        store = Mock()
        client = Mock()

        result = submit_ready_orders(store, client, "live")

        self.assertEqual([], result["submitted_orders"])
        self.assertIn("실계좌 주문은 지원하지 않아", result["skipped_reason"])
        self.assertEqual([], store.method_calls)
        self.assertEqual([], client.method_calls)

    def test_strict_live_submission_is_rejected(self):
        with self.assertRaisesRegex(KisApiError, "실계좌 주문은 지원하지 않아"):
            submit_ready_orders(Mock(), Mock(), "live", strict=True)

    def test_price_inside_ai_range_is_submitted(self):
        order = {
            "id": 1,
            "symbol": "005930",
            "market": "KRX",
            "minimum_price": "95000",
            "maximum_price": "105000",
        }
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": True}
        store.unresolved_order_count.return_value = 0
        store.orders_in_state.return_value = [order]
        store.transition_order.side_effect = [
            {**order, "state": "SUBMITTING"},
            {**order, "state": "SUBMITTED"},
        ]
        client = Mock()
        client.get_domestic_quote.return_value = {"stck_prpr": "101000"}
        client.submit_order.return_value = {"broker_order_number": "12345"}

        with patch(
            "make_me_rich.order_submission.split_orders_by_submission_session",
            return_value=([order], []),
        ):
            result = submit_ready_orders(store, client, "paper")

        self.assertEqual(1, len(result["submitted_orders"]))
        self.assertEqual([], result["price_blocked_orders"])
        store.record_order_price_check.assert_called_once_with(
            1,
            allowed=True,
            current_price="101000",
            reason=None,
        )
        client.submit_order.assert_called_once_with(order)

    def test_price_outside_ai_range_is_not_submitted(self):
        order = {
            "id": 1,
            "symbol": "AAPL",
            "market": "NASD",
            "minimum_price": "190",
            "maximum_price": "210",
        }
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": True}
        store.unresolved_order_count.return_value = 0
        store.orders_in_state.return_value = [order]
        client = Mock()
        client.get_overseas_quote.return_value = {"last": "215"}

        with patch(
            "make_me_rich.order_submission.split_orders_by_submission_session",
            return_value=([order], []),
        ):
            result = submit_ready_orders(store, client, "paper")

        self.assertEqual([], result["submitted_orders"])
        self.assertEqual(1, len(result["price_blocked_orders"]))
        self.assertIn("허용 범위", result["price_blocked_orders"][0]["reason"])
        store.record_order_price_check.assert_called_once_with(
            1,
            allowed=False,
            current_price="215",
            reason="현재가 215가 AI 허용 범위 190~210 밖입니다.",
        )
        client.submit_order.assert_not_called()
        store.transition_order.assert_not_called()

    def test_paper_overseas_buy_checks_integrated_buying_power_before_submit(self):
        order = {
            "id": 1,
            "symbol": "AAPL",
            "market": "NASD",
            "currency": "USD",
            "side": "BUY",
            "quantity": 600,
            "limit_price": "200",
            "minimum_price": "190",
            "maximum_price": "210",
        }
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": True}
        store.unresolved_order_count.return_value = 0
        store.orders_in_state.return_value = [order]
        store.transition_order.side_effect = [
            {**order, "state": "SUBMITTING"},
            {**order, "state": "SUBMITTED"},
        ]
        client = Mock()
        client.get_overseas_quote.return_value = {"last": "200"}
        client.get_overseas_buying_power.return_value = {
            "tr_crcy_cd": "USD",
            "max_ord_psbl_qty": "495",
            "ovrs_max_ord_psbl_qty": "1047",
        }
        client.submit_order.return_value = {"broker_order_number": "12345"}

        with patch(
            "make_me_rich.order_submission.split_orders_by_submission_session",
            return_value=([order], []),
        ):
            result = submit_ready_orders(store, client, "paper")

        self.assertEqual(1, len(result["submitted_orders"]))
        self.assertEqual([], result["funding_blocked_orders"])
        client.get_overseas_buying_power.assert_called_once_with(
            "NASD", "AAPL", "200"
        )
        client.submit_order.assert_called_once_with(order)

    def test_paper_overseas_buy_is_blocked_when_broker_quantity_is_insufficient(self):
        order = {
            "id": 1,
            "symbol": "AAPL",
            "market": "NASD",
            "currency": "USD",
            "side": "BUY",
            "quantity": 600,
            "limit_price": "200",
            "minimum_price": "190",
            "maximum_price": "210",
        }
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": True}
        store.unresolved_order_count.return_value = 0
        store.orders_in_state.return_value = [order]
        client = Mock()
        client.get_overseas_quote.return_value = {"last": "200"}
        client.get_overseas_buying_power.return_value = {
            "tr_crcy_cd": "USD",
            "ovrs_max_ord_psbl_qty": "500",
        }

        with patch(
            "make_me_rich.order_submission.split_orders_by_submission_session",
            return_value=([order], []),
        ):
            result = submit_ready_orders(store, client, "paper")

        self.assertEqual([], result["submitted_orders"])
        self.assertEqual(1, len(result["funding_blocked_orders"]))
        self.assertIn("주문 600주", result["funding_blocked_orders"][0]["reason"])
        client.submit_order.assert_not_called()
        store.transition_order.assert_not_called()


if __name__ == "__main__":
    unittest.main()
