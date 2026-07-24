import unittest
from datetime import datetime, timedelta, timezone

from make_me_rich.execution import (
    OrderPlanError,
    apply_broker_buying_power,
    build_order_draft,
    build_order_risk_plan,
    is_order_submission_open,
    refresh_order_draft_funding,
    split_orders_by_submission_session,
)


class OrderDraftTests(unittest.TestCase):
    def test_builds_limit_order_from_approved_target_quantity(self):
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
            "proposal": {"allocations": [{
                "symbol": "005930",
                "target_quantity": 10,
                "max_price_deviation_rate": 0.05,
            }]},
        }

        draft = build_order_draft(snapshot, approval)

        self.assertEqual("DRAFT", draft["status"])
        self.assertEqual(1, len(draft["orders"]))
        order = draft["orders"][0]
        self.assertEqual("BUY", order["side"])
        self.assertEqual(8, order["quantity"])
        self.assertEqual(10, order["target_quantity"])
        self.assertEqual("70000", order["limit_price"])
        self.assertEqual("66500.00", order["minimum_price"])
        self.assertEqual("73500.00", order["maximum_price"])
        self.assertEqual(64, len(order["idempotency_key"]))

    def test_omitted_holding_is_blocked_instead_of_sold(self):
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

        draft = build_order_draft(snapshot, approval)

        self.assertEqual("BLOCKED", draft["status"])
        self.assertEqual([], draft["orders"])
        self.assertIn("목표 수량을 명시", draft["blockers"][0])

    def test_explicit_zero_target_plans_a_full_sale(self):
        snapshot = {
            "id": 4,
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "2",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "70000"},
                },
            ],
        }
        approval = {
            "analysis_id": 20,
            "proposal": {
                "allocations": [{
                    "symbol": "005930",
                    "target_quantity": 0,
                    "max_price_deviation_rate": 0.03,
                }],
            },
        }

        draft = build_order_draft(snapshot, approval)

        order = draft["orders"][0]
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
                "allocations": [{
                    "symbol": "AAPL",
                    "target_quantity": 1,
                    "max_price_deviation_rate": 0.05,
                }]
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
            "overseas_currencies": [{"currency": "USD", "amount": "1000"}],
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
                "allocations": [{
                    "symbol": "AAPL",
                    "target_quantity": 5,
                    "max_price_deviation_rate": 0.05,
                }]
            },
        }

        draft = build_order_draft(snapshot, approval)

        self.assertEqual("DRAFT", draft["status"])
        order = draft["orders"][0]
        self.assertEqual("BUY", order["side"])
        self.assertEqual(3, order["quantity"])
        self.assertEqual(5, order["target_quantity"])
        self.assertEqual("200", order["limit_price"])
        self.assertEqual("190.00", order["minimum_price"])
        self.assertEqual("210.00", order["maximum_price"])
        self.assertEqual("USD", order["currency"])
        self.assertEqual("300000", order["base_price"])
        self.assertEqual("KRW", order["base_currency"])
        self.assertEqual("us", order["submission_session"]["group"])
        self.assertEqual("미국 정규장", order["submission_session"]["label"])

    def test_overseas_buy_waits_for_currency_exchange_without_invalidating_plan(self):
        snapshot = {
            "id": 4,
            "total_evaluation_amount": "1000000",
            "overseas_currencies": [],
            "positions": [
                {
                    "pdno": "AAPL",
                    "hldg_qty": "0",
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {"price": "100", "base_price": "100000"},
                }
            ],
        }
        approval = {
            "id": 3,
            "proposal": {
                "allocations": [{
                    "symbol": "AAPL",
                    "target_quantity": 1,
                    "max_price_deviation_rate": 0.05,
                }]
            },
        }

        draft = build_order_draft(snapshot, approval)

        self.assertEqual("AWAITING_FX", draft["status"])
        self.assertEqual([], draft["blockers"])
        self.assertEqual(
            [{
                "currency": "USD",
                "required_amount": "100",
                "available_amount": "0",
                "shortfall_amount": "100",
            }],
            draft["foreign_funding"],
        )
        self.assertTrue(draft["requires_foreign_exchange"])
        self.assertEqual(
            [
                {
                    "from_currency": "KRW",
                    "to_currency": "USD",
                    "amount": "100",
                    "reason": "foreign_buy_shortfall",
                }
            ],
            draft["foreign_exchange_actions"],
        )

        funded = refresh_order_draft_funding(
            draft,
            {"overseas_currencies": [{"currency": "USD", "amount": "100"}]},
        )

        self.assertEqual("DRAFT", funded["status"])
        self.assertFalse(funded["requires_foreign_exchange"])
        self.assertEqual([], funded["foreign_exchange_actions"])

    def test_paper_overseas_buy_never_waits_for_manual_exchange(self):
        snapshot = {
            "id": 4,
            "environment": "paper",
            "total_evaluation_amount": "1000000",
            "overseas_currencies": [],
            "positions": [
                {
                    "pdno": "AAPL",
                    "hldg_qty": "0",
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {"price": "100", "base_price": "140000"},
                }
            ],
        }
        approval = {
            "id": 3,
            "proposal": {
                "allocations": [{
                    "symbol": "AAPL",
                    "target_quantity": 1,
                    "max_price_deviation_rate": 0.05,
                }]
            },
        }

        draft = build_order_draft(snapshot, approval)

        self.assertEqual("DRAFT", draft["status"])
        self.assertEqual("paper_broker_managed", draft["funding_mode"])
        self.assertFalse(draft["requires_foreign_exchange"])
        self.assertEqual([], draft["foreign_exchange_actions"])

    def test_paper_broker_integrated_buying_power_allows_order(self):
        draft = {
            "status": "DRAFT",
            "orders": [{
                "symbol": "AAPL",
                "market": "NASD",
                "currency": "USD",
                "side": "BUY",
                "quantity": 600,
                "limit_price": "200",
            }],
            "blockers": [],
        }

        refreshed = apply_broker_buying_power(
            draft,
            {"environment": "paper"},
            [{
                "tr_crcy_cd": "USD",
                "ovrs_ord_psbl_amt": "100000",
                "frcr_ord_psbl_amt1": "211514.98",
                "echm_af_ord_psbl_amt": "100000",
                "exrt": "1469.4",
            }],
        )

        self.assertEqual("DRAFT", refreshed["status"])
        self.assertFalse(refreshed["requires_foreign_exchange"])
        self.assertEqual(
            "paper_virtual_integrated",
            refreshed["foreign_funding"][0]["funding_mode"],
        )
        self.assertEqual(
            "211514.98",
            refreshed["foreign_funding"][0]["available_amount"],
        )

    def test_live_only_waits_for_fx_when_integrated_buying_power_is_insufficient(self):
        draft = {
            "status": "DRAFT",
            "orders": [{
                "symbol": "AAPL",
                "market": "NASD",
                "currency": "USD",
                "side": "BUY",
                "quantity": 2,
                "limit_price": "100",
            }],
            "blockers": [],
        }

        refreshed = apply_broker_buying_power(
            draft,
            {"environment": "live"},
            [{
                "tr_crcy_cd": "USD",
                "ovrs_ord_psbl_amt": "50",
                "frcr_ord_psbl_amt1": "150",
                "echm_af_ord_psbl_amt": "250",
                "exrt": "1400",
            }],
        )

        self.assertEqual("AWAITING_FX", refreshed["status"])
        self.assertTrue(refreshed["requires_foreign_exchange"])
        self.assertEqual("50", refreshed["foreign_exchange_actions"][0]["amount"])

    def test_domestic_order_carries_submission_session(self):
        snapshot = {
            "id": 4,
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "100000"},
                }
            ],
        }
        approval = {
            "id": 3,
            "analysis_id": 2,
            "proposal": {
                "allocations": [{
                    "symbol": "005930",
                    "target_quantity": 1,
                    "max_price_deviation_rate": 0.05,
                }]
            },
        }

        order = build_order_draft(snapshot, approval)["orders"][0]

        self.assertEqual("domestic", order["submission_session"]["group"])
        self.assertEqual("09:00~15:30", order["submission_session"]["regular_hours"])

    def test_submission_open_uses_market_timezone(self):
        order = {"market": "KRX"}
        open_time = datetime(2026, 7, 7, 10, 0, tzinfo=timezone(timedelta(hours=9)))
        closed_time = datetime(2026, 7, 7, 17, 0, tzinfo=timezone(timedelta(hours=9)))

        self.assertTrue(is_order_submission_open(order, open_time))
        self.assertFalse(is_order_submission_open(order, closed_time))

    def test_mixed_market_orders_wait_for_each_market_session(self):
        orders = [
            {"id": 1, "market": "KRX", "symbol": "005930"},
            {"id": 2, "market": "NASD", "symbol": "AAPL"},
        ]
        korea_regular_hours = datetime(
            2026, 7, 7, 10, 0, tzinfo=timezone(timedelta(hours=9))
        )

        ready, waiting = split_orders_by_submission_session(
            orders,
            korea_regular_hours,
        )

        self.assertEqual([1], [order["id"] for order in ready])
        self.assertEqual([2], [order["id"] for order in waiting])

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
                "allocations": [{
                    "symbol": "005930",
                    "target_quantity": 1,
                    "max_price_deviation_rate": 0.05,
                }]
            },
        }

        with self.assertRaisesRegex(OrderPlanError, "현재가"):
            build_order_draft(snapshot, approval)

    def test_order_risk_plan_calculates_turnover_from_base_notional(self):
        proposal_plan = {
            "allocations": [],
            "cash_weight": 1.0,
            "all_sources_attributed": True,
        }
        order_plan = {
            "id": 8,
            "approval_id": 3,
            "plan": {
                "orders": [
                    {
                        "quantity": 2,
                        "base_price": "100000",
                        "order_type": "LIMIT",
                    }
                ]
            },
        }

        plan = build_order_risk_plan(
            proposal_plan,
            order_plan,
            "1000000",
            {
                "submitted_order_count": 2,
                "submitted_turnover_notional": 100000,
            },
        )

        self.assertEqual("order_plan", plan["evaluation_scope"])
        self.assertEqual(8, plan["order_plan_id"])
        self.assertEqual(3, plan["order_count"])
        self.assertEqual(0.3, plan["turnover"])
        self.assertNotIn("daily_loss", plan)
        self.assertNotIn("drawdown", plan)
        self.assertFalse(plan["contains_market_order"])

    def test_draft_is_blocked_when_target_requires_no_orders(self):
        snapshot = {
            "id": 4,
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "1",
                    "currency": "KRW",
                    "market_data": {"price": "100000"},
                }
            ],
        }
        approval = {
            "analysis_id": 2,
            "proposal": {
                "allocations": [{
                    "symbol": "005930",
                    "target_quantity": 1,
                    "max_price_deviation_rate": 0.05,
                }]
            },
        }

        draft = build_order_draft(snapshot, approval)

        self.assertEqual("BLOCKED", draft["status"])
        self.assertIn("실행할 주문이 없습니다", draft["blockers"][0])


if __name__ == "__main__":
    unittest.main()
