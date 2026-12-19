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
from make_me_rich.risk import project_account_after_plan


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
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "600"},
                },
                {
                    "pdno": "AAPL",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {
                        "quote_status": "deferred_until_selected",
                    },
                },
                {
                    "pdno": "SGOV",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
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
                    "market": "KRX",
                    "currency": "KRW",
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

    def test_a_percentage_belongs_to_the_asset_class_nearest_before_it(self):
        """The share was read as the first percentage within 80 characters of
        the keyword, whatever stood in between - so a request to drop an asset
        class was read as a request to hold it, and the app then enforced both
        halves and refused every plan that did not."""
        for request, expected in (
            ("단기채는 빼고 개별주 30%로 해줘", {"individual_stocks": 0.3}),
            ("단기채 ETF는 팔고 S&P500 50%로", {"s_and_p_500": 0.5}),
            ("개별주 대신 단기채로 30% 채워줘", {"short_term_bond_etf": 0.3}),
        ):
            with self.subTest(request=request):
                constraints = self.client._parse_user_request_constraints(request)

                self.assertEqual(
                    expected,
                    {
                        item["bucket"]: item["target_weight"]
                        for item in constraints.get("target_buckets") or []
                    },
                )

    def test_two_asset_classes_in_one_request_each_keep_their_own_share(self):
        for request in ("개별주 30%, 단기채 20%로 나눠줘", "단기채 20%, 개별주 30%"):
            with self.subTest(request=request):
                constraints = self.client._parse_user_request_constraints(request)

                self.assertEqual(
                    {"individual_stocks": 0.3, "short_term_bond_etf": 0.2},
                    {
                        item["bucket"]: item["target_weight"]
                        for item in constraints["target_buckets"]
                    },
                )

    def test_the_retry_hint_names_the_share_that_would_close_the_gap(self):
        """The hint listed only symbols the plan had not picked, and a
        satisfied asset class was dropped whole. But a satisfied class still
        has tolerance, and across the rejections measured this way the single
        share that closed the cash gap was almost always one more of a fund
        already in the plan - so the model was told to add symbols while the
        fix sat in the ones it had."""
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "5000000",
            "positions": [
                {"pdno": "360750", "prdt_name": "TIGER 미국S&P500",
                 "market": "KRX", "currency": "KRW", "hldg_qty": "0",
                 "eligible_for_proposal": True,
                 "market_data": {"price": "26360"}},
                {"pdno": "005930", "prdt_name": "삼성전자", "market": "KRX",
                 "currency": "KRW", "hldg_qty": "0",
                 "eligible_for_proposal": True,
                 "market_data": {"price": "265000"}},
            ],
        }

        hint = OllamaClient._cash_correction_hint(
            snapshot,
            True,
            {"360750"},
            None,
            {"s_and_p_500"},
            {"360750"},
        )

        self.assertIn("360750", hint)
        self.assertIn("005930", hint)

    def test_room_to_grow_asks_the_question_the_validator_asks(self):
        """Offering a share the validator would then refuse is the same dead
        end as offering none: the hint has to use the validator's own test."""
        positions = {
            "360750": {"pdno": "360750", "prdt_name": "TIGER 미국S&P500",
                       "market": "KRX", "eligible_for_proposal": True},
            "153130": {"pdno": "153130", "prdt_name": "KODEX 단기채권",
                       "market": "KRX", "eligible_for_proposal": True},
        }
        buckets = {"360750": "s_and_p_500", "153130": "short_term_bond_etf"}
        one_share = {"360750": 0.02, "153130": 0.02}
        # 360750 is pinned to an exact weight the next share would overshoot;
        # 153130 is under no target of its own.
        weights = {"360750": 0.10, "153130": 0.05}
        constraints = {"target_symbols": [
            {"symbol": "360750", "target_weight": 0.10},
        ]}

        room = OllamaClient._symbols_with_room_to_grow(
            weights, one_share, buckets, positions, constraints
        )

        self.assertIn("153130", room)
        self.assertNotIn("360750", room)

    def test_a_symbol_that_cannot_take_another_share_is_not_offered(self):
        """The plan that has to get wider is the case the exclusion was for:
        a fund already at its cap cannot absorb more, and naming it sent the
        model back with the same plan."""
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "5000000",
            "positions": [
                {"pdno": "360750", "prdt_name": "TIGER 미국S&P500",
                 "market": "KRX", "currency": "KRW", "hldg_qty": "0",
                 "eligible_for_proposal": True,
                 "market_data": {"price": "26360"}},
                {"pdno": "005930", "prdt_name": "삼성전자", "market": "KRX",
                 "currency": "KRW", "hldg_qty": "0",
                 "eligible_for_proposal": True,
                 "market_data": {"price": "265000"}},
            ],
        }

        hint = OllamaClient._cash_correction_hint(
            snapshot, True, {"360750"}, None, set(), set()
        )

        self.assertNotIn("360750", hint)
        self.assertIn("005930", hint)

    def test_a_shortfall_hint_does_not_blame_a_limit_it_cannot_see(self):
        """This text goes back to the model verbatim as retry feedback. It used
        to name the per-symbol cap as the cause whenever candidates were left,
        including runs with no cap set at all, where the model had simply not
        picked the fund - so the feedback pointed at something the model could
        not act on, and the retries ran out."""
        positions = {
            "360750": {
                "pdno": "360750",
                "prdt_name": "TIGER 미국S&P500",
                "market": "KRX",
                "eligible_for_proposal": True,
                "hldg_qty": "0",
            },
            "005930": {
                "pdno": "005930",
                "prdt_name": "삼성전자",
                "market": "KRX",
                "eligible_for_proposal": True,
                "hldg_qty": "0",
            },
            "000660": {
                "pdno": "000660",
                "prdt_name": "SK하이닉스",
                "market": "KRX",
                "eligible_for_proposal": True,
                "hldg_qty": "0",
            },
        }
        allocations = [{"symbol": "005930", "target_quantity": 3}]

        hint = OllamaClient._bucket_capacity_hint(
            "s_and_p_500", 0.2, 0.0, allocations, positions
        )

        self.assertIn("360750", hint)
        self.assertNotIn("종목당 비중 한도", hint)
        # A company is not an S&P 500 candidate, so it must not be offered -
        # not even one the proposal has not picked yet.
        self.assertNotIn("000660", hint)

    def test_a_shortfall_with_nothing_left_says_so_instead(self):
        positions = {
            "360750": {
                "pdno": "360750",
                "prdt_name": "TIGER 미국S&P500",
                "market": "KRX",
                "eligible_for_proposal": True,
                "hldg_qty": "0",
            }
        }
        allocations = [{"symbol": "360750", "target_quantity": 1}]

        hint = OllamaClient._bucket_capacity_hint(
            "s_and_p_500", 0.2, 0.01, allocations, positions
        )

        self.assertIn("이미 모두 선택했습니다", hint)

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
                    "market": "KRX",
                    "currency": "KRW",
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
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": price},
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
                    "country": "KR",
                    "one_share_weight": 0.005,
                    "maximum_weight": 0.05,
                },
                {
                    "symbol": "AAPL",
                    "country": "KR",
                    "one_share_weight": 0.04,
                    "maximum_weight": 0.04,
                },
                {
                    "symbol": "MSFT",
                    "country": "KR",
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
                        "035420",
                        "NAVER",
                        "0",
                        "KRX",
                        "KRW",
                        {"price": "480000"},
                    ),
                    (
                        "005380",
                        "현대차",
                        "0",
                        "KRX",
                        "KRW",
                        {"price": "580000"},
                    ),
                )
            ],
        }

        self.client.analyze_snapshot(
            snapshot,
            user_request="NAVER 20%, 현금 80%로 구성",
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        columns = analysis_input["account_snapshot"]["position_columns"]
        rows = analysis_input["account_snapshot"]["position_rows"]
        self.assertEqual(
            {"005930", "035420"},
            {row[columns.index("symbol")] for row in rows},
        )
        symbol_schema = payload["format"]["properties"]["proposal"]["properties"][
            "allocations"
        ]["items"]["properties"]["symbol"]
        self.assertEqual(["005930", "035420"], symbol_schema["enum"])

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
                        "market": "KRX",
                        "currency": "KRW",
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
        self.assertEqual("KRX", row[columns.index("market")])
        self.assertEqual("KRW", row[columns.index("currency")])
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
                        "symbol": "360750",
                        "market": "KRX",
                        "currency": "KRW",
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
                    "pdno": "360750",
                    "prdt_name": "TIGER 미국S&P500",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {
                        "price": "487963.32",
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
        self.assertEqual(10, allocations["360750"]["target_quantity"])
        total_cost = 259000 * 19 + 487963.32 * 10
        self.assertLessEqual(total_cost, 9973960)
        self.assertIn("애플리케이션이", allocations["005930"]["rationale"])
        self.assertIn("애플리케이션이", allocations["360750"]["rationale"])

    def _adjust(self, quantities, constraints, price="100000", total="1000000"):
        """Run the real quantity normalizer and return each symbol's rationale."""
        result = {
            "proposal": {
                "allocations": [
                    {"symbol": symbol, "target_quantity": quantity, "rationale": ""}
                    for symbol, quantity in quantities.items()
                ]
            }
        }
        snapshot = {
            "total_evaluation_amount": total,
            "positions": [
                {
                    "pdno": symbol,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": price},
                }
                for symbol in quantities
            ],
        }
        released = {
            "max_position_weight": 1.0,
            "max_country_weight": 1.0,
            "max_currency_weight": 1.0,
            "min_cash_weight": 0.0,
        }
        self.client._normalize_proposal_quantities(
            result, snapshot, {**released, **constraints}
        )
        return {
            item["symbol"]: (item["target_quantity"], item["rationale"])
            for item in result["proposal"]["allocations"]
        }

    def test_a_proposal_the_account_can_afford_is_left_alone(self):
        # Every limit released, target cost 40% of the account: nothing should
        # touch these quantities, and no explanation should be invented.
        adjusted = self._adjust({"AAA": 2, "BBB": 2}, {})

        self.assertEqual((2, ""), adjusted["AAA"])
        self.assertEqual((2, ""), adjusted["BBB"])

    def test_an_unaffordable_proposal_blames_the_account_not_a_risk_limit(self):
        # With every limit at 1.0 there is no risk cap in play; the only thing
        # standing in the way is that the plan costs more than the account holds.
        adjusted = self._adjust({"AAA": 8, "BBB": 8}, {})

        quantity, rationale = adjusted["AAA"]
        self.assertEqual(5, quantity)
        self.assertIn("계좌 총자산", rationale)
        self.assertNotIn("리스크 한도", rationale)

    def test_a_position_limit_is_named_when_it_is_the_one_that_binds(self):
        adjusted = self._adjust({"AAA": 8}, {"max_position_weight": 0.3})

        quantity, rationale = adjusted["AAA"]
        self.assertEqual(3, quantity)
        self.assertIn("종목 비중 한도", rationale)

    def test_a_cash_floor_is_named_rather_than_called_total_assets(self):
        adjusted = self._adjust({"AAA": 8, "BBB": 8}, {"min_cash_weight": 0.5})

        quantity, rationale = adjusted["AAA"]
        self.assertEqual(2, quantity)
        self.assertIn("현금 하한", rationale)

    def _normalize_with_unpriced(self, quantities, held, status="unavailable"):
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": symbol, "target_quantity": quantity, "rationale": ""}
                    for symbol, quantity in quantities.items()
                ],
            }
        }
        snapshot = {
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "PRICED",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "0",
                    "market_data": {"price": "100000"},
                },
                {
                    # An overseas row is valued from base_price; without it the
                    # application has no way to size or budget the symbol.
                    # "unavailable" means the quote was tried and failed, which
                    # is not the same as a candidate whose quote comes later.
                    "pdno": "UNPRICED",
                    "market": "NYSE",
                    "currency": "USD",
                    "hldg_qty": str(held),
                    "market_data": {"price": "91.1", "quote_status": status},
                },
            ],
        }
        self.client._normalize_proposal_quantities(
            result,
            snapshot,
            {
                "max_position_weight": 1.0,
                "max_country_weight": 1.0,
                "max_currency_weight": 1.0,
                "min_cash_weight": 0.0,
            },
        )
        return {
            item["symbol"]: item["target_quantity"]
            for item in result["proposal"]["allocations"]
        }

    def test_a_symbol_with_no_krw_price_is_dropped_rather_than_left_unsized(self):
        # It used to survive at whatever the model asked for: capped by nothing,
        # counted toward no budget, and then fatal to the whole risk evaluation.
        adjusted = self._normalize_with_unpriced({"PRICED": 4, "UNPRICED": 20}, held=0)

        self.assertNotIn("UNPRICED", adjusted)
        self.assertEqual(4, adjusted["PRICED"])

    def test_dropping_it_does_not_disturb_the_rest_of_the_plan(self):
        adjusted = self._normalize_with_unpriced({"PRICED": 20, "UNPRICED": 20}, held=0)

        # The account affords 10 of PRICED, and UNPRICED must not eat any of it.
        self.assertEqual({"PRICED": 10}, adjusted)

    def test_an_unpriced_symbol_the_account_holds_is_kept(self):
        # Silently removing a holding would read as "sell it all"; the risk
        # engine is the right place to refuse a portfolio it cannot price.
        adjusted = self._normalize_with_unpriced({"PRICED": 4, "UNPRICED": 9}, held=2)

        self.assertEqual(9, adjusted["UNPRICED"])

    def test_a_candidate_whose_quote_comes_later_is_left_in_the_plan(self):
        # deferred_until_selected symbols have no price on purpose: the quote is
        # fetched once the model picks them, and the plan is then recalculated.
        adjusted = self._normalize_with_unpriced(
            {"PRICED": 4, "UNPRICED": 20}, held=0, status="deferred_until_selected"
        )

        self.assertEqual(20, adjusted["UNPRICED"])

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
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "1000000"},
                },
                {
                    "pdno": "SGOV",
                    "prdt_name": "iShares 0-3 Month Treasury Bond ETF",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "100000"},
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
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "500000"},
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
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "1100000"},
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
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {"price": "100000"},
                },
                {
                    "pdno": "BIL",
                    "prdt_name": "SPDR Bloomberg 1-3 Month T-Bill ETF",
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {
                        "price": "100000",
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
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "1000000"},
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
            "SPY": ("TIGER 미국S&P500", "1104000"),
            "SGOV": ("KODEX 단기채권", "148000"),
            "AAPL": ("SK하이닉스", "480000"),
            "MSFT": ("현대차", "580000"),
            "005930": ("삼성전자", "260000"),
        }
        snapshot = {
            "total_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": symbol,
                    "prdt_name": name,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": price},
                }
                for symbol, (name, price) in prices.items()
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
            for symbol, (_name, price) in prices.items()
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
                "prdt_name": "TIGER 미국S&P500",
                "market": "KRX",
                "currency": "KRW",
                "market_data": {"price": "1090"},
            },
            "BIL": {
                "pdno": "BIL",
                "prdt_name": "KODEX 단기채권",
                "market": "KRX",
                "currency": "KRW",
                "market_data": {"price": "135"},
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
                    "prdt_name": "TIGER 미국S&P500",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "1104354"},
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

    #: 10,000,000 in 원화 예수금 and nothing held, so a KRX buy moves the cash
    #: share one share at a time and the arithmetic stays readable.
    KRX_CASH_SNAPSHOT = {
        "total_evaluation_amount": "10000000",
        "cash_evaluation_amount": "10000000",
        "positions": [
            {
                "pdno": "005930",
                "hldg_qty": "0",
                "market": "KRX",
                "currency": "KRW",
                "market_data": {"price": "2200000"},
            },
            {
                "pdno": "000660",
                "hldg_qty": "0",
                "market": "KRX",
                "currency": "KRW",
                "market_data": {"price": "2000000"},
            },
            {
                "pdno": "035420",
                "hldg_qty": "0",
                "market": "KRX",
                "currency": "KRW",
                "market_data": {"price": "2000000"},
            },
        ],
    }

    def test_cash_target_accepts_a_locally_closest_whole_share_result(self):
        # 6,200,000 spent leaves 38%, and every single-share move lands further
        # from 40% than that.
        allocations = [
            {"symbol": "005930", "target_quantity": 1},
            {"symbol": "000660", "target_quantity": 1},
            {"symbol": "035420", "target_quantity": 1},
        ]

        self.assertTrue(
            self.client._cash_target_is_locally_closest(
                allocations,
                self.KRX_CASH_SNAPSHOT,
                {"005930": 0.22, "000660": 0.20, "035420": 0.20},
                {"005930": 0.22, "000660": 0.20, "035420": 0.20},
                {
                    "005930": "individual_stocks",
                    "000660": "individual_stocks",
                    "035420": "individual_stocks",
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
        # One share leaves 89% cash; a second lands at 78%, far closer to 80%.
        snapshot = {
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "005930",
                    "hldg_qty": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "1100000"},
                }
            ],
        }
        allocations = [{"symbol": "005930", "target_quantity": 1}]

        self.assertFalse(
            self.client._cash_target_is_locally_closest(
                allocations,
                snapshot,
                {"005930": 0.11},
                {"005930": 0.11},
                {"005930": "individual_stocks"},
                0.80,
                None,
            )
        )

    def test_cash_target_does_not_restore_an_unspecified_holding(self):
        """Buying 005930 is the only thing that would move the deposit — and it
        is still not bought, because the request allocated the whole portfolio
        to the bond bucket and never asked for it."""
        snapshot = {
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "10000000",
            "positions": [
                {
                    "pdno": "BIL",
                    "hldg_qty": "0",
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"base_price": "135000"},
                },
                {
                    "pdno": "005930",
                    "hldg_qty": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "501000"},
                },
            ],
        }
        # 75 BIL is as close to the whole bond bucket as one more share allows.
        allocations = [
            {"symbol": "BIL", "target_quantity": 75},
            {"symbol": "005930", "target_quantity": 0},
        ]
        constraints = {
            "target_buckets": [
                {"bucket": "short_term_bond_etf", "target_weight": 1.0},
            ],
            "target_cash_weight": 0.0,
        }

        self.assertTrue(
            self.client._cash_target_is_locally_closest(
                allocations,
                snapshot,
                {"BIL": 1.0125, "005930": 0.0},
                {"BIL": 0.0135, "005930": 0.0501},
                {
                    "BIL": "short_term_bond_etf",
                    "005930": "individual_stocks",
                },
                0.0,
                None,
                constraints,
                {
                    "BIL": {"market": "AMEX"},
                    "005930": {"market": "KRX"},
                },
            )
        )

    def test_a_stated_request_replaces_the_default_target(self):
        """The 60% floor is what to do when the user said nothing. Saying
        something is the whole point of saying it, so it must not arrive
        alongside a target the user did not ask for."""
        source_url = "https://apiportal.koreainvestment.com/"
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {
                    "role": "assistant",
                    "content": json.dumps(
                        {
                            "decision": "review",
                            "summary": "반도체 비중을 유지했습니다.",
                            "confidence": 0.5,
                            "observations": [],
                            "risks": [],
                            "data_gaps": [],
                            "proposal": {
                                "status": "proposed",
                                "allocations": [
                                    {
                                        "symbol": "360750",
                                        "market": "KRX",
                                        "currency": "KRW",
                                        "target_quantity": 1,
                                        "max_price_deviation_rate": 0.05,
                                        "rationale": "KIS 시세",
                                        "source_urls": [source_url],
                                    }
                                ],
                            },
                        }
                    ),
                },
            }
        )
        snapshot = {
            "positions": [
                {
                    "pdno": "360750",
                    "prdt_name": "TIGER 미국S&P500",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"source_url": source_url},
                }
            ]
        }

        self.client.analyze_snapshot(
            snapshot, user_request="반도체 비중은 유지해줘", proposal_required=True
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        self.assertEqual("user_defined", analysis_input["request_mode"])
        self.assertIn("스스로 구성", analysis_input["planning_goal"])
        self.assertNotIn("60% 이상", analysis_input["planning_goal"])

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
                        "symbol": "360750",
                        "market": "KRX",
                        "currency": "KRW",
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
                    "pdno": "360750",
                    "prdt_name": "TIGER 미국S&P500",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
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
        goal = analysis_input["planning_goal"]
        self.assertIn("스스로 구성", goal)
        # A request that names nothing still names a target to aim at: without
        # one a live run answered "hold everything" on an 81%-cash account for
        # all eight attempts. It is guidance, and says so.
        self.assertIn("60% 이상", goal)
        self.assertIn("변동성", goal)
        # It has to read as a default, not a rule: the model is meant to be
        # able to hold more cash when it can say why.
        self.assertIn("강제 조건이 아니다", goal)
        self.assertNotIn("반드시", goal)
        self.assertNotIn("강제 조건이다", goal)
        # And it stays out of what the application enforces, or the model could
        # not act on a reason to hold cash even after stating one.
        self.assertNotIn(
            "target_cash_weight", analysis_input["user_request_constraints"] or {}
        )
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
                        "symbol": "360750",
                        "market": "KRX",
                        "currency": "KRW",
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
                    "pdno": "360750",
                    "prdt_name": "TIGER 미국S&P500",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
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
                        "symbol": "360750",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 4,
                        "max_price_deviation_rate": 0.04,
                        "rationale": "분산 투자",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "069500",
                        "market": "KRX",
                        "currency": "KRW",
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
                    "prdt_name": name,
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"source_url": source_url},
                }
                for symbol, name in (
                    ("360750", "TIGER 미국S&P500"),
                    ("069500", "KODEX 200"),
                )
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
                        "symbol": "005930",
                        "market": "KRX",
                        "currency": "KRW",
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
                    "pdno": "005930",
                    "hldg_qty": "0",
                    "eligible_for_proposal": True,
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"source_url": source_url},
                }
            ]
        }

        with self.assertRaisesRegex(OllamaApiError, "목표 수량"):
            self.client.analyze_snapshot(
                snapshot,
                user_request="005930 중심으로 구성",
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
            "request_understanding": {
                "summary": "S&P 500 50%, 단기채 ETF 20%, 개별주 30%, 개별주 종목당 최대 10%",
                "constraints": [
                    {"kind": "bucket_weight", "target": "s_and_p_500", "value": 0.5},
                    {"kind": "bucket_weight", "target": "short_term_bond_etf", "value": 0.2},
                    {"kind": "bucket_weight", "target": "individual_stocks", "value": 0.3},
                    {"kind": "max_per_stock_weight", "target": "", "value": 0.1},
                ],
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "360750",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 3,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "S&P 500",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "153130",
                        "market": "KRX",
                        "currency": "KRW",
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
                        "symbol": "000660",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "개별주",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "005380",
                        "market": "KRX",
                        "currency": "KRW",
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
            {"360750": 5, "153130": 2, "005930": 1, "000660": 1, "005380": 1},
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
            "request_understanding": {
                "summary": "S&P 500 50%, 단기채 ETF 20%, 개별주 30%, 개별주 종목당 최대 10%",
                "constraints": [
                    {"kind": "bucket_weight", "target": "s_and_p_500", "value": 0.5},
                    {"kind": "bucket_weight", "target": "short_term_bond_etf", "value": 0.2},
                    {"kind": "bucket_weight", "target": "individual_stocks", "value": 0.3},
                    {"kind": "max_per_stock_weight", "target": "", "value": 0.1},
                ],
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "360750",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 5,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "S&P 500",
                        "source_urls": [source_url],
                    },
                    {
                        "symbol": "153130",
                        "market": "KRX",
                        "currency": "KRW",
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
                        "symbol": "000660",
                        "market": "KRX",
                        "currency": "KRW",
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
        """Every candidate settles from the 원화 예수금.

        Overseas exposure is reached through KRX-listed funds, so a requested
        weight is a share of a total that buying does not move.
        """
        def row(symbol, name, held="0"):
            return {
                "pdno": symbol,
                "prdt_name": name,
                "hldg_qty": held,
                "eligible_for_proposal": True,
                "market": "KRX",
                "currency": "KRW",
                "market_data": {"source_url": source_url, "price": "100000"},
            }

        return {
            "total_evaluation_amount": "1000000",
            "positions": [
                row("360750", "TIGER 미국S&P500"),
                row("153130", "KODEX 단기채권"),
                row("005930", "삼성전자", held="1"),
                row("000660", "SK하이닉스"),
                row("005380", "현대차"),
            ],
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


class AccountInputTests(unittest.TestCase):
    """What the model can actually see about the account."""

    SNAPSHOT = {
        "id": 7,
        "captured_at": "2026-08-22T00:00:00+00:00",
        "environment": "paper",
        "total_evaluation_amount": "10000000",
        "cash_evaluation_amount": "5000000",
        "positions": [
            {
                "pdno": "005930",
                "prdt_name": "삼성전자",
                "market": "KRX",
                "currency": "KRW",
                "hldg_qty": "1",
                "evlu_amt": "2000000",
                "pchs_avg_pric": "2500000.0000",
                "evlu_pfls_rt": "-20.00",
                "market_data": {"price": "2000000", "source_url": "https://kis.example/"},
            },
            {
                "pdno": "SPY",
                "prdt_name": "SPDR S&P 500 ETF",
                "market": "AMEX",
                "currency": "USD",
                "hldg_qty": "2",
                "krw_evaluation_amount": "3000000",
                "pchs_avg_pric": "700.0000",
                "evlu_pfls_rt": "5.00",
                "market_data": {"price": "760", "base_price": "1500000", "source_url": "https://kis.example/"},
            },
            {
                "pdno": "NVDA",
                "prdt_name": "NVIDIA",
                "market": "NASD",
                "currency": "USD",
                "hldg_qty": "0",
                "eligible_for_proposal": True,
                "market_data": {"price": "200", "base_price": "280000", "source_url": "https://kis.example/"},
            },
        ],
    }

    def _compact(self):
        allowed = {str(p["pdno"]): p for p in self.SNAPSHOT["positions"]}
        return OllamaClient._compact_account_snapshot(self.SNAPSHOT, allowed)

    def test_the_model_can_tell_a_winner_from_a_loser(self):
        # Without cost basis "should I sell this?" is unanswerable.
        compact = self._compact()
        columns = compact["position_columns"]
        rows = {row[0]: row for row in compact["position_rows"]}

        cost = columns.index("purchase_average_price")
        rate = columns.index("unrealized_return_rate")
        self.assertEqual("2500000.0000", rows["005930"][cost])
        self.assertEqual("-20.00", rows["005930"][rate])
        self.assertEqual("5.00", rows["SPY"][rate])
        # A candidate that is not held has no cost to report.
        self.assertEqual("", rows["NVDA"][cost])
        self.assertEqual("", rows["NVDA"][rate])

    def test_current_exposure_is_grouped_the_way_the_limits_are_written(self):
        # risk_constraints names a country and currency ceiling; the model was
        # left to add up every row itself to find out where it stands.
        exposure = self._compact()["current_exposure"]

        self.assertEqual({"KR": 0.2, "US": 0.3}, exposure["by_country"])
        self.assertEqual({"KRW": 0.2, "USD": 0.3}, exposure["by_currency"])
        self.assertEqual({"ETF": 0.3, "STOCK": 0.2}, exposure["by_instrument_kind"])
        self.assertEqual(0.3, exposure["largest_position_weight"])
        # The unheld candidate must not count as exposure.
        self.assertEqual(2, exposure["held_position_count"])

    def test_a_krx_fund_is_counted_as_a_fund_not_as_a_company(self):
        """KRX funds are named after their sponsor's brand, so a test for the
        word ETF read every one of them as a single company - and the shape the
        model reads its own diversification from said so."""
        snapshot = {
            "id": 1,
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "069500",
                    "prdt_name": "KODEX 200",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "1",
                    "krw_evaluation_amount": "600000",
                },
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "1",
                    "krw_evaluation_amount": "400000",
                },
            ],
        }
        allowed = {str(p["pdno"]): p for p in snapshot["positions"]}
        exposure = OllamaClient._compact_account_snapshot(snapshot, allowed)[
            "current_exposure"
        ]

        self.assertEqual({"ETF": 0.6, "STOCK": 0.4}, exposure["by_instrument_kind"])

    def test_exposure_is_omitted_rather_than_divided_by_zero(self):
        empty = {"id": 1, "total_evaluation_amount": "0", "positions": []}
        self.assertEqual({}, OllamaClient._compact_account_snapshot(empty, {})["current_exposure"])


class PromptTruncationTests(unittest.TestCase):
    """Ollama drops the front of an oversized prompt and answers anyway.

    The account snapshot is at the front, so the run comes back confident about
    a portfolio it never read. Nothing in the response says so except the token
    count, which is why this is checked rather than trusted.
    """

    def setUp(self):
        self.client = OllamaClient(
            OllamaSettings(context_length=16384, output_tokens=4096)
        )

    def test_a_prompt_that_filled_the_window_is_refused(self):
        with self.assertRaises(OllamaConstraintError) as caught:
            self.client._raise_if_prompt_was_truncated({"prompt_eval_count": 12288})

        self.assertIn("OLLAMA_CONTEXT_LENGTH", str(caught.exception))

    def test_a_prompt_that_fit_is_accepted(self):
        self.client._raise_if_prompt_was_truncated({"prompt_eval_count": 12287})

    def test_a_response_without_a_token_count_is_not_second_guessed(self):
        # Older servers omit it; refusing every run then would be worse.
        self.client._raise_if_prompt_was_truncated({})
        self.client._raise_if_prompt_was_truncated({"prompt_eval_count": None})

    def test_retrying_is_not_attempted_because_the_input_cannot_change(self):
        # OllamaConstraintError is re-raised by the caller instead of feeding
        # another eight identical requests to a local model.
        self.assertTrue(issubclass(OllamaConstraintError, OllamaApiError))

    def test_a_truncated_analysis_never_reaches_the_caller(self):
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "prompt_eval_count": 99999,
                "message": {"role": "assistant", "content": json.dumps({
                    "decision": "hold", "summary": "s", "confidence": 0.5,
                    "observations": [], "risks": [], "data_gaps": [],
                })},
            }
        )

        with self.assertRaises(OllamaConstraintError):
            self.client.analyze_snapshot({"positions": []})


