import json
import unittest
from unittest.mock import Mock

from make_me_rich.config import OpenAISettings
from make_me_rich.openai_client import OpenAIApiError, OpenAIClient


class OpenAIClientTests(unittest.TestCase):
    def setUp(self):
        self.client = OpenAIClient(OpenAISettings("test-key", "gpt-5.4-mini"))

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
                "id": "resp_test",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(result)}],
                    }
                ],
            }
        )

        analysis = self.client.analyze_snapshot(
            {"id": 1, "positions": []},
            {"captured_at": "2026-07-01T09:00:00+09:00", "items": []},
        )

        payload = self.client._request_json.call_args.args[0]
        analysis_input = json.loads(payload["input"])
        self.assertFalse(payload["store"])
        self.assertEqual("json_schema", payload["text"]["format"]["type"])
        self.assertEqual(1, analysis_input["account_snapshot"]["id"])
        self.assertIsNotNone(analysis_input["research_context"])
        self.assertEqual("hold", analysis["result"]["decision"])

    def test_missing_output_text_is_rejected(self):
        with self.assertRaisesRegex(OpenAIApiError, "분석 텍스트"):
            self.client._extract_output_text({"output": []})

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
                "id": "resp_test",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "output_text", "text": json.dumps(result)}],
                    }
                ],
            }
        )

        with self.assertRaisesRegex(OpenAIApiError, "confidence"):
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

        with self.assertRaisesRegex(OpenAIApiError, "observations"):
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

        with self.assertRaisesRegex(OpenAIApiError, "투자 후보"):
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


if __name__ == "__main__":
    unittest.main()
