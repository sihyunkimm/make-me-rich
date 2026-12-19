import unittest
from unittest.mock import Mock, patch

from make_me_rich.kis import KisApiError
from make_me_rich.order_submission import submit_ready_orders


class SubmissionGateTests(unittest.TestCase):
    """The guards that must hold before anything reaches the broker."""

    def test_paused_orders_block_submission(self):
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": False}
        client = Mock()

        with self.assertRaisesRegex(KisApiError, "신규 주문이 중지"):
            submit_ready_orders(store, client, "paper", strict=True)

        client.submit_order.assert_not_called()

    def test_paused_orders_are_reported_without_raising_when_not_strict(self):
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": False}
        client = Mock()

        result = submit_ready_orders(store, client, "paper")

        self.assertIn("중지", result["skipped_reason"])
        client.submit_order.assert_not_called()

    def test_unresolved_orders_block_submission(self):
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": True}
        store.unresolved_order_count.return_value = 1
        client = Mock()

        with self.assertRaisesRegex(KisApiError, "미확정 주문"):
            submit_ready_orders(store, client, "paper", strict=True)

        client.submit_order.assert_not_called()

    def test_only_orders_in_an_open_session_are_submitted(self):
        ready_order = {
            "id": 1,
            "market": "KRX",
            "symbol": "005930",
            "side": "BUY",
            "quantity": 1,
            "limit_price": "70000",
            "minimum_price": "66500",
            "maximum_price": "73500",
        }
        waiting_order = {
            "id": 2,
            "market": "NASD",
            "symbol": "AAPL",
            "side": "BUY",
            "quantity": 1,
            "limit_price": "200",
            "minimum_price": "190",
            "maximum_price": "210",
        }
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": True}
        store.unresolved_order_count.return_value = 0
        store.orders_in_state.return_value = [ready_order, waiting_order]
        client = Mock()
        client.get_domestic_quote.return_value = {"stck_prpr": "70000"}
        client.submit_order.return_value = {"broker_order_number": "12345"}
        store.transition_order.side_effect = [
            {**ready_order, "state": "SUBMITTING"},
            {**ready_order, "state": "SUBMITTED", "broker_order_number": "12345"},
        ]

        with patch(
            "make_me_rich.order_submission.split_orders_by_submission_session",
            return_value=([ready_order], [waiting_order]),
        ):
            result = submit_ready_orders(store, client, "paper")

        client.submit_order.assert_called_once()
        self.assertEqual([1], [e["order"]["id"] for e in result["submitted_orders"]])
        self.assertEqual([2], [o["id"] for o in result["waiting_orders"]])


    def test_the_sale_that_funds_a_purchase_is_submitted_first(self):
        """A draft is built one symbol at a time in code order, so a rebalance
        that sells 삼성전자 to buy 기아 used to send the buy first - against a
        deposit that had not received the proceeds yet."""
        buy = {
            "id": 1,
            "market": "KRX",
            "symbol": "000270",
            "side": "BUY",
            "quantity": 10,
            "limit_price": "126100",
            "minimum_price": "119795",
            "maximum_price": "132405",
        }
        sell = {
            "id": 2,
            "market": "KRX",
            "symbol": "005930",
            "side": "SELL",
            "quantity": 5,
            "limit_price": "266000",
            "minimum_price": "252700",
            "maximum_price": "279300",
        }
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": True}
        store.unresolved_order_count.return_value = 0
        store.orders_in_state.return_value = [buy, sell]
        store.transition_order.side_effect = lambda order_id, _from, to, **kwargs: {
            "id": order_id, "state": to, **kwargs
        }
        client = Mock()
        client.get_domestic_quote.side_effect = lambda symbol: {
            "stck_prpr": "126100" if symbol == "000270" else "266000"
        }
        client.submit_order.return_value = {"broker_order_number": "1"}

        # The session gate is a separate concern; this test is about order.
        with patch(
            "make_me_rich.order_submission.split_orders_by_submission_session",
            return_value=([buy, sell], []),
        ):
            submit_ready_orders(store, client, "paper")

        submitted = [call.args[0]["symbol"] for call in client.submit_order.call_args_list]
        self.assertEqual(["005930", "000270"], submitted)

    def test_orders_on_one_side_keep_the_order_they_were_created_in(self):
        orders = [
            {
                "id": index,
                "market": "KRX",
                "symbol": symbol,
                "side": "BUY",
                "quantity": 1,
                "limit_price": "1000",
                "minimum_price": "950",
                "maximum_price": "1050",
            }
            for index, symbol in enumerate(("000270", "005930", "069500"), start=1)
        ]
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": True}
        store.unresolved_order_count.return_value = 0
        store.orders_in_state.return_value = orders
        store.transition_order.side_effect = lambda order_id, _from, to, **kwargs: {
            "id": order_id, "state": to, **kwargs
        }
        client = Mock()
        client.get_domestic_quote.return_value = {"stck_prpr": "1000"}
        client.submit_order.return_value = {"broker_order_number": "1"}

        with patch(
            "make_me_rich.order_submission.split_orders_by_submission_session",
            return_value=(list(orders), []),
        ):
            submit_ready_orders(store, client, "paper")

        submitted = [call.args[0]["symbol"] for call in client.submit_order.call_args_list]
        self.assertEqual(["000270", "005930", "069500"], submitted)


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

