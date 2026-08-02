import json
import unittest
from threading import Event
from unittest.mock import MagicMock, Mock, patch

from make_me_rich.config import OllamaSettings
from make_me_rich.ollama_client import (
    ANALYSIS_SCHEMA,
    OllamaApiError,
    OllamaClient,
    OllamaConstraintError,
    OllamaTransientError,
    ensure_ollama_running,
)


class OllamaClientTests(unittest.TestCase):
    def setUp(self):
        self.client = OllamaClient(OllamaSettings(model="qwen3:8b"))

    def test_running_ollama_is_reused(self):
        with patch("make_me_rich.ollama_client._ollama_is_ready", return_value=True):
            started = ensure_ollama_running(self.client.settings)

        self.assertFalse(started)

    def test_stopped_ollama_is_started_and_waited_for(self):
        process = Mock()
        process.poll.return_value = None
        with (
            patch(
                "make_me_rich.ollama_client._ollama_is_ready",
                side_effect=[False, True],
            ),
            patch("make_me_rich.ollama_client.shutil.which", return_value="ollama"),
            patch("make_me_rich.ollama_client.subprocess.Popen", return_value=process) as popen,
        ):
            started = ensure_ollama_running(self.client.settings)

        self.assertTrue(started)
        self.assertEqual(["ollama", "serve"], popen.call_args.args[0])

    def test_inaccessible_ollama_executable_uses_friendly_error(self):
        with (
            patch("make_me_rich.ollama_client._ollama_is_ready", return_value=False),
            patch("make_me_rich.ollama_client.shutil.which", return_value=None),
            patch("make_me_rich.ollama_client.Path.exists", side_effect=PermissionError),
            self.assertRaisesRegex(OllamaApiError, "Ollama 실행 파일에 접근"),
        ):
            ensure_ollama_running(self.client.settings)

    @staticmethod
    def empty_proposal():
        return {"status": "none", "allocations": []}

    def test_structured_analysis_is_parsed(self):
        result = {
            "decision": "hold",
            "summary": "시장 데이터가 없습니다.",
            "confidence": 0.9,
            "observations": [],
            "risks": [],
            "data_gaps": ["시장 데이터"],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "created_at": "2026-07-04T00:00:00Z",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )

        analysis = self.client.analyze_snapshot(
            {"id": 1, "positions": []},
            {"captured_at": "2026-07-01T09:00:00+09:00", "items": []},
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        instructions = payload["messages"][0]["content"]
        self.assertFalse(payload["stream"])
        self.assertFalse(payload["think"])
        self.assertEqual("object", payload["format"]["type"])
        self.assertEqual(16384, payload["options"]["num_ctx"])
        self.assertEqual(4096, payload["options"]["num_predict"])
        self.assertIn("proposal_required가 false인 분석", instructions)
        self.assertIn("현금 100% 배분", instructions)
        self.assertEqual(1, analysis_input["account_snapshot"]["id"])
        self.assertEqual("rebalance", analysis_input["analysis_mode"])
        self.assertIsNotNone(analysis_input["research_context"])
        self.assertEqual("hold", analysis["result"]["decision"])
        self.assertEqual("2026-07-04T00:00:00Z", analysis["response_id"])

    def test_analysis_schema_limits_response_size(self):
        self.assertEqual(240, ANALYSIS_SCHEMA["properties"]["summary"]["maxLength"])
        observations = ANALYSIS_SCHEMA["properties"]["observations"]
        self.assertEqual(4, observations["maxItems"])
        self.assertEqual(
            320,
            observations["items"]["properties"]["detail"]["maxLength"],
        )
        self.assertEqual(6, ANALYSIS_SCHEMA["properties"]["risks"]["maxItems"])
        allocations = ANALYSIS_SCHEMA["properties"]["proposal"]["properties"][
            "allocations"
        ]
        self.assertEqual(10, allocations["maxItems"])
        self.assertEqual(
            180,
            allocations["items"]["properties"]["rationale"]["maxLength"],
        )
        self.assertEqual(
            3,
            allocations["items"]["properties"]["source_urls"]["maxItems"],
        )

    def test_single_json_code_fence_is_tolerated(self):
        result = {
            "decision": "hold",
            "summary": "시장 데이터가 없습니다.",
            "confidence": 0.9,
            "observations": [],
            "risks": [],
            "data_gaps": ["시장 데이터"],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {
                    "role": "assistant",
                    "content": f"```json\n{json.dumps(result)}\n```",
                },
            }
        )

        analysis = self.client.analyze_snapshot({"id": 1, "positions": []})

        self.assertEqual("hold", analysis["result"]["decision"])

    def test_prose_around_json_is_still_rejected(self):
        result = {
            "decision": "hold",
            "summary": "시장 데이터가 없습니다.",
            "confidence": 0.9,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {
                    "role": "assistant",
                    "content": f"결과입니다. {json.dumps(result)}",
                },
            }
        )

        with self.assertRaisesRegex(OllamaApiError, "유효한 분석 JSON"):
            self.client.analyze_snapshot({"id": 1, "positions": []})

    def test_user_request_is_sent_with_analysis_input(self):
        result = {
            "decision": "hold",
            "summary": "hold",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )

        self.client.analyze_snapshot(
            {"id": 1, "positions": []}, user_request="keep more cash"
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        self.assertEqual("keep more cash", analysis_input["user_request"])
        self.assertEqual("user_defined", analysis_input["request_mode"])
        self.assertFalse(analysis_input["proposal_required"])
        self.assertNotIn("user_request_guidance", analysis_input)
        self.assertIn(
            "Treat percentages, asset-class shares, and per-position maximums",
            payload["messages"][0]["content"],
        )
        self.assertIn("the task is not complete", payload["messages"][0]["content"])

    def test_timeout_retry_scope_keeps_only_quoted_candidates(self):
        result = {
            "decision": "hold",
            "summary": "hold",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "positions": [
                {
                    "pdno": "SPY",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"price": "600"},
                },
                {
                    "pdno": "AAPL",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {
                        "quote_status": "deferred_until_selected",
                    },
                },
                {
                    "pdno": "SGOV",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"price": ""},
                },
            ]
        }

        self.client.analyze_snapshot(snapshot, quoted_candidates_only=True)

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        columns = analysis_input["account_snapshot"]["position_columns"]
        rows = analysis_input["account_snapshot"]["position_rows"]
        self.assertEqual("quoted_retry", analysis_input["candidate_scope"])
        self.assertEqual(["SPY"], [row[columns.index("symbol")] for row in rows])

    def test_user_request_constraints_are_structured_for_model(self):
        result = {
            "decision": "hold",
            "summary": "hold",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        request = (
            "s&p 500 50퍼센트, 단기채 etf 20퍼센트, 적당한 개별주 30퍼센트로 구성하고, "
            "현재 가지고있는 종목은 개별에 포함, 개별주 30퍼센트 중 각 개별주 는 최대 비중을 10퍼센트로"
        )

        self.client.analyze_snapshot({"id": 1, "positions": []}, user_request=request)

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        constraints = analysis_input["user_request_constraints"]
        self.assertEqual(
            [
                {"bucket": "s_and_p_500", "target_weight": 0.5},
                {"bucket": "short_term_bond_etf", "target_weight": 0.2},
                {"bucket": "individual_stocks", "target_weight": 0.3},
            ],
            constraints["target_buckets"],
        )
        self.assertEqual(0.1, constraints["max_individual_stock_weight"])
        self.assertEqual(1.0, constraints["target_bucket_weight_sum"])
        self.assertEqual(3, constraints["minimum_individual_stock_count"])
        self.assertEqual(
            "individual_stocks",
            constraints["include_current_holdings_in_bucket"],
        )
        self.assertIn("user_request_constraints", payload["messages"][0]["content"])

    def test_impossible_requested_weight_sum_is_rejected_before_model_call(self):
        snapshot = {
            "id": 1,
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "eligible_for_proposal": True,
                    "market_data": {"base_price": "1000000"},
                },
                {
                    "pdno": "BIL",
                    "prdt_name": "SPDR Bloomberg 1-3 Month T-Bill ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "eligible_for_proposal": True,
                    "market_data": {"base_price": "150000"},
                },
            ],
        }

        with (
            patch.object(self.client, "_request_json") as request_json,
            self.assertRaisesRegex(OllamaConstraintError, "120.00%.*100%"),
        ):
            self.client.analyze_snapshot(
                snapshot,
                user_request=(
                    "S&P 500 ETF 50%, short-term bond ETF 50%, cash 20%로 구성해."
                ),
                proposal_required=True,
            )

        request_json.assert_not_called()

    def test_named_target_inside_bucket_is_not_double_counted(self):
        constraints = {
            "target_buckets": [
                {"bucket": "individual_stocks", "target_weight": 0.5},
            ],
            "target_symbols": [
                {"symbol": "AAPL", "target_weight": 0.1},
            ],
            "target_cash_weight": 0.5,
        }

        self.assertEqual(
            1.0,
            self.client._explicit_portfolio_weight(
                constraints,
                {
                    "AAPL": {
                        "pdno": "AAPL",
                        "prdt_name": "Apple",
                        "market": "NASD",
                    }
                },
            ),
        )

    def test_unnumbered_remainder_cash_is_calculated_after_named_targets(self):
        result = {
            "decision": "hold",
            "summary": "hold",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "id": 1,
            "positions": [
                {
                    "pdno": "AAPL",
                    "prdt_name": "Apple",
                    "market": "NASD",
                    "currency": "USD",
                    "eligible_for_proposal": True,
                },
            ],
        }

        self.client.analyze_snapshot(
            snapshot,
            user_request="AAPL 20%, 나머지는 현금으로 구성해.",
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        self.assertEqual(
            0.8,
            analysis_input["user_request_constraints"]["target_cash_weight"],
        )

    def test_all_cash_without_a_percentage_is_structured_as_one_hundred_percent(self):
        constraints = self.client._parse_user_request_constraints(
            "보유 종목을 모두 매도하고 전부 현금으로 전환해."
        )

        self.assertEqual(1.0, constraints["target_cash_weight"])

    def test_only_requested_positions_is_structured(self):
        for request in (
            "AAPL 2주와 MSFT 1주만 보유해.",
            "AAPL 2주만 사줘.",
            "SPY 1주와 BIL 5주만 남겨줘.",
        ):
            with self.subTest(request=request):
                constraints = self.client._parse_user_request_constraints(request)
                self.assertTrue(constraints["only_requested_positions"])

    def test_remainder_cash_after_share_quantity_does_not_create_fixed_cash_weight(self):
        result = {
            "decision": "hold",
            "summary": "hold",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "id": 1,
            "positions": [
                {
                    "pdno": "AAPL",
                    "prdt_name": "Apple",
                    "market": "NASD",
                    "currency": "USD",
                    "eligible_for_proposal": True,
                },
            ],
        }

        self.client.analyze_snapshot(
            snapshot,
            user_request="AAPL 2주를 보유하고 나머지는 현금으로 구성해.",
        )

        payload = self.client._request_json.call_args.args[0]
        constraints = json.loads(payload["messages"][1]["content"])[
            "user_request_constraints"
        ]
        self.assertNotIn("target_cash_weight", constraints)
        self.assertEqual(
            [{"symbol": "AAPL", "target_quantity": 2}],
            constraints["target_quantities"],
        )

    def test_remainder_cash_before_targets_does_not_take_the_next_weight(self):
        constraints = self.client._parse_user_request_constraints(
            "나머지는 현금으로 하고 삼성전자 10%, AAPL 2주로 맞춰."
        )

        self.assertTrue(constraints["fill_remainder_with_cash"])
        self.assertNotIn("target_cash_weight", constraints)

    def test_s_and_p_etf_request_is_parsed_as_s_and_p_500_bucket(self):
        constraints = self.client._parse_user_request_constraints(
            "s&p etf 50%, 단기채 etf 30%, 개별주 20%로 구성"
        )

        self.assertEqual(
            [
                {"bucket": "s_and_p_500", "target_weight": 0.5},
                {"bucket": "short_term_bond_etf", "target_weight": 0.3},
                {"bucket": "individual_stocks", "target_weight": 0.2},
            ],
            constraints["target_buckets"],
        )
        self.assertEqual(1.0, constraints["target_bucket_weight_sum"])

    def test_individual_stock_capacities_are_sent_to_model(self):
        result = {
            "decision": "hold",
            "summary": "hold",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "id": 1,
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": symbol,
                    "prdt_name": name,
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {"base_price": price},
                }
                for symbol, name, price in (
                    ("AAPL", "Apple", "400000"),
                    ("MSFT", "Microsoft", "200000"),
                    ("NVDA", "NVIDIA", "50000"),
                )
            ],
        }

        self.client.analyze_snapshot(
            snapshot,
            user_request="개별주 12%, 현금 88%. 개별주는 종목당 최대 5%",
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        constraints = analysis_input["user_request_constraints"]
        self.assertEqual(
            [
                {
                    "symbol": "NVDA",
                    "country": "US",
                    "one_share_weight": 0.005,
                    "maximum_weight": 0.05,
                },
                {
                    "symbol": "AAPL",
                    "country": "US",
                    "one_share_weight": 0.04,
                    "maximum_weight": 0.04,
                },
                {
                    "symbol": "MSFT",
                    "country": "US",
                    "one_share_weight": 0.02,
                    "maximum_weight": 0.04,
                },
            ],
            constraints["individual_stock_capacities"],
        )
        self.assertEqual(3, constraints["minimum_individual_stock_count"])

    def test_impossible_country_target_is_rejected_before_model_call(self):
        self.client._request_json = Mock()
        snapshot = {
            "id": 1,
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": symbol,
                    "prdt_name": name,
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": price},
                }
                for symbol, name, price in (
                    ("005930", "삼성전자", "260000"),
                    ("005380", "현대차", "418000"),
                )
            ],
        }

        with self.assertRaisesRegex(
            OllamaConstraintError,
            "정수 주식 기준 최대",
        ):
            self.client.analyze_snapshot(
                snapshot,
                risk_constraints={"max_position_weight": 0.1},
                user_request="한국 개별주 50%, 현금 50%. 개별주는 종목당 최대 10%",
            )

        self.client._request_json.assert_not_called()

    def test_named_only_request_focuses_candidates_on_targets_and_holdings(self):
        result = {
            "decision": "hold",
            "summary": "hold",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "id": 1,
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": symbol,
                    "prdt_name": name,
                    "hldg_qty": quantity,
                    "eligible_for_proposal": True,
                    "market": market,
                    "currency": currency,
                    "market_data": market_data,
                }
                for symbol, name, quantity, market, currency, market_data in (
                    (
                        "005930",
                        "삼성전자",
                        "1",
                        "KRX",
                        "KRW",
                        {"price": "260000"},
                    ),
                    (
                        "AAPL",
                        "Apple",
                        "0",
                        "NASD",
                        "USD",
                        {"base_price": "480000"},
                    ),
                    (
                        "MSFT",
                        "Microsoft",
                        "0",
                        "NASD",
                        "USD",
                        {"base_price": "580000"},
                    ),
                )
            ],
        }

        self.client.analyze_snapshot(
            snapshot,
            user_request="Apple 20%, 현금 80%로 구성",
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        columns = analysis_input["account_snapshot"]["position_columns"]
        rows = analysis_input["account_snapshot"]["position_rows"]
        self.assertEqual(
            {"005930", "AAPL"},
            {row[columns.index("symbol")] for row in rows},
        )
        symbol_schema = payload["format"]["properties"]["proposal"]["properties"][
            "allocations"
        ]["items"]["properties"]["symbol"]
        self.assertEqual(["005930", "AAPL"], symbol_schema["enum"])

    def test_cash_and_country_stock_targets_are_parsed(self):
        constraints = self.client._parse_user_request_constraints(
            "한국 개별주 40%, 미국 개별주 40%, 현금 20%로 분산"
        )

        self.assertEqual(0.2, constraints["target_cash_weight"])
        self.assertEqual(
            [
                {"country": "KR", "bucket": "individual_stocks", "target_weight": 0.4},
                {"country": "US", "bucket": "individual_stocks", "target_weight": 0.4},
            ],
            constraints["target_groups"],
        )

    def test_named_position_targets_are_structured_from_available_positions(self):
        positions = {
            "005930": {"pdno": "005930", "prdt_name": "삼성전자"},
            "AAPL": {"pdno": "AAPL", "prdt_name": "Apple"},
            "MSFT": {"pdno": "MSFT", "prdt_name": "Microsoft"},
        }

        targets = self.client._position_target_constraints(
            "삼성전자 20%, Apple 20%, Microsoft 20%, 나머지 현금 40%",
            positions,
        )

        self.assertEqual(
            [
                {"symbol": "005930", "target_weight": 0.2},
                {"symbol": "AAPL", "target_weight": 0.2},
                {"symbol": "MSFT", "target_weight": 0.2},
            ],
            targets,
        )

    def test_cash_weight_after_named_sale_is_not_attached_to_symbol(self):
        targets = self.client._position_target_constraints(
            "현재 보유한 삼성전자를 전량 매도하고 현금 100%로 구성해.",
            {"005930": {"pdno": "005930", "prdt_name": "삼성전자"}},
        )

        self.assertEqual([{"symbol": "005930", "target_weight": 0.0}], targets)

    def test_full_sale_is_not_replaced_by_the_next_symbols_weight(self):
        targets = self.client._position_target_constraints(
            "삼성전자를 전량 매도하고 AAPL 30%, 단기채 ETF 40%, 현금 30%로 구성해.",
            {
                "005930": {"pdno": "005930", "prdt_name": "삼성전자"},
                "AAPL": {"pdno": "AAPL", "prdt_name": "Apple"},
            },
        )

        self.assertEqual(
            [
                {"symbol": "005930", "target_weight": 0.0},
                {"symbol": "AAPL", "target_weight": 0.3},
            ],
            targets,
        )

    def test_full_sale_does_not_cross_back_from_the_next_symbol(self):
        positions = {
            "005930": {"pdno": "005930", "prdt_name": "삼성전자"},
            "AAPL": {"pdno": "AAPL", "prdt_name": "Apple"},
        }

        self.assertEqual(
            [{"symbol": "005930", "target_weight": 0.0}],
            self.client._position_target_constraints(
                "AAPL은 3주로 하고 삼성전자는 전부 매도해.",
                positions,
            ),
        )

    def test_shared_full_sale_applies_to_all_named_symbols(self):
        positions = {
            "005930": {"pdno": "005930", "prdt_name": "삼성전자"},
            "AAPL": {"pdno": "AAPL", "prdt_name": "Apple"},
        }

        for request in (
            "삼성전자와 AAPL을 모두 매도해.",
            "AAPL과 삼성전자를 전부 매도해.",
        ):
            with self.subTest(request=request):
                self.assertEqual(
                    [
                        {"symbol": "005930", "target_weight": 0.0},
                        {"symbol": "AAPL", "target_weight": 0.0},
                    ],
                    self.client._position_target_constraints(request, positions),
                )

    def test_each_weight_applies_to_all_named_symbols(self):
        positions = {
            "005930": {"pdno": "005930", "prdt_name": "삼성전자"},
            "AAPL": {"pdno": "AAPL", "prdt_name": "Apple"},
        }
        for request in (
            "삼성전자와 AAPL을 각각 20%로 하고 현금 60%로 구성해.",
            "삼성전자와 AAPL을 20%씩 보유해.",
            "삼성전자와 AAPL 모두 20%로 맞춰.",
        ):
            with self.subTest(request=request):
                self.assertEqual(
                    [
                        {"symbol": "005930", "target_weight": 0.2},
                        {"symbol": "AAPL", "target_weight": 0.2},
                    ],
                    self.client._position_target_constraints(request, positions),
                )

    def test_named_holding_does_not_take_the_next_asset_bucket_weight(self):
        targets = self.client._position_target_constraints(
            "현재 보유한 삼성전자는 유지하고 S&P 500 ETF만 30%로 맞춰.",
            {"005930": {"pdno": "005930", "prdt_name": "삼성전자"}},
        )

        self.assertEqual([], targets)

    def test_named_share_quantities_are_structured(self):
        targets = self.client._position_quantity_constraints(
            "삼성전자는 0주, AAPL은 3주로 맞춰.",
            {
                "005930": {"pdno": "005930", "prdt_name": "삼성전자"},
                "AAPL": {"pdno": "AAPL", "prdt_name": "Apple"},
            },
        )

        self.assertEqual(
            [
                {"symbol": "005930", "target_quantity": 0},
                {"symbol": "AAPL", "target_quantity": 3},
            ],
            targets,
        )

    def test_share_quantity_does_not_cross_from_the_next_symbol(self):
        positions = {
            "005930": {
                "pdno": "005930",
                "prdt_name": "삼성전자",
                "hldg_qty": "1",
            },
            "AAPL": {"pdno": "AAPL", "prdt_name": "Apple"},
        }

        self.assertEqual(
            [
                {"symbol": "005930", "target_quantity": 1},
                {"symbol": "AAPL", "target_quantity": 3},
            ],
            self.client._position_quantity_constraints(
                "삼성전자는 유지하고 AAPL 3주로 맞춰.",
                positions,
            ),
        )
        self.assertEqual(
            [{"symbol": "AAPL", "target_quantity": 3}],
            self.client._position_quantity_constraints(
                "삼성전자를 전량 매도하고 AAPL 3주로 맞춰.",
                positions,
            ),
        )

    def test_keep_current_quantity_is_structured_with_remainder_cash(self):
        positions = {
            "005930": {
                "pdno": "005930",
                "prdt_name": "삼성전자",
                "hldg_qty": "1",
            },
            "AAPL": {
                "pdno": "AAPL",
                "prdt_name": "Apple",
                "hldg_qty": "0",
            },
        }

        self.assertEqual(
            [{"symbol": "005930", "target_quantity": 1}],
            self.client._position_quantity_constraints(
                "삼성전자는 현재 수량을 유지하고 AAPL 10%, 나머지는 현금으로 구성해.",
                positions,
            ),
        )

    def test_shared_share_quantity_applies_to_all_named_symbols(self):
        positions = {
            "005930": {"pdno": "005930", "prdt_name": "삼성전자"},
            "AAPL": {"pdno": "AAPL", "prdt_name": "Apple"},
        }

        for request in (
            "삼성전자와 AAPL을 각각 2주로 맞춰.",
            "삼성전자와 AAPL 모두 2주로 맞춰.",
            "삼성전자와 AAPL을 2주씩 보유해.",
        ):
            with self.subTest(request=request):
                self.assertEqual(
                    [
                        {"symbol": "005930", "target_quantity": 2},
                        {"symbol": "AAPL", "target_quantity": 2},
                    ],
                    self.client._position_quantity_constraints(request, positions),
                )

    def test_shared_weight_does_not_override_an_earlier_share_quantity(self):
        positions = {
            "005930": {"pdno": "005930", "prdt_name": "삼성전자"},
            "AAPL": {"pdno": "AAPL", "prdt_name": "Apple"},
            "MSFT": {"pdno": "MSFT", "prdt_name": "Microsoft"},
        }

        self.assertEqual(
            [
                {"symbol": "AAPL", "target_weight": 0.1},
                {"symbol": "MSFT", "target_weight": 0.1},
            ],
            self.client._position_target_constraints(
                "삼성전자 0주, AAPL과 MSFT를 10%씩 보유해.",
                positions,
            ),
        )

    def test_named_maximum_weight_is_not_parsed_as_an_exact_target(self):
        positions = {
            "AAPL": {"pdno": "AAPL", "prdt_name": "Apple"},
            "MSFT": {"pdno": "MSFT", "prdt_name": "Microsoft"},
        }

        self.assertEqual(
            [],
            self.client._position_target_constraints(
                "AAPL은 최대 10%로 제한해.",
                positions,
            ),
        )
        self.assertEqual(
            [
                {"symbol": "AAPL", "max_weight": 0.1},
                {"symbol": "MSFT", "max_weight": 0.1},
            ],
            self.client._position_weight_limit_constraints(
                "AAPL과 MSFT를 각각 최대 10%로 제한해.",
                positions,
            ),
        )

    def test_named_maximum_weight_caps_and_validates_quantity(self):
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "AAPL",
                        "target_quantity": 5,
                        "rationale": "미국 주식",
                    }
                ],
            }
        }
        snapshot = {
            "total_evaluation_amount": "1000",
            "positions": [
                {
                    "pdno": "AAPL",
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {"base_price": "40"},
                }
            ],
        }
        constraints = {
            "max_symbol_weights": [{"symbol": "AAPL", "max_weight": 0.1}]
        }

        with self.assertRaisesRegex(OllamaApiError, "사용자 지정 상한"):
            self.client._validate_user_request_constraints(
                result["proposal"],
                snapshot,
                constraints,
            )

        self.client._apply_requested_max_symbol_weights(
            result,
            snapshot,
            constraints,
        )
        self.client._validate_user_request_constraints(
            result["proposal"],
            snapshot,
            constraints,
        )
        self.assertEqual(2, result["proposal"]["allocations"][0]["target_quantity"])

    def test_requested_share_quantities_are_applied_and_validated(self):
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": "005930", "target_quantity": 5},
                ],
            }
        }
        snapshot = {
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "250000"},
                },
                {
                    "pdno": "AAPL",
                    "prdt_name": "Apple",
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {
                        "base_price": "500000",
                        "source_url": "https://example.test/aapl",
                    },
                },
            ],
        }
        constraints = {
            "target_quantities": [
                {"symbol": "005930", "target_quantity": 0},
                {"symbol": "AAPL", "target_quantity": 3},
            ]
        }

        self.client._apply_requested_target_quantities(
            result,
            snapshot,
            constraints,
        )
        self.client._validate_user_request_constraints(
            result["proposal"],
            snapshot,
            constraints,
        )

        self.assertEqual(
            {"005930": 0, "AAPL": 3},
            {
                item["symbol"]: item["target_quantity"]
                for item in result["proposal"]["allocations"]
            },
        )

    def test_ollama_timeout_is_classified_as_transient(self):
        with (
            patch("make_me_rich.ollama_client.urlopen", side_effect=TimeoutError("timed out")),
            self.assertRaisesRegex(OllamaTransientError, "Ollama 응답"),
        ):
            self.client._request_json({"model": "qwen3:8b"})

    def test_ollama_disconnected_response_is_classified_as_transient(self):
        with (
            patch(
                "make_me_rich.ollama_client.urlopen",
                side_effect=ConnectionResetError(
                    "Remote end closed connection without response"
                ),
            ),
            self.assertRaisesRegex(OllamaTransientError, "응답 도중 끊겼습니다"),
        ):
            self.client._request_json({"model": "qwen3:8b"})

    def test_cancelable_request_assembles_streamed_chat_content(self):
        response = MagicMock()
        response.__iter__.return_value = iter(
            [
                b'{"message":{"content":"{\\"decision\\":"}}\n',
                b'{"message":{"content":"\\"hold\\"}"},"done":true}\n',
            ]
        )
        response.__enter__.return_value = response
        cancel_event = Event()

        with patch("make_me_rich.ollama_client.urlopen", return_value=response):
            result = self.client._request_json(
                {"model": "qwen3:8b", "stream": True}, cancel_event
            )

        self.assertEqual('{"decision":"hold"}', result["message"]["content"])
        self.assertTrue(result["done"])

    def test_cancelable_stream_closes_the_ollama_response(self):
        response = MagicMock()
        cancel_event = Event()

        def chunks():
            yield b'{"message":{"content":"partial"}}\n'
            cancel_event.set()
            yield b'{"message":{"content":"ignored"}}\n'

        response.__iter__.side_effect = chunks
        response.__enter__.return_value = response

        with (
            patch("make_me_rich.ollama_client.urlopen", return_value=response),
            self.assertRaisesRegex(OllamaApiError, "취소"),
        ):
            self.client._request_json(
                {"model": "qwen3:8b", "stream": True}, cancel_event
            )

        response.close.assert_called_once_with()

    def test_empty_account_with_candidates_uses_initial_portfolio_mode(self):
        result = {
            "decision": "hold",
            "summary": "초기 구성을 검토했습니다.",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        constraints = {
            "max_position_weight": 0.1,
            "max_daily_turnover": 0.2,
        }

        self.client.analyze_snapshot(
            {
                "positions": [
                    {
                        "pdno": "SPY",
                        "hldg_qty": "0",
                        "eligible_for_proposal": True,
                        "market": "AMEX",
                        "currency": "USD",
                    }
                ]
            },
            None,
            constraints,
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        self.assertEqual("initial_portfolio", analysis_input["analysis_mode"])
        self.assertNotIn("allowed_proposal_symbols", analysis_input)
        self.assertNotIn("allowed_proposal_instruments", analysis_input)
        columns = analysis_input["account_snapshot"]["position_columns"]
        row = analysis_input["account_snapshot"]["position_rows"][0]
        self.assertEqual("SPY", row[columns.index("symbol")])
        self.assertEqual("AMEX", row[columns.index("market")])
        self.assertEqual("USD", row[columns.index("currency")])
        symbol_schema = payload["format"]["properties"]["proposal"]["properties"][
            "allocations"
        ]["items"]["properties"]["symbol"]
        self.assertEqual(["SPY"], symbol_schema["enum"])
        self.assertEqual(constraints, analysis_input["risk_constraints"])
        self.assertIn("첫 목표 포트폴리오", payload["messages"][0]["content"])

    def test_compact_snapshot_keeps_candidates_without_raw_kis_fields(self):
        positions = {
            f"SYM{index:02d}": {
                "pdno": f"SYM{index:02d}",
                "prdt_name": f"Candidate {index}",
                "market": "NASD",
                "currency": "USD",
                "hldg_qty": "0",
                "evlu_amt": "0",
                "loan_amt": "0" * 100,
                "bfdy_buy_qty": "0" * 100,
                "market_data": {
                    "price": "100.0",
                    "change_rate": "1.2",
                    "source_url": "https://apiportal.koreainvestment.com/",
                },
            }
            for index in range(61)
        }
        snapshot = {
            "id": 7,
            "positions": list(positions.values()),
            "total_evaluation_amount": "1000000",
            "cash_evaluation_amount": "1000000",
        }

        compact = self.client._compact_account_snapshot(snapshot, positions)

        compact_json = json.dumps(compact, ensure_ascii=False)
        full_json = json.dumps(snapshot, ensure_ascii=False)
        self.assertEqual(61, len(compact["position_rows"]))
        self.assertNotIn("loan_amt", compact_json)
        self.assertNotIn("bfdy_buy_qty", compact_json)
        self.assertLess(len(compact_json), len(full_json) * 0.5)
        self.assertEqual(
            ["https://apiportal.koreainvestment.com/"],
            compact["market_data_sources"],
        )

    def test_compact_snapshot_scales_to_larger_candidate_sets(self):
        positions = {
            f"SYM{index:03d}": {
                "pdno": f"SYM{index:03d}",
                "prdt_name": f"Candidate {index}",
                "market": "NASD",
                "currency": "USD",
                "hldg_qty": "0",
                "evlu_amt": "0",
                "raw_kis_field": "x" * 300,
                "market_data": {
                    "price": str(100 + index),
                    "change_rate": "0.1",
                    "source_url": "https://apiportal.koreainvestment.com/",
                },
            }
            for index in range(200)
        }
        snapshot = {
            "id": 9,
            "positions": list(positions.values()),
            "total_evaluation_amount": "1000000",
            "cash_evaluation_amount": "1000000",
        }

        compact = self.client._compact_account_snapshot(snapshot, positions)

        compact_json = json.dumps(compact, ensure_ascii=False)
        full_json = json.dumps(snapshot, ensure_ascii=False)
        self.assertEqual(200, len(compact["position_rows"]))
        self.assertNotIn("raw_kis_field", compact_json)
        self.assertLess(len(compact_json), len(full_json) * 0.4)

    def test_compact_snapshot_includes_maximum_affordable_quantity(self):
        snapshot = {
            "id": 9,
            "total_evaluation_amount": "9969960",
            "cash_evaluation_amount": "9218087.888",
            "positions": [],
        }
        positions = {
            "005930": {
                "pdno": "005930",
                "market": "KRX",
                "currency": "KRW",
                "evlu_amt": "255000",
                "market_data": {"price": "255000"},
            },
            "AAPL": {
                "pdno": "AAPL",
                "market": "NASD",
                "currency": "USD",
                "krw_evaluation_amount": "496872.112",
                "market_data": {
                    "price": "333.74",
                    "base_price": "496872.112",
                },
            },
        }

        compact = self.client._compact_account_snapshot(snapshot, positions)

        columns = compact["position_columns"]
        rows = {
            row[columns.index("symbol")]: row
            for row in compact["position_rows"]
        }
        self.assertEqual(
            "255000",
            rows["005930"][columns.index("base_price_krw")],
        )
        self.assertEqual(
            39,
            rows["005930"][columns.index("maximum_affordable_quantity")],
        )
        self.assertEqual(
            "496872.112",
            rows["AAPL"][columns.index("base_price_krw")],
        )
        self.assertEqual(
            20,
            rows["AAPL"][columns.index("maximum_affordable_quantity")],
        )
        self.assertAlmostEqual(
            255000 / 9969960,
            rows["005930"][columns.index("current_weight")],
        )
        self.assertAlmostEqual(
            496872.112 / 9969960,
            rows["AAPL"][columns.index("current_weight")],
        )
        self.assertAlmostEqual(
            9218087.888 / 9969960,
            compact["current_cash_weight"],
        )
        self.assertEqual("total assets including cash", compact["weight_basis"])

    def test_excessive_ai_quantities_are_scaled_to_account_and_risk_limits(self):
        source_url = "https://example.com/quote"
        result = {
            "decision": "review",
            "summary": "두 종목을 비슷한 규모로 구성합니다.",
            "confidence": 0.7,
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
                        "target_quantity": 1000,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "삼성전자 목표 수량",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "AAPL",
                        "market": "NASD",
                        "currency": "USD",
                        "target_quantity": 500,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "AAPL 목표 수량",
                        "source_urls": [source_url],
                    },
                ],
            },
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "total_evaluation_amount": "9973960",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "1",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "259000", "source_url": source_url},
                },
                {
                    "pdno": "AAPL",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {
                        "price": "329.26",
                        "base_price": "487963.32",
                        "source_url": source_url,
                    },
                },
            ],
        }

        analysis = self.client.analyze_snapshot(
            snapshot,
            risk_constraints={
                "max_position_weight": 1.0,
                "max_country_weight": 1.0,
                "max_currency_weight": 1.0,
                "min_cash_weight": 0.0,
                "require_source_attribution": True,
            },
            proposal_required=True,
        )

        allocations = {
            item["symbol"]: item
            for item in analysis["result"]["proposal"]["allocations"]
        }
        self.assertEqual(19, allocations["005930"]["target_quantity"])
        self.assertEqual(10, allocations["AAPL"]["target_quantity"])
        total_cost = 259000 * 19 + 487963.32 * 10
        self.assertLessEqual(total_cost, 9973960)
        self.assertIn("애플리케이션이", allocations["005930"]["rationale"])
        self.assertIn("애플리케이션이", allocations["AAPL"]["rationale"])

    def test_quantity_scaling_applies_group_limits_and_cash_reserve(self):
        result = {
            "proposal": {
                "allocations": [
                    {
                        "symbol": "AAA",
                        "target_quantity": 100,
                        "rationale": "첫 종목",
                    },
                    {
                        "symbol": "BBB",
                        "target_quantity": 100,
                        "rationale": "둘째 종목",
                    },
                ]
            }
        }
        snapshot = {
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "AAA",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "100000"},
                },
                {
                    "pdno": "BBB",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "100000"},
                },
            ],
        }

        self.client._normalize_proposal_quantities(
            result,
            snapshot,
            {
                "max_position_weight": 0.4,
                "max_country_weight": 0.5,
                "max_currency_weight": 0.6,
                "min_cash_weight": 0.2,
            },
        )

        quantities = [
            item["target_quantity"]
            for item in result["proposal"]["allocations"]
        ]
        self.assertEqual([2, 2], quantities)
        invested = sum(quantity * 100000 for quantity in quantities)
        self.assertLessEqual(invested, 500000)
        self.assertGreaterEqual(1000000 - invested, 200000)

    def test_market_and_currency_are_normalized_from_allowed_candidate(self):
        result = {
            "proposal": {
                "allocations": [
                    {"symbol": "SPY", "market": "NASD", "currency": "KRW"}
                ]
            }
        }

        self.client._normalize_proposal_instruments(
            result,
            {"SPY": {"market": "AMEX", "currency": "USD"}},
        )

        self.assertEqual("AMEX", result["proposal"]["allocations"][0]["market"])
        self.assertEqual("USD", result["proposal"]["allocations"][0]["currency"])

    def test_missing_sources_are_normalized_from_candidate_metadata(self):
        result = {
            "proposal": {
                "allocations": [
                    {
                        "symbol": "SPY",
                        "market": "AMEX",
                        "currency": "USD",
                        "source_urls": [],
                    }
                ]
            }
        }
        source_url = "https://apiportal.koreainvestment.com/"

        self.client._normalize_proposal_instruments(
            result,
            {
                "SPY": {
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"source_url": source_url},
                }
            },
        )

        self.assertEqual(
            [source_url],
            result["proposal"]["allocations"][0]["source_urls"],
        )

    def test_duplicate_symbol_proposals_are_merged_as_one_final_target(self):
        result = {
            "proposal": {
                "allocations": [
                    {
                        "symbol": "V",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.1,
                        "rationale": "첫 번째 제안",
                        "source_urls": ["https://example.com/first"],
                    },
                    {
                        "symbol": "V",
                        "target_quantity": 3,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "두 번째 제안",
                        "source_urls": ["https://example.com/second"],
                    },
                ]
            }
        }

        self.client._deduplicate_proposal_allocations(result)

        allocations = result["proposal"]["allocations"]
        self.assertEqual(1, len(allocations))
        self.assertEqual("V", allocations[0]["symbol"])
        self.assertEqual(3, allocations[0]["target_quantity"])
        self.assertEqual(0.05, allocations[0]["max_price_deviation_rate"])
        self.assertEqual(
            ["https://example.com/first", "https://example.com/second"],
            allocations[0]["source_urls"],
        )
        self.assertIn("중복 제안", allocations[0]["rationale"])

    def test_missing_held_position_is_added_at_current_quantity(self):
        source_url = "https://apiportal.koreainvestment.com/"
        result = {"proposal": {"status": "proposed", "allocations": []}}
        held_positions = [
            {
                "pdno": "005930",
                "hldg_qty": "1",
                "market": "KRX",
                "currency": "KRW",
                "market_data": {"source_url": source_url},
            }
        ]

        self.client._ensure_held_positions_in_proposal(result, held_positions)

        self.assertEqual(
            [
                {
                    "symbol": "005930",
                    "market": "KRX",
                    "currency": "KRW",
                    "target_quantity": 1,
                    "max_price_deviation_rate": 0.05,
                    "rationale": "누락된 현재 보유 종목을 기존 수량으로 유지합니다.",
                    "source_urls": [source_url],
                }
            ],
            result["proposal"]["allocations"],
        )

    def test_requested_bucket_weights_are_converted_to_integer_quantities(self):
        result = {
            "proposal": {
                "allocations": [
                    {"symbol": "SPY", "target_quantity": 100, "rationale": "S&P"},
                    {"symbol": "SGOV", "target_quantity": 100, "rationale": "단기채"},
                    {"symbol": "005930", "target_quantity": 1, "rationale": "보유주"},
                    {"symbol": "V", "target_quantity": 100, "rationale": "개별주"},
                ]
            }
        }
        snapshot = {
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"base_price": "1000000"},
                },
                {
                    "pdno": "SGOV",
                    "prdt_name": "iShares 0-3 Month Treasury Bond ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"base_price": "100000"},
                },
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "250000"},
                },
                {
                    "pdno": "V",
                    "prdt_name": "Visa",
                    "market": "NYSE",
                    "currency": "USD",
                    "market_data": {"base_price": "500000"},
                },
            ],
        }
        constraints = self.client._parse_user_request_constraints(
            "s&p etf 50%, 단기채 etf 30%, 개별주 20%로 구성"
        )

        self.client._normalize_user_request_quantities(
            result,
            snapshot,
            constraints,
        )

        quantities = {
            item["symbol"]: item["target_quantity"]
            for item in result["proposal"]["allocations"]
        }
        self.assertEqual({"SPY": 5, "SGOV": 30, "005930": 4, "V": 2}, quantities)
        self.assertTrue(
            all(
                "사용자 요청 비중" in item["rationale"]
                for item in result["proposal"]["allocations"]
            )
        )

    def test_bucket_quantity_uses_closest_whole_share_instead_of_floor(self):
        result = {
            "proposal": {
                "allocations": [
                    {"symbol": "SPY", "target_quantity": 1, "rationale": "S&P"},
                ]
            }
        }
        snapshot = {
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"base_price": "1100000"},
                }
            ],
        }

        self.client._normalize_user_request_quantities(
            result,
            snapshot,
            {"target_buckets": [{"bucket": "s_and_p_500", "target_weight": 0.2}]},
        )

        self.assertEqual(2, result["proposal"]["allocations"][0]["target_quantity"])

    def test_normalization_adds_a_missing_requested_bucket_candidate(self):
        result = {
            "proposal": {
                "allocations": [
                    {"symbol": "SPY", "target_quantity": 1, "rationale": "S&P"},
                ]
            }
        }
        snapshot = {
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "eligible_for_proposal": True,
                    "market_data": {"base_price": "100000"},
                },
                {
                    "pdno": "BIL",
                    "prdt_name": "SPDR Bloomberg 1-3 Month T-Bill ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "eligible_for_proposal": True,
                    "market_data": {
                        "base_price": "100000",
                        "source_url": "https://example.test/bil",
                    },
                },
            ],
        }
        constraints = {
            "target_buckets": [
                {"bucket": "s_and_p_500", "target_weight": 0.3},
                {"bucket": "short_term_bond_etf", "target_weight": 0.3},
            ],
            "target_cash_weight": 0.4,
        }

        self.client._normalize_user_request_quantities(
            result,
            snapshot,
            constraints,
        )

        allocations = {
            item["symbol"]: item for item in result["proposal"]["allocations"]
        }
        self.assertEqual(3, allocations["BIL"]["target_quantity"])
        self.assertEqual(["https://example.test/bil"], allocations["BIL"]["source_urls"])

    def test_full_explicit_allocation_zeros_and_does_not_restore_other_symbols(self):
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": "SPY", "target_quantity": 1, "rationale": "S&P"},
                    {"symbol": "BIL", "target_quantity": 1, "rationale": "단기채"},
                    {"symbol": "005930", "target_quantity": 1, "rationale": "기존 보유"},
                ],
            }
        }
        snapshot = {
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"base_price": "200000"},
                },
                {
                    "pdno": "BIL",
                    "prdt_name": "SPDR Bloomberg 1-3 Month T-Bill ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"base_price": "100000"},
                },
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "1",
                    "market_data": {"price": "50000"},
                },
            ],
        }
        constraints = {
            "target_buckets": [
                {"bucket": "s_and_p_500", "target_weight": 0.5},
                {"bucket": "short_term_bond_etf", "target_weight": 0.5},
            ],
            "target_cash_weight": 0.0,
        }

        self.client._normalize_user_request_quantities(
            result,
            snapshot,
            constraints,
        )

        quantities = {
            item["symbol"]: item["target_quantity"]
            for item in result["proposal"]["allocations"]
        }
        self.assertEqual(0, quantities["005930"])

    def test_partial_allocation_preserves_an_unspecified_current_holding(self):
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": "SPY", "target_quantity": 1, "rationale": "S&P"},
                    {"symbol": "005930", "target_quantity": 0, "rationale": "기존 보유"},
                    {"symbol": "005490", "target_quantity": 3, "rationale": "미지정 신규"},
                ],
            }
        }
        snapshot = {
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"base_price": "1000000"},
                },
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "2",
                    "market_data": {"price": "250000"},
                },
                {
                    "pdno": "005490",
                    "prdt_name": "POSCO홀딩스",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "0",
                    "market_data": {"price": "300000"},
                },
            ],
        }

        self.client._normalize_user_request_quantities(
            result,
            snapshot,
            {
                "target_buckets": [
                    {"bucket": "s_and_p_500", "target_weight": 0.3},
                ],
            },
        )

        self.assertEqual(
            {"SPY": 3, "005930": 2, "005490": 0},
            {
                item["symbol"]: item["target_quantity"]
                for item in result["proposal"]["allocations"]
            },
        )

    def test_quantity_with_remainder_cash_zeros_unspecified_holding(self):
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": "AAPL", "target_quantity": 1},
                    {"symbol": "005930", "target_quantity": 1},
                ],
            }
        }
        snapshot = {
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "AAPL",
                    "prdt_name": "Apple",
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {"base_price": "500000"},
                },
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "1",
                    "market_data": {"price": "250000"},
                },
            ],
        }
        constraints = {
            "fill_remainder_with_cash": True,
            "target_quantities": [{"symbol": "AAPL", "target_quantity": 2}],
        }

        self.client._normalize_user_request_quantities(
            result,
            snapshot,
            constraints,
        )
        self.client._apply_requested_target_quantities(
            result,
            snapshot,
            constraints,
        )

        self.assertEqual(
            {"AAPL": 2, "005930": 0},
            {
                item["symbol"]: item["target_quantity"]
                for item in result["proposal"]["allocations"]
            },
        )

    def test_bucket_rounding_reduces_the_least_harmful_asset_when_total_overflows(self):
        result = {
            "proposal": {
                "allocations": [
                    {"symbol": "SPY", "target_quantity": 1, "rationale": "S&P"},
                    {"symbol": "SGOV", "target_quantity": 1, "rationale": "채권"},
                    {"symbol": "AAPL", "target_quantity": 1, "rationale": "주식"},
                    {"symbol": "MSFT", "target_quantity": 1, "rationale": "주식"},
                    {"symbol": "005930", "target_quantity": 1, "rationale": "주식"},
                ]
            }
        }
        prices = {
            "SPY": ("SPDR S&P 500 ETF", "USD", "1104000"),
            "SGOV": ("iShares 0-3 Month Treasury Bond ETF", "USD", "148000"),
            "AAPL": ("Apple", "USD", "480000"),
            "MSFT": ("Microsoft", "USD", "580000"),
            "005930": ("삼성전자", "KRW", "260000"),
        }
        snapshot = {
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": symbol,
                    "prdt_name": name,
                    "market": "KRX" if currency == "KRW" else "NASD",
                    "currency": currency,
                    "market_data": (
                        {"price": price}
                        if currency == "KRW"
                        else {"base_price": price}
                    ),
                }
                for symbol, (name, currency, price) in prices.items()
            ],
        }
        constraints = {
            "target_buckets": [
                {"bucket": "s_and_p_500", "target_weight": 0.5},
                {"bucket": "short_term_bond_etf", "target_weight": 0.3},
                {"bucket": "individual_stocks", "target_weight": 0.2},
            ]
        }

        self.client._normalize_user_request_quantities(result, snapshot, constraints)

        quantities = {
            item["symbol"]: item["target_quantity"]
            for item in result["proposal"]["allocations"]
        }
        invested = sum(
            quantities[symbol] * int(price)
            for symbol, (_name, _currency, price) in prices.items()
        )
        self.assertLessEqual(invested, 10000000)
        self.assertLessEqual(abs(quantities["SPY"] * 1104000 / 10000000 - 0.5), 0.1104)
        self.assertLessEqual(abs(quantities["SGOV"] * 148000 / 10000000 - 0.3), 0.0222)

    def test_cash_target_prefers_the_closest_valid_invested_quantity(self):
        allocations = [
            {"symbol": "SPY", "target_quantity": 3},
            {"symbol": "BIL", "target_quantity": 19},
        ]
        positions = {
            "SPY": {
                "pdno": "SPY",
                "prdt_name": "SPDR S&P 500 ETF",
                "currency": "USD",
                "market_data": {"base_price": "1090"},
            },
            "BIL": {
                "pdno": "BIL",
                "prdt_name": "SPDR Bloomberg 1-3 Month T-Bill ETF",
                "currency": "USD",
                "market_data": {"base_price": "135"},
            },
        }
        target_sets = [
            (
                {"bucket": "s_and_p_500", "target_weight": 0.35},
                lambda symbol, position: (
                    self.client._allocation_bucket(symbol, position)
                    == "s_and_p_500"
                ),
            ),
            (
                {"bucket": "short_term_bond_etf", "target_weight": 0.25},
                lambda symbol, position: (
                    self.client._allocation_bucket(symbol, position)
                    == "short_term_bond_etf"
                ),
            ),
        ]

        self.client._reduce_target_overflow(
            allocations,
            positions,
            10000,
            0.6,
            target_sets,
            allow_nearest_overflow=True,
            restrict_additions_to_targets=True,
        )

        self.assertEqual(20, allocations[1]["target_quantity"])

    def test_global_cash_adjustment_does_not_worsen_named_targets(self):
        result = {
            "proposal": {
                "allocations": [
                    {"symbol": "005380", "target_quantity": 1, "rationale": "현대차"},
                    {"symbol": "005930", "target_quantity": 1, "rationale": "삼성전자"},
                    {"symbol": "035420", "target_quantity": 1, "rationale": "NAVER"},
                ]
            }
        }
        snapshot = {
            "total_evaluation_amount": "9975000",
            "positions": [
                {
                    "pdno": symbol,
                    "prdt_name": name,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": price},
                }
                for symbol, name, price in (
                    ("005380", "현대차", "418000"),
                    ("005930", "삼성전자", "260500"),
                    ("035420", "NAVER", "196900"),
                )
            ],
        }
        constraints = {
            "target_symbols": [
                {"symbol": "005380", "target_weight": 0.1},
                {"symbol": "005930", "target_weight": 0.1},
                {"symbol": "035420", "target_weight": 0.1},
            ],
            "target_cash_weight": 0.7,
        }

        self.client._normalize_user_request_quantities(result, snapshot, constraints)

        self.assertEqual(
            {"005380": 2, "005930": 4, "035420": 5},
            {
                item["symbol"]: item["target_quantity"]
                for item in result["proposal"]["allocations"]
            },
        )

    def test_named_targets_take_priority_over_unreachable_exact_cash(self):
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": "SPY", "target_quantity": 1, "rationale": "SPY"},
                    {"symbol": "005930", "target_quantity": 1, "rationale": "삼성전자"},
                ],
            }
        }
        snapshot = {
            "total_evaluation_amount": "9975000",
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"base_price": "1104354"},
                },
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "260500"},
                },
            ],
        }
        constraints = {
            "target_symbols": [
                {"symbol": "SPY", "target_weight": 0.2},
                {"symbol": "005930", "target_weight": 0.2},
            ],
            "target_cash_weight": 0.6,
        }

        self.client._normalize_user_request_quantities(result, snapshot, constraints)
        self.client._validate_user_request_constraints(
            result["proposal"],
            snapshot,
            constraints,
        )

        self.assertEqual(
            {"SPY": 2, "005930": 8},
            {
                item["symbol"]: item["target_quantity"]
                for item in result["proposal"]["allocations"]
            },
        )

    def test_bucket_validation_rejects_a_non_closest_whole_share_result(self):
        proposal = {
            "status": "proposed",
            "allocations": [{"symbol": "SPY", "target_quantity": 1}],
        }
        snapshot = {
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"base_price": "1100000"},
                }
            ],
        }

        with self.assertRaisesRegex(OllamaApiError, "현금 목표 비중"):
            self.client._validate_user_request_constraints(
                proposal,
                snapshot,
                {
                    "target_buckets": [{"bucket": "s_and_p_500", "target_weight": 0.2}],
                    "target_cash_weight": 0.8,
                },
            )

    def test_cash_target_accepts_a_locally_closest_whole_share_result(self):
        allocations = [
            {"symbol": "SPY", "target_quantity": 1},
            {"symbol": "QQQ", "target_quantity": 1},
            {"symbol": "SGOV", "target_quantity": 1},
        ]

        self.assertTrue(
            self.client._cash_target_is_locally_closest(
                allocations,
                {"SPY": 0.22, "QQQ": 0.20, "SGOV": 0.20},
                {"SPY": 0.22, "QQQ": 0.20, "SGOV": 0.20},
                {
                    "SPY": "s_and_p_500",
                    "QQQ": "other_etf",
                    "SGOV": "short_term_bond_etf",
                },
                0.40,
                None,
            )
        )

    def test_bil_is_classified_as_short_term_bond_etf(self):
        self.assertEqual(
            "short_term_bond_etf",
            self.client._allocation_bucket(
                "BIL",
                {"prdt_name": "SPDR Bloomberg 1-3 Month T-Bill ETF"},
            ),
        )

    def test_cash_target_rejects_when_one_share_move_is_closer(self):
        allocations = [{"symbol": "SPY", "target_quantity": 1}]

        self.assertFalse(
            self.client._cash_target_is_locally_closest(
                allocations,
                {"SPY": 0.11},
                {"SPY": 0.11},
                {"SPY": "s_and_p_500"},
                0.80,
                None,
            )
        )

    def test_cash_target_does_not_restore_an_unspecified_holding(self):
        allocations = [
            {"symbol": "SPY", "target_quantity": 4},
            {"symbol": "BIL", "target_quantity": 38},
            {"symbol": "005930", "target_quantity": 0},
        ]
        constraints = {
            "target_buckets": [
                {"bucket": "s_and_p_500", "target_weight": 0.5},
                {"bucket": "short_term_bond_etf", "target_weight": 0.5},
            ],
            "target_cash_weight": 0.0,
        }

        self.assertTrue(
            self.client._cash_target_is_locally_closest(
                allocations,
                {"SPY": 0.4359, "BIL": 0.5133, "005930": 0.0},
                {"SPY": 0.1090, "BIL": 0.0135, "005930": 0.0501},
                {
                    "SPY": "s_and_p_500",
                    "BIL": "short_term_bond_etf",
                    "005930": "individual_stocks",
                },
                0.0,
                None,
                constraints,
                {
                    "SPY": {"market": "AMEX"},
                    "BIL": {"market": "AMEX"},
                    "005930": {"market": "KRX"},
                },
            )
        )

    def test_required_plan_schema_disallows_hold_and_empty_allocations(self):
        source_url = "https://apiportal.koreainvestment.com/"
        result = {
            "decision": "review",
            "summary": "기본 설정으로 구성했습니다.",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "SPY",
                        "market": "AMEX",
                        "currency": "USD",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "KIS 시세",
                        "source_urls": [source_url],
                    }
                ],
            },
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"source_url": source_url},
                }
            ]
        }

        self.client.analyze_snapshot(snapshot, proposal_required=True)

        payload = self.client._request_json.call_args.args[0]
        schema = payload["format"]
        self.assertEqual(["review"], schema["properties"]["decision"]["enum"])
        proposal_schema = schema["properties"]["proposal"]["properties"]
        self.assertEqual(["proposed"], proposal_schema["status"]["enum"])
        self.assertEqual(1, proposal_schema["allocations"]["minItems"])
        analysis_input = json.loads(payload["messages"][1]["content"])
        self.assertTrue(analysis_input["proposal_required"])
        self.assertIn("스스로 구성", analysis_input["planning_goal"])
        self.assertEqual("default", analysis_input["request_mode"])
        self.assertIn("사용자 추가 요청 없음", analysis_input["user_request"])
        self.assertIn("JSON object only", analysis_input["output_contract"]["response_type"])
        self.assertEqual(
            [
                "decision",
                "summary",
                "confidence",
                "observations",
                "risks",
                "data_gaps",
                "proposal",
            ],
            analysis_input["output_contract"]["required_top_level_keys"],
        )
        self.assertIn("Markdown 코드 블록", payload["messages"][0]["content"])

    def test_default_plan_does_not_inject_hidden_holding_minimums(self):
        source_url = "https://apiportal.koreainvestment.com/"
        result = {
            "decision": "review",
            "summary": "신규 ETF만 편입합니다.",
            "confidence": 0.7,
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
                        "rationale": "기존 보유 유지",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "SPY",
                        "market": "AMEX",
                        "currency": "USD",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "분산 투자",
                        "source_urls": [source_url],
                    }
                ],
            },
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "total_evaluation_amount": "1000000",
            "cash_evaluation_amount": "900000",
            "positions": [
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "hldg_qty": "1",
                    "evlu_amt": "100000",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"source_url": source_url},
                },
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"source_url": source_url},
                },
            ],
        }

        self.client.analyze_snapshot(
            snapshot,
            risk_constraints={"max_position_weight": 0.2},
            proposal_required=True,
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        self.assertEqual({}, analysis_input["user_request_constraints"])
        self.assertNotIn("minimum_holding_weights", analysis_input)
        self.assertNotIn("minimum_holding_weights", payload["messages"][0]["content"])

    def test_default_plan_preserves_ai_target_quantities(self):
        source_url = "https://apiportal.koreainvestment.com/"
        result = {
            "decision": "review",
            "summary": "기본 분산 계획",
            "confidence": 0.7,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "SPY",
                        "market": "AMEX",
                        "currency": "USD",
                        "target_quantity": 4,
                        "max_price_deviation_rate": 0.04,
                        "rationale": "분산 투자",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "AAPL",
                        "market": "NASD",
                        "currency": "USD",
                        "target_quantity": 3,
                        "max_price_deviation_rate": 0.08,
                        "rationale": "개별주 투자",
                        "source_urls": [source_url],
                    },
                ],
            },
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "positions": [
                {
                    "pdno": symbol,
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": market,
                    "currency": "USD",
                    "market_data": {"source_url": source_url},
                }
                for symbol, market in (("SPY", "AMEX"), ("AAPL", "NASD"))
            ]
        }

        analysis = self.client.analyze_snapshot(
            snapshot,
            risk_constraints={"min_cash_weight": 0.15},
            proposal_required=True,
        )

        proposal = analysis["result"]["proposal"]
        self.assertEqual(
            [4, 3],
            [item["target_quantity"] for item in proposal["allocations"]],
        )
        self.assertEqual(
            [0.04, 0.08],
            [item["max_price_deviation_rate"] for item in proposal["allocations"]],
        )
        instructions = self.client._request_json.call_args.args[0]["messages"][0][
            "content"
        ]
        self.assertIn("final whole-share target_quantity", instructions)

    def test_schema_uses_quantities_without_ai_cash_or_target_weights(self):
        proposal = ANALYSIS_SCHEMA["properties"]["proposal"]
        allocation = proposal["properties"]["allocations"]["items"]

        self.assertNotIn("cash_weight", proposal["properties"])
        self.assertNotIn("target_weight", allocation["properties"])
        self.assertIn("target_quantity", allocation["required"])
        self.assertIn("max_price_deviation_rate", allocation["required"])

    def test_fractional_target_quantity_is_rejected(self):
        source_url = "https://apiportal.koreainvestment.com/"
        result = {
            "decision": "review",
            "summary": "사용자 요청 계획",
            "confidence": 0.7,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "SPY",
                        "market": "AMEX",
                        "currency": "USD",
                        "target_quantity": 1.5,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "사용자 요청",
                        "source_urls": [source_url],
                    }
                ],
            },
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "positions": [
                {
                    "pdno": "SPY",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"source_url": source_url},
                }
            ]
        }

        with self.assertRaisesRegex(OllamaApiError, "목표 수량"):
            self.client.analyze_snapshot(
                snapshot,
                user_request="SPY 중심으로 구성",
                proposal_required=True,
            )

    def test_held_symbol_must_have_an_explicit_target_quantity(self):
        proposal = {
            "status": "proposed",
            "allocations": [{
                "symbol": "AAPL",
                "market": "NASD",
                "currency": "USD",
                "target_quantity": 1,
                "max_price_deviation_rate": 0.05,
                "rationale": "신규 편입",
                "source_urls": [],
            }],
        }
        snapshot = {
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "1",
                    "market": "KRX",
                    "currency": "KRW",
                },
                {
                    "pdno": "AAPL",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "NASD",
                    "currency": "USD",
                },
            ]
        }

        with self.assertRaisesRegex(OllamaApiError, "005930"):
            self.client._validate_proposal(
                proposal,
                snapshot,
                None,
                require_source_attribution=False,
            )

    def test_price_deviation_rate_outside_range_is_rejected(self):
        proposal = {
            "status": "proposed",
            "allocations": [{
                "symbol": "AAPL",
                "market": "NASD",
                "currency": "USD",
                "target_quantity": 1,
                "max_price_deviation_rate": 1.1,
                "rationale": "신규 편입",
                "source_urls": [],
            }],
        }
        snapshot = {
            "positions": [{
                "pdno": "AAPL",
                "hldg_qty": "0",
                "eligible_for_proposal": True,
                "market": "NASD",
                "currency": "USD",
            }]
        }

        with self.assertRaisesRegex(OllamaApiError, "허용 가격 변동률"):
            self.client._validate_proposal(
                proposal,
                snapshot,
                None,
                require_source_attribution=False,
            )

    def test_user_request_bucket_weights_are_normalized(self):
        source_url = "https://apiportal.koreainvestment.com/"
        request = (
            "s&p 500 50퍼센트, 단기채 etf 20퍼센트, 적당한 개별주 30퍼센트로 구성하고, "
            "현재 가지고있는 종목은 개별에 포함, 개별주 30퍼센트 중 각 개별주 는 최대 비중을 10퍼센트로"
        )
        result = {
            "decision": "review",
            "summary": "요청 비중을 구성했습니다.",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "SPY",
                        "market": "AMEX",
                        "currency": "USD",
                        "target_quantity": 3,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "S&P 500",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "SGOV",
                        "market": "AMEX",
                        "currency": "USD",
                        "target_quantity": 2,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "단기채",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "005930",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "보유 개별주",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "AAPL",
                        "market": "NASD",
                        "currency": "USD",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "개별주",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "MSFT",
                        "market": "NASD",
                        "currency": "USD",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "개별주",
                        "source_urls": [source_url],
                    },
                ],
            },
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = self._portfolio_request_snapshot(source_url)

        analysis = self.client.analyze_snapshot(
            snapshot,
            user_request=request,
            proposal_required=True,
        )

        quantities = {
            item["symbol"]: item["target_quantity"]
            for item in analysis["result"]["proposal"]["allocations"]
        }
        self.assertEqual(
            {"SPY": 5, "SGOV": 2, "005930": 1, "AAPL": 1, "MSFT": 1},
            quantities,
        )

    def test_user_request_individual_stock_cap_is_validated(self):
        source_url = "https://apiportal.koreainvestment.com/"
        request = (
            "s&p 500 50퍼센트, 단기채 etf 20퍼센트, 적당한 개별주 30퍼센트로 구성하고, "
            "현재 가지고있는 종목은 개별에 포함, 개별주 30퍼센트 중 각 개별주 는 최대 비중을 10퍼센트로"
        )
        result = {
            "decision": "review",
            "summary": "요청 비중을 구성했습니다.",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "SPY",
                        "market": "AMEX",
                        "currency": "USD",
                        "target_quantity": 5,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "S&P 500",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "SGOV",
                        "market": "AMEX",
                        "currency": "USD",
                        "target_quantity": 2,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "단기채",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "005930",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 2,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "보유 개별주",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "AAPL",
                        "market": "NASD",
                        "currency": "USD",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "개별주",
                        "source_urls": [source_url],
                    },
                ],
            },
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = self._portfolio_request_snapshot(source_url)

        with self.assertRaisesRegex(
            OllamaApiError,
            "(?:개별주 (?:목표 비중|종목 수)|선택한 개별주)",
        ):
            self.client.analyze_snapshot(
                snapshot,
                user_request=request,
                proposal_required=True,
            )

    def test_risk_feedback_is_sent_for_revised_proposal(self):
        result = {
            "decision": "hold",
            "summary": "한도에 맞게 수정했습니다.",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        feedback = [
            {
                "code": "max_position_weight",
                "message": "AAPL 목표 비중 40%가 한도를 초과합니다.",
            }
        ]

        self.client.analyze_snapshot(
            {"positions": []},
            None,
            {"max_position_weight": 0.1},
            feedback,
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        self.assertEqual(feedback, analysis_input["risk_feedback"])
        self.assertIn("같은 위반을 반복하지 말고", payload["messages"][0]["content"])

    @staticmethod
    def _portfolio_request_snapshot(source_url):
        return {
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {
                        "source_url": source_url,
                        "price": "100",
                        "base_price": "100000",
                    },
                },
                {
                    "pdno": "SGOV",
                    "prdt_name": "iShares 0-3 Month Treasury Bond ETF",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {
                        "source_url": source_url,
                        "price": "100",
                        "base_price": "100000",
                    },
                },
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "hldg_qty": "1",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {
                        "source_url": source_url,
                        "price": "100000",
                    },
                },
                {
                    "pdno": "AAPL",
                    "prdt_name": "Apple",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {
                        "source_url": source_url,
                        "price": "100",
                        "base_price": "100000",
                    },
                },
                {
                    "pdno": "MSFT",
                    "prdt_name": "Microsoft",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {
                        "source_url": source_url,
                        "price": "100",
                        "base_price": "100000",
                    },
                },
            ]
        }

    def test_missing_output_text_is_rejected(self):
        with self.assertRaisesRegex(OllamaApiError, "분석 텍스트"):
            self.client._extract_output_text({"message": {"content": ""}})

    def test_invalid_confidence_is_rejected(self):
        result = {
            "decision": "hold",
            "summary": "요약",
            "confidence": 1.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )

        with self.assertRaisesRegex(OllamaApiError, "confidence"):
            self.client.analyze_snapshot({"id": 1, "positions": []})

    def test_malformed_observation_is_rejected(self):
        result = {
            "decision": "review",
            "summary": "요약",
            "confidence": 0.5,
            "observations": [{"title": "제목"}],
            "risks": [],
            "data_gaps": [],
            "proposal": self.empty_proposal(),
        }

        with self.assertRaisesRegex(OllamaApiError, "observations"):
            self.client._validate_analysis_result(result)

    def test_removes_ai_claim_that_risk_constraints_are_violated(self):
        result = {
            "decision": "review",
            "summary": (
                "삼성전자가 전체 자산의 100%이며 리스크 제약 조건에 위배됩니다. "
                "가격 변동 위험을 검토했습니다."
            ),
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
                        "target_quantity": 0,
                        "max_price_deviation_rate": 0.1,
                        "rationale": "집중도를 낮추기 위해 전량 매도합니다.",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    }
                ],
            },
        }
        snapshot = {
            "total_evaluation_amount": "9958960",
            "cash_evaluation_amount": "9714960",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "1",
                    "evlu_amt": "244000",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {
                        "source_url": "https://apiportal.koreainvestment.com/",
                        "price": "244000",
                    },
                }
            ],
        }

        self.client._validate_analysis_result(result, snapshot)

        self.assertEqual("가격 변동 위험을 검토했습니다.", result["summary"])
        self.assertEqual(
            1,
            result["proposal"]["allocations"][0]["target_quantity"],
        )
        self.assertIn(
            "현재 보유 수량을 유지",
            result["proposal"]["allocations"][0]["rationale"],
        )

    def test_removes_investment_restriction_claim_and_prevents_forced_sale(self):
        result = {
            "decision": "review",
            "summary": "시장 참여 제한 및 리스크 관리 기준에 따라 투자가 제한됩니다.",
            "confidence": 0.7,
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
                        "target_quantity": 0,
                        "max_price_deviation_rate": 0.0,
                        "rationale": "투자 제한 조건에 따라 투자 기회가 제한됩니다.",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    }
                ],
            },
        }
        snapshot = {
            "total_evaluation_amount": "9973960",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "1",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {
                        "price": "259000",
                        "source_url": "https://apiportal.koreainvestment.com/",
                    },
                }
            ],
        }

        self.client._validate_analysis_result(result, snapshot)

        self.assertNotIn("투자 제한", result["summary"])
        self.assertEqual(
            1,
            result["proposal"]["allocations"][0]["target_quantity"],
        )
        self.assertIn(
            "현재 보유 수량을 유지",
            result["proposal"]["allocations"][0]["rationale"],
        )

    def test_policy_claim_removal_does_not_override_an_only_request(self):
        result = {
            "decision": "review",
            "summary": "리스크 제약 조건을 준수하도록 포트폴리오를 조정했습니다.",
            "confidence": 0.7,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "SPY",
                        "market": "AMEX",
                        "currency": "USD",
                        "target_quantity": 2,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "사용자가 지정한 수량입니다.",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    },
                    {
                        "symbol": "005930",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 0,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "리스크 한도를 반영해 매도합니다.",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    },
                ],
            },
        }
        snapshot = {
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "hldg_qty": "0",
                    "market": "AMEX",
                    "currency": "USD",
                    "eligible_for_proposal": True,
                    "market_data": {
                        "base_price": "700000",
                        "source_url": "https://apiportal.koreainvestment.com/",
                    },
                },
                {
                    "pdno": "005930",
                    "hldg_qty": "1",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {
                        "price": "250000",
                        "source_url": "https://apiportal.koreainvestment.com/",
                    },
                },
            ],
        }

        self.client._validate_analysis_result(
            result,
            snapshot,
            user_request_constraints={
                "only_requested_positions": True,
                "target_quantities": [
                    {"symbol": "SPY", "target_quantity": 2},
                ],
            },
        )

        self.assertEqual(
            {"SPY": 2, "005930": 0},
            {
                item["symbol"]: item["target_quantity"]
                for item in result["proposal"]["allocations"]
            },
        )

    def test_only_request_rejects_an_unspecified_positive_position(self):
        proposal = {
            "status": "proposed",
            "allocations": [
                {"symbol": "SPY", "target_quantity": 2},
                {"symbol": "005930", "target_quantity": 1},
            ],
        }
        snapshot = {
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"base_price": "700000"},
                },
                {
                    "pdno": "005930",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "250000"},
                },
            ],
        }

        with self.assertRaisesRegex(
            OllamaApiError,
            "'만 보유' 요청에 포함되지 않은 종목",
        ):
            self.client._validate_user_request_constraints(
                proposal,
                snapshot,
                {
                    "only_requested_positions": True,
                    "target_quantities": [
                        {"symbol": "SPY", "target_quantity": 2},
                    ],
                },
            )

    def test_required_proposal_rejects_no_change_after_policy_claim_removal(self):
        result = {
            "decision": "review",
            "summary": "투자 제한 조건에 따라 투자가 제한됩니다.",
            "confidence": 0.7,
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
                        "target_quantity": 0,
                        "max_price_deviation_rate": 0.0,
                        "rationale": "시장 참여 제한으로 전량 매도합니다.",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    }
                ],
            },
        }
        snapshot = {
            "total_evaluation_amount": "9973960",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "1",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {
                        "price": "259000",
                        "source_url": "https://apiportal.koreainvestment.com/",
                    },
                }
            ],
        }

        with self.assertRaisesRegex(OllamaApiError, "현재 보유 수량과 모두 같습니다"):
            self.client._validate_analysis_result(
                result,
                snapshot,
                proposal_required=True,
            )

    def test_validates_proposal_against_snapshot_and_sources(self):
        result = {
            "decision": "review",
            "summary": "비중 검토",
            "confidence": 0.7,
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
                        "rationale": "공시 근거",
                        "source_urls": ["https://example.com/filing"],
                    }
                ],
            },
        }

        self.client._validate_analysis_result(
            result,
            {
                "positions": [
                    {
                        "pdno": "005930",
                        "hldg_qty": "1",
                        "market": "KRX",
                        "currency": "KRW",
                    }
                ]
            },
            {"items": [{"source": {"url": "https://example.com/filing"}}]},
        )

    def test_source_attribution_policy_can_be_disabled(self):
        result = {
            "decision": "review",
            "summary": "출처 없이 비중만 검토합니다.",
            "confidence": 0.5,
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
                        "rationale": "사용자 정책에 따른 비중",
                        "source_urls": [],
                    }
                ],
            },
        }

        self.client._validate_analysis_result(
            result,
            {
                "positions": [
                    {
                        "pdno": "005930",
                        "hldg_qty": "1",
                        "market": "KRX",
                        "currency": "KRW",
                    }
                ]
            },
            require_source_attribution=False,
        )

    def test_rejects_proposal_for_unknown_symbol(self):
        result = {
            "decision": "review",
            "summary": "비중 검토",
            "confidence": 0.7,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "UNKNOWN",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "근거",
                        "source_urls": ["https://example.com/source"],
                    }
                ],
            },
        }

        with self.assertRaisesRegex(OllamaApiError, "투자 후보"):
            self.client._validate_analysis_result(
                result,
                {
                    "positions": [
                        {
                            "pdno": "005930",
                            "hldg_qty": "1",
                            "market": "KRX",
                            "currency": "KRW",
                        }
                    ]
                },
                {"items": [{"source": {"url": "https://example.com/source"}}]},
            )

    def test_allows_configured_zero_quantity_candidate(self):
        result = {
            "decision": "review",
            "summary": "신규 후보 검토",
            "confidence": 0.7,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "AAPL",
                        "market": "NASD",
                        "currency": "USD",
                        "target_quantity": 0,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "공시 근거",
                        "source_urls": ["https://example.com/filing"],
                    }
                ],
            },
        }

        self.client._validate_analysis_result(
            result,
            {
                "positions": [
                    {
                        "pdno": "AAPL",
                        "hldg_qty": "0",
                        "market": "NASD",
                        "currency": "USD",
                        "eligible_for_proposal": True,
                    }
                ]
            },
            {"items": [{"source": {"url": "https://example.com/filing"}}]},
        )

    def test_allows_kis_quote_source_without_news_or_filing(self):
        result = {
            "decision": "review",
            "summary": "기본 시세 기준 검토",
            "confidence": 0.7,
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
                        "rationale": "KIS 시세 확인",
                        "source_urls": ["https://apiportal.koreainvestment.com/"],
                    }
                ],
            },
        }

        self.client._validate_analysis_result(
            result,
            {
                "positions": [
                    {
                        "pdno": "005930",
                        "hldg_qty": "0",
                        "market": "KRX",
                        "currency": "KRW",
                        "eligible_for_proposal": True,
                        "market_data": {
                            "source_url": "https://apiportal.koreainvestment.com/"
                        },
                    }
                ]
            },
            None,
        )


if __name__ == "__main__":
    unittest.main()