class CashCurrencyInputTests(unittest.TestCase):
    """A request to cut 원화 예수금 was answered with overseas buys.

    In the paper environment KIS funds an overseas order from its own
    per-currency buying power, so those buys never touch the KRW deposit. The
    model was only ever shown one lumped cash number and could not know that.
    """

    def _compact(self, environment="paper", overseas=()):
        snapshot = {
            "id": 1,
            "environment": environment,
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "8000000",
            "overseas_currencies": list(overseas),
            "positions": [],
        }
        return OllamaClient._compact_account_snapshot(snapshot, {})

    def test_the_deposit_is_split_by_currency(self):
        compact = self._compact(
            overseas=[{"currency": "USD", "amount": "1000", "krw_amount": "1400000"}]
        )

        self.assertEqual(
            [
                {"currency": "KRW", "krw_amount": 6600000, "weight": 0.66},
                {"currency": "USD", "krw_amount": 1400000, "weight": 0.14},
            ],
            compact["cash_by_currency"],
        )

    def test_an_account_holding_only_won_still_names_the_currency(self):
        compact = self._compact()

        self.assertEqual(
            [{"currency": "KRW", "krw_amount": 8000000, "weight": 0.8}],
            compact["cash_by_currency"],
        )

    def test_the_paper_account_is_told_overseas_orders_are_out_of_reach(self):
        note = self._compact(environment="paper")["cash_funding_note"]

        self.assertIn("원화 예수금과 이어지지 않", note)
        self.assertIn("KRX에 상장된", note)

    def test_a_live_account_is_told_an_exchange_is_needed_instead(self):
        note = self._compact(environment="prod")["cash_funding_note"]

        self.assertIn("환전", note)

    def test_the_lumped_cash_number_is_still_there_for_the_risk_limits(self):
        # min_cash_weight is enforced on all currencies together.
        compact = self._compact()

        self.assertEqual("8000000", compact["cash_evaluation_amount_krw"])
        self.assertAlmostEqual(0.8, compact["current_cash_weight"])


