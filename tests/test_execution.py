import unittest

from make_me_rich.execution import OrderPlanError, build_order_draft


class OrderDraftTests(unittest.TestCase):
    def test_builds_limit_order_from_approved_target_weight(self):
        snapshot = {
            "id": 4,
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "hldg_qty": "2",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "70000"},
                }
            ],
        }
        approval = {
            "id": 3,
            "analysis_id": 2,
            "proposal": {
                "cash_weight": 0.3,
                "allocations": [
                    {"symbol": "005930", "target_weight": 0.7}
                ],
            },
        }

        draft = build_order_draft(snapshot, approval)

        self.assertEqual("DRAFT", draft["status"])
        self.assertEqual(1, len(draft["orders"]))
        order = draft["orders"][0]
        self.assertEqual("BUY", order["side"])
        self.assertEqual(8, order["quantity"])
        self.assertEqual(10, order["target_quantity"])
        self.assertEqual("70000", order["limit_price"])
        self.assertEqual(64, len(order["idempotency_key"]))

    def test_omitted_position_is_planned_as_full_sale(self):
        snapshot = {
            "id": 4,
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "2",
                    "currency": "KRW",
                    "market_data": {"price": "70000"},
                }
            ],
        }
        approval = {"id": 3, "proposal": {"allocations": []}}

        order = build_order_draft(snapshot, approval)["orders"][0]

        self.assertEqual("SELL", order["side"])
        self.assertEqual(2, order["quantity"])
        self.assertEqual(0, order["target_quantity"])

    def test_overseas_position_is_blocked_without_base_currency_valuation(self):
        snapshot = {
            "id": 4,
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "AAPL",
                    "hldg_qty": "2",
                    "currency": "USD",
                    "market_data": {"price": "200"},
                }
            ],
        }
        approval = {
            "id": 3,
            "proposal": {
                "allocations": [{"symbol": "AAPL", "target_weight": 0.1}]
            },
        }

        draft = build_order_draft(snapshot, approval)

        self.assertEqual("BLOCKED", draft["status"])
        self.assertEqual([], draft["orders"])
        self.assertIn("AAPL", draft["blockers"][0])

    def test_overseas_order_uses_base_price_and_keeps_foreign_limit_price(self):
        snapshot = {
            "id": 4,
            "total_evaluation_amount": "3000000",
            "positions": [
                {
                    "pdno": "AAPL",
                    "hldg_qty": "2",
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {"price": "200", "base_price": "300000"},
                }
            ],
        }
        approval = {
            "id": 3,
            "analysis_id": 2,
            "proposal": {
                "allocations": [{"symbol": "AAPL", "target_weight": 0.5}]
            },
        }

        draft = build_order_draft(snapshot, approval)

        self.assertEqual("DRAFT", draft["status"])
        order = draft["orders"][0]
        self.assertEqual("BUY", order["side"])
        self.assertEqual(3, order["quantity"])
        self.assertEqual(5, order["target_quantity"])
        self.assertEqual("200", order["limit_price"])
        self.assertEqual("USD", order["currency"])
        self.assertEqual("300000", order["base_price"])
        self.assertEqual("KRW", order["base_currency"])

    def test_missing_quote_is_rejected(self):
        snapshot = {
            "id": 4,
            "total_evaluation_amount": "1000000",
            "positions": [
                {"pdno": "005930", "hldg_qty": "2", "currency": "KRW"}
            ],
        }
        approval = {
            "id": 3,
            "proposal": {
                "allocations": [{"symbol": "005930", "target_weight": 0.1}]
            },
        }

        with self.assertRaisesRegex(OrderPlanError, "현재가"):
            build_order_draft(snapshot, approval)


if __name__ == "__main__":
    unittest.main()
