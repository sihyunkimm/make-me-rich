import json
import unittest
from unittest.mock import Mock

from make_me_rich.config import OpenAISettings
from make_me_rich.openai_client import OpenAIApiError, OpenAIClient


class OpenAIClientTests(unittest.TestCase):
    def setUp(self):
        self.client = OpenAIClient(OpenAISettings("test-key", "gpt-5.4-mini"))

    def test_structured_analysis_is_parsed(self):
        result = {
            "decision": "hold",
            "summary": "시장 데이터가 없습니다.",
            "confidence": 0.9,
            "observations": [],
            "risks": [],
            "data_gaps": ["시장 데이터"],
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
        }

        with self.assertRaisesRegex(OpenAIApiError, "observations"):
            self.client._validate_analysis_result(result)


if __name__ == "__main__":
    unittest.main()