class QuantityNoteTests(unittest.TestCase):
    """Sizing runs again after the selected symbols get fresh quotes."""

    RELEASED = {
        "max_position_weight": 1.0,
        "max_country_weight": 1.0,
        "max_currency_weight": 1.0,
        "min_cash_weight": 0.0,
    }

    def _snapshot(self, price):
        return {
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "AAA",
                    "market": "KRX",
                    "currency": "KRW",
                    "hldg_qty": "0",
                    "market_data": {"price": price},
                }
            ],
        }

    def test_a_second_pass_replaces_its_note_instead_of_adding_another(self):
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": "AAA", "target_quantity": 20, "rationale": "분산 목적"}
                ],
            }
        }

        OllamaClient._normalize_proposal_quantities(
            result, self._snapshot("100000"), self.RELEASED
        )
        OllamaClient._normalize_proposal_quantities(
            result, self._snapshot("250000"), self.RELEASED
        )

        rationale = result["proposal"]["allocations"][0]["rationale"]
        self.assertEqual(1, rationale.count("조정했습니다"))
        self.assertIn("4주로", rationale)
        self.assertNotIn("10주로", rationale)
        self.assertTrue(rationale.startswith("분산 목적"))


class DeclaredRequestConstraintTests(unittest.TestCase):
    """The model reads the request; the application enforces what it read.

    Regexes could not tell a per-symbol ceiling from a whole-bucket target and
    the application enforced the wrong one. Reading Korean is the model's job.
    """

    POSITIONS = {"005930": {"pdno": "005930"}, "SPY": {"pdno": "SPY"}}

    def _declare(self, *constraints):
        return OllamaClient._declared_request_constraints(
            {"request_understanding": {"summary": "s", "constraints": list(constraints)}},
            self.POSITIONS,
        )

    def test_a_per_stock_ceiling_is_a_ceiling_not_a_bucket_target(self):
        # "개별주는 종목당 5% 넘지 않게" used to become "개별주 전체를 5%로".
        declared = self._declare(
            {"kind": "max_per_stock_weight", "target": "", "value": 0.05}
        )

        self.assertEqual({"max_individual_stock_weight": 0.05}, declared)

    def test_every_kind_lands_in_the_shape_the_enforcement_layer_reads(self):
        declared = self._declare(
            {"kind": "cash_weight", "target": "", "value": 0.3},
            {"kind": "bucket_weight", "target": "s_and_p_500", "value": 0.4},
            {"kind": "country_stock_weight", "target": "kr", "value": 0.2},
            {"kind": "symbol_weight", "target": "SPY", "value": 0.1},
            {"kind": "max_symbol_weight", "target": "005930", "value": 0.15},
            {"kind": "symbol_quantity", "target": "005930", "value": 5},
            {"kind": "fill_remainder_with_cash", "target": "", "value": 0},
            {"kind": "only_requested_positions", "target": "", "value": 0},
        )

        self.assertEqual(0.3, declared["target_cash_weight"])
        self.assertEqual(
            [{"bucket": "s_and_p_500", "target_weight": 0.4}], declared["target_buckets"]
        )
        self.assertEqual(
            [{"country": "KR", "bucket": "individual_stocks", "target_weight": 0.2}],
            declared["target_groups"],
        )
        self.assertEqual(
            [{"symbol": "SPY", "target_weight": 0.1}], declared["target_symbols"]
        )
        self.assertEqual(
            [{"symbol": "005930", "max_weight": 0.15}], declared["max_symbol_weights"]
        )
        self.assertEqual(
            [{"symbol": "005930", "target_quantity": 5}], declared["target_quantities"]
        )
        self.assertIs(True, declared["fill_remainder_with_cash"])
        self.assertIs(True, declared["only_requested_positions"])

    def test_a_symbol_the_account_cannot_trade_is_dropped(self):
        declared = self._declare(
            {"kind": "symbol_weight", "target": "TSLA", "value": 0.2},
            {"kind": "symbol_quantity", "target": "TSLA", "value": 3},
        )

        self.assertEqual({}, declared)

    def test_an_unknown_bucket_or_country_is_dropped(self):
        declared = self._declare(
            {"kind": "bucket_weight", "target": "gold_etf", "value": 0.2},
            {"kind": "country_stock_weight", "target": "JP", "value": 0.2},
        )

        self.assertEqual({}, declared)

    def test_a_weight_outside_zero_to_one_is_dropped(self):
        declared = self._declare(
            {"kind": "cash_weight", "target": "", "value": 26.0},
            {"kind": "bucket_weight", "target": "s_and_p_500", "value": -0.1},
        )

        self.assertEqual({}, declared)

    def test_a_fractional_share_count_is_dropped(self):
        declared = self._declare(
            {"kind": "symbol_quantity", "target": "005930", "value": 2.5}
        )

        self.assertEqual({}, declared)

    def test_a_missing_readback_enforces_nothing(self):
        self.assertEqual(
            {}, OllamaClient._declared_request_constraints({}, self.POSITIONS)
        )
        self.assertEqual(
            {},
            OllamaClient._declared_request_constraints(
                {"request_understanding": {"summary": "요청 없음", "constraints": []}},
                self.POSITIONS,
            ),
        )

    def test_a_country_target_replaces_the_generic_individual_bucket(self):
        declared = self._declare(
            {"kind": "bucket_weight", "target": "individual_stocks", "value": 0.5},
            {"kind": "country_stock_weight", "target": "US", "value": 0.5},
        )

        self.assertNotIn("target_buckets", declared)
        self.assertEqual(1, len(declared["target_groups"]))


