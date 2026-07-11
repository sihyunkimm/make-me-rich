from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from make_me_rich.config import OllamaSettings


class OllamaApiError(RuntimeError):
    pass


def ensure_ollama_running(
    settings: OllamaSettings, *, timeout_seconds: float = 20.0
) -> bool:
    if _ollama_is_ready(settings):
        return False

    executable = shutil.which("ollama")
    if not executable and os.name == "nt":
        local_app_data = os.getenv("LOCALAPPDATA")
        candidate = (
            Path(local_app_data) / "Programs" / "Ollama" / "ollama.exe"
            if local_app_data
            else None
        )
        if candidate and candidate.exists():
            executable = str(candidate)
    if not executable:
        raise OllamaApiError(
            "Ollama가 설치되어 있지 않아요. Ollama를 설치한 뒤 다시 시도해 주세요."
        )

    environment = os.environ.copy()
    environment["OLLAMA_HOST"] = settings.base_url.removeprefix("http://")
    try:
        process = subprocess.Popen(
            [executable, "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=environment,
            creationflags=(
                getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            ),
        )
    except OSError as exc:
        raise OllamaApiError(
            "Ollama 실행 파일을 시작하지 못했어요. 설치 상태를 확인해 주세요."
        ) from exc
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if _ollama_is_ready(settings):
            return True
        if process.poll() is not None:
            raise OllamaApiError(
                "Ollama를 시작하지 못했어요. Ollama 설치 상태를 확인해 주세요."
            )
        time.sleep(0.5)
    raise OllamaApiError(
        "Ollama를 시작했지만 응답이 없어요. 잠시 후 다시 시도해 주세요."
    )


def _ollama_is_ready(settings: OllamaSettings) -> bool:
    request = Request(f"{settings.base_url}/api/tags", method="GET")
    try:
        with urlopen(request, timeout=1) as response:
            return 200 <= int(response.status) < 300
    except (HTTPError, URLError, OSError):
        return False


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
        "proposal": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["none", "proposed"]},
                "cash_weight": {"type": "number", "minimum": 0, "maximum": 1},
                "allocations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "symbol": {"type": "string"},
                            "market": {"type": "string"},
                            "currency": {"type": "string"},
                            "target_weight": {
                                "type": "number",
                                "minimum": 0,
                                "maximum": 1,
                            },
                            "rationale": {"type": "string"},
                            "source_urls": {
                                "type": "array",
                                "items": {"type": "string"},
                            },
                        },
                        "required": [
                            "symbol",
                            "market",
                            "currency",
                            "target_weight",
                            "rationale",
                            "source_urls",
                        ],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["status", "cash_weight", "allocations"],
            "additionalProperties": False,
        },
    },
    "required": [
        "decision",
        "summary",
        "confidence",
        "observations",
        "risks",
        "data_gaps",
        "proposal",
    ],
    "additionalProperties": False,
}


