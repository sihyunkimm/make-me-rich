import json
import unittest
from threading import Event
from unittest.mock import MagicMock, Mock, patch

from make_me_rich.config import OllamaSettings
from make_me_rich.ollama_client import (
    ANALYSIS_SCHEMA,
    OllamaApiError,
    OllamaClient,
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
        self.assertEqual(2048, payload["options"]["num_predict"])
        self.assertIn("proposal_required가 false인 분석", instructions)
        self.assertIn("현금 100% 배분", instructions)
        self.assertEqual(1, analysis_input["account_snapshot"]["id"])
        self.assertEqual("rebalance", analysis_input["analysis_mode"])
        self.assertIsNotNone(analysis_input["research_context"])
        self.assertEqual("hold", analysis["result"]["decision"])
        self.assertEqual("2026-07-04T00:00:00Z", analysis["response_id"])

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

    def test_ollama_timeout_is_classified_as_transient(self):
        with (
            patch("make_me_rich.ollama_client.urlopen", side_effect=TimeoutError("timed out")),
            self.assertRaisesRegex(OllamaTransientError, "Ollama 응답"),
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

    def test_user_request_bucket_weights_are_validated(self):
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

        with self.assertRaisesRegex(OllamaApiError, "S&P 500 목표 비중"):
            self.client.analyze_snapshot(
                snapshot,
                user_request=request,
                proposal_required=True,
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

        with self.assertRaisesRegex(OllamaApiError, "개별주 목표 비중"):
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

    def test_rejects_ai_claim_that_risk_constraints_are_violated(self):
        result = {
            "decision": "review",
            "summary": (
                "삼성전자가 전체 자산의 100%이며 리스크 제약 조건에 위배됩니다."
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

        with self.assertRaisesRegex(OllamaApiError, "리스크 제약 위반 여부"):
            self.client._validate_analysis_result(result, snapshot)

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