class NoRequestReadbackTests(unittest.TestCase):
    """Nothing was asked, so there is nothing to read back."""

    def test_a_plan_with_no_request_shows_no_readback(self):
        # qwen3:8b restated the placeholder that stands in for a missing request
        # — "사용자 추가 요청 없음. risk_constraints와 허용 후보만 사용해…" — which
        # is a sentence written for the model, rendered on the user's screen.
        result = {
            "decision": "hold",
            "summary": "유지",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "request_understanding": {
                "summary": "사용자 추가 요청 없음. risk_constraints와 허용 후보만 사용해 "
                "실행 가능한 분산 목표 포트폴리오를 스스로 구성한다.",
                "constraints": [],
            },
            "proposal": {"status": "none", "allocations": []},
        }
        client = OllamaClient(OllamaSettings())
        client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )

        analysis = client.analyze_snapshot({"positions": []})

        self.assertEqual(
            {"summary": "", "constraints": []},
            analysis["result"]["request_understanding"],
        )


class RiskPolicyHasTheLastWordTests(unittest.TestCase):
    """The request is now the model's own readback of itself.

    A model that wants a bigger position could declare that the user asked for
    it, so plan variables are applied after request shaping, not before.
    """

    SOURCE = "https://apiportal.koreainvestment.com/"

    def _run(self, declared_quantity, max_position_weight):
        result = {
            "decision": "review",
            "summary": "요청 반영",
            "confidence": 0.6,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "request_understanding": {
                "summary": "삼성전자 40주",
                "constraints": [
                    {
                        "kind": "symbol_quantity",
                        "target": "005930",
                        "value": declared_quantity,
                    }
                ],
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "005930",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "요청 반영",
                        "source_urls": [self.SOURCE],
                    }
                ],
            },
        }
        client = OllamaClient(OllamaSettings())
        client._request_json = Mock(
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
                    "market_data": {"price": "100000", "source_url": self.SOURCE},
                }
            ],
        }
        analysis = client.analyze_snapshot(
            snapshot,
            risk_constraints={
                "max_position_weight": max_position_weight,
                "max_country_weight": 1.0,
                "max_currency_weight": 1.0,
                "min_cash_weight": 0.0,
            },
            user_request="삼성전자 40주 사줘",
            proposal_required=True,
        )
        return analysis["result"]["proposal"]["allocations"][0]

    def test_a_declared_quantity_cannot_exceed_the_users_plan_variables(self):
        # 40 shares at 100,000 is four times a 1,000,000 account.
        allocation = self._run(40, max_position_weight=0.5)

        self.assertEqual(5, allocation["target_quantity"])

    def test_a_declared_quantity_within_the_limits_is_honoured(self):
        allocation = self._run(4, max_position_weight=1.0)

        self.assertEqual(4, allocation["target_quantity"])


class CashDirectionAndCurrencyTests(unittest.TestCase):
    """이상/이하 and 원화/달러 were both lost by the old exact-target constraint."""

    SNAPSHOT = {
        "environment": "paper",
        "total_evaluation_amount": "10000000",
        "cash_evaluation_amount": "8000000",
        "overseas_currencies": [
            {"currency": "USD", "amount": "1000", "krw_amount": "1400000"}
        ],
        "positions": [
            {
                "pdno": "005930",
                "hldg_qty": "0",
                "market": "KRX",
                "currency": "KRW",
                "market_data": {"price": "1000000"},
            },
            {
                "pdno": "AAPL",
                "hldg_qty": "0",
                "market": "NASD",
                "currency": "USD",
                "market_data": {"price": "700", "base_price": "1000000"},
            },
        ],
    }

    def _declare(self, *constraints):
        return OllamaClient._declared_request_constraints(
            {"request_understanding": {"summary": "s", "constraints": list(constraints)}},
            {"005930": {}, "AAPL": {}},
            self.SNAPSHOT,
            {},
        )

    def _check(self, constraints, quantities):
        proposal = {
            "status": "proposed",
            "allocations": [
                {"symbol": symbol, "target_quantity": quantity}
                for symbol, quantity in quantities.items()
            ],
        }
        OllamaClient._validate_cash_bounds(proposal, self.SNAPSHOT, constraints)

    def test_a_floor_and_a_ceiling_are_no_longer_the_same_constraint(self):
        self.assertEqual(
            {"minimum_cash_weight": 0.3},
            self._declare({"kind": "min_cash_weight", "target": "", "value": 0.3}),
        )
        self.assertEqual(
            {"maximum_cash_weight": 0.3},
            self._declare({"kind": "max_cash_weight", "target": "", "value": 0.3}),
        )

    def test_a_currency_scoped_bound_keeps_its_currency(self):
        declared = self._declare(
            {"kind": "max_cash_weight", "target": "KRW", "value": 0.3}
        )

        self.assertEqual(
            [{"currency": "KRW", "maximum": 0.3}], declared["currency_cash_bounds"]
        )

    def test_a_currency_the_account_does_not_hold_is_dropped_not_widened(self):
        # Treating "엔화 현금 30%" as "cash 30%" would enforce a request nobody made.
        self.assertEqual(
            {}, self._declare({"kind": "min_cash_weight", "target": "JPY", "value": 0.3})
        )

    def test_a_floor_below_the_cash_left_over_is_a_violation(self):
        # 6 KRX shares at 1,000,000 spend 6,000,000 of 8,000,000 cash → 20% left.
        with self.assertRaisesRegex(OllamaApiError, "하한"):
            self._check({"minimum_cash_weight": 0.3}, {"005930": 6})

    def test_a_ceiling_above_the_cash_left_over_is_a_violation(self):
        with self.assertRaisesRegex(OllamaApiError, "상한"):
            self._check({"maximum_cash_weight": 0.3}, {"005930": 1})

    def test_a_plan_inside_the_bound_passes(self):
        self._check({"minimum_cash_weight": 0.3}, {"005930": 4})
        self._check({"maximum_cash_weight": 0.5}, {"005930": 4})

    def test_an_overseas_buy_does_not_count_as_spending_the_won_deposit(self):
        # This is the request that started it: KIS funds a paper overseas order
        # from its own per-currency buying power, so 원화 예수금 does not move.
        krw_cash = 8000000 - 1400000
        self.assertAlmostEqual(0.66, krw_cash / 10000000)

        # Ten AAPL leaves the KRW deposit exactly where it was, so a request to
        # cut 원화 예수금 to 30% is still unmet.
        with self.assertRaisesRegex(OllamaApiError, "KRW 현금 비중"):
            self._check(
                {"currency_cash_bounds": [{"currency": "KRW", "maximum": 0.3}]},
                {"AAPL": 4},
            )

    def test_buying_domestic_is_what_reduces_the_won_deposit(self):
        self._check(
            {"currency_cash_bounds": [{"currency": "KRW", "maximum": 0.3}]},
            {"005930": 4},
        )


class RequestedCashFloorTests(unittest.TestCase):
    def test_a_request_can_tighten_the_policy_floor(self):
        merged = OllamaClient._with_requested_cash_floor(
            {"min_cash_weight": 0.05}, {"minimum_cash_weight": 0.3}
        )

        self.assertEqual(0.3, merged["min_cash_weight"])

    def test_a_request_can_never_loosen_it(self):
        merged = OllamaClient._with_requested_cash_floor(
            {"min_cash_weight": 0.4}, {"minimum_cash_weight": 0.1}
        )

        self.assertEqual(0.4, merged["min_cash_weight"])

    def test_no_requested_floor_leaves_the_policy_untouched(self):
        policy = {"min_cash_weight": 0.05}

        self.assertEqual(policy, OllamaClient._with_requested_cash_floor(policy, {}))


class CashBoundsReachEnforcementTests(unittest.TestCase):
    """The bound has to travel the whole path, not just exist as a function.

    Asserting on the checker directly passes even when nothing calls it, so
    these drive analyze_snapshot and look at what comes out the other end.
    """

    SOURCE = "https://apiportal.koreainvestment.com/"

    def _analyze(self, kind, value, quantity, policy_floor=0.0):
        result = {
            "decision": "review",
            "summary": "요청 반영",
            "confidence": 0.6,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "request_understanding": {
                "summary": "현금 요청",
                "constraints": [{"kind": kind, "target": "", "value": value}],
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "005930",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": quantity,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "요청 반영",
                        "source_urls": [self.SOURCE],
                    }
                ],
            },
        }
        client = OllamaClient(OllamaSettings())
        client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "9000000",
            "overseas_currencies": [],
            "positions": [
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "hldg_qty": "1",
                    "evlu_amt": "1000000",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "1000000", "source_url": self.SOURCE},
                }
            ],
        }
        analysis = client.analyze_snapshot(
            snapshot,
            risk_constraints={
                "max_position_weight": 1.0,
                "max_country_weight": 1.0,
                "max_currency_weight": 1.0,
                "min_cash_weight": policy_floor,
            },
            user_request="현금 요청",
            proposal_required=True,
        )
        return analysis["result"]["proposal"]["allocations"][0]["target_quantity"]

    def test_a_requested_floor_shrinks_the_plan(self):
        # 8 shares would leave 20% cash; a 40% floor allows 6.
        self.assertEqual(6, self._analyze("min_cash_weight", 0.4, 8))

    def test_a_requested_floor_that_the_plan_meets_changes_nothing(self):
        self.assertEqual(3, self._analyze("min_cash_weight", 0.4, 3))

    def test_a_requested_ceiling_the_plan_ignores_is_rejected(self):
        # Buying one more share leaves 80% cash, far above a 30% ceiling, and
        # the application cannot invent purchases — the model has to redo it.
        with self.assertRaisesRegex(OllamaApiError, "상한"):
            self._analyze("max_cash_weight", 0.3, 2)


SOURCE_URL = "https://apiportal.koreainvestment.com/"