class OllamaClient:
    def __init__(self, settings: OllamaSettings) -> None:
        self.settings = settings

    def analyze_snapshot(
        self,
        snapshot: dict[str, Any],
        research_context: dict[str, Any] | None = None,
        risk_constraints: dict[str, Any] | None = None,
        risk_feedback: list[dict[str, str]] | None = None,
        user_request: str = "",
        format_feedback: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        held_positions = [
            position
            for position in snapshot.get("positions") or []
            if float(position.get("hldg_qty") or 0) != 0
        ]
        eligible_candidates = [
            position
            for position in snapshot.get("positions") or []
            if position.get("eligible_for_proposal") is True
        ]
        analysis_mode = (
            "initial_portfolio"
            if not held_positions and eligible_candidates
            else "rebalance"
        )
        allowed_positions = {
            str(position.get("pdno") or ""): position
            for position in [*held_positions, *eligible_candidates]
            if position.get("pdno")
        }
        allowed_proposal_symbols = sorted(allowed_positions)
        allowed_proposal_instruments = [
            {
                "symbol": symbol,
                "market": str(position.get("market") or ""),
                "currency": str(position.get("currency") or ""),
            }
            for symbol, position in sorted(allowed_positions.items())
        ]
        user_request_guidance = self._build_user_request_guidance(
            user_request, set(allowed_positions)
        )
        analysis_input = {
            "analysis_mode": analysis_mode,
            "allowed_proposal_symbols": allowed_proposal_symbols,
            "allowed_proposal_instruments": allowed_proposal_instruments,
            "account_snapshot": snapshot,
            "research_context": research_context,
            "risk_constraints": risk_constraints,
            "risk_feedback": risk_feedback,
            "user_request": user_request,
            "user_request_guidance": user_request_guidance,
            "format_feedback": format_feedback,
        }
        instructions = (
                    "당신은 읽기 전용 포트폴리오 리스크 분석가다. 제공된 계좌 스냅샷만 사용한다. "
                    "자료에 없는 시장 상황, 뉴스, 가격 전망을 만들지 않는다. 주문이나 매수·매도 지시를 "
                    "생성하지 않는다. hold도 유효한 최종 운용 결정이며 항상 hold 또는 review 중 하나를 "
                    "결정한다. 보유 주식이 없으면 이를 포지션 부재가 아니라 현금 100% 배분으로 해석한다. "
                    "analysis_mode가 initial_portfolio이면 보유 종목이 없다는 이유만으로 hold하지 않는다. "
                    "후보 종목별 시세와 출처가 있으면 risk_constraints를 지키는 첫 목표 포트폴리오를 구성하고 "
                    "decision을 review, proposal.status를 proposed로 작성한다. 현금 계좌의 신규 목표 비중 합계는 "
                    "max_daily_turnover를 넘지 않는다. 근거가 실제로 부족할 때만 현금 배분 유지 여부를 판단해 "
                    "decision을 hold로 하고 data_gaps에 명시한다. "
                    "연구 항목은 source가 명시된 내용만 근거로 사용하고 사실과 요약을 구분한다. "
                    "충분한 근거가 있을 때만 현재 보유 종목 또는 eligible_for_proposal이 true인 "
                    "후보 종목에 한정한 목표 비중을 proposal로 제안한다. 입력에 없는 종목을 추가하지 "
                    "않으며 각 제안은 입력에 있는 source URL을 근거로 포함한다. "
                    "제안이 없으면 proposal.status를 none, allocations를 빈 배열로 작성한다. "
                    "risk_feedback이 있으면 이전 제안이 사전 검사에서 막힌 이유다. 같은 위반을 반복하지 말고 "
                    "risk_constraints 안에서 목표 비중과 현금 비중을 수정한 새 제안을 작성한다. "
                    "proposal은 주문이 아니며 매수·매도 수량이나 주문 유형을 생성하지 않는다. "
                    "결과는 한국어로 작성한다."
        )
        instructions += (
            " Respect user_request only when it does not conflict with account data, "
            "research context, or risk constraints. If format_feedback is present, "
            "correct the listed error and return the complete JSON response again. "
            "Each allocation.symbol must exactly match allowed_proposal_symbols. "
            "Copy each allocation's symbol, market, and currency exactly from "
            "allowed_proposal_instruments; do not infer or change its market or currency. "
            "Never put cash, deposits, settlement products, or any symbol outside that "
            "list in allocations; express uninvested money through cash_weight instead."
        )
        if user_request_guidance:
            instructions += (
                " user_request_guidance is a hard allocation template parsed from the "
                "user's request. When it is present, return a review/proposed portfolio "
                "that matches every fixed allocation, cash_weight, and individual-stock "
                "limit in it. A short-term Treasury ETF allocation is invested money, "
                "not cash_weight."
            )
        response = self._request_json(
            {
                "model": self.settings.model,
                "stream": False,
                "think": False,
                "format": ANALYSIS_SCHEMA,
                "messages": [
                    {"role": "system", "content": instructions},
                    {
                        "role": "user",
                        "content": json.dumps(analysis_input, ensure_ascii=False),
                    },
                ],
                "options": {
                    "temperature": 0,
                    "num_ctx": self.settings.context_length,
                },
            }
        )
        text = self._extract_output_text(response)
        try:
            result = json.loads(text)
        except json.JSONDecodeError as exc:
            raise OllamaApiError("Ollama가 유효한 분석 JSON을 반환하지 않았습니다.") from exc
        self._validate_analysis_result(
            result, snapshot, research_context, user_request_guidance
        )
        response_id = response.get("created_at") or response.get("model")
        return {"response_id": response_id, "model": self.settings.model, "result": result}

    @staticmethod
    def _validate_analysis_result(
        result: Any,
        snapshot: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
        user_request_guidance: dict[str, Any] | None = None,
    ) -> None:
        if not isinstance(result, dict):
            raise OllamaApiError("Ollama 분석 결과가 객체가 아닙니다.")
        if result.get("decision") not in {"hold", "review"}:
            raise OllamaApiError("Ollama 분석 decision 값이 올바르지 않습니다.")
        if not isinstance(result.get("summary"), str):
            raise OllamaApiError("Ollama 분석 summary 값이 문자열이 아닙니다.")

        confidence = result.get("confidence")
        if (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not 0 <= confidence <= 1
        ):
            raise OllamaApiError("Ollama 분석 confidence 값은 0과 1 사이여야 합니다.")

        observations = result.get("observations")
        if not isinstance(observations, list) or any(
            not isinstance(item, dict)
            or not isinstance(item.get("title"), str)
            or not isinstance(item.get("detail"), str)
            for item in observations
        ):
            raise OllamaApiError("Ollama 분석 observations 형식이 올바르지 않습니다.")

        for field in ("risks", "data_gaps"):
            values = result.get(field)
            if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
                raise OllamaApiError(f"Ollama 분석 {field} 형식이 올바르지 않습니다.")

        proposal = result.get("proposal")
        if isinstance(proposal, dict) and proposal.get("status") == "proposed":
            if result["decision"] != "review":
                raise OllamaApiError("목표 포트폴리오 제안은 review 판단이어야 합니다.")
        OllamaClient._validate_proposal(proposal, snapshot or {}, research_context)
        OllamaClient._validate_user_request_guidance(proposal, user_request_guidance)

    @staticmethod
    def _build_user_request_guidance(
        user_request: str, allowed_symbols: set[str]
    ) -> dict[str, Any] | None:
        """Extract the supported ETF-plus-individual-stock allocation request.

        This intentionally returns guidance only when every percentage is explicit and
        the required ETFs are available in the account candidate universe.
        """
        request = user_request.lower().replace("％", "%")
        if not request or "SPY" not in allowed_symbols or "SGOV" not in allowed_symbols:
            return None
        if not re.search(r"s\s*&\s*p(?:\s*500)?|spy", request):
            return None
        if not re.search(r"단기\s*채|short[-\s]*term\s+(?:treasury|bond)", request):
            return None
        if not re.search(r"개별\s*주|individual\s+stocks?", request):
            return None

        sp500_weight = OllamaClient._percentage_after(
            request, r"(?:s\s*&\s*p(?:\s*500)?|spy)"
        )
        short_bond_weight = OllamaClient._percentage_after(request, r"현금\s*비중")
        individual_weight = OllamaClient._percentage_before(
            request, r"개별\s*주|individual\s+stocks?"
        )
        individual_limit = OllamaClient._percentage_after(
            request, r"(?:각\s*종목|종목별|individual\s+stock).{0,20}?(?:최대|이하|up\s*to)"
        )
        values = (sp500_weight, short_bond_weight, individual_weight, individual_limit)
        if any(value is None for value in values):
            return None
        assert sp500_weight is not None
        assert short_bond_weight is not None
        assert individual_weight is not None
        assert individual_limit is not None
        if abs(sp500_weight + short_bond_weight + individual_weight - 1.0) > 0.0001:
            return None
        if individual_limit <= 0 or individual_limit > individual_weight:
            return None
        return {
            "kind": "allocation_template",
            "cash_weight": 0.0,
            "fixed_allocations": [
                {"symbol": "SPY", "target_weight": sp500_weight},
                {"symbol": "SGOV", "target_weight": short_bond_weight},
            ],
            "individual_stock_total_weight": individual_weight,
            "max_individual_stock_weight": individual_limit,
            "instructions": [
                "The requested cash allocation is represented by SGOV, not cash_weight.",
                "Use the remaining allocation only for individual stocks.",
            ],
        }

    @staticmethod
    def _percentage_after(text: str, pattern: str) -> float | None:
        match = re.search(
            rf"{pattern}.{{0,40}}?(\d+(?:\.\d+)?)\s*(?:%|퍼센트)", text
        )
        return float(match.group(1)) / 100 if match else None

    @staticmethod
    def _percentage_before(text: str, pattern: str) -> float | None:
        match = re.search(
            rf"(\d+(?:\.\d+)?)\s*(?:%|퍼센트).{{0,20}}?(?:{pattern})", text
        )
        return float(match.group(1)) / 100 if match else None

    @staticmethod
    def _validate_user_request_guidance(
        proposal: Any, guidance: dict[str, Any] | None
    ) -> None:
        if not guidance:
            return
        if not isinstance(proposal, dict) or proposal.get("status") != "proposed":
            raise OllamaApiError("사용자 요청 조건을 충족하지 않습니다: 목표 포트폴리오 제안이 필요합니다.")
        allocations = proposal.get("allocations")
        if not isinstance(allocations, list):
            return
        weights = {
            str(allocation.get("symbol")): float(allocation.get("target_weight"))
            for allocation in allocations
            if isinstance(allocation, dict)
            and isinstance(allocation.get("target_weight"), (int, float))
            and not isinstance(allocation.get("target_weight"), bool)
        }
        expected_cash = float(guidance["cash_weight"])
        if abs(float(proposal.get("cash_weight", -1)) - expected_cash) > 0.0001:
            raise OllamaApiError("사용자 요청 조건을 충족하지 않습니다: 실제 현금 비중이 다릅니다.")
        fixed_symbols = set()
        for fixed in guidance["fixed_allocations"]:
            symbol = str(fixed["symbol"])
            fixed_symbols.add(symbol)
            if abs(weights.get(symbol, -1) - float(fixed["target_weight"])) > 0.0001:
                raise OllamaApiError(
                    f"사용자 요청 조건을 충족하지 않습니다: {symbol} 목표 비중이 다릅니다."
                )
        individual_weights = [
            weight for symbol, weight in weights.items() if symbol not in fixed_symbols
        ]
        if abs(sum(individual_weights) - float(guidance["individual_stock_total_weight"])) > 0.0001:
            raise OllamaApiError("사용자 요청 조건을 충족하지 않습니다: 개별주 비중 합계가 다릅니다.")
        if any(weight > float(guidance["max_individual_stock_weight"]) + 0.0001 for weight in individual_weights):
            raise OllamaApiError("사용자 요청 조건을 충족하지 않습니다: 개별주 한 종목 비중이 너무 큽니다.")

    @staticmethod
    def _validate_proposal(
        proposal: Any,
        snapshot: dict[str, Any],
        research_context: dict[str, Any] | None,
    ) -> None:
        if not isinstance(proposal, dict) or proposal.get("status") not in {
            "none",
            "proposed",
        }:
            raise OllamaApiError("Ollama 분석 proposal 형식이 올바르지 않습니다.")
        cash_weight = proposal.get("cash_weight")
        allocations = proposal.get("allocations")
        if (
            isinstance(cash_weight, bool)
            or not isinstance(cash_weight, (int, float))
            or not 0 <= cash_weight <= 1
            or not isinstance(allocations, list)
        ):
            raise OllamaApiError("Ollama 분석 proposal 비중 형식이 올바르지 않습니다.")
        if proposal["status"] == "none":
            if allocations:
                raise OllamaApiError("제안 없음 proposal에는 목표 비중을 포함할 수 없습니다.")
            return
        if not allocations:
            raise OllamaApiError("목표 포트폴리오 제안이 비어 있습니다.")

        eligible_positions = {
            str(position.get("pdno")): position
            for position in snapshot.get("positions") or []
            if float(position.get("hldg_qty") or 0) != 0
            or position.get("eligible_for_proposal") is True
        }
        allowed_sources = {
            str(item.get("source", {}).get("url"))
            for item in (research_context or {}).get("items") or []
        }
        allowed_sources.update(
            str(position.get("market_data", {}).get("source_url"))
            for position in eligible_positions.values()
            if isinstance(position.get("market_data"), dict)
            and position["market_data"].get("source_url")
        )
        symbols: set[str] = set()
        total_weight = float(cash_weight)
        for allocation in allocations:
            if not isinstance(allocation, dict):
                raise OllamaApiError("Ollama 분석 allocation 형식이 올바르지 않습니다.")
            symbol = str(allocation.get("symbol") or "")
            weight = allocation.get("target_weight")
            source_urls = allocation.get("source_urls")
            if symbol not in eligible_positions:
                raise OllamaApiError(f"허용된 투자 후보가 아닌 제안입니다: {symbol or '-'}")
            if symbol in symbols:
                raise OllamaApiError(f"목표 포트폴리오에 종목이 중복됐습니다: {symbol}")
            if (
                isinstance(weight, bool)
                or not isinstance(weight, (int, float))
                or not 0 <= weight <= 1
            ):
                raise OllamaApiError(f"{symbol} 목표 비중이 올바르지 않습니다.")
            if not isinstance(allocation.get("market"), str) or not isinstance(
                allocation.get("currency"), str
            ):
                raise OllamaApiError(f"{symbol} 시장 또는 통화가 올바르지 않습니다.")
            position = eligible_positions[symbol]
            if allocation["market"] != position.get("market") or allocation[
                "currency"
            ] != position.get("currency"):
                raise OllamaApiError(f"{symbol} 시장 또는 통화가 계좌 정보와 다릅니다.")
            if not isinstance(allocation.get("rationale"), str):
                raise OllamaApiError(f"{symbol} 제안 근거가 올바르지 않습니다.")
            if (
                not isinstance(source_urls, list)
                or not source_urls
                or any(
                    not isinstance(url, str) or url not in allowed_sources
                    for url in source_urls
                )
            ):
                raise OllamaApiError(f"{symbol} 제안에 확인되지 않은 출처가 있습니다.")
            symbols.add(symbol)
            total_weight += float(weight)

        if abs(total_weight - 1.0) > 0.0001:
            raise OllamaApiError("목표 비중과 현금 비중의 합이 100%가 아닙니다.")

    @staticmethod
    def _extract_output_text(response: dict[str, Any]) -> str:
        message = response.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            content = message["content"].strip()
            if content:
                return content
        raise OllamaApiError("Ollama 응답에 분석 텍스트가 없습니다.")

    def _request_json(self, payload: dict[str, Any]) -> dict[str, Any]:
        request = Request(
            f"{self.settings.base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.settings.timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8"))
                error = detail.get("error")
                message = error if isinstance(error, str) else "HTTP 오류"
            except (UnicodeDecodeError, json.JSONDecodeError):
                message = "HTTP 오류"
            raise OllamaApiError(f"Ollama API HTTP {exc.code}: {message}") from exc
        except URLError as exc:
            raise OllamaApiError(
                f"Ollama API에 연결할 수 없습니다: {exc.reason}. Ollama가 실행 중인지 확인하세요."
            ) from exc
        except json.JSONDecodeError as exc:
            raise OllamaApiError("Ollama API가 유효한 JSON을 반환하지 않았습니다.") from exc
