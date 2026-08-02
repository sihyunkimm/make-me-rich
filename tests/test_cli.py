import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock, patch

from make_me_rich.cli import (
    PlanGenerationCanceled,
    _add_fx_valuation,
    _add_market_context,
    _collect_snapshot,
    _ensure_snapshot_fresh,
    _ensure_planning_research_context,
    _execution_state,
    _needs_initial_portfolio_run,
    _planning_quote_positions,
    _prepare_planning_market_context,
    _proposal_uses_deferred_quote,
    _risk_failure_message,
    _run_automated_cycle,
    _run_shadow,
    _reusable_snapshot,
    _save_proposal_risk_evaluation,
    _save_analysis,
    main,
)
from make_me_rich.ollama_client import OllamaApiError, OllamaTransientError
from make_me_rich.config import KisSettings, OllamaSettings
from make_me_rich.kis import KisApiError
from make_me_rich.storage import SnapshotStore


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

    def test_planning_quotes_prioritize_the_only_requested_country(self):
        positions = [
            *[
                {
                    "pdno": f"KR{index:02d}",
                    "market": "KRX",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
                for index in range(5)
            ],
            *[
                {
                    "pdno": f"US{index:02d}",
                    "market": "NASD",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                }
                for index in range(5)
            ],
        ]

        selected = _planning_quote_positions(
            positions,
            "미국 개별주 70%, 현금 30%로 구성해.",
            candidate_limit=4,
        )

        self.assertEqual(
            ["US00", "US01", "US02", "US03"],
            [item["pdno"] for item in selected],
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
            for index in range(28)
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

        self.assertEqual(20, add_market_context_mock.call_count)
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

    def test_automated_cycle_records_no_proposal_after_planning(self):
        store = Mock()
        store.start_operation.return_value = 14
        store.latest_analysis.return_value = {
            "id": 9,
            "result": {"proposal": {"status": "hold"}},
        }
        server = Mock()
        server.store = store

        _run_automated_cycle(Mock(env_file=Path(".env")), server)

        server.run_shadow_sync.assert_called_once_with()
        store.start_operation.assert_called_once_with("automated-run")
        store.complete_operation.assert_called_once_with(14, analysis_id=9)

    def test_paper_submit_is_blocked_by_order_control(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "control.db"
            SnapshotStore(database).set_order_submission_enabled(False)
            with (
                patch(
                    "make_me_rich.cli.KisSettings.from_env",
                    return_value=KisSettings("paper", "key", "secret", "12345678"),
                ),
                patch("make_me_rich.cli.KisClient") as client,
            ):
                exit_code = main(["paper-submit", "--db", str(database)])

        self.assertEqual(1, exit_code)
        client.assert_not_called()

    def test_paper_submit_is_blocked_by_unresolved_order(self):
        store = Mock()
        store.order_submission_control.return_value = {"orders_enabled": True}
        store.unresolved_order_count.return_value = 1
        with (
            patch(
                "make_me_rich.cli.KisSettings.from_env",
                return_value=KisSettings("paper", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.cli.SnapshotStore", return_value=store),
            patch("make_me_rich.cli.KisClient") as client,
        ):
            exit_code = main(["paper-submit"])

        self.assertEqual(1, exit_code)
        client.assert_not_called()

    def test_paper_submit_only_submits_orders_in_open_session(self):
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
        with (
            patch(
                "make_me_rich.cli.KisSettings.from_env",
                return_value=KisSettings("paper", "key", "secret", "12345678"),
            ),
            patch("make_me_rich.cli.SnapshotStore", return_value=store),
            patch("make_me_rich.cli.KisClient", return_value=client),
            patch(
                "make_me_rich.order_submission.split_orders_by_submission_session",
                return_value=([ready_order], [waiting_order]),
            ),
        ):
            exit_code = main(["paper-submit"])

        self.assertEqual(0, exit_code)
        client.submit_order.assert_called_once_with(ready_order)
        store.transition_order.assert_any_call(1, "RISK_APPROVED", "SUBMITTING")
        self.assertEqual(2, store.transition_order.call_count)
        transitioned_order_ids = [
            call.args[0] for call in store.transition_order.call_args_list
        ]
        self.assertNotIn(2, transitioned_order_ids)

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

    @patch("make_me_rich.cli.collect_official_context")
    def test_official_collect_saves_context(self, collect):
        context = {
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "items": [
                {
                    "category": "filing",
                    "title": "Apple 8-K",
                    "summary": "공식 공시",
                    "symbols": ["AAPL"],
                    "source": {
                        "name": "U.S. SEC EDGAR",
                        "url": "https://www.sec.gov/example",
                        "published_at": datetime.now(timezone.utc).isoformat(),
                    },
                }
            ],
        }
        collect.return_value = context
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "official.db"
            config = Path(temporary_directory) / "official.toml"
            config.write_text("version = 1", encoding="utf-8")

            exit_code = main(
                [
                    "official-collect",
                    "--db",
                    str(database),
                    "--official-research-config",
                    str(config),
                ]
            )

            self.assertEqual(0, exit_code)
            self.assertEqual(context, SnapshotStore(database).latest_research_context()["content"])
    @patch("make_me_rich.cli.time.sleep", side_effect=KeyboardInterrupt)
    def test_scheduler_records_stopped_status_on_exit(self, sleep):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            database = root / "schedule.db"
            schedule = root / "schedule.toml"
            schedule.write_text(
                """
[schedule]
timezone = "Asia/Seoul"
times = ["09:10"]
weekdays = [1, 2, 3, 4, 5]
poll_interval_seconds = 30
""".strip(),
                encoding="utf-8",
            )

            exit_code = main(
                [
                    "schedule",
                    "--db",
                    str(database),
                    "--schedule-config",
                    str(schedule),
                ]
            )

            self.assertEqual(0, exit_code)
            self.assertEqual("stopped", SnapshotStore(database).scheduler_status()["status"])
            sleep.assert_called_once_with(30)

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

    def test_empty_account_without_candidates_needs_initial_portfolio_run(self):
        self.assertTrue(
            _needs_initial_portfolio_run(
                {"positions": [], "cash_weight": 1.0}
            )
        )
        self.assertFalse(
            _needs_initial_portfolio_run(
                {
                    "positions": [
                        {
                            "pdno": "AAPL",
                            "hldg_qty": "0",
                            "eligible_for_proposal": True,
                        }
                    ]
                }
            )
        )

    def test_analyze_bootstraps_shadow_run_for_empty_account(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            database = root / "analysis.db"
            universe = root / "universe.toml"
            universe.write_text("version = 1", encoding="utf-8")
            SnapshotStore(database).save_balance(
                {"positions": [], "summary": [{"tot_evlu_amt": "10000000"}]},
                "paper",
            )

            with patch("make_me_rich.cli._run_shadow") as run_shadow:
                exit_code = main(
                    [
                        "analyze",
                        "--db",
                        str(database),
                        "--universe-config",
                        str(universe),
                    ]
                )

            self.assertEqual(0, exit_code)
            run_shadow.assert_called_once()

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
symbol = "AAPL"
name = "Apple"
market = "NASD"
currency = "USD"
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
                                "symbol": "AAPL",
                                "market": "NASD",
                                "currency": "USD",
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
                        "price": "244000" if position["pdno"] == "005930" else "333",
                        "base_price": (
                            None if position["pdno"] == "005930" else "496000"
                        ),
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
            self.assertTrue({"005930", "AAPL"} <= analyzed_symbols)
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
                patch("make_me_rich.cli.KisClient"),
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
                exit_code = main(
                    [
                        "shadow-run",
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
            self.assertEqual(62, len(store.latest()["positions"]))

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
                exit_code = main(
                    [
                        "shadow-run",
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
            self.assertEqual(8, ollama_client.return_value.analyze_snapshot.call_count)
            self.assertEqual("failed", store.latest_operation()["status"])
            self.assertIn("목표 포트폴리오", store.latest_operation()["error"])
            self.assertEqual(snapshot_id, store.latest_operation()["snapshot_id"])

    def test_shadow_run_records_failure_stage(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "shadow.db"
            with (
                patch(
                    "make_me_rich.cli.KisSettings.from_env",
                    return_value=KisSettings("paper", "key", "secret", "12345678"),
                ),
                patch("make_me_rich.cli.KisClient"),
                patch("make_me_rich.cli.ensure_ollama_running"),
                patch(
                    "make_me_rich.cli._collect_snapshot",
                    side_effect=OllamaApiError("잔고 조회 실패"),
                ),
            ):
                exit_code = main(
                    [
                        "shadow-run",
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
                patch("make_me_rich.cli.KisClient"),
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
                exit_code = main(
                    [
                        "shadow-run",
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
                        "symbol": "SPY",
                        "market": "AMEX",
                        "currency": "USD",
                        "target_quantity": 50,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "S&P 500 비중",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    },
                    {
                        "symbol": "SGOV",
                        "market": "AMEX",
                        "currency": "USD",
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
                        "symbol": "AAPL",
                        "market": "NASD",
                        "currency": "USD",
                        "target_quantity": 10,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "개별주 분산",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    },
                    {
                        "symbol": "MSFT",
                        "market": "NASD",
                        "currency": "USD",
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
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "hldg_qty": "0",
                    "market": "AMEX",
                    "currency": "USD",
                    "scope": "candidate",
                    "eligible_for_proposal": True,
                },
                {
                    "pdno": "SGOV",
                    "prdt_name": "iShares 0-3 Month Treasury Bond ETF",
                    "hldg_qty": "0",
                    "market": "AMEX",
                    "currency": "USD",
                    "scope": "candidate",
                    "eligible_for_proposal": True,
                },
                {
                    "pdno": "AAPL",
                    "prdt_name": "Apple",
                    "hldg_qty": "0",
                    "market": "NASD",
                    "currency": "USD",
                    "scope": "candidate",
                    "eligible_for_proposal": True,
                },
                {
                    "pdno": "MSFT",
                    "prdt_name": "Microsoft",
                    "hldg_qty": "0",
                    "market": "NASD",
                    "currency": "USD",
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
                patch("make_me_rich.cli.KisClient"),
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
                {"005930", "SPY", "SGOV", "AAPL", "MSFT"},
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
                exit_code = main(
                    [
                        "shadow-run",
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


if __name__ == "__main__":
    unittest.main()