class CashTargetShapingTests(unittest.TestCase):
    """Reaching a cash share, not pretending the plan already did.

    Sizing used to spend `1 - target_cash_weight` of the account, which is only
    the cash share if buying converts cash one for one. It does not: a KRX order
    settles from the 원화 예수금, a paper overseas order is funded by the broker
    and only raises total assets. A live run against qwen3:8b answered "원화 현금
    예수금 비중 30퍼센트까지 축소" with an overseas-only plan that the old
    arithmetic called 29.9% and the account would have left at 51.5%.
    """

    SOURCE = SOURCE_URL

    def _snapshot(self, *, with_domestic_holding: bool):
        positions = [
            {
                "pdno": "SPY",
                "prdt_name": "SPDR S&P 500 ETF",
                "hldg_qty": "0",
                "evlu_amt": "0",
                "market": "AMEX",
                "currency": "USD",
                "eligible_for_proposal": True,
                "market_data": {
                    "price": "700",
                    "base_price": "1000000",
                    "source_url": self.SOURCE,
                },
            },
            {
                "pdno": "005930",
                "prdt_name": "삼성전자",
                "hldg_qty": "1" if with_domestic_holding else "0",
                "evlu_amt": "500000" if with_domestic_holding else "0",
                "market": "KRX",
                "currency": "KRW",
                "eligible_for_proposal": True,
                "market_data": {"price": "500000", "source_url": self.SOURCE},
            },
        ]
        if not with_domestic_holding:
            positions.append(
                {
                    "pdno": "BIL",
                    "prdt_name": "SPDR Bloomberg 1-3 Month T-Bill ETF",
                    "hldg_qty": "1",
                    "evlu_amt": "500000",
                    "market": "AMEX",
                    "currency": "USD",
                    "eligible_for_proposal": True,
                    "market_data": {
                        "price": "350",
                        "base_price": "500000",
                        "source_url": self.SOURCE,
                    },
                }
            )
        return {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "9500000",
            "overseas_currencies": [],
            "positions": positions,
        }

    def _analyze(self, snapshot, quantities, extra_constraints=()):
        result = {
            "decision": "review",
            "summary": "원화 예수금 축소",
            "confidence": 0.6,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "request_understanding": {
                "summary": "원화 현금 예수금 비중을 30%까지 축소",
                "constraints": [
                    {"kind": "cash_weight", "target": "KRW", "value": 0.3},
                    *extra_constraints,
                ],
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": symbol,
                        "market": "KRX" if symbol == "005930" else "AMEX",
                        "currency": "KRW" if symbol == "005930" else "USD",
                        "target_quantity": quantity,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "요청 반영",
                        "source_urls": [self.SOURCE],
                    }
                    for symbol, quantity in quantities.items()
                ],
            },
        }
        client = OllamaClient(OllamaSettings())
        client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        analysis = client.analyze_snapshot(
            snapshot,
            risk_constraints={
                "max_position_weight": 1.0,
                "max_country_weight": 1.0,
                "max_currency_weight": 1.0,
                "min_cash_weight": 0.0,
            },
            user_request="원화 현금 예수금 비중 30퍼센트까지 축소",
            proposal_required=True,
        )
        return analysis["result"]["proposal"]["allocations"]

    #: 6,000,000 of 원화 예수금, 4,000,000 of it already spent on an overseas
    #: holding. The old arithmetic and the account only agree while every
    #: holding is domestic, so this is the account that tells them apart.
    MIXED_SNAPSHOT = {
        "environment": "paper",
        "total_evaluation_amount": "10000000",
        "cash_evaluation_amount": "6000000",
        "overseas_currencies": [],
        "positions": [
            {
                "pdno": "NVDA",
                "prdt_name": "NVIDIA",
                "hldg_qty": "4",
                "evlu_amt": "4000000",
                "market": "NASD",
                "currency": "USD",
                "eligible_for_proposal": True,
                "market_data": {
                    "price": "700",
                    "base_price": "1000000",
                    "source_url": SOURCE_URL,
                },
            },
            {
                "pdno": "SPY",
                "prdt_name": "SPDR S&P 500 ETF",
                "hldg_qty": "0",
                "evlu_amt": "0",
                "market": "AMEX",
                "currency": "USD",
                "eligible_for_proposal": True,
                "market_data": {
                    "price": "700",
                    "base_price": "1000000",
                    "source_url": SOURCE_URL,
                },
            },
            {
                "pdno": "005930",
                "prdt_name": "삼성전자",
                "hldg_qty": "0",
                "evlu_amt": "0",
                "market": "KRX",
                "currency": "KRW",
                "eligible_for_proposal": True,
                "market_data": {"price": "500000", "source_url": SOURCE_URL},
            },
        ],
    }

    def test_a_foreign_balance_is_not_deposit_the_plan_can_spend(self):
        """5,000,000 of the cash line sits in USD.

        Subtracting the holdings from the account reads the whole cash line as
        one pool and calls this plan 50% cash. The deposit a KRX order actually
        draws on is 2,000,000, and the plan spends all of it.
        """
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "7000000",
            "overseas_currencies": [{"currency": "USD", "krw_amount": "5000000"}],
            "positions": [
                {
                    "pdno": "NVDA",
                    "prdt_name": "NVIDIA",
                    "hldg_qty": "3",
                    "evlu_amt": "3000000",
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {"price": "700", "base_price": "1000000"},
                },
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "hldg_qty": "0",
                    "evlu_amt": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "500000"},
                },
            ],
        }
        proposal = {
            "status": "proposed",
            "allocations": [
                {"symbol": "NVDA", "target_quantity": 3},
                {"symbol": "005930", "target_quantity": 4},
            ],
        }

        with self.assertRaises(OllamaApiError) as caught:
            OllamaClient._validate_user_request_constraints(
                proposal, snapshot, {"target_cash_weight": 0.5}
            )

        self.assertIn("0.00%", str(caught.exception))

    #: 6,000,000 of deposit, 4,000,000 already in an overseas holding, and two
    #: ways to move the cash share: 005930 at 500,000 spends the deposit, and a
    #: KRX fund at 2,000,000 spends more of it per share.
    TWO_LEVER_SNAPSHOT = {
        "environment": "paper",
        "total_evaluation_amount": "10000000",
        "cash_evaluation_amount": "6000000",
        "overseas_currencies": [],
        "positions": [
            {
                "pdno": "NVDA",
                "prdt_name": "NVIDIA",
                "hldg_qty": "4",
                "evlu_amt": "4000000",
                "market": "NASD",
                "currency": "USD",
                "eligible_for_proposal": True,
                "market_data": {
                    "price": "700",
                    "base_price": "1000000",
                    "source_url": SOURCE_URL,
                },
            },
            {
                "pdno": "360750",
                "prdt_name": "TIGER 미국S&P500",
                "hldg_qty": "0",
                "evlu_amt": "0",
                "market": "KRX",
                "currency": "KRW",
                "eligible_for_proposal": True,
                "market_data": {"price": "2000000", "source_url": SOURCE_URL},
            },
            {
                "pdno": "005930",
                "prdt_name": "삼성전자",
                "hldg_qty": "0",
                "evlu_amt": "0",
                "market": "KRX",
                "currency": "KRW",
                "eligible_for_proposal": True,
                "market_data": {"price": "500000", "source_url": SOURCE_URL},
            },
        ],
    }

    def _shape(self, snapshot, quantities, constraints):
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": symbol, "target_quantity": quantity, "rationale": ""}
                    for symbol, quantity in quantities.items()
                ],
            }
        }
        OllamaClient._normalize_user_request_quantities(
            result, snapshot, constraints
        )
        return {
            item["symbol"]: item["target_quantity"]
            for item in result["proposal"]["allocations"]
        }

    def _holdings_value(self, snapshot, quantities):
        prices = {
            str(position["pdno"]): float(
                position["market_data"].get("base_price")
                or position["market_data"]["price"]
            )
            for position in snapshot["positions"]
        }
        return sum(prices[symbol] * quantity for symbol, quantity in quantities.items())

    def test_a_cash_request_does_not_throw_away_the_symbols_the_model_chose(self):
        """A cash share names no instrument.

        Sizing used to read any explicit weight — a cash share included — as
        "leave everything the request did not name at its current quantity",
        which reset every symbol the model had picked to what the account
        already held and then re-chose replacements by price. Choosing symbols
        is the model's half of this.
        """
        quantities = self._shape(
            self.TWO_LEVER_SNAPSHOT,
            {"NVDA": 4, "360750": 2, "005930": 0},
            {"target_cash_weight": 0.3},
        )

        self.assertEqual(2, quantities["360750"])

    def test_shaping_never_buys_past_what_the_account_holds(self):
        # A zero cash target asks for the whole deposit. What the plan holds
        # afterwards still cannot exceed what the account is worth, and the
        # overseas row it cannot pay for stays where it was.
        quantities = self._shape(
            self.TWO_LEVER_SNAPSHOT,
            {"NVDA": 4, "360750": 0, "005930": 0},
            {"target_cash_weight": 0.0},
        )

        self.assertEqual(4, quantities["NVDA"])
        self.assertLessEqual(
            self._holdings_value(self.TWO_LEVER_SNAPSHOT, quantities),
            float(self.TWO_LEVER_SNAPSHOT["total_evaluation_amount"]),
        )

    def test_a_plan_the_old_arithmetic_called_exact_is_rejected(self):
        # 7,000,000 of holdings against 10,000,000 reads as 30% cash only if
        # buying spent the deposit. It did not: the deposit is untouched at
        # 6,000,000 and the account grew to 13,000,000, which is 46.15%.
        proposal = {
            "status": "proposed",
            "allocations": [
                {"symbol": "NVDA", "target_quantity": 4},
                {"symbol": "SPY", "target_quantity": 3},
            ],
        }

        with self.assertRaises(OllamaApiError) as caught:
            OllamaClient._validate_user_request_constraints(
                proposal,
                self.MIXED_SNAPSHOT,
                {"target_cash_weight": 0.3},
            )

        self.assertIn("46.15%", str(caught.exception))

    def test_domestic_buying_is_sized_to_the_requested_cash_share(self):
        # 9,500,000 of deposit against 10,000,000 of assets is 95%. Reaching 30%
        # means spending 6,500,000 of it, which is 13 more shares at 500,000.
        snapshot = self._snapshot(with_domestic_holding=True)

        allocations = self._analyze(snapshot, {"005930": 2})

        quantities = {
            item["symbol"]: item["target_quantity"] for item in allocations
        }
        self.assertEqual(14, quantities["005930"])
        self.assertAlmostEqual(
            0.30,
            project_account_after_plan(snapshot, allocations)["cash_weight"],
            places=4,
        )

    def test_an_overseas_only_plan_is_refused_before_any_arithmetic(self):
        """This used to be a cash-weight argument. Now it is a candidate check.

        The old rejection reasoned about the deposit: no KRX row is in the plan,
        so nothing in it touches the 원화 예수금 and the target is unreachable.
        True, but it took the whole sizing pass to find out. Overseas rows never
        reach the planner now, so naming one is refused outright.
        """
        snapshot = self._snapshot(with_domestic_holding=False)

        with self.assertRaises(OllamaApiError) as caught:
            self._analyze(snapshot, {"SPY": 5, "BIL": 1})

        self.assertIn("허용된 투자 후보", str(caught.exception))

    def test_the_rejection_names_the_market_that_moves_the_deposit(self):
        snapshot = self._snapshot(with_domestic_holding=False)

        message = OllamaClient._cash_correction_hint(snapshot, True)

        self.assertIn("KRX", message)
        self.assertIn("005930", message)
        self.assertIn("원화 예수금", message)

    def test_sizing_spreads_a_cash_errand_within_the_per_symbol_cap(self):
        """Shaping did not know the cap the next pass would enforce.

        Told to reach 30% cash, it put the whole 7,000,000 errand onto one
        symbol at 58% of the account. `_normalize_proposal_quantities` then cut
        that symbol to the 10% cap and the plan collapsed to 2,200,000 - a
        quarter of the target - which the validator refused. The model had
        picked seven symbols that could carry it at 10% each.
        """
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "10000000",
            "overseas_currencies": [],
            "positions": [
                {
                    "pdno": f"00593{index}",
                    "prdt_name": f"종목{index}",
                    "hldg_qty": "0",
                    "evlu_amt": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {"price": "100000", "source_url": self.SOURCE},
                }
                for index in range(9)
            ],
        }
        result = {
            "decision": "review",
            "summary": "원화 예수금 축소",
            "confidence": 0.6,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "request_understanding": {
                "summary": "원화 현금 예수금 비중을 30%까지 축소",
                "constraints": [
                    {"kind": "cash_weight", "target": "KRW", "value": 0.3}
                ],
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": f"00593{index}",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 2,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "요청 반영",
                        "source_urls": [self.SOURCE],
                    }
                    for index in range(7)
                ],
            },
        }
        client = OllamaClient(OllamaSettings())
        client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )

        analysis = client.analyze_snapshot(
            snapshot,
            user_request="원화 현금 예수금 비중 30퍼센트까지 축소",
            risk_constraints={"max_position_weight": 0.1, "min_cash_weight": 0.0},
        )

        allocations = analysis["result"]["proposal"]["allocations"]
        self.assertAlmostEqual(
            0.30,
            project_account_after_plan(snapshot, allocations)["cash_weight"],
            places=4,
        )
        # No symbol may carry more than the plan variables allow, and the app
        # must not have reached the target by adding one of its own.
        self.assertEqual(7, len(allocations))
        for allocation in allocations:
            self.assertLessEqual(allocation["target_quantity"] * 100000, 1000000)

    def test_selling_to_a_cash_target_leaves_no_holding_over_the_cap(self):
        """The same two-pass disagreement, in the sell direction.

        Shaping stopped as soon as the plan's total was small enough, which
        left two holdings at 16.7% under a 10% cap. The next pass cut those
        holdings to the cap and the account landed at 73% cash instead of the
        60% asked for - and the rejection told the model to buy more.
        """
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "12000000",
            "cash_evaluation_amount": "2000000",
            "overseas_currencies": [],
            "positions": [
                {
                    "pdno": f"00593{index}",
                    "prdt_name": f"종목{index}",
                    "hldg_qty": "20",
                    "evlu_amt": "2000000",
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {"price": "100000", "source_url": self.SOURCE},
                }
                for index in range(5)
            ],
        }
        result = {
            "decision": "review",
            "summary": "원화 예수금 확대",
            "confidence": 0.6,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "request_understanding": {
                "summary": "원화 현금 비중을 60%까지 확대",
                "constraints": [
                    {"kind": "cash_weight", "target": "KRW", "value": 0.6}
                ],
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": f"00593{index}",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 20,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "요청 반영",
                        "source_urls": [self.SOURCE],
                    }
                    for index in range(5)
                ],
            },
        }
        client = OllamaClient(OllamaSettings())
        client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )

        analysis = client.analyze_snapshot(
            snapshot,
            user_request="원화 현금 비중 60퍼센트까지 확대",
            risk_constraints={"max_position_weight": 0.1, "min_cash_weight": 0.0},
        )

        allocations = analysis["result"]["proposal"]["allocations"]
        self.assertAlmostEqual(
            0.60,
            project_account_after_plan(snapshot, allocations)["cash_weight"],
            places=4,
        )
        for allocation in allocations:
            self.assertLessEqual(allocation["target_quantity"] * 100000, 1200000)

    def test_a_cash_target_above_the_sellable_ceiling_is_planned_not_retried(self):
        """A live run burned eight retries on a request no plan could reach.

        The only KRX holding was 삼성전자 1주; the rest of the account is frozen
        overseas holdings. Selling everything sellable reaches 76.6%, and the
        request was 85%. The app sold it all, then told the model eight times to
        reduce quantities that were already zero.
        """
        # BIL is held and overseas, so 500,000 of the 10,000,000 account can
        # never come back as won: 95% is the ceiling and the request is 99%.
        snapshot = self._snapshot(with_domestic_holding=False)
        result = {
            "decision": "review",
            "summary": "원화 예수금 확대",
            "confidence": 0.6,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "request_understanding": {
                "summary": "원화 현금 비중을 99%까지 확대",
                "constraints": [
                    {"kind": "cash_weight", "target": "KRW", "value": 0.99}
                ],
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "005930",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 1,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "요청 반영",
                        "source_urls": [self.SOURCE],
                    }
                ],
            },
        }
        client = OllamaClient(OllamaSettings())
        client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )

        analysis = client.analyze_snapshot(
            snapshot,
            user_request="원화 현금 비중 99퍼센트까지 확대",
            risk_constraints={"max_position_weight": 0.1, "min_cash_weight": 0.0},
        )

        analysed = analysis["result"]
        landed = project_account_after_plan(
            snapshot, analysed["proposal"]["allocations"]
        )
        self.assertAlmostEqual(0.95, landed["cash_weight"], places=4)
        # And the user is told the request was cut, not left to notice.
        self.assertIn("99%", analysed["summary"])
        self.assertIn("해외 보유", analysed["summary"])

    def test_selling_candidates_the_account_does_not_hold_are_not_offered(self):
        snapshot = self._snapshot(with_domestic_holding=False)

        message = OllamaClient._cash_correction_hint(snapshot, False)

        # 005930 is a candidate but unheld: it cannot be sold to raise cash.
        self.assertNotIn("005930", message)
        self.assertIn("매도할 수 있는 KRX 보유 종목이 없어", message)

    def test_the_hint_skips_a_candidate_one_share_of_which_breaks_the_cap(self):
        # A live retry offered SK하이닉스 at 13.3% of the account under a 10%
        # cap: a purchase the sizer would strip straight back out.
        snapshot = self._snapshot(with_domestic_holding=True)
        snapshot["positions"].append(
            {
                "pdno": "000660",
                "prdt_name": "SK하이닉스",
                "hldg_qty": "0",
                "evlu_amt": "0",
                "market": "KRX",
                "currency": "KRW",
                "eligible_for_proposal": True,
                "market_data": {"price": "1500000", "source_url": self.SOURCE},
            }
        )

        message = OllamaClient._cash_correction_hint(snapshot, True, None, 0.10)

        self.assertNotIn("000660", message)
        self.assertIn("005930", message)

    def test_a_cash_target_stays_inside_the_concentration_caps(self):
        """The plan variables the user set are absolute.

        Every candidate is KRX now, so the country and currency caps measure one
        thing: how much of the account may be invested at all. A 70% country cap
        is a 30% cash floor. Asking for 15% used to produce a plan this
        validator accepted and the independent risk engine refused, as "KR 비중
        75.00%가 한도를 초과합니다" - about a request the user never made.
        """
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "10000000",
            "overseas_currencies": [],
            "positions": [
                {
                    "pdno": f"0059{index:02d}",
                    "prdt_name": f"종목{index}",
                    "hldg_qty": "0",
                    "evlu_amt": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {"price": "100000", "source_url": self.SOURCE},
                }
                for index in range(20)
            ],
        }
        result = {
            "decision": "review",
            "summary": "원화 예수금 축소",
            "confidence": 0.6,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "request_understanding": {
                "summary": "원화 현금 비중을 15%까지 축소",
                "constraints": [
                    {"kind": "cash_weight", "target": "KRW", "value": 0.15}
                ],
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": f"0059{index:02d}",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 2,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "요청 반영",
                        "source_urls": [self.SOURCE],
                    }
                    for index in range(10)
                ],
            },
        }
        client = OllamaClient(OllamaSettings())
        client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )

        analysis = client.analyze_snapshot(
            snapshot,
            user_request="원화 현금 비중 15퍼센트까지 축소",
            risk_constraints={
                "max_position_weight": 0.10,
                "max_country_weight": 0.70,
                "max_currency_weight": 0.80,
                "min_cash_weight": 0.0,
            },
        )

        analysed = analysis["result"]
        landed = project_account_after_plan(
            snapshot, analysed["proposal"]["allocations"]
        )
        self.assertAlmostEqual(0.30, landed["cash_weight"], places=4)
        self.assertIn("70%", analysed["summary"])
        self.assertIn("계획 변수", analysed["summary"])

    def test_a_class_already_at_its_named_weight_is_not_offered(self):
        # "현금 40%, 개별주 30%" with the stock side already at 30%: the money
        # left must go somewhere else, and offering stocks sent the model back
        # to the one class that was full.
        snapshot = self._snapshot(with_domestic_holding=True)
        snapshot["positions"].append(
            {
                "pdno": "360750",
                "prdt_name": "TIGER 미국S&P500",
                "hldg_qty": "0",
                "evlu_amt": "0",
                "market": "KRX",
                "currency": "KRW",
                "eligible_for_proposal": True,
                "market_data": {"price": "20000", "source_url": self.SOURCE},
            }
        )

        message = OllamaClient._cash_correction_hint(
            snapshot, True, set(), None, {"individual_stocks"}
        )

        self.assertNotIn("005930", message)
        self.assertIn("360750", message)

    def test_raising_cash_still_names_the_holdings_to_sell(self):
        # Selling is the opposite errand: the symbols to name are exactly the
        # ones already in the plan.
        snapshot = self._snapshot(with_domestic_holding=True)

        message = OllamaClient._cash_correction_hint(snapshot, False, {"005930"})

        self.assertIn("005930", message)

    def test_a_fully_used_candidate_list_says_so_instead_of_repeating_itself(self):
        snapshot = self._snapshot(with_domestic_holding=True)

        message = OllamaClient._cash_correction_hint(snapshot, True, {"005930"})

        self.assertIn("이미 모두 선택했습니다", message)
        self.assertNotIn("005930", message)

    def test_an_account_without_a_krx_candidate_says_so(self):
        snapshot = self._snapshot(with_domestic_holding=False)
        snapshot["positions"] = [
            position
            for position in snapshot["positions"]
            if position["market"] != "KRX"
        ]

        self.assertIn(
            "KRX 종목이 없어",
            OllamaClient._cash_correction_hint(snapshot, True),
        )

    def test_an_unreachable_cash_share_does_not_bend_a_requested_weight(self):
        # "S&P 30, 단기채 30, 현금 40" adds up only under the old arithmetic.
        # The named weights are exact requests, so the cash share gives way.
        result = {
            "proposal": {
                "allocations": [
                    {"symbol": "SPY", "target_quantity": 1, "rationale": "S&P"},
                    {"symbol": "BIL", "target_quantity": 1, "rationale": "단기채"},
                ]
            }
        }
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "1000000",
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {"price": "100000"},
                },
                {
                    "pdno": "BIL",
                    "prdt_name": "SPDR Bloomberg 1-3 Month T-Bill ETF",
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {"price": "100000"},
                },
            ],
        }

        OllamaClient._normalize_user_request_quantities(
            result,
            snapshot,
            {
                "target_buckets": [
                    {"bucket": "s_and_p_500", "target_weight": 0.3},
                    {"bucket": "short_term_bond_etf", "target_weight": 0.3},
                ],
                "target_cash_weight": 0.4,
            },
        )

        self.assertEqual(
            {"SPY": 3, "BIL": 3},
            {
                item["symbol"]: item["target_quantity"]
                for item in result["proposal"]["allocations"]
            },
        )


