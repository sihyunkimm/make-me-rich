from __future__ import annotations

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from make_me_rich.config import OpenAISettings


class OpenAIApiError(RuntimeError):
    pass


ANALYSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["hold", "review"]},
        "summary": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "observations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "detail": {"type": "string"},
                },
                "required": ["title", "detail"],
                "additionalProperties": False,
            },
        },
        "risks": {"type": "array", "items": {"type": "string"}},
        "data_gaps": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["decision", "summary", "confidence", "observations", "risks", "data_gaps"],
    "additionalProperties": False,
}


class OpenAIClient:
    def __init__(self, settings: OpenAISettings) -> None:
        self.settings = settings

    def analyze_snapshot(
        self,
        snapshot: dict[str, Any],
        research_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        analysis_input = {
            "account_snapshot": snapshot,
            "research_context": research_context,
        }
        response = self._request_json(
            {
                "model": self.settings.model,
                "store": False,
                "instructions": (
                    "당신은 읽기 전용 포트폴리오 리스크 분석가다. 제공된 계좌 스냅샷만 사용한다. "
                    "자료에 없는 시장 상황, 뉴스, 가격 전망을 만들지 않는다. 주문이나 매수·매도 지시를 "
                    "생성하지 않는다. 데이터가 부족하면 decision을 hold로 하고 data_gaps에 명시한다. "
                    "연구 항목은 source가 명시된 내용만 근거로 사용하고 사실과 요약을 구분한다. "
                    "결과는 한국어로 작성한다."
                ),
                "input": json.dumps(analysis_input, ensure_ascii=False),
                "text": {
                    "format": {
                        "type": "json_schema",
                        "name": "portfolio_shadow_analysis",
                        "strict": True,
                        "schema": ANALYSIS_SCHEMA,
                    }
                },
            }
        )
        text = self._extract_output_text(response)
        try:
            result = json.loads(text)
        except json.JSONDecodeError as exc:
            raise OpenAIApiError("OpenAI가 유효한 분석 JSON을 반환하지 않았습니다.") from exc
        self._validate_analysis_result(result)
        return {"response_id": response.get("id"), "model": self.settings.model, "result": result}

    @staticmethod
    def _validate_analysis_result(result: Any) -> None:
        if not isinstance(result, dict):
            raise OpenAIApiError("OpenAI 분석 결과가 객체가 아닙니다.")
        if result.get("decision") not in {"hold", "review"}:
            raise OpenAIApiError("OpenAI 분석 decision 값이 올바르지 않습니다.")
        if not isinstance(result.get("summary"), str):
            raise OpenAIApiError("OpenAI 분석 summary 값이 문자열이 아닙니다.")

        confidence = result.get("confidence")
        if (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not 0 <= confidence <= 1
        ):
            raise OpenAIApiError("OpenAI 분석 confidence 값은 0과 1 사이여야 합니다.")

        observations = result.get("observations")
        if not isinstance(observations, list) or any(
            not isinstance(item, dict)
            or not isinstance(item.get("title"), str)
            or not isinstance(item.get("detail"), str)
            for item in observations
        ):
            raise OpenAIApiError("OpenAI 분석 observations 형식이 올바르지 않습니다.")

        for field in ("risks", "data_gaps"):
            values = result.get(field)
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                raise OpenAIApiError(f"OpenAI 분석 {field} 형식이 올바르지 않습니다.")

    @staticmethod
    def _extract_output_text(response: dict[str, Any]) -> str:
        for output in response.get("output") or []:
            if output.get("type") != "message":
                continue
            for content in output.get("content") or []:
                if content.get("type") == "output_text" and content.get("text"):
                    return str(content["text"])
                if content.get("type") == "refusal":
                    raise OpenAIApiError(f"OpenAI 분석 거부: {content.get('refusal', '사유 없음')}")
        raise OpenAIApiError("OpenAI 응답에 분석 텍스트가 없습니다.")

    def _request_json(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = Request(
            "https://api.openai.com/v1/responses",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.settings.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=60) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8"))
                message = detail.get("error", {}).get("message") or "HTTP 오류"
            except (UnicodeDecodeError, json.JSONDecodeError):
                message = "HTTP 오류"
            raise OpenAIApiError(f"OpenAI API HTTP {exc.code}: {message}") from exc
        except URLError as exc:
            raise OpenAIApiError(f"OpenAI API에 연결할 수 없습니다: {exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise OpenAIApiError("OpenAI API가 유효한 JSON을 반환하지 않았습니다.") from exc
