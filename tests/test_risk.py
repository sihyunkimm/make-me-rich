import tempfile
import unittest
from pathlib import Path

from make_me_rich.risk import RiskEngine, RiskPolicy, RiskPolicyError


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
max_quote_age_seconds = 30
[loss_limits]
max_daily_loss = 0.02
max_drawdown = 0.10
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
                "quote_age_seconds": 5,
            }
        ],
        "cash_weight": 0.9,
        "order_count": 1,
        "turnover": 0.1,
        "daily_loss": 0,
        "drawdown": 0,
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
        plan["allocations"][0]["quote_age_seconds"] = 60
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

    def test_policy_rejects_string_boolean(self):
        path = Path(self.temporary_directory.name) / "invalid-policy.toml"
        path.write_text(
            POLICY.replace("allow_market_orders = false", 'allow_market_orders = "false"'),
            encoding="utf-8",
        )

        with self.assertRaisesRegex(RiskPolicyError, "리스크 정책 파일"):
            RiskPolicy.from_toml(path)


if __name__ == "__main__":
    unittest.main()