class CandidateCapacityTests(unittest.TestCase):
    """A per-symbol cap limits a whole asset class too.

    With the cap at 10% and two S&P funds on the candidate list, 30% of the
    account cannot be S&P however the shares are arranged. A live run spent all
    eight retries being told its plan was missing a weight no plan could reach,
    then failed with a message blaming the model for the user's own setting.
    """

    SOURCE = "https://apiportal.koreainvestment.com/"

    def _snapshot(self, fund_count):
        funds = [
            ("360750", "TIGER 미국S&P500"),
            ("379800", "KODEX 미국S&P500TR"),
            ("448290", "SOL 미국S&P500"),
            ("449180", "PLUS 미국S&P500"),
        ][:fund_count]
        return {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "10000000",
            "overseas_currencies": [],
            "positions": [
                {
                    "pdno": symbol,
                    "prdt_name": name,
                    "hldg_qty": "0",
                    "evlu_amt": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {"price": "10000", "source_url": self.SOURCE},
                }
                for symbol, name in funds
            ],
        }

    def _declare(self, snapshot, weight, max_position_weight):
        return OllamaClient._declared_request_constraints(
            {
                "request_understanding": {
                    "summary": "s",
                    "constraints": [
                        {
                            "kind": "bucket_weight",
                            "target": "s_and_p_500",
                            "value": weight,
                        }
                    ],
                }
            },
            {
                str(position["pdno"]): position
                for position in snapshot["positions"]
            },
            snapshot,
            {"max_position_weight": max_position_weight},
        )

    def test_a_class_target_is_held_to_what_the_candidates_can_carry(self):
        declared = self._declare(self._snapshot(2), 0.3, 0.1)

        self.assertAlmostEqual(0.2, declared["target_buckets"][0]["target_weight"])
        self.assertAlmostEqual(0.3, declared["target_buckets"][0]["clamped_from"])

    def test_enough_candidates_leave_the_request_alone(self):
        declared = self._declare(self._snapshot(4), 0.3, 0.1)

        self.assertAlmostEqual(0.3, declared["target_buckets"][0]["target_weight"])
        self.assertNotIn("clamped_from", declared["target_buckets"][0])

    def test_no_cap_leaves_the_request_alone(self):
        declared = self._declare(self._snapshot(2), 0.3, 1.0)

        self.assertAlmostEqual(0.3, declared["target_buckets"][0]["target_weight"])

    def test_a_capped_class_gets_enough_holdings_to_reach_its_target(self):
        """One fund cannot be 20% of an account capped at 10% a symbol.

        A live run watched the model swap between the two S&P funds on every
        retry, holding one at a time, and never reach the class weight it had
        been asked for. Filling in a class the request named by name is the
        application's half; which companies to hold is still the model's.
        """
        snapshot = self._snapshot(2)
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": "360750", "target_quantity": 0, "rationale": "S&P"}
                ],
            }
        }

        OllamaClient._normalize_user_request_quantities(
            result, snapshot, self._declare(snapshot, 0.3, 0.1)
        )

        self.assertEqual(
            {"360750", "379800"},
            {item["symbol"] for item in result["proposal"]["allocations"]},
        )

    def test_a_class_already_wide_enough_gains_nothing(self):
        snapshot = self._snapshot(4)
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": "360750", "target_quantity": 0, "rationale": "S&P"},
                    {"symbol": "379800", "target_quantity": 0, "rationale": "S&P"},
                ],
            }
        }

        OllamaClient._normalize_user_request_quantities(
            result, snapshot, self._declare(snapshot, 0.15, 0.1)
        )

        self.assertEqual(2, len(result["proposal"]["allocations"]))

    def test_a_cash_target_says_how_many_holdings_it_needs(self):
        """A live run sent two- and three-holding plans for seven retries.

        Lowering the deposit to 30% of the account means spending 70% of it,
        and a 10% cap lets one symbol take a tenth. Nothing in the rejection
        said how wide the plan had to be, so the model kept guessing.
        """
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "10000000",
            "overseas_currencies": [],
            "positions": [
                {
                    "pdno": f"00593{index}",
                    "prdt_name": f"종목{index}",
                    "hldg_qty": "0",
                    "evlu_amt": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {"price": "100000"},
                }
                for index in range(9)
            ],
        }
        # One share of this is 15% of the account, so the cap rules it out
        # however the plan is arranged and the rejection should not offer it.
        snapshot["positions"].append(
            {
                "pdno": "000660",
                "prdt_name": "비싼종목",
                "hldg_qty": "0",
                "evlu_amt": "0",
                "market": "KRX",
                "currency": "KRW",
                "eligible_for_proposal": True,
                "market_data": {"price": "1500000"},
            }
        )
        declared = OllamaClient._declared_request_constraints(
            {
                "request_understanding": {
                    "summary": "현금 30%",
                    "constraints": [
                        {"kind": "cash_weight", "target": "KRW", "value": 0.3}
                    ],
                }
            },
            {str(item["pdno"]): item for item in snapshot["positions"]},
            snapshot,
            {"max_position_weight": 0.1},
        )

        self.assertEqual(7, declared["minimum_position_count"])

        proposal = {
            "status": "proposed",
            "allocations": [
                {"symbol": "005930", "target_quantity": 10},
                {"symbol": "005931", "target_quantity": 10},
            ],
        }
        with self.assertRaises(OllamaApiError) as caught:
            OllamaClient._validate_user_request_constraints(
                proposal, snapshot, declared
            )

        message = str(caught.exception)
        self.assertIn("7개 이상", message)
        self.assertIn("현재 2개", message)
        # A live run stalled here: the model re-sent the same holdings because
        # the hint kept listing them. Ask for the shortfall, name the spares.
        self.assertIn("5개를 더", message)
        self.assertNotIn("005930", message)
        self.assertNotIn("005931", message)
        self.assertIn("005932", message)
        # Two percentages left the model to work out the amount, and a live run
        # answered with enough symbols but a quarter of the spending.
        self.assertIn("5,000,000원", message)
        self.assertIn("2,000,000원", message)
        self.assertNotIn("000660", message)

    def test_no_cap_asks_for_no_particular_breadth(self):
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "10000000",
            "overseas_currencies": [],
            "positions": [],
        }
        declared = OllamaClient._declared_request_constraints(
            {
                "request_understanding": {
                    "summary": "현금 30%",
                    "constraints": [
                        {"kind": "cash_weight", "target": "KRW", "value": 0.3}
                    ],
                }
            },
            {},
            snapshot,
            {"max_position_weight": 1.0},
        )

        self.assertNotIn("minimum_position_count", declared)

    def test_the_shortfall_names_the_funds_that_could_close_it(self):
        """Repeating the gap is not feedback.

        A live run answered the same request with the same single fund for all
        eight retries, because the rejection told it only that the weight was
        short - never which other candidates were still unpicked.
        """
        snapshot = self._snapshot(4)
        proposal = {
            "status": "proposed",
            "allocations": [{"symbol": "360750", "target_quantity": 100}],
        }

        with self.assertRaises(OllamaApiError) as caught:
            OllamaClient._validate_user_request_constraints(
                proposal,
                snapshot,
                {"target_buckets": [{"bucket": "s_and_p_500", "target_weight": 0.3}]},
            )

        message = str(caught.exception)
        self.assertIn("379800", message)
        self.assertNotIn("360750(", message)

    def test_a_class_with_nothing_left_to_add_says_so(self):
        snapshot = self._snapshot(1)
        proposal = {
            "status": "proposed",
            "allocations": [{"symbol": "360750", "target_quantity": 100}],
        }

        with self.assertRaises(OllamaApiError) as caught:
            OllamaClient._validate_user_request_constraints(
                proposal,
                snapshot,
                {"target_buckets": [{"bucket": "s_and_p_500", "target_weight": 0.3}]},
            )

        self.assertIn("이미 모두 선택했습니다", str(caught.exception))

    def test_the_plan_says_the_cap_lowered_the_target(self):
        snapshot = self._snapshot(2)
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": "360750", "target_quantity": 0, "rationale": "S&P"},
                    {"symbol": "379800", "target_quantity": 0, "rationale": "S&P"},
                ],
            }
        }

        OllamaClient._normalize_user_request_quantities(
            result, snapshot, self._declare(snapshot, 0.3, 0.1)
        )

        rationales = " ".join(
            item["rationale"] for item in result["proposal"]["allocations"]
        )
        self.assertIn("종목 비중 한도", rationales)
        self.assertIn("30%", rationales)


