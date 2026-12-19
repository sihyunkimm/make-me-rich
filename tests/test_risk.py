import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from make_me_rich.risk import (
    instrument_country,
    project_account_after_plan,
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


def _krx_position(symbol, name, quantity, price):
    return {
        "pdno": symbol,
        "prdt_name": name,
        "market": "KRX",
        "currency": "KRW",
        "hldg_qty": str(quantity),
        "market_data": {"price": str(price), "captured_at": _NOW.isoformat()},
    }


_NOW = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)


class InstrumentCountryTests(unittest.TestCase):
    """A KRX fund is exposed to whatever it tracks, not to the KRX."""

    def test_a_won_denominated_us_equity_fund_is_not_korean_exposure(self):
        self.assertEqual(
            "US",
            instrument_country(
                {"market": "KRX", "prdt_name": "TIGER 미국S&P500"}
            ),
        )

    def test_a_domestic_index_fund_stays_korean(self):
        self.assertEqual(
            "KR", instrument_country({"market": "KRX", "prdt_name": "KODEX 200"})
        )

    def test_a_fund_naming_no_country_falls_back_to_its_exchange(self):
        self.assertEqual(
            "KR",
            instrument_country(
                {"market": "KRX", "prdt_name": "KODEX 종합채권(AA-이상)액티브"}
            ),
        )

    def test_a_single_company_is_read_from_its_exchange_not_its_name(self):
        """A company name is a name. Reading one for country words would put a
        Korean issuer whose brand mentions a foreign market in that market."""
        self.assertEqual(
            "KR",
            instrument_country({"market": "KRX", "prdt_name": "미국물산"}),
        )

    def test_a_plan_split_between_seoul_and_new_york_clears_the_country_limit(self):
        """The whole point of judging by product. Half the account in a KRX
        S&P 500 fund is not 100% Korean concentration, and refusing it as such
        left 국가 비중 한도 unable to distinguish any two KRX holdings."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        path = Path(temporary_directory.name) / "policy.toml"
        path.write_text(POLICY, encoding="utf-8")
        engine = RiskEngine(RiskPolicy.from_toml(path))
        snapshot = {
            "total_evaluation_amount": "1000000",
            "positions": [
                _krx_position("069500", "KODEX 200", 5, 50000),
                _krx_position("360750", "TIGER 미국S&P500", 5, 50000),
            ],
        }
        proposal = {
            "status": "proposed",
            "allocations": [
                {
                    "symbol": symbol,
                    "target_quantity": 5,
                    "max_price_deviation_rate": 0.05,
                    "source_urls": ["https://example.com/source"],
                }
                for symbol in ("069500", "360750")
            ],
        }

        plan = build_proposal_risk_plan(snapshot, proposal, _NOW)
        plan.update(
            order_count=2,
            turnover=0.1,
            contains_market_order=False,
            ai_policy_changed=False,
        )
        countries = {
            allocation["symbol"]: allocation["country"]
            for allocation in plan["allocations"]
        }

        self.assertEqual({"069500": "KR", "360750": "US"}, countries)
        self.assertNotIn(
            "max_country_weight",
            {violation.code for violation in engine.evaluate(plan)},
        )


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

    def test_a_plan_landing_exactly_on_a_group_limit_passes(self):
        """A weight is a sum of quotients, and the sum overshoots in the last
        bits: ten holdings of 7% add up to 0.7000000000000002. The limit the
        user set could not be used in full - every plan that reached it was
        refused, with a message about country concentration."""
        plan = valid_plan()
        plan["allocations"] = [
            {
                "symbol": f"0059{index:02d}",
                "country": "KR",
                "currency": "KRW",
                "target_weight": 0.07,
                "quote_age_minutes": 1,
            }
            for index in range(10)
        ]
        plan["cash_weight"] = 0.30
        plan["foreign_cash_weight"] = 0.0

        codes = {violation.code for violation in self.engine.evaluate(plan)}

        self.assertNotIn("max_country_weight", codes)
        self.assertNotIn("max_currency_weight", codes)

    def test_a_plan_over_a_group_limit_is_still_refused(self):
        plan = valid_plan()
        plan["allocations"] = [
            {
                "symbol": f"0059{index:02d}",
                "country": "KR",
                "currency": "KRW",
                "target_weight": 0.08,
                "quote_age_minutes": 1,
            }
            for index in range(10)
        ]
        plan["cash_weight"] = 0.20
        plan["foreign_cash_weight"] = 0.0

        codes = {violation.code for violation in self.engine.evaluate(plan)}

        self.assertIn("max_country_weight", codes)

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


class AccountProjectionTests(unittest.TestCase):
    """How a purchase actually moves this account, measured from its own history.

    Seven fills: one domestic buy moved the KRW cash line, six overseas buys did
    not move it at all. In the paper environment KIS funds an overseas order from
    its own per-currency buying power, so it adds an asset without spending the
    deposit. `1 - invested` described neither case.
    """

    SNAPSHOT = {
        "environment": "paper",
        "total_evaluation_amount": "10000000",
        "cash_evaluation_amount": "8000000",
        "overseas_currencies": [],
        "positions": [
            {
                "pdno": "005930",
                "market": "KRX",
                "currency": "KRW",
                "hldg_qty": "0",
                "market_data": {"price": "1000000"},
            },
            {
                "pdno": "AAPL",
                "market": "NASD",
                "currency": "USD",
                "hldg_qty": "0",
                "market_data": {"price": "700", "base_price": "1000000"},
            },
        ],
    }

    def _project(self, **quantities):
        return project_account_after_plan(
            self.SNAPSHOT,
            [
                {"symbol": symbol, "target_quantity": quantity}
                for symbol, quantity in quantities.items()
            ],
        )

    def test_doing_nothing_leaves_the_account_where_it_is(self):
        projected = self._project()

        self.assertEqual(8000000, projected["krw_cash"])
        self.assertEqual(10000000, projected["total_value"])
        self.assertAlmostEqual(0.8, projected["cash_weight"])

    def test_a_domestic_buy_spends_the_deposit_at_a_constant_total(self):
        projected = self._project(**{"005930": 3})

        self.assertEqual(5000000, projected["krw_cash"])
        self.assertEqual(10000000, projected["total_value"])
        self.assertAlmostEqual(0.5, projected["cash_weight"])

    def test_an_overseas_buy_grows_the_total_and_spares_the_deposit(self):
        projected = self._project(AAPL=3)

        self.assertEqual(8000000, projected["krw_cash"])
        self.assertEqual(13000000, projected["total_value"])
        self.assertAlmostEqual(8 / 13, projected["cash_weight"])

    def test_overseas_buying_cannot_reach_a_cash_target_on_its_own(self):
        # The plan qwen3:8b produced for "원화 예수금 30%까지 축소" was entirely
        # overseas. Under the old arithmetic it read as 30%; it is nowhere near.
        projected = self._project(AAPL=6)

        self.assertGreater(projected["cash_weight"], 0.4)

    def test_a_foreign_balance_is_an_asset_not_spendable_cash(self):
        snapshot = dict(
            self.SNAPSHOT,
            overseas_currencies=[{"currency": "USD", "krw_amount": "3000000"}],
        )

        projected = project_account_after_plan(snapshot, [])

        self.assertEqual(5000000, projected["krw_cash"])
        self.assertAlmostEqual(0.5, projected["cash_weight"])


if __name__ == "__main__":
    unittest.main()
