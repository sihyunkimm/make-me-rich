import json
import unittest
from unittest.mock import Mock, patch

from make_me_rich.config import OllamaSettings
from make_me_rich.ollama_client import (
    OllamaApiError,
    OllamaClient,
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
        return {"status": "none", "cash_weight": 0, "allocations": []}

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
        self.assertEqual(8192, payload["options"]["num_ctx"])
        self.assertIn("hold도 유효한 최종 운용 결정", instructions)
        self.assertIn("현금 100% 배분", instructions)
        self.assertEqual(1, analysis_input["account_snapshot"]["id"])
        self.assertEqual("rebalance", analysis_input["analysis_mode"])
        self.assertIsNotNone(analysis_input["research_context"])
        self.assertEqual("hold", analysis["result"]["decision"])
        self.assertEqual("2026-07-04T00:00:00Z", analysis["response_id"])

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

    def test_etf_cash_request_is_sent_as_a_fixed_allocation_template(self):
        result = {
            "decision": "review",
            "summary": "template",
            "confidence": 0.5,
            "observations": [],
            "risks": [],
            "data_gaps": [],
            "proposal": {
                "status": "proposed",
                "cash_weight": 0,
                "allocations": [
                    {
                        "symbol": symbol,
                        "market": market,
                        "currency": "USD",
                        "target_weight": weight,
                        "rationale": "quote",
                        "source_urls": ["https://example.com/quote"],
                    }
                    for symbol, market, weight in [
                        ("SPY", "AMEX", 0.5),
                        ("SGOV", "AMEX", 0.2),
                        ("AAPL", "NASD", 0.1),
                        ("MSFT", "NASD", 0.1),
                        ("NVDA", "NASD", 0.1),
                    ]
                ],
            },
        }
        self.client._request_json = Mock(
            return_value={
                "model": "qwen3:8b",
                "message": {"role": "assistant", "content": json.dumps(result)},
            }
        )
        positions = [
            {
                "pdno": symbol,
                "hldg_qty": "0",
                "eligible_for_proposal": True,
                "market": market,
                "currency": "USD",
                "market_data": {"source_url": "https://example.com/quote"},
            }
            for symbol, market in [
                ("SPY", "AMEX"),
                ("SGOV", "AMEX"),
                ("AAPL", "NASD"),
                ("MSFT", "NASD"),
                ("NVDA", "NASD"),
            ]
        ]

        self.client.analyze_snapshot(
            {"positions": positions},
            user_request=(
                "s&p 500 50%, 현금 비중 20퍼센트로 하되 현금 비중은 단기채 etf로 하고, "
                "나머지 30퍼센트는 개별주들로 구성해줘. 개별주는 각 종목을 최대 10퍼센트로 해."
            ),
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["messages"][1]["content"])
        self.assertEqual(
            {
                "kind": "allocation_template",
                "cash_weight": 0.0,
                "fixed_allocations": [
                    {"symbol": "SPY", "target_weight": 0.5},
                    {"symbol": "SGOV", "target_weight": 0.2},
                ],
                "individual_stock_total_weight": 0.3,
                "max_individual_stock_weight": 0.1,
                "instructions": [
                    "The requested cash allocation is represented by SGOV, not cash_weight.",
                    "Use the remaining allocation only for individual stocks.",
                ],
            },
            analysis_input["user_request_guidance"],
        )

    def test_etf_cash_template_rejects_a_large_individual_stock(self):
        guidance = {
            "cash_weight": 0.0,
            "fixed_allocations": [
                {"symbol": "SPY", "target_weight": 0.5},
                {"symbol": "SGOV", "target_weight": 0.2},
            ],
            "individual_stock_total_weight": 0.3,
            "max_individual_stock_weight": 0.1,
        }
        proposal = {
            "status": "proposed",
            "cash_weight": 0,
            "allocations": [
                {"symbol": "SPY", "target_weight": 0.5},
                {"symbol": "SGOV", "target_weight": 0.2},
                {"symbol": "AAPL", "target_weight": 0.2},
                {"symbol": "MSFT", "target_weight": 0.1},
            ],
        }

        with self.assertRaisesRegex(OllamaApiError, "개별주 한 종목"):
            self.client._validate_user_request_guidance(proposal, guidance)

    def test_etf_cash_template_rejects_a_missing_proposal(self):
        guidance = {
            "cash_weight": 0.0,
            "fixed_allocations": [],
            "individual_stock_total_weight": 0.0,
            "max_individual_stock_weight": 0.1,
        }

        with self.assertRaisesRegex(OllamaApiError, "목표 포트폴리오 제안"):
            self.client._validate_user_request_guidance(self.empty_proposal(), guidance)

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
        self.assertEqual(["SPY"], analysis_input["allowed_proposal_symbols"])
        self.assertEqual(
            [{"symbol": "SPY", "market": "AMEX", "currency": "USD"}],
            analysis_input["allowed_proposal_instruments"],
        )
        self.assertEqual(constraints, analysis_input["risk_constraints"])
        self.assertIn("첫 목표 포트폴리오", payload["messages"][0]["content"])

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
                "cash_weight": 0.9,
                "allocations": [
                    {
                        "symbol": "005930",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_weight": 0.1,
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
                "cash_weight": 0.9,
                "allocations": [
                    {
                        "symbol": "UNKNOWN",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_weight": 0.1,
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
                "cash_weight": 0.9,
                "allocations": [
                    {
                        "symbol": "AAPL",
                        "market": "NASD",
                        "currency": "USD",
                        "target_weight": 0.1,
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
                "cash_weight": 0.9,
                "allocations": [
                    {
                        "symbol": "005930",
                        "market": "KRX",
                        "currency": "KRW",
                        "target_weight": 0.1,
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