class FullReadbackTests(unittest.TestCase):
    """A plan has to answer the whole request, not the half it read.

    A live run asked for "s&p500 30퍼센트, 단기채 20퍼센트" and the readback came
    back naming only the S&P half. Everything downstream enforces the readback,
    so the missing half was not merely unmet - nothing knew it had been asked
    for, and the plan passed every check.
    """

    SOURCE = "https://apiportal.koreainvestment.com/"

    def _analyze(self, request, constraints):
        result = {
            "decision": "review",
            "summary": "구성했습니다.",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "request_understanding": {
                "summary": request,
                "constraints": list(constraints),
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": "360750",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_quantity": 3,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "S&P",
                        "source_urls": [self.SOURCE],
                    }
                ],
            },
        }
        client = OllamaClient(OllamaSettings())
        client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        snapshot = {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "10000000",
            "overseas_currencies": [],
            "positions": [
                {
                    "pdno": symbol,
                    "prdt_name": name,
                    "hldg_qty": "0",
                    "evlu_amt": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {"price": "1000000", "source_url": self.SOURCE},
                }
                for symbol, name in (
                    ("360750", "TIGER 미국S&P500"),
                    ("153130", "KODEX 단기채권"),
                )
            ],
        }
        return client.analyze_snapshot(
            snapshot, user_request=request, proposal_required=True
        )

    REQUEST = "s&p500 30퍼센트, 단기채 20퍼센트로 맞춰줘"

    def test_a_readback_that_drops_an_asset_class_is_sent_back(self):
        with self.assertRaises(OllamaApiError) as caught:
            self._analyze(
                self.REQUEST,
                [{"kind": "bucket_weight", "target": "s_and_p_500", "value": 0.3}],
            )

        self.assertIn("단기채", str(caught.exception))

    def test_the_rejection_says_where_to_put_the_missing_condition(self):
        with self.assertRaises(OllamaApiError) as caught:
            self._analyze(
                self.REQUEST,
                [{"kind": "bucket_weight", "target": "s_and_p_500", "value": 0.3}],
            )

        self.assertIn("request_understanding.constraints", str(caught.exception))

    def test_a_readback_covering_both_passes(self):
        analysis = self._analyze(
            self.REQUEST,
            [
                {"kind": "bucket_weight", "target": "s_and_p_500", "value": 0.3},
                {"kind": "bucket_weight", "target": "short_term_bond_etf", "value": 0.2},
            ],
        )

        self.assertEqual(
            "proposed", analysis["result"]["proposal"]["status"]
        )

    def test_a_different_value_is_interpretation_not_omission(self):
        # The model read the same two classes and sized one differently. Its
        # reading is what gets enforced; only a missing one is sent back.
        analysis = self._analyze(
            self.REQUEST,
            [
                {"kind": "bucket_weight", "target": "s_and_p_500", "value": 0.25},
                {"kind": "bucket_weight", "target": "short_term_bond_etf", "value": 0.2},
            ],
        )

        self.assertEqual(
            "proposed", analysis["result"]["proposal"]["status"]
        )

    def test_a_dropped_cash_share_is_sent_back_too(self):
        with self.assertRaises(OllamaApiError) as caught:
            self._analyze(
                "s&p500 30퍼센트, 현금 70퍼센트로 맞춰줘",
                [{"kind": "bucket_weight", "target": "s_and_p_500", "value": 0.3}],
            )

        self.assertIn("현금", str(caught.exception))


