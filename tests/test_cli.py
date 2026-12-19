import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock, patch

from make_me_rich import cli
from make_me_rich.cli import (
    ANALYSIS_STALLED_FORMAT_ATTEMPTS,
    PlanGenerationCanceled,
    build_parser,
    _add_fx_valuation,
    _add_market_context,
    _collect_snapshot,
    _ensure_snapshot_fresh,
    _ensure_planning_research_context,
    _planning_quote_positions,
    _prepare_planning_market_context,
    _proposal_uses_deferred_quote,
    _risk_failure_message,
    _run_shadow,
    _reusable_snapshot,
    _save_proposal_risk_evaluation,
    _save_analysis,
    main,
)
from make_me_rich.dashboard import APPROVAL_SNAPSHOT_MAX_AGE_MINUTES
from make_me_rich.ollama_client import OllamaApiError, OllamaTransientError
from make_me_rich.config import KisSettings, OllamaSettings
from make_me_rich.kis import KisApiError, KisRequestCanceled
from make_me_rich.universe import DEFAULT_INSTRUMENTS
from make_me_rich.reconciliation import execution_state as _execution_state
from make_me_rich.risk import RiskPolicy
from make_me_rich.storage import SnapshotStore


def run_shadow_flow(argv: list[str]) -> int:
    """Run the planning flow with CLI defaults, the way the dashboard drives it.

    The CLI only exposes `run` and `token` now, so these tests call the planner
    directly. The exit-code contract of the old subcommand is reproduced here so
    the assertions still describe what a caller observes on failure.
    """
    try:
        _run_shadow(build_parser().parse_args(argv))
    except (OllamaApiError, KisApiError):
        return 1
    return 0


