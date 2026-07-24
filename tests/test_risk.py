import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from make_me_rich.risk import (
    RiskEngine,
    RiskPolicy,
    RiskPolicyError,
    build_proposal_risk_plan,
)


POLICY = """
version = 1
[portfolio]
max_position_weight = 0.10
max_country_weight = 0.70
max_currency_weight = 0.80
min_cash_weight = 0.05
[trading]
max_orders_per_trading_day = 10
max_daily_turnover = 0.20
allow_market_orders = false
require_fresh_quote = true
max_quote_age_minutes = 10
[automation]
require_source_attribution = true
allow_ai_policy_changes = false
"""


def valid_plan():
    return {
        "allocations": [
            {
                "symbol": "005930",
                "country": "KR",
                "currency": "KRW",
                "target_weight": 0.1,
                "quote_age_minutes": 0.1,
            }
        ],
        "cash_weight": 0.9,
        "order_count": 1,
        "turnover": 0.1,
        "contains_market_order": False,
        "all_sources_attributed": True,
        "ai_policy_changed": False,
    }


class RiskEngineTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        path = Path(self.temporary_directory.name) / "policy.toml"
        path.write_text(POLICY, encoding="utf-8")
        self.policy = RiskPolicy.from_toml(path)
        self.engine = RiskEngine(self.policy)

    def test_valid_plan_passes(self):
        self.assertEqual([], self.engine.evaluate(valid_plan()))

    def test_multiple_policy_violations_are_reported(self):
        plan = valid_plan()
        plan["allocations"][0]["target_weight"] = 0.9
        plan["allocations"][0]["quote_age_minutes"] = 11
        plan["cash_weight"] = 0.1
        plan["contains_market_order"] = True

        codes = {violation.code for violation in self.engine.evaluate(plan)}

        self.assertTrue({"max_position_weight", "max_country_weight", "max_currency_weight"} <= codes)
        self.assertTrue({"stale_quote", "market_order"} <= codes)

    def test_invalid_numeric_value_is_rejected(self):
        plan = valid_plan()
        plan["turnover"] = "not-a-number"

        with self.assertRaisesRegex(RiskPolicyError, "turnover"):
            self.engine.evaluate(plan)

    def test_trading_limit_messages_distinguish_order_count_and_turnover(self):
        plan = valid_plan()
        plan["order_count"] = 11
        plan["turnover"] = 0.25

        violations = {item.code: item.message for item in self.engine.evaluate(plan)}

        self.assertIn("11건", violations["max_orders"])
        self.assertIn("한도 10건", violations["max_orders"])
        self.assertIn("예상 25.00%", violations["max_turnover"])
        self.assertIn("한도 20.00%", violations["max_turnover"])
        self.assertIn("이번 계획 주문금액", violations["max_turnover"])

    def test_policy_rejects_string_boolean(self):
        path = Path(self.temporary_directory.name) / "invalid-policy.toml"
        path.write_text(
            POLICY.replace("allow_market_orders = false", 'allow_market_orders = "false"'),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(RiskPolicyError, "리스크 정책 파일"):
            RiskPolicy.from_toml(path)

    def test_proposal_check_only_requires_portfolio_fields(self):
        plan = {
            "evaluation_scope": "proposal",
            "allocations": valid_plan()["allocations"],
            "cash_weight": 0.9,
            "all_sources_attributed": True,
        }

        self.assertEqual([], self.engine.evaluate_proposal(plan))

    def test_build_proposal_plan_uses_account_market_data(self):
        now = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)
        snapshot = {
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "005930",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "2",
                    "market_data": {
                        "price": "50000",
                        "captured_at": (now - timedelta(seconds=5)).isoformat()
                    },
                }
            ]
        }
        proposal = {
            "status": "proposed",
            "allocations": [
                {
                    "symbol": "005930",
                    "market": "WRONG",
                    "currency": "WRONG",
                    "target_quantity": 2,
                    "max_price_deviation_rate": 0.05,
                    "source_urls": ["https://example.com/source"],
                }
            ],
        }

        plan = build_proposal_risk_plan(snapshot, proposal, now)

        self.assertEqual("proposal", plan["evaluation_scope"])
        self.assertEqual("KR", plan["allocations"][0]["country"])
        self.assertEqual("KRW", plan["allocations"][0]["currency"])
        self.assertAlmostEqual(5 / 60, plan["allocations"][0]["quote_age_minutes"])

    def test_missing_quote_is_stale_in_proposal_plan(self):
        snapshot = {
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "005930",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "2",
                    "market_data": {"price": "50000"},
                }
            ]
        }
        proposal = {
            "status": "proposed",
            "allocations": [
                {
                    "symbol": "005930",
                    "target_quantity": 2,
                    "max_price_deviation_rate": 0.05,
                    "source_urls": ["https://example.com/source"],
                }
            ],
        }

        plan = build_proposal_risk_plan(snapshot, proposal)
        codes = {item.code for item in self.engine.evaluate_proposal(plan)}

        self.assertIn("stale_quote", codes)

    def test_candidate_position_can_be_checked_before_purchase(self):
        now = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)
        snapshot = {
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "AAPL",
                    "market": "NASD",
                    "currency": "USD",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market_data": {
                        "price": "100",
                        "base_price": "100000",
                        "captured_at": now.isoformat(),
                    },
                }
            ]
        }
        proposal = {
            "allocations": [
                {
                    "symbol": "AAPL",
                    "target_quantity": 1,
                    "max_price_deviation_rate": 0.05,
                    "source_urls": ["https://example.com/source"],
                }
            ],
        }

        plan = build_proposal_risk_plan(snapshot, proposal, now)

        self.assertEqual("AAPL", plan["allocations"][0]["symbol"])
        self.assertEqual("US", plan["allocations"][0]["country"])


if __name__ == "__main__":
    unittest.main()