class DomesticOnlyOrderTests(unittest.TestCase):
    """Every order settles from the 원화 예수금, so every order is a KRX order.

    A paper overseas order is funded by the broker's own per-currency buying
    power: buying one cannot spend the deposit and selling one cannot pay back
    into it. Won and overseas holdings are two pools with no route between them,
    which left a whole class of requests unreachable - an account holding 74% of
    itself in won could not put any of it into an overseas position, at any
    quantity. Overseas exposure is offered as KRX-listed funds instead.
    """

    SOURCE = "https://apiportal.koreainvestment.com/"

    def _snapshot(self):
        return {
            "environment": "paper",
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "8000000",
            "overseas_currencies": [],
            "positions": [
                {
                    "pdno": "AAPL",
                    "prdt_name": "Apple",
                    "hldg_qty": "4",
                    "evlu_amt": "2000000",
                    "market": "NASD",
                    "currency": "USD",
                    "market_data": {
                        "price": "350",
                        "base_price": "500000",
                        "source_url": self.SOURCE,
                    },
                },
                {
                    "pdno": "360750",
                    "prdt_name": "TIGER 미국S&P500",
                    "hldg_qty": "0",
                    "evlu_amt": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "eligible_for_proposal": True,
                    "market_data": {"price": "500000", "source_url": self.SOURCE},
                },
            ],
        }

    def _analyze(self, quantities, user_request="", constraints=()):
        result = {
            "decision": "review",
            "summary": "재조정",
            "confidence": 0.6,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "request_understanding": {
                "summary": user_request,
                "constraints": list(constraints),
            },
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {
                        "symbol": symbol,
                        "market": "NASD" if symbol == "AAPL" else "KRX",
                        "currency": "USD" if symbol == "AAPL" else "KRW",
                        "target_quantity": quantity,
                        "max_price_deviation_rate": 0.05,
                        "rationale": "제안",
                        "source_urls": [self.SOURCE],
                    }
                    for symbol, quantity in quantities.items()
                ],
            },
        }
        client = OllamaClient(OllamaSettings())
        client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        analysis = client.analyze_snapshot(
            self._snapshot(),
            risk_constraints={
                "max_position_weight": 1.0,
                "max_country_weight": 1.0,
                "max_currency_weight": 1.0,
                "min_cash_weight": 0.0,
            },
            user_request=user_request,
            proposal_required=True,
        )
        return {
            item["symbol"]: item
            for item in analysis["result"]["proposal"]["allocations"]
        }

    def test_an_overseas_symbol_cannot_appear_in_a_plan(self):
        # It is not pinned at its current quantity any more. It is not a
        # candidate at all, so naming it is refused like any unknown symbol -
        # which is the point: refusing needs no sizing step to remember.
        with self.assertRaises(OllamaApiError) as caught:
            self._analyze({"AAPL": 9, "360750": 4})

        self.assertIn("AAPL", str(caught.exception))

    def test_selling_an_overseas_holding_is_refused_the_same_way(self):
        # Selling AAPL credits a USD balance, not the 원화 예수금.
        with self.assertRaises(OllamaApiError) as caught:
            self._analyze({"AAPL": 0, "360750": 4})

        self.assertIn("AAPL", str(caught.exception))

    def test_an_untradeable_holding_still_counts_as_account_value(self):
        """Hidden from the planner is not the same as written off.

        AAPL is 2,000,000 of this 10,000,000 account. Measuring weights against
        only what the planner can trade would inflate every one of them by the
        share it cannot see, so the total it divides by is the whole account.
        """
        allocations = self._analyze(
            {"360750": 1},
            user_request="현금 비중 30%로 맞춰줘",
            constraints=[{"kind": "cash_weight", "target": "KRW", "value": 0.3}],
        )

        # 8,000,000 of deposit against the whole 10,000,000 is 80%. Reaching 30%
        # means spending 5,000,000, which is 10 shares at 500,000.
        self.assertEqual(10, allocations["360750"]["target_quantity"])

    def test_a_plan_over_the_account_budget_is_cut_back(self):
        allocations = self._analyze({"360750": 30})

        self.assertLess(allocations["360750"]["target_quantity"], 30)

class KrxFundNameTests(unittest.TestCase):
    """A KRX-listed fund is named after its sponsor, not with the word "ETF".

    Sorting by that word put every domestic fund in the individual-stock bucket,
    which is where a request like "개별주 20%" would have counted it.
    """

    def _bucket(self, symbol, name):
        return OllamaClient._allocation_bucket(symbol, {"prdt_name": name})

    def test_a_domestic_s_and_p_fund_lands_in_the_s_and_p_bucket(self):
        self.assertEqual("s_and_p_500", self._bucket("360750", "TIGER 미국S&P500"))
        self.assertEqual("s_and_p_500", self._bucket("379800", "KODEX 미국S&P500TR"))

    def test_a_domestic_short_term_bond_fund_lands_in_its_bucket(self):
        self.assertEqual("short_term_bond_etf", self._bucket("153130", "KODEX 단기채권"))

    def test_another_domestic_fund_is_a_fund_not_a_stock(self):
        self.assertEqual("other_etf", self._bucket("069500", "KODEX 200"))
        self.assertEqual("other_etf", self._bucket("133690", "TIGER 미국나스닥100"))

    def test_a_company_is_still_an_individual_stock(self):
        self.assertEqual("individual_stocks", self._bucket("005930", "삼성전자"))
        self.assertEqual("individual_stocks", self._bucket("AAPL", "Apple"))

    def test_the_model_is_told_a_domestic_fund_is_a_fund(self):
        compacted = OllamaClient._compact_account_snapshot(
            {"total_evaluation_amount": "1000000"},
            {
                "133690": {
                    "pdno": "133690",
                    "prdt_name": "TIGER 미국나스닥100",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "20000"},
                }
            },
        )
        columns = compacted["position_columns"]

        self.assertEqual(
            "ETF",
            compacted["position_rows"][0][columns.index("instrument_kind")],
        )


class SpendingCapTests(unittest.TestCase):
    """What the plan is allowed to spend, and out of which pocket.

    Two separate rules were folded into one budget of
    `총자산 x (1 - min_cash_weight)`. Total assets are the holdings the account
    has plus its cash, so the first half of that is a real rule: buy no more
    than the cash on hand. The `min_cash_weight` half is not, because it is a
    statement about the 원화 예수금 and only KRX orders draw on that.
    """

    def _size(self, snapshot, quantities, min_cash_weight=0.0):
        result = {
            "proposal": {
                "status": "proposed",
                "allocations": [
                    {"symbol": symbol, "target_quantity": quantity, "rationale": ""}
                    for symbol, quantity in quantities.items()
                ],
            }
        }
        OllamaClient._normalize_proposal_quantities(
            result,
            snapshot,
            {
                "max_position_weight": 1.0,
                "max_country_weight": 1.0,
                "max_currency_weight": 1.0,
                "min_cash_weight": min_cash_weight,
            },
        )
        return {
            item["symbol"]: item["target_quantity"]
            for item in result["proposal"]["allocations"]
        }

    def _snapshot(self, *, krw_cash, foreign_cash=0, held_overseas=0):
        total = krw_cash + foreign_cash + held_overseas * 1000000
        return {
            "environment": "paper",
            "total_evaluation_amount": str(total),
            "cash_evaluation_amount": str(krw_cash + foreign_cash),
            "overseas_currencies": (
                [{"currency": "USD", "krw_amount": str(foreign_cash)}]
                if foreign_cash
                else []
            ),
            "positions": [
                {
                    "pdno": "SPY",
                    "prdt_name": "SPDR S&P 500 ETF",
                    "hldg_qty": str(held_overseas),
                    "evlu_amt": str(held_overseas * 1000000),
                    "market": "AMEX",
                    "currency": "USD",
                    "market_data": {"price": "700", "base_price": "1000000"},
                },
                {
                    "pdno": "005930",
                    "prdt_name": "삼성전자",
                    "hldg_qty": "0",
                    "evlu_amt": "0",
                    "market": "KRX",
                    "currency": "KRW",
                    "market_data": {"price": "500000"},
                },
            ],
        }

    def test_the_plan_may_not_buy_more_than_the_cash_on_hand(self):
        # 8,000,000 of deposit and 2,000,000 already held is a 10,000,000
        # account, so 10,000,000 of holdings is the ceiling however it is split.
        snapshot = self._snapshot(krw_cash=8000000, held_overseas=2)

        quantities = self._size(snapshot, {"SPY": 2, "005930": 20})

        self.assertEqual({"SPY": 1, "005930": 16}, quantities)
        self.assertLessEqual(
            quantities["SPY"] * 1000000 + quantities["005930"] * 500000, 10000000
        )

    def test_a_foreign_balance_cannot_pay_for_a_domestic_order(self):
        """5,000,000 sitting in USD is an asset, not won.

        Charging a KRX order against the whole cash line let a plan spend a
        balance the paper environment will not convert, and the deposit would
        have gone negative on the fill.
        """
        snapshot = self._snapshot(krw_cash=2000000, foreign_cash=5000000, held_overseas=3)

        quantities = self._size(snapshot, {"SPY": 3, "005930": 10})

        self.assertEqual(4, quantities["005930"])
        self.assertLessEqual(quantities["005930"] * 500000, 2000000)

    def test_a_cash_floor_no_longer_blocks_buying_that_never_touches_it(self):
        # The floor is about the 원화 예수금. Six overseas shares leave all
        # 8,000,000 of it in place and raise the account to 16,000,000, which is
        # 50% cash - comfortably above a 30% floor the old budget refused.
        snapshot = self._snapshot(krw_cash=8000000, held_overseas=2)

        quantities = self._size(snapshot, {"SPY": 8}, min_cash_weight=0.3)

        self.assertEqual(8, quantities["SPY"])
        self.assertGreaterEqual(
            project_account_after_plan(
                snapshot, [{"symbol": "SPY", "target_quantity": 8}]
            )["cash_weight"],
            0.3,
        )

    def test_a_cash_floor_still_holds_back_domestic_buying(self):
        # Domestic buying is what spends the deposit, so the floor lands there:
        # 8,000,000 - 0.3 x 10,000,000 leaves 5,000,000 to spend, or 10 shares.
        snapshot = self._snapshot(krw_cash=8000000, held_overseas=2)

        quantities = self._size(snapshot, {"005930": 16}, min_cash_weight=0.3)

        self.assertEqual(10, quantities["005930"])
        self.assertAlmostEqual(
            0.30,
            project_account_after_plan(
                snapshot, [{"symbol": "005930", "target_quantity": 10}]
            )["cash_weight"],
            places=4,
        )


class WholeCashLineTests(unittest.TestCase):
    """A currency holding all the cash is the cash line, not a slice of it.

    Live runs against qwen3:8b read "원화 현금 예수금 비중 30퍼센트까지 축소" as a
    KRW-scoped constraint, which is correct. Routing it to the currency check
    alone left the request verified but never acted on: the model returned an
    unchanged plan five times in a row and nothing corrected it, because the
    sizing that moves a plan toward a cash share only reads the undivided line.
    """

    def _declare(self, snapshot, **item):
        return OllamaClient._declared_request_constraints(
            {"request_understanding": {"summary": "s", "constraints": [item]}},
            {},
            snapshot,
            {},
        )

    def _snapshot(self, overseas):
        return {
            "total_evaluation_amount": "10000000",
            "cash_evaluation_amount": "8000000",
            "overseas_currencies": overseas,
            "positions": [],
        }

    def test_a_won_request_against_won_only_cash_reaches_the_sizing(self):
        declared = self._declare(
            self._snapshot([]), kind="cash_weight", target="KRW", value=0.3
        )

        self.assertEqual({"target_cash_weight": 0.3}, declared)

    def test_a_direction_survives_the_same_absorption(self):
        declared = self._declare(
            self._snapshot([]), kind="max_cash_weight", target="KRW", value=0.3
        )

        self.assertEqual({"maximum_cash_weight": 0.3}, declared)

    def test_a_split_account_keeps_the_currency_scope(self):
        # Here KRW is only part of the cash, so widening it would enforce a
        # share of the dollar deposit that nobody asked about.
        declared = self._declare(
            self._snapshot([{"currency": "USD", "krw_amount": "1400000"}]),
            kind="cash_weight",
            target="KRW",
            value=0.3,
        )

        self.assertEqual(
            [{"currency": "KRW", "target": 0.3}], declared["currency_cash_bounds"]
        )
        self.assertNotIn("target_cash_weight", declared)

    def test_a_minor_currency_never_absorbs_the_whole_line(self):
        declared = self._declare(
            self._snapshot([{"currency": "USD", "krw_amount": "1400000"}]),
            kind="max_cash_weight",
            target="USD",
            value=0.1,
        )

        self.assertEqual(
            [{"currency": "USD", "maximum": 0.1}], declared["currency_cash_bounds"]
        )
        self.assertNotIn("maximum_cash_weight", declared)


if __name__ == "__main__":
    unittest.main()