class CliTests(unittest.TestCase):
    USER_PORTFOLIO_REQUEST = (
        "s&p 500 50퍼센트, 단기채 etf 20퍼센트, 적당한 개별주 30퍼센트로 구성하고, "
        "현재 가지고있는 종목은 개별에 포함, 개별주 30퍼센트 중 각 개별주 는 최대 비중을 10퍼센트로"
    )

    def test_risk_failure_reports_attempt_count_and_last_violations(self):
        message = _risk_failure_message(
            {
                "violations": [
                    {
                        "code": "max_position_weight",
                        "message": "005930 목표 비중 25.00%가 한도를 초과합니다.",
                    }
                ]
            }
        )

        self.assertIn("8회의 리스크 검사", message)
        self.assertIn("마지막 위반", message)
        self.assertIn("005930 목표 비중 25.00%", message)

    def test_stalled_risk_failure_reports_early_stop(self):
        message = _risk_failure_message(
            {
                "violations": [
                    {
                        "code": "max_turnover",
                        "message": "예상 56.74%, 한도 55.00%",
                    }
                ]
            },
            attempt_count=3,
            stalled=True,
        )

        self.assertIn("3회의 리스크 검사", message)
        self.assertIn("동일한 목표 수량과 위반이 3회 반복", message)
        self.assertIn("예상 56.74%, 한도 55.00%", message)

    def test_selected_deferred_quote_requires_quantity_revision(self):
        snapshot = {
            "positions": [
                {
                    "pdno": "AAPL",
                    "market_data": {"quote_status": "deferred_until_selected"},
                },
                {"pdno": "MSFT", "market_data": {"price": "400"}},
            ]
        }

        self.assertTrue(
            _proposal_uses_deferred_quote(
                snapshot,
                {"allocations": [{"symbol": "AAPL", "target_quantity": 1}]},
            )
        )
        self.assertFalse(
            _proposal_uses_deferred_quote(
                snapshot,
                {"allocations": [{"symbol": "MSFT", "target_quantity": 1}]},
            )
        )

    def test_planning_quotes_are_bounded_but_keep_requested_etfs_and_holdings(self):
        positions = [
            {
                "pdno": "HELD",
                "market": "KRX",
                "hldg_qty": "1",
                "eligible_for_proposal": True,
            },
            *[
                {
                    "pdno": f"KR{index:02d}",
                    "market": "KRX",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
                for index in range(20)
            ],
            *[
                {
                    "pdno": symbol,
                    "market": "AMEX" if symbol in {"SPY", "BIL", "SGOV"} else "NASD",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
                for symbol in [
                    "SPY",
                    "BIL",
                    "SGOV",
                    *[f"US{index:02d}" for index in range(20)],
                ]
            ],
        ]

        selected = _planning_quote_positions(
            positions,
            self.USER_PORTFOLIO_REQUEST,
            candidate_limit=20,
        )
        symbols = {str(item["pdno"]) for item in selected}

        self.assertEqual(21, len(selected))
        self.assertIn("HELD", symbols)
        self.assertIn("SPY", symbols)
        self.assertIn("BIL", symbols)
        self.assertIn("SGOV", symbols)

    #: Ten companies and three funds, in the order the universe lists them:
    #: every company first, which is what used to starve the funds.
    def _stocks_and_funds(self):
        return [
            *[
                {
                    "pdno": f"KR{index:02d}",
                    "prdt_name": f"한국 종목 {index}",
                    "market": "KRX",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
                for index in range(10)
            ],
            *[
                {
                    "pdno": symbol,
                    "prdt_name": name,
                    "market": "KRX",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
                for symbol, name in (
                    ("069500", "KODEX 200"),
                    ("360750", "TIGER 미국S&P500"),
                    ("153130", "KODEX 단기채권"),
                )
            ],
        ]

    def test_a_fund_is_quoted_even_when_nothing_asks_for_one(self):
        # Taking candidates in list order spent the whole quote budget on
        # companies, so the model could only reach a fund it had no price for.
        selected = _planning_quote_positions(
            self._stocks_and_funds(), "", candidate_limit=4
        )

        self.assertEqual(
            ["KR00", "069500", "KR01", "360750"],
            [item["pdno"] for item in selected],
        )

    def test_a_requested_bucket_brings_its_own_funds_forward(self):
        # Which funds those are is the classifier's answer, not a ticker list
        # kept here - that list still named SPY and BIL long after the account
        # stopped being able to buy either.
        selected = _planning_quote_positions(
            self._stocks_and_funds(), "S&P500 30%로 구성해.", candidate_limit=4
        )

        self.assertEqual(
            ["KR00", "360750", "KR01", "069500"],
            [item["pdno"] for item in selected],
        )

    def test_a_requested_bond_bucket_brings_its_own_funds_forward(self):
        selected = _planning_quote_positions(
            self._stocks_and_funds(), "단기채 ETF 20%로 구성해.", candidate_limit=2
        )

        self.assertEqual(
            ["KR00", "153130"], [item["pdno"] for item in selected]
        )

    def test_planning_quotes_keep_named_quantities_outside_requested_country(self):
        positions = [
            *[
                {
                    "pdno": f"KR{index:02d}",
                    "prdt_name": f"한국 종목 {index}",
                    "market": "KRX",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
                for index in range(5)
            ],
            {
                "pdno": "AAPL",
                "prdt_name": "Apple",
                "market": "NASD",
                "hldg_qty": "0",
                "eligible_for_proposal": True,
            },
        ]

        selected = _planning_quote_positions(
            positions,
            "AAPL 2주와 한국 개별주 30%로 하고 나머지는 현금으로 구성해.",
            candidate_limit=4,
        )

        self.assertEqual(
            ["AAPL", "KR00", "KR01", "KR02"],
            [item["pdno"] for item in selected],
        )

    def test_planning_quotes_keep_named_caps_outside_requested_country(self):
        positions = [
            *[
                {
                    "pdno": f"KR{index:02d}",
                    "prdt_name": f"한국 종목 {index}",
                    "market": "KRX",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
                for index in range(5)
            ],
            {
                "pdno": "AAPL",
                "prdt_name": "Apple",
                "market": "NASD",
                "hldg_qty": "0",
                "eligible_for_proposal": True,
            },
        ]

        selected = _planning_quote_positions(
            positions,
            "AAPL은 최대 10%, 한국 개별주 30%로 구성해.",
            candidate_limit=4,
        )

        self.assertEqual(
            ["AAPL", "KR00", "KR01", "KR02"],
            [item["pdno"] for item in selected],
        )

    def test_planning_quotes_keep_each_named_quantity_with_a_small_limit(self):
        positions = [
            {
                "pdno": symbol,
                "prdt_name": symbol,
                "market": "AMEX",
                "hldg_qty": "0",
                "eligible_for_proposal": True,
            }
            for symbol in ("OTHER", "SPY", "BIL")
        ]

        selected = _planning_quote_positions(
            positions,
            "SPY 2주와 BIL 10주만 보유해.",
            candidate_limit=2,
        )

        self.assertEqual(
            ["BIL", "SPY"],
            sorted(item["pdno"] for item in selected),
        )

    def test_unquoted_candidates_remain_available_for_ai_selection(self):
        positions = [
            {
                "pdno": f"SYM{index:02d}",
                "market": "NASD",
                "currency": "USD",
                "hldg_qty": "0",
                "eligible_for_proposal": True,
            }
            for index in range(48)
        ]
        client = Mock()

        def add_market_context(_client, selected):
            for item in selected:
                item["market_data"] = {
                    "price": "100",
                    "source_url": "https://apiportal.koreainvestment.com/",
                }

        with patch(
            "make_me_rich.cli._add_market_context",
            side_effect=add_market_context,
        ) as add_market_context_mock:
            _prepare_planning_market_context(client, positions)

        self.assertEqual(40, add_market_context_mock.call_count)
        deferred = [
            item
            for item in positions
            if item.get("market_data", {}).get("quote_status")
            == "deferred_until_selected"
        ]
        self.assertEqual(8, len(deferred))
        self.assertTrue(all(item["eligible_for_proposal"] for item in deferred))

    def test_candidate_quote_failure_defers_remaining_candidates(self):
        positions = [
            {
                "pdno": f"SYM{index:02d}",
                "market": "NASD",
                "currency": "USD",
                "hldg_qty": "0",
                "eligible_for_proposal": True,
            }
            for index in range(5)
        ]

        with patch(
            "make_me_rich.cli._add_market_context",
            side_effect=KisApiError("quote failed"),
        ) as add_market_context:
            _prepare_planning_market_context(Mock(), positions)

        self.assertEqual(5, add_market_context.call_count)
        self.assertTrue(
            all(
                item["market_data"]["quote_status"] == "deferred_until_selected"
                for item in positions
            )
        )

    def test_a_canceled_run_stops_instead_of_finishing_the_candidate_list(self):
        # A failed quote means "this candidate is unavailable, try the next
        # one". A cancel means the opposite, and the loop above would otherwise
        # walk all twenty candidates before anyone noticed.
        positions = [
            {
                "pdno": f"SYM{index:02d}",
                "market": "KRX",
                "currency": "KRW",
                "hldg_qty": "0",
                "eligible_for_proposal": True,
            }
            for index in range(5)
        ]

        with patch(
            "make_me_rich.cli._add_market_context",
            side_effect=KisRequestCanceled("취소"),
        ) as add_market_context:
            with self.assertRaises(KisRequestCanceled):
                _prepare_planning_market_context(Mock(), positions)

        self.assertEqual(1, add_market_context.call_count)

    def test_account_exchange_rate_adds_overseas_base_price_without_research(self):
        positions = [
            {
                "pdno": "AAPL",
                "currency": "USD",
                "market_data": {"price": "200"},
            }
        ]

        _add_fx_valuation(
            positions,
            None,
            [{"currency": "USD", "exchange_rate": "1400"}],
        )

        self.assertEqual("280000", positions[0]["market_data"]["base_price"])

    def test_execution_state_distinguishes_partial_and_terminal_results(self):
        self.assertEqual(
            "PARTIALLY_FILLED",
            _execution_state({"filled_quantity": 1, "canceled": False, "rejected": False}, 2),
        )
        self.assertEqual(
            "FILLED",
            _execution_state({"filled_quantity": 2, "canceled": False, "rejected": False}, 2),
        )
        self.assertEqual(
            "CANCELED",
            _execution_state({"filled_quantity": 0, "canceled": True, "rejected": False}, 2),
        )

    def test_fx_context_adds_krw_base_price_to_overseas_quote(self):
        positions = [
            {
                "pdno": "AAPL",
                "currency": "USD",
                "market_data": {"price": "200"},
            }
        ]
        context = {
            "items": [
                {
                    "category": "fx",
                    "data": {
                        "value": "1500",
                        "currency": "USD",
                        "base_currency": "KRW",
                        "quote_unit": 1,
                    },
                    "source": {"published_at": "2026-07-02T00:00:00+00:00"},
                }
            ]
        }

        _add_fx_valuation(positions, context)

        market_data = positions[0]["market_data"]
        self.assertEqual("300000", market_data["base_price"])
        self.assertEqual("1500", market_data["fx_rate"])
        self.assertEqual("KRW", market_data["base_currency"])

    def test_snapshot_collection_includes_overseas_krw_summary(self):
        client = Mock()
        client.get_domestic_balance.return_value = {
            "positions": [],
            "summary": [{"tot_evlu_amt": "1000000"}],
        }
        client.get_overseas_balance.return_value = {
            "exchange": "NASD",
            "currency": "USD",
            "positions": [],
            "summary": [],
        }
        client.get_overseas_present_balance.return_value = {
            "positions": [],
            "cash": [
                {
                    "crcy_cd": "USD",
                    "crcy_cd_name": "미국달러",
                    "frcr_dncl_amt_2": "205.24",
                    "frcr_evlu_amt2": "281199",
                    "frst_bltn_exrt": "1370.1",
                }
            ],
            "summary": [
                {"frcr_evlu_tota": "281199", "tot_asst_amt": "530537"}
            ],
        }

        balance = _collect_snapshot(client, "paper")

        self.assertEqual("281199", balance["overseas_summary"][0]["frcr_evlu_tota"])
        self.assertEqual(
            {
                "currency": "USD",
                "name": "미국달러",
                "amount": "205.24",
                "krw_amount": "281199",
                "exchange_rate": "1370.1",
            },
            balance["overseas_cash"][0],
        )
        client.get_overseas_present_balance.assert_called_once_with()

    def test_snapshot_collection_omits_zero_overseas_currencies(self):
        client = Mock()
        client.get_domestic_balance.return_value = {"positions": [], "summary": []}
        client.get_overseas_balance.return_value = {
            "exchange": "NASD",
            "currency": "USD",
            "positions": [],
            "summary": [],
        }
        client.get_overseas_present_balance.return_value = {
            "positions": [],
            "cash": [
                {
                    "crcy_cd": "USD",
                    "frcr_dncl_amt_2": "0.000000",
                    "frcr_evlu_amt2": "0.000000",
                }
            ],
            "summary": [{"frcr_evlu_tota": "387369500"}],
        }

        balance = _collect_snapshot(client, "paper")

        self.assertEqual([], balance["overseas_cash"])

    def test_snapshot_collection_keeps_exchange_rate_for_zero_currency_balance(self):
        client = Mock()
        client.get_domestic_balance.return_value = {"positions": [], "summary": []}
        client.get_overseas_present_balance.return_value = {
            "positions": [],
            "cash": [
                {
                    "crcy_cd": "USD",
                    "frcr_dncl_amt_2": "0",
                    "frcr_evlu_amt2": "0",
                    "frst_bltn_exrt": "1400",
                }
            ],
            "summary": [],
        }

        balance = _collect_snapshot(client, "paper")

        self.assertEqual([], balance["overseas_cash"])
        self.assertEqual(
            [{"currency": "USD", "exchange_rate": "1400"}],
            balance["overseas_exchange_rates"],
        )

    def test_proposed_portfolio_is_saved_as_risk_evaluation(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = SnapshotStore(Path(temporary_directory) / "risk.db")
            captured_at = datetime.now(timezone.utc).isoformat()
            snapshot_id = store.save_balance(
                {
                    "positions": [
                        {
                            "pdno": "005930",
                            "hldg_qty": "1",
                            "market": "KRX",
                            "currency": "KRW",
                            "market_data": {
                                "captured_at": captured_at,
                                "price": "100000",
                            },
                        }
                    ],
                    "summary": [{"tot_evlu_amt": "1000000"}],
                },
                "paper",
            )
            proposal = {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "005930",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "source_urls": ["https://example.com/source"],
                    }
                ],
            }

            evaluation_id = _save_proposal_risk_evaluation(
                store,
                store.latest(),
                proposal,
                Path("config/risk-policy.example.toml"),
                analysis_id=17,
            )

            evaluation = store.latest_risk_evaluation()
            self.assertEqual(snapshot_id, store.latest()["id"])
            self.assertEqual(evaluation_id, evaluation["id"])
            self.assertEqual("proposal", evaluation["plan"]["evaluation_scope"])
            self.assertEqual(snapshot_id, evaluation["plan"]["snapshot_id"])
            self.assertEqual(17, evaluation["plan"]["analysis_id"])

    def test_proposal_risk_rejects_quantities_over_account_value(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = SnapshotStore(Path(temporary_directory) / "risk.db")
            captured_at = datetime.now(timezone.utc).isoformat()
            store.save_balance(
                {
                    "positions": [
                        {
                            "pdno": "005930",
                            "hldg_qty": "1",
                            "market": "KRX",
                            "currency": "KRW",
                            "market_data": {
                                "captured_at": captured_at,
                                "price": "255000",
                            },
                        }
                    ],
                    "summary": [{"tot_evlu_amt": "9969960"}],
                },
                "paper",
            )
            proposal = {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "005930",
                        "target_quantity": 40,
                        "max_price_deviation_rate": 0.05,
                        "source_urls": ["https://example.com/source"],
                    }
                ],
            }

            _save_proposal_risk_evaluation(
                store,
                store.latest(),
                proposal,
                Path("config/risk-policy.example.toml"),
                analysis_id=17,
            )

            evaluation = store.latest_risk_evaluation()
            self.assertFalse(evaluation["passed"])
            self.assertIn(
                "cash_weight_range",
                {item["code"] for item in evaluation["violations"]},
            )

    def test_missing_selected_quote_is_saved_as_retryable_risk_feedback(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = SnapshotStore(Path(temporary_directory) / "risk.db")
            store.save_balance(
                {
                    "positions": [
                        {
                            "pdno": "SGOV",
                            "hldg_qty": "0",
                            "market": "AMEX",
                            "currency": "USD",
                            "eligible_for_proposal": True,
                            "market_data": {
                                "captured_at": datetime.now(timezone.utc).isoformat(),
                                "price": "",
                                "base_price": None,
                            },
                        }
                    ],
                    "summary": [{"tot_evlu_amt": "9964460"}],
                },
                "paper",
            )
            proposal = {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "SGOV",
                        "target_quantity": 30,
                        "max_price_deviation_rate": 0.05,
                    }
                ],
            }

            _save_proposal_risk_evaluation(
                store,
                store.latest(),
                proposal,
                Path("config/risk-policy.example.toml"),
                analysis_id=18,
            )

            evaluation = store.latest_risk_evaluation()
            self.assertFalse(evaluation["passed"])
            self.assertEqual(18, evaluation["plan"]["analysis_id"])
            self.assertEqual(
                ["proposal_market_data_unavailable"],
                [item["code"] for item in evaluation["violations"]],
            )

    def test_saved_research_context_is_passed_to_analysis(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = SnapshotStore(Path(temporary_directory) / "analysis.db")
            snapshot_id = store.save_balance({"positions": [], "summary": []}, "paper")
            context = {
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "items": [{"category": "news"}],
            }
            store.save_research_context(context)
            analysis = {
                "response_id": "resp_test",
                "model": "gpt-5.4-mini",
                "result": {"decision": "hold"},
            }

            with (
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
            ):
                ollama_client.return_value.analyze_snapshot.return_value = analysis
                _save_analysis(store, store.latest(), Path(".env"), 120)

            ollama_client.return_value.analyze_snapshot.assert_called_once_with(
                store.latest(),
                context,
                None,
                None,
                user_request="",
                format_feedback=None,
                proposal_required=False,
                account_drift=None,
            )
            self.assertEqual(snapshot_id, store.latest_analysis()["snapshot_id"])

    def test_invalid_analysis_response_is_sent_back_for_one_retry(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = SnapshotStore(Path(temporary_directory) / "analysis.db")
            store.save_balance({"positions": [], "summary": []}, "paper")
            analysis = {
                "response_id": "fixed",
                "model": "qwen3:8b",
                "result": {"decision": "hold"},
            }
            with (
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
            ):
                ollama_client.return_value.analyze_snapshot.side_effect = [
                    OllamaApiError("invalid response"),
                    analysis,
                ]
                _save_analysis(store, store.latest(), Path(".env"), 120)

            self.assertEqual(2, ollama_client.return_value.analyze_snapshot.call_count)
            retry = ollama_client.return_value.analyze_snapshot.call_args_list[1]
            self.assertEqual("invalid_analysis_response", retry.kwargs["format_feedback"][0]["code"])

    def test_user_request_constraint_violation_is_sent_back_for_retry(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = SnapshotStore(Path(temporary_directory) / "analysis.db")
            store.save_balance({"positions": [], "summary": []}, "paper")
            analysis = {
                "response_id": "fixed",
                "model": "qwen3:8b",
                "result": {"decision": "review", "proposal": {"status": "proposed"}},
            }
            with (
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
            ):
                ollama_client.return_value.analyze_snapshot.side_effect = [
                    OllamaApiError("S&P 500 목표 비중이 요청과 다릅니다."),
                    analysis,
                ]
                _save_analysis(
                    store,
                    store.latest(),
                    Path(".env"),
                    120,
                    user_request=self.USER_PORTFOLIO_REQUEST,
                    require_proposal=True,
                )

            retry = ollama_client.return_value.analyze_snapshot.call_args_list[1]
            self.assertEqual(
                "S&P 500 목표 비중이 요청과 다릅니다.",
                retry.kwargs["format_feedback"][0]["message"],
            )
            self.assertEqual(
                self.USER_PORTFOLIO_REQUEST,
                retry.kwargs["user_request"],
            )

    def test_invalid_analysis_response_retries_until_fifth_attempt(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = SnapshotStore(Path(temporary_directory) / "analysis.db")
            store.save_balance({"positions": [], "summary": []}, "paper")
            analysis = {
                "response_id": "fixed",
                "model": "qwen3:8b",
                "result": {"decision": "hold"},
            }
            with (
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
            ):
                ollama_client.return_value.analyze_snapshot.side_effect = [
                    OllamaApiError("first invalid response"),
                    OllamaApiError("second invalid response"),
                    OllamaApiError("third invalid response"),
                    OllamaApiError("fourth invalid response"),
                    analysis,
                ]
                _save_analysis(store, store.latest(), Path(".env"), 120)

            self.assertEqual(5, ollama_client.return_value.analyze_snapshot.call_count)
            final_retry = ollama_client.return_value.analyze_snapshot.call_args_list[4]
            self.assertEqual(
                [
                    "first invalid response",
                    "second invalid response",
                    "third invalid response",
                    "fourth invalid response",
                ],
                [item["message"] for item in final_retry.kwargs["format_feedback"]],
            )

    def test_transient_ai_timeout_retries_without_format_feedback(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = SnapshotStore(Path(temporary_directory) / "analysis.db")
            store.save_balance({"positions": [], "summary": []}, "paper")
            analysis = {
                "response_id": "after-timeout",
                "model": "qwen3:8b",
                "result": {"decision": "hold"},
            }
            retry_callback = Mock()
            with (
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
                patch("make_me_rich.cli.time.sleep") as sleep,
            ):
                ollama_client.return_value.analyze_snapshot.side_effect = [
                    OllamaTransientError("Ollama 응답이 제한 시간을 넘겼습니다."),
                    analysis,
                ]
                _save_analysis(
                    store,
                    store.latest(),
                    Path(".env"),
                    120,
                    on_transport_retry=retry_callback,
                )

            self.assertEqual(2, ollama_client.return_value.analyze_snapshot.call_count)
            self.assertIsNone(
                ollama_client.return_value.analyze_snapshot.call_args_list[1].kwargs[
                    "format_feedback"
                ]
            )
            self.assertTrue(
                ollama_client.return_value.analyze_snapshot.call_args_list[1].kwargs[
                    "quoted_candidates_only"
                ]
            )
            retry_callback.assert_called_once()
            sleep.assert_called_once_with(2.0)

    def test_analysis_receives_risk_constraints(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            store = SnapshotStore(root / "analysis.db")
            store.save_balance({"positions": [], "summary": []}, "paper")
            policy_path = root / "risk.toml"
            policy_path.write_text(
                """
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
""".strip(),
                encoding="utf-8",
            )
            analysis = {
                "response_id": "response",
                "model": "qwen3:8b",
                "result": {"decision": "hold"},
            }

            with (
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
            ):
                ollama_client.return_value.analyze_snapshot.return_value = analysis
                _save_analysis(
                    store,
                    store.latest(),
                    Path(".env"),
                    120,
                    policy_path,
                )

            constraints = ollama_client.return_value.analyze_snapshot.call_args.args[2]
            self.assertEqual(0.10, constraints["max_position_weight"])
            self.assertEqual(0.20, constraints["max_daily_turnover"])
            self.assertEqual(10, constraints["max_quote_age_minutes"])
            self.assertTrue(constraints["require_source_attribution"])

    def test_market_context_is_added_to_held_positions(self):
        client = Mock()
        client.get_domestic_quote.return_value = {
            "stck_prpr": "70000",
            "prdy_ctrt": "1.2",
            "acml_vol": "1234",
        }
        positions = [
            {"pdno": "005930", "hldg_qty": "2", "scope": "domestic", "market": "KRX"},
            {"pdno": "000660", "hldg_qty": "0", "scope": "domestic", "market": "KRX"},
        ]

        _add_market_context(client, positions)

        self.assertEqual("KIS Open API", positions[0]["market_data"]["source"])
        self.assertEqual("70000", positions[0]["market_data"]["price"])
        self.assertNotIn("market_data", positions[1])
        client.get_domestic_quote.assert_called_once_with("005930")

    def test_market_context_is_added_to_zero_quantity_candidate(self):
        client = Mock()
        client.get_overseas_quote.return_value = {"last": "200"}
        positions = [
            {
                "pdno": "AAPL",
                "hldg_qty": "0",
                "market": "NASD",
                "currency": "USD",
                "scope": "candidate",
                "eligible_for_proposal": True,
            }
        ]

        _add_market_context(client, positions)

        self.assertEqual("200", positions[0]["market_data"]["price"])
        client.get_overseas_quote.assert_called_once_with("NASD", "AAPL")

    def test_empty_overseas_quote_is_retried_once(self):
        client = Mock()
        client.get_overseas_quote.side_effect = [
            {"last": ""},
            {"last": "91.61"},
        ]
        positions = [
            {
                "pdno": "BIL",
                "hldg_qty": "0",
                "market": "AMEX",
                "currency": "USD",
                "eligible_for_proposal": True,
            }
        ]

        _add_market_context(client, positions)

        self.assertEqual("91.61", positions[0]["market_data"]["price"])
        self.assertEqual(2, client.get_overseas_quote.call_count)

    def test_stale_snapshot_is_rejected_before_analysis(self):
        now = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)
        snapshot = {"captured_at": (now - timedelta(minutes=31)).isoformat()}

        with self.assertRaisesRegex(OllamaApiError, "30분보다 오래"):
            _ensure_snapshot_fresh(snapshot, 30, now)

    def test_recent_snapshot_is_allowed(self):
        now = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)
        snapshot = {"captured_at": (now - timedelta(minutes=5)).isoformat()}

        _ensure_snapshot_fresh(snapshot, 30, now)

    def test_recent_snapshot_is_reused_without_a_previous_failure(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            store = SnapshotStore(Path(temporary_directory) / "shadow.db")
            snapshot_id = store.save_balance(
                {"positions": [], "summary": []}, "paper"
            )

            snapshot = _reusable_snapshot(store, 30)

            self.assertEqual(snapshot_id, snapshot["id"])

    def test_a_snapshot_is_not_reused_once_the_plan_would_outlive_it(self):
        """A plan stops being approvable when its snapshot passes the approval
        window, and the run takes minutes. Reusing one right up to that window
        produced plans that expired before they could be read: a 23-minute-old
        snapshot yielded a plan the approval panel refused seven minutes later,
        while the page still announced it as ready."""
        default_age = build_parser().parse_args([]).max_snapshot_age_minutes
        now = datetime(2026, 7, 1, 3, 0, tzinfo=timezone.utc)
        near_expiry = {
            "captured_at": (
                now
                - timedelta(minutes=APPROVAL_SNAPSHOT_MAX_AGE_MINUTES - 1)
            ).isoformat()
        }

        with self.assertRaises(OllamaApiError):
            _ensure_snapshot_fresh(near_expiry, default_age, now)
        # And what is reused still leaves most of the window to approve in.
        self.assertLessEqual(
            default_age * 2, APPROVAL_SNAPSHOT_MAX_AGE_MINUTES
        )

    def test_shadow_run_merges_universe_into_reused_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            database = root / "shadow.db"
            universe = root / "universe.toml"
            universe.write_text(
                """
version = 1

[[instruments]]
symbol = "005930"
name = "삼성전자"
market = "KRX"
currency = "KRW"

[[instruments]]
symbol = "360750"
name = "TIGER 미국S&P500"
market = "KRX"
currency = "KRW"
""".strip(),
                encoding="utf-8",
            )
            risk_policy = root / "risk.toml"
            risk_policy.write_text(
                """
version = 1

[portfolio]
max_position_weight = 1.00
max_country_weight = 1.00
max_currency_weight = 1.00
min_cash_weight = 0.00

[trading]
max_orders_per_trading_day = 10
max_daily_turnover = 1.00
allow_market_orders = false
require_fresh_quote = true
max_quote_age_minutes = 10

[automation]
default_mode = "shadow"
require_source_attribution = true
require_risk_approval = true
allow_ai_policy_changes = false
""".strip(),
                encoding="utf-8",
            )
            store = SnapshotStore(database)
            snapshot_id = store.save_balance(
                {
                    "positions": [
                        {
                            "pdno": "005930",
                            "prdt_name": "삼성전자",
                            "hldg_qty": "1",
                            "evlu_amt": "244000",
                            "market": "KRX",
                            "currency": "KRW",
                        }
                    ],
                    "summary": [{"tot_evlu_amt": "9958960"}],
                },
                "paper",
            )
            analysis = {
                "response_id": "reused-with-universe",
                "model": "qwen3:8b",
                "result": {
                    "decision": "review",
                    "summary": "후보군을 포함해 검토했습니다.",
                    "confidence": 0.8,
                    "observations": [],
                    "risks": [],
                    "data_gaps": [],
                    "proposal": {
                        "status": "proposed",
                        "allocations": [
                            {
                                "symbol": "005930",
                                "market": "KRX",
                                "currency": "KRW",
                                "target_quantity": 1,
                                "max_price_deviation_rate": 0.05,
                                "rationale": "현재 보유 유지",
                                "source_urls": [
                                    "https://apiportal.koreainvestment.com/"
                                ],
                            },
                            {
                                "symbol": "360750",
                                "market": "KRX",
                                "currency": "KRW",
                                "target_quantity": 0,
                                "max_price_deviation_rate": 0.05,
                                "rationale": "후보 검토",
                                "source_urls": [
                                    "https://apiportal.koreainvestment.com/"
                                ],
                            },
                        ],
                    },
                },
            }

            def prepare_market_context(_client, positions, _request):
                captured_at = datetime.now(timezone.utc).isoformat()
                for position in positions:
                    position["market_data"] = {
                        "source": "KIS Open API",
                        "source_url": "https://apiportal.koreainvestment.com/",
                        "captured_at": captured_at,
                        "price": "244000" if position["pdno"] == "005930" else "20000",
                    }

            args = Mock(
                db=database,
                env_file=Path(".env"),
                risk_policy=risk_policy,
                universe_config=universe,
                official_research_config=root / "missing-official.toml",
                max_snapshot_age_minutes=30,
                max_context_age_minutes=120,
            )
            with (
                patch("make_me_rich.cli.ensure_ollama_running"),
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch(
                    "make_me_rich.cli.KisSettings.from_env",
                    return_value=KisSettings("paper", "key", "secret", "12345678"),
                ),
                patch("make_me_rich.cli.KisClient"),
                patch(
                    "make_me_rich.cli._prepare_planning_market_context",
                    side_effect=prepare_market_context,
                ),
                patch(
                    "make_me_rich.cli._refresh_proposal_market_context",
                    side_effect=lambda _store, _client, snapshot, _proposal: snapshot,
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
            ):
                ollama_client.return_value.analyze_snapshot.return_value = analysis
                _run_shadow(args)

            analyzed_snapshot = ollama_client.return_value.analyze_snapshot.call_args.args[0]
            analyzed_symbols = {
                position["pdno"] for position in analyzed_snapshot["positions"]
            }
            stored_symbols = {
                position["pdno"]
                for position in store.get_snapshot(snapshot_id)["positions"]
            }
            self.assertTrue({"005930", "360750"} <= analyzed_symbols)
            self.assertEqual(analyzed_symbols, stored_symbols)
            self.assertGreater(len(analyzed_symbols), 1)

    def test_stale_research_is_recollected_independently_of_account(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            store = SnapshotStore(root / "shadow.db")
            store.save_research_context(
                {
                    "captured_at": (
                        datetime.now(timezone.utc) - timedelta(minutes=121)
                    ).isoformat(),
                    "items": [{"category": "news"}],
                }
            )
            config = root / "official.toml"
            config.write_text("version = 1", encoding="utf-8")
            operation_id = store.start_operation("shadow-run")
            args = Mock(
                max_context_age_minutes=120,
                official_research_config=config,
                env_file=root / ".env",
            )
            refreshed = {
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "items": [{"category": "market"}],
            }

            with patch(
                "make_me_rich.cli.collect_official_context",
                return_value=refreshed,
            ) as collect:
                _ensure_planning_research_context(
                    store, args, operation_id, None
                )

            collect.assert_called_once_with(config, args.env_file)
            self.assertEqual(refreshed, store.latest_research_context()["content"])

    def test_recent_research_is_reused_without_network_collection(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            store = SnapshotStore(root / "shadow.db")
            context = {
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "items": [{"category": "news"}],
            }
            store.save_research_context(context)
            config = root / "official.toml"
            config.write_text("version = 1", encoding="utf-8")
            operation_id = store.start_operation("shadow-run")
            args = Mock(
                max_context_age_minutes=120,
                official_research_config=config,
                env_file=root / ".env",
            )

            with patch("make_me_rich.cli.collect_official_context") as collect:
                _ensure_planning_research_context(
                    store, args, operation_id, None
                )

            collect.assert_not_called()
            self.assertEqual(context, store.latest_research_context()["content"])

    def test_cancel_discards_an_in_progress_ai_result(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            database = root / "shadow.db"
            SnapshotStore(database).save_balance(
                {"positions": [], "summary": []}, "paper"
            )
            entered = Event()
            release = Event()
            canceled = Event()
            cancel_event = Event()
            args = Mock(
                db=database,
                env_file=root / ".env",
                risk_policy=Path("config/risk-policy.example.toml"),
                official_research_config=root / "missing-official.toml",
                max_snapshot_age_minutes=30,
                max_context_age_minutes=120,
            )

            def analyze(*_args, **_kwargs):
                entered.set()
                release.wait(2)
                return {}

            def run_shadow():
                try:
                    _run_shadow(args, cancel_event=cancel_event)
                except PlanGenerationCanceled:
                    canceled.set()

            with (
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.ensure_ollama_running"),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
            ):
                ollama_client.return_value.analyze_snapshot.side_effect = analyze
                worker = Thread(target=run_shadow)
                worker.start()
                self.assertTrue(entered.wait(1))
                cancel_event.set()
                worker.join(1)
                release.set()

            self.assertFalse(worker.is_alive())
            self.assertTrue(canceled.is_set())
            store = SnapshotStore(database)
            self.assertEqual("canceled", store.latest_operation()["status"])
            self.assertIsNone(store.latest_analysis())

    def test_shadow_run_saves_snapshot_and_analysis(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "shadow.db"
            analysis = {
                "response_id": "resp_test",
                "model": "gpt-5.4-mini",
                "result": {
                    "decision": "hold",
                    "summary": "추가 시장 데이터가 필요합니다.",
                    "confidence": 0.8,
                    "observations": [],
                    "risks": [],
                    "data_gaps": ["시장 데이터"],
                    "proposal": {
                        "status": "proposed",
                        "allocations": [{
                            "symbol": "005930",
                            "market": "KRX",
                            "currency": "KRW",
                            "target_quantity": 1,
                            "max_price_deviation_rate": 0.05,
                            "rationale": "기본 계획",
                            "source_urls": ["https://apiportal.koreainvestment.com/"],
                        }],
                    },
                },
            }

            with (
                patch(
                    "make_me_rich.cli.KisSettings.from_env",
                    return_value=KisSettings("paper", "key", "secret", "12345678"),
                ),
                # The real client always returns (name, closes); a bare
                # MagicMock unpacks to nothing.
                patch(
                    "make_me_rich.cli.KisClient",
                    **{
                        "return_value.get_domestic_daily_chart"
                        ".return_value": ("삼성전자", ["100"]),
                    },
                ),
                patch("make_me_rich.cli.ensure_ollama_running"),
                patch(
                    "make_me_rich.cli._collect_snapshot",
                    return_value={
                        "positions": [],
                        "summary": [{"tot_evlu_amt": "1000000"}],
                    },
                ),
                patch("make_me_rich.cli._add_market_context") as add_market_context,
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
            ):
                ollama_client.return_value.analyze_snapshot = Mock(return_value=analysis)
                add_market_context.side_effect = lambda _client, positions: [
                    position.update({
                        "market_data": {
                            "price": "100000",
                            "captured_at": datetime.now(timezone.utc).isoformat(),
                            "source_url": "https://apiportal.koreainvestment.com/",
                        }
                    })
                    for position in positions
                ]
                exit_code = run_shadow_flow([
                        "--db",
                        str(database),
                        "--official-research-config",
                        str(Path(temporary_directory) / "missing-official.toml"),
                    ]
                )

            store = SnapshotStore(database)
            self.assertEqual(0, exit_code)
            self.assertEqual(1, store.latest()["id"])
            self.assertEqual(1, store.latest_analysis()["snapshot_id"])
            self.assertEqual("hold", store.latest_analysis()["result"]["decision"])
            self.assertEqual("completed", store.latest_operation()["status"])
            self.assertEqual(1, store.latest_operation()["snapshot_id"])
            self.assertEqual(1, store.latest_operation()["analysis_id"])
            self.assertGreaterEqual(add_market_context.call_count, 12)
            self.assertEqual(
                len(DEFAULT_INSTRUMENTS), len(store.latest()["positions"])
            )

    def test_shadow_run_reuses_snapshot_but_fails_without_a_proposal(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "shadow.db"
            store = SnapshotStore(database)
            snapshot_id = store.save_balance({"positions": [], "summary": []}, "paper")
            failed_operation_id = store.start_operation("shadow-run")
            store.update_operation(
                failed_operation_id, "analyzing", snapshot_id=snapshot_id
            )
            store.fail_operation(failed_operation_id, "invalid AI response")
            analysis = {
                "response_id": "retry-response",
                "model": "local-model",
                "result": {
                    "decision": "hold",
                    "summary": "기존 계좌 정보로 다시 분석했습니다.",
                    "confidence": 0.8,
                    "observations": [],
                    "risks": [],
                    "data_gaps": [],
                    "proposal": {
                        "status": "hold",
                        "cash_weight": 1.0,
                        "allocations": [],
                    },
                },
            }
            with (
                patch("make_me_rich.cli.ensure_ollama_running"),
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
                patch("make_me_rich.cli._collect_snapshot") as collect_snapshot,
                patch("make_me_rich.cli.KisSettings.from_env") as kis_settings,
                patch("make_me_rich.cli.KisClient") as kis_client,
            ):
                ollama_client.return_value.analyze_snapshot.return_value = analysis
                exit_code = run_shadow_flow([
                        "--db",
                        str(database),
                        "--universe-config",
                        str(Path(temporary_directory) / "missing-universe.toml"),
                        "--official-research-config",
                        str(Path(temporary_directory) / "missing-official.toml"),
                    ]
                )

            self.assertEqual(1, exit_code)
            collect_snapshot.assert_not_called()
            kis_settings.assert_not_called()
            kis_client.assert_not_called()
            self.assertEqual(1, len(store.history()))
            self.assertIsNone(store.latest_analysis())
            # The mock answers the same way every time, which is what a stuck
            # model looks like. Spending all eight attempts on it took a live
            # run 22 minutes to report a refusal it already had after three.
            self.assertEqual(
                ANALYSIS_STALLED_FORMAT_ATTEMPTS,
                ollama_client.return_value.analyze_snapshot.call_count,
            )
            self.assertEqual("failed", store.latest_operation()["status"])
            self.assertIn("목표 포트폴리오", store.latest_operation()["error"])
            self.assertIn("추가 재요청을 중단", store.latest_operation()["error"])
            # And every refusal is readable afterwards, not just the last.
            retries = [
                event
                for event in store.audit_history()
                if event["event_type"] == "analysis.retry"
            ]
            self.assertEqual(
                [2, 1], [event["payload"]["attempt"] for event in retries]
            )
            self.assertEqual(snapshot_id, store.latest_operation()["snapshot_id"])

    def test_the_plan_loop_resizes_between_refreshing_quotes_and_checking_risk(self):
        """Order is the whole point: resizing after the risk check proves nothing.

        Patching the three steps and recording the order is what a reader needs,
        because the bug was not a missing function but a function called too late.
        """
        calls = []
        analysis = {
            "response_id": "r",
            "model": "local-model",
            "result": {
                "decision": "review",
                "summary": "제안",
                "confidence": 0.8,
                "observations": [],
                "risks": [],
                "data_gaps": [],
                "proposal": {"status": "proposed", "allocations": []},
            },
        }
        with tempfile.TemporaryDirectory() as folder:
            database = Path(folder) / "shadow.db"
            store = SnapshotStore(database)
            snapshot_id = store.save_balance({"positions": [], "summary": []}, "paper")
            operation_id = store.start_operation("shadow-run")
            store.update_operation(operation_id, "analyzing", snapshot_id=snapshot_id)
            store.fail_operation(operation_id, "invalid AI response")

            def record(name, value=None):
                def spy(*_args, **_kwargs):
                    calls.append(name)
                    return value

                return spy

            with (
                patch("make_me_rich.cli.ensure_ollama_running"),
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
                patch("make_me_rich.cli.KisSettings.from_env"),
                patch("make_me_rich.cli.KisClient"),
                patch(
                    "make_me_rich.cli._refresh_proposal_market_context",
                    side_effect=record("refresh", store.get_snapshot(snapshot_id)),
                ),
                patch(
                    "make_me_rich.cli._recalculate_after_quote_refresh",
                    side_effect=record("recalculate"),
                ),
                patch(
                    "make_me_rich.cli._save_proposal_risk_evaluation",
                    side_effect=record("risk_check"),
                ),
            ):
                ollama_client.return_value.analyze_snapshot = Mock(return_value=analysis)
                run_shadow_flow([
                    "--db", str(database),
                    "--universe-config", str(Path(folder) / "missing-universe.toml"),
                    "--official-research-config", str(Path(folder) / "missing.toml"),
                ])

        self.assertEqual(["refresh", "recalculate", "risk_check"], calls[:3])

    def test_shadow_run_records_failure_stage(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "shadow.db"
            with (
                patch(
                    "make_me_rich.cli.KisSettings.from_env",
                    return_value=KisSettings("paper", "key", "secret", "12345678"),
                ),
                # The real client always returns (name, closes); a bare
                # MagicMock unpacks to nothing.
                patch(
                    "make_me_rich.cli.KisClient",
                    **{
                        "return_value.get_domestic_daily_chart"
                        ".return_value": ("삼성전자", ["100"]),
                    },
                ),
                patch("make_me_rich.cli.ensure_ollama_running"),
                patch(
                    "make_me_rich.cli._collect_snapshot",
                    side_effect=OllamaApiError("잔고 조회 실패"),
                ),
            ):
                exit_code = run_shadow_flow([
                        "--db",
                        str(database),
                        "--official-research-config",
                        str(Path(temporary_directory) / "missing-official.toml"),
                    ]
                )

            run = SnapshotStore(database).latest_operation()
            self.assertEqual(1, exit_code)
            self.assertEqual("failed", run["status"])
            self.assertEqual("collecting_snapshot", run["stage"])
            self.assertEqual("잔고 조회 실패", run["error"])

    def test_shadow_run_reasks_ollama_after_risk_violation(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            database = root / "shadow.db"
            risk_policy = root / "risk.toml"
            risk_policy.write_text(
                """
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
default_mode = "shadow"
require_source_attribution = true
require_risk_approval = true
allow_ai_policy_changes = false
""".strip(),
                encoding="utf-8",
            )
            base_result = {
                "decision": "review",
                "summary": "목표 비중을 제안했습니다.",
                "confidence": 0.8,
                "observations": [],
                "risks": [],
                "data_gaps": [],
            }
            first = {
                "response_id": "first",
                "model": "qwen3:8b",
                "result": {
                    **base_result,
                    "proposal": {
                        "status": "proposed",
                        "allocations": [
                            {
                                "symbol": "005930",
                                "market": "KRX",
                                "currency": "KRW",
                                "target_quantity": 40,
                                "max_price_deviation_rate": 0.05,
                                "rationale": "초기 제안",
                                "source_urls": ["https://example.com"],
                            }
                        ],
                    },
                },
            }
            corrected = {
                "response_id": "corrected",
                "model": "qwen3:8b",
                "result": {
                    **base_result,
                    "proposal": {
                        "status": "proposed",
                        "allocations": [
                            {
                                "symbol": "005930",
                                "market": "KRX",
                                "currency": "KRW",
                                "target_quantity": 10,
                                "max_price_deviation_rate": 0.05,
                                "rationale": "한도 반영",
                                "source_urls": ["https://example.com"],
                            }
                        ],
                    },
                },
            }

            def add_market_context(_client, positions):
                for position in positions:
                    position["market_data"] = {
                        "price": "100000",
                        "captured_at": datetime.now(timezone.utc).isoformat(),
                    }

            with (
                patch(
                    "make_me_rich.cli.KisSettings.from_env",
                    return_value=KisSettings("paper", "key", "secret", "12345678"),
                ),
                # The real client always returns (name, closes); a bare
                # MagicMock unpacks to nothing.
                patch(
                    "make_me_rich.cli.KisClient",
                    **{
                        "return_value.get_domestic_daily_chart"
                        ".return_value": ("삼성전자", ["100"]),
                    },
                ),
                patch("make_me_rich.cli.ensure_ollama_running"),
                patch(
                    "make_me_rich.cli._collect_snapshot",
                    return_value={
                        "positions": [
                            {
                                "pdno": "005930",
                                "hldg_qty": "0",
                                "market": "KRX",
                                "currency": "KRW",
                                "scope": "domestic",
                                "eligible_for_proposal": True,
                            }
                        ],
                        "summary": [{"tot_evlu_amt": "10000000"}],
                    },
                ),
                patch(
                    "make_me_rich.cli._add_market_context",
                    side_effect=add_market_context,
                ),
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
            ):
                ollama_client.return_value.analyze_snapshot.side_effect = [
                    first,
                    first,
                    corrected,
                ]
                exit_code = run_shadow_flow([
                        "--db",
                        str(database),
                        "--universe-config",
                        str(root / "missing-universe.toml"),
                        "--official-research-config",
                        str(root / "missing-official.toml"),
                        "--risk-policy",
                        str(risk_policy),
                    ]
                )

            self.assertEqual(0, exit_code)
            self.assertEqual(3, ollama_client.return_value.analyze_snapshot.call_count)
            retry_calls = ollama_client.return_value.analyze_snapshot.call_args_list[1:]
            for retry_number, call in enumerate(retry_calls, start=1):
                feedback = call.args[3]
                self.assertEqual("risk_retry_context", feedback[0]["code"])
                self.assertIn(f"{retry_number}/7", feedback[0]["message"])
                self.assertIn("모든 위반을 동시에 수정", feedback[0]["message"])
            final_feedback = retry_calls[-1].args[3]
            position_feedback = next(
                item
                for item in final_feedback
                if item["code"] == "max_position_weight"
            )
            self.assertIn("한도를 초과", position_feedback["message"])
            self.assertIn("10.00% 이하", position_feedback["message"])
            self.assertIn("target_quantity", position_feedback["message"])
            self.assertTrue(SnapshotStore(database).latest_risk_evaluation()["passed"])

    def test_shadow_run_refreshes_proposed_symbols_before_risk_check(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            database = root / "shadow.db"
            risk_policy = root / "risk.toml"
            risk_policy.write_text(
                """
version = 1

[portfolio]
max_position_weight = 1.00
max_country_weight = 1.00
max_currency_weight = 1.00
min_cash_weight = 0.00

[trading]
max_orders_per_trading_day = 10
max_daily_turnover = 1.00
allow_market_orders = false
require_fresh_quote = true
max_quote_age_minutes = 10

[automation]
default_mode = "shadow"
require_source_attribution = true
require_risk_approval = true
allow_ai_policy_changes = false
""".strip(),
                encoding="utf-8",
            )
            proposal = {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "360750",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 50,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "S&P 500 비중",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    },
                    {
                        "symbol": "153130",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 20,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "단기채 ETF 비중",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    },
                    {
                        "symbol": "005930",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 10,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "현재 보유 개별주",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    },
                    {
                        "symbol": "000660",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 10,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "개별주 분산",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    },
                    {
                        "symbol": "035420",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 10,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "개별주 분산",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    },
                ],
            }
            analysis = {
                "response_id": "requested-plan",
                "model": "qwen3:8b",
                "result": {
                    "decision": "review",
                    "summary": "요청한 비중으로 구성했습니다.",
                    "confidence": 0.8,
                    "observations": [],
                    "risks": [],
                    "data_gaps": [],
                    "proposal": proposal,
                },
            }
            positions = [
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "hldg_qty": "1",
                    "evlu_amt": "100000",
                    "market": "KRX",
                    "currency": "KRW",
                    "scope": "domestic",
                    "eligible_for_proposal": True,
                },
                {
                    "pdno": "360750",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "hldg_qty": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "scope": "candidate",
                    "eligible_for_proposal": True,
                },
                {
                    "pdno": "153130",
                    "prdt_name": "iShares 0-3 Month Treasury Bond ETF",
                    "hldg_qty": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "scope": "candidate",
                    "eligible_for_proposal": True,
                },
                {
                    "pdno": "000660",
                    "prdt_name": "Apple",
                    "hldg_qty": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "scope": "candidate",
                    "eligible_for_proposal": True,
                },
                {
                    "pdno": "035420",
                    "prdt_name": "Microsoft",
                    "hldg_qty": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "scope": "candidate",
                    "eligible_for_proposal": True,
                },
            ]
            stale_time = datetime.now(timezone.utc) - timedelta(minutes=5)
            calls = []

            def add_market_context(_client, refreshed_positions):
                calls.append([position["pdno"] for position in refreshed_positions])
                captured_at = (
                    stale_time.isoformat()
                    if len(calls) == 1
                    else datetime.now(timezone.utc).isoformat()
                )
                for position in refreshed_positions:
                    position["market_data"] = {
                        "source": "KIS Open API",
                        "source_url": "https://apiportal.koreainvestment.com/",
                        "captured_at": captured_at,
                        "price": "100000" if position["currency"] == "KRW" else "100",
                        "base_price": "100000" if position["currency"] != "KRW" else None,
                    }

            args = Mock(
                db=database,
                env_file=Path(".env"),
                risk_policy=risk_policy,
                universe_config=root / "missing-universe.toml",
                official_research_config=root / "missing-official.toml",
                max_snapshot_age_minutes=30,
                max_context_age_minutes=120,
            )
            with (
                patch(
                    "make_me_rich.cli.KisSettings.from_env",
                    return_value=KisSettings("paper", "key", "secret", "12345678"),
                ),
                # The real client always returns (name, closes); a bare
                # MagicMock unpacks to nothing.
                patch(
                    "make_me_rich.cli.KisClient",
                    **{
                        "return_value.get_domestic_daily_chart"
                        ".return_value": ("삼성전자", ["100"]),
                    },
                ),
                patch("make_me_rich.cli.ensure_ollama_running"),
                patch(
                    "make_me_rich.cli._collect_snapshot",
                    return_value={
                        "positions": positions,
                        "summary": [{"tot_evlu_amt": "10000000"}],
                    },
                ),
                patch(
                    "make_me_rich.cli._add_market_context",
                    side_effect=add_market_context,
                ),
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch("make_me_rich.cli.OllamaClient") as ollama_client,
            ):
                ollama_client.return_value.analyze_snapshot.return_value = analysis
                _run_shadow(args, user_request=self.USER_PORTFOLIO_REQUEST)

            store = SnapshotStore(database)
            self.assertEqual(
                self.USER_PORTFOLIO_REQUEST,
                ollama_client.return_value.analyze_snapshot.call_args.kwargs[
                    "user_request"
                ],
            )
            self.assertGreaterEqual(len(calls), 2)
            self.assertEqual(
                {"005930", "360750", "153130", "000660", "035420"},
                {
                    symbol
                    for refreshed_call in calls[1:]
                    for symbol in refreshed_call
                },
            )
            evaluation = store.latest_risk_evaluation()
            self.assertTrue(evaluation["passed"])
            self.assertEqual(1, store.latest_analysis()["snapshot_id"])
            self.assertEqual(1, evaluation["plan"]["snapshot_id"])

    def test_shadow_run_records_ollama_start_failure(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "shadow.db"
            with (
                patch(
                    "make_me_rich.cli.OllamaSettings.from_env",
                    return_value=OllamaSettings(),
                ),
                patch(
                    "make_me_rich.cli.ensure_ollama_running",
                    side_effect=OllamaApiError("Ollama 시작 실패"),
                ),
            ):
                exit_code = run_shadow_flow([
                        "--db",
                        str(database),
                        "--official-research-config",
                        str(Path(temporary_directory) / "missing-official.toml"),
                    ]
                )

            run = SnapshotStore(database).latest_operation()
            self.assertEqual(1, exit_code)
            self.assertEqual("failed", run["status"])
            self.assertEqual("starting_ollama", run["stage"])
            self.assertEqual("Ollama 시작 실패", run["error"])


class ProposalMarketRefreshTests(unittest.TestCase):
    def test_refreshing_the_proposal_quotes_keeps_the_price_trend(self):
        """The retry analyses used to see less than the first one.

        `_refresh_proposal_market_context` rebuilds market_data for exactly the
        held and proposed symbols, which dropped the 5/20 day figures the model
        was given on the first pass. Every risk-retry after that reasoned on a
        thinner input than the attempt it was correcting.
        """
        position = {
            "pdno": "005930",
            "hldg_qty": "1",
            "market": "KRX",
            "currency": "KRW",
            "market_data": {
                "price": "100",
                "change_rate_5d": "1.20",
                "change_rate_20d": "-3.40",
                "range_position": "0.65",
                "range_days": 20,
            },
        }
        snapshot = {"id": 1, "positions": [position], "overseas_currencies": []}

        def refresh_quote(_client, positions):
            # What add_market_context really does: a brand new dict.
            positions[0]["market_data"] = {
                "price": "101",
                "change_rate": "1.00",
                "source_url": "https://example.invalid/",
                "quote_status": "current",
            }

        store = Mock()
        store.latest_research_context.return_value = None
        store.get_snapshot.return_value = snapshot

        with patch("make_me_rich.cli._add_market_context", side_effect=refresh_quote):
            cli._refresh_proposal_market_context(
                store, Mock(), snapshot, {"allocations": [{"symbol": "005930"}]}
            )

        refreshed = position["market_data"]
        self.assertEqual("101", refreshed["price"], "시세는 새로 받은 값이어야 합니다")
        self.assertEqual("1.20", refreshed["change_rate_5d"])
        self.assertEqual("-3.40", refreshed["change_rate_20d"])
        self.assertEqual("0.65", refreshed["range_position"])


class QuoteRefreshRecalculationTests(unittest.TestCase):
    """Target quantities are sized against the quotes the model was shown.

    Those quotes are then refreshed for exactly the selected symbols, so a plan
    that fit the account a moment ago can stop fitting. The order draft is built
    from the stored analysis, so a resize has to reach the stored row too.
    """

    #: Every limit released, so the only thing sizing the plan is the account.
    POLICY = RiskPolicy(
        max_position_weight=1.0,
        max_country_weight=1.0,
        max_currency_weight=1.0,
        min_cash_weight=0.0,
        max_orders_per_trading_day=10,
        max_daily_turnover=1.0,
        allow_market_orders=False,
        require_fresh_quote=True,
        max_quote_age_minutes=10,
        require_source_attribution=True,
        allow_ai_policy_changes=False,
    )

    def _analysis(self, quantity):
        return {
            "result": {
                "decision": "review",
                "proposal": {
                    "status": "proposed",
                    "allocations": [
                        {
                            "symbol": "005930",
                            "target_quantity": quantity,
                            "rationale": "",
                        }
                    ],
                },
            }
        }

    def _snapshot(self, price):
        return {
            "id": 1,
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": price},
                }
            ],
        }

    def _run(self, quantity, price):
        store = Mock()
        analysis = self._analysis(quantity)
        cli._recalculate_after_quote_refresh(
            store, 7, analysis, self._snapshot(price), self.POLICY
        )
        return store, analysis["result"]["proposal"]["allocations"][0]

    def test_a_plan_that_stopped_fitting_is_resized_and_stored(self):
        # 8 shares at 100,000 fit a 1,000,000 account; at 200,000 they do not.
        store, allocation = self._run(8, "200000")

        self.assertEqual(5, allocation["target_quantity"])
        store.update_analysis_result.assert_called_once()
        stored = store.update_analysis_result.call_args.args[1]
        self.assertEqual(
            5, stored["proposal"]["allocations"][0]["target_quantity"]
        )

    def test_a_plan_that_still_fits_is_left_alone_and_not_rewritten(self):
        store, allocation = self._run(4, "100000")

        self.assertEqual(4, allocation["target_quantity"])
        store.update_analysis_result.assert_not_called()

    def test_an_analysis_without_a_proposal_is_not_touched(self):
        store = Mock()
        analysis = {"result": {"decision": "hold", "proposal": {"status": "none"}}}

        cli._recalculate_after_quote_refresh(
            store, 7, analysis, self._snapshot("200000"), self.POLICY
        )

        store.update_analysis_result.assert_not_called()


class RiskPolicySeedingTests(unittest.TestCase):
    """The dashboard writes every settings change to the policy path.

    Pointing that path at the tracked example turned the user's own limits into
    a repository change that any checkout would overwrite.
    """

    def test_the_default_policy_path_is_not_the_tracked_example(self):
        default = build_parser().parse_args([]).risk_policy

        self.assertEqual(Path("config/risk-policy.toml"), default)

    def test_a_missing_policy_is_created_from_the_shipped_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config"
            config.mkdir()
            (config / "risk-policy.example.toml").write_text(
                "version = 1", encoding="utf-8"
            )
            live = config / "risk-policy.toml"

            cli._seed_risk_policy(live)

            self.assertEqual("version = 1", live.read_text(encoding="utf-8"))

    def test_settings_already_saved_are_never_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config"
            config.mkdir()
            (config / "risk-policy.example.toml").write_text(
                "version = 1\nshipped = true\n", encoding="utf-8"
            )
            live = config / "risk-policy.toml"
            live.write_text("version = 1\nmine = true\n", encoding="utf-8")

            cli._seed_risk_policy(live)

            self.assertIn("mine = true", live.read_text(encoding="utf-8"))

    def test_the_shipped_example_still_parses_as_a_policy(self):
        # It is copied verbatim on first run, so a broken example is a broken
        # first start rather than a documentation problem.
        policy = RiskPolicy.from_toml(Path("config/risk-policy.example.toml"))

        self.assertEqual(1.0, max(policy.max_position_weight, 1.0))


class AccountDriftTests(unittest.TestCase):
    """Each analysis starts with no memory of the last one."""

    def _store(self, history):
        store = Mock()
        store.history.return_value = history
        return store

    def test_reports_the_move_since_the_previous_collection(self):
        store = self._store([
            {"id": 2, "captured_at": "2026-08-22T00:00:00+00:00",
             "total_evaluation_amount": "11000000", "position_return_rate": 0.012},
            {"id": 1, "captured_at": "2026-08-21T00:00:00+00:00",
             "total_evaluation_amount": "10000000", "position_return_rate": -0.004},
        ])
        snapshot = {"id": 2, "total_evaluation_amount": "11000000",
                    "position_return_rate": 0.012}

        drift = cli._account_drift(store, snapshot)

        self.assertEqual("2026-08-21T00:00:00+00:00", drift["previous_captured_at"])
        self.assertEqual(10.0, drift["total_change_rate"])
        self.assertEqual(-0.4, drift["previous_return_rate"])
        self.assertEqual(1.2, drift["current_return_rate"])
        # Total assets climbs on a paper account just by buying, so the basis of
        # the honest number has to be stated.
        self.assertIn("cost", drift["return_rate_basis"])

    def test_the_first_ever_collection_has_nothing_to_compare_against(self):
        store = self._store([
            {"id": 1, "captured_at": "2026-08-22T00:00:00+00:00",
             "total_evaluation_amount": "10000000", "position_return_rate": None},
        ])

        self.assertIsNone(cli._account_drift(store, {"id": 1}))

    def test_an_unmeasurable_return_is_left_out_rather_than_guessed(self):
        store = self._store([
            {"id": 2, "captured_at": "2026-08-22T00:00:00+00:00",
             "total_evaluation_amount": "10000000", "position_return_rate": None},
            {"id": 1, "captured_at": "2026-08-21T00:00:00+00:00",
             "total_evaluation_amount": "10000000", "position_return_rate": None},
        ])

        drift = cli._account_drift(store, {"id": 2, "total_evaluation_amount": "10000000",
                                           "position_return_rate": None})

        self.assertNotIn("current_return_rate", drift)
        self.assertNotIn("previous_return_rate", drift)
        self.assertEqual(0.0, drift["total_change_rate"])


if __name__ == "__main__":
    unittest.main()
