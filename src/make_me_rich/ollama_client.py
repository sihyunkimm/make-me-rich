from __future__ import annotations

from copy import deepcopy
import json
import math
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from threading import Event
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from make_me_rich.config import OllamaSettings


class OllamaApiError(RuntimeError):
    pass


class OllamaTransientError(OllamaApiError):
    pass


_PERCENT_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|퍼센트|프로|percent)", re.IGNORECASE)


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
                "allocations": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "symbol": {"type": "string"},
                            "market": {"type": "string"},
                            "currency": {"type": "string"},
                            "target_quantity": {
                                "type": "integer",
                                "minimum": 0,
                            },
                            "max_price_deviation_rate": {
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
                            "target_quantity",
                            "max_price_deviation_rate",
                            "rationale",
                            "source_urls",
                        ],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["status", "allocations"],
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
        proposal_required: bool = False,
        quoted_candidates_only: bool = False,
        cancel_event: Event | None = None,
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
        if quoted_candidates_only:
            quoted_candidates = [
                position
                for position in eligible_candidates
                if (position.get("market_data") or {}).get("quote_status")
                != "deferred_until_selected"
            ]
            if quoted_candidates:
                eligible_candidates = quoted_candidates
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
        response_schema = deepcopy(ANALYSIS_SCHEMA)
        if allowed_proposal_symbols:
            response_schema["properties"]["proposal"]["properties"]["allocations"][
                "items"
            ]["properties"]["symbol"]["enum"] = allowed_proposal_symbols
        if proposal_required:
            response_schema["properties"]["decision"]["enum"] = ["review"]
            response_schema["properties"]["proposal"]["properties"]["status"][
                "enum"
            ] = ["proposed"]
            response_schema["properties"]["proposal"]["properties"]["allocations"][
                "minItems"
            ] = 1
        normalized_user_request = str(user_request or "").strip()
        request_mode = "user_defined" if normalized_user_request else "default"
        effective_user_request = normalized_user_request or (
            "사용자 추가 요청 없음. risk_constraints와 허용 후보만 사용해 실행 가능한 "
            "분산 목표 포트폴리오를 스스로 구성한다."
        )
        user_request_constraints = self._parse_user_request_constraints(
            normalized_user_request
        )
        analysis_input = {
            "analysis_mode": analysis_mode,
            "account_snapshot": self._compact_account_snapshot(
                snapshot, allowed_positions
            ),
            "research_context": research_context,
            "risk_constraints": risk_constraints,
            "risk_feedback": risk_feedback,
            "request_mode": request_mode,
            "user_request": effective_user_request,
            "user_request_constraints": user_request_constraints,
            "format_feedback": format_feedback,
            "proposal_required": proposal_required,
            "candidate_scope": (
                "quoted_retry" if quoted_candidates_only else "full_universe"
            ),
            "planning_goal": (
                "추가 요구사항이 없으면 투자 성향, 리스크 한도, 허용 후보의 시세를 "
                "기준으로 분산된 목표 포트폴리오를 스스로 구성한다."
                if proposal_required
                else None
            ),
            "output_contract": {
                "response_type": "JSON object only; no markdown or prose outside JSON",
                "required_top_level_keys": [
                    "decision",
                    "summary",
                    "confidence",
                    "observations",
                    "risks",
                    "data_gaps",
                    "proposal",
                ],
                "when_proposal_required": (
                    "decision must be review, proposal.status must be proposed, and "
                    "proposal.allocations must contain at least one item"
                ),
                "final_checks": [
                    "copy symbol, market, and currency from the same input row",
                    "use only input source URLs",
                    "set an integer target_quantity for every selected or currently held symbol",
                    "set max_price_deviation_rate for every allocation",
                    "keep total target cost within account value and the risk cash reserve",
                    "return every required key even when its array is empty",
                ],
            },
        }
        instructions = (
                    "응답은 제공된 format JSON schema를 만족하는 JSON 객체 하나만 반환한다. "
                    "Markdown 코드 블록이나 JSON 밖의 설명을 절대 추가하지 않는다. "
                    "당신은 읽기 전용 포트폴리오 리스크 분석가다. 제공된 계좌 스냅샷만 사용한다. "
                    "자료에 없는 시장 상황, 뉴스, 가격 전망을 만들지 않는다. 주문이나 매수·매도 지시를 "
                    "생성하지 않는다. proposal_required가 false인 분석에서는 hold 또는 review 중 하나를 "
                    "결정한다. 보유 주식이 없으면 이를 포지션 부재가 아니라 현금 100% 배분으로 해석한다. "
                    "현재 비중은 현금을 포함한 total_evaluation_amount_krw를 분모로 계산한다. 주식만 놓고 "
                    "계산한 비중을 전체 자산 비중이라고 표현하지 않는다. 리스크 정책 위반 여부는 "
                    "애플리케이션이 계산하므로 요약, 관찰, 위험, 제안 근거에서 정책 위반·준수 여부를 "
                    "단정하지 않고 투자 위험만 설명한다. "
                    "analysis_mode가 initial_portfolio이면 보유 종목이 없다는 이유만으로 hold하지 않는다. "
                    "후보 종목별 시세와 출처가 있으면 risk_constraints를 지키는 첫 목표 포트폴리오를 구성하고 "
                    "decision을 review, proposal.status를 proposed로 작성한다. 목표 수량에서 계산한 신규 투자액은 "
                    "max_daily_turnover 한도를 넘지 않는다. proposal_required가 false이고 근거가 실제로 부족할 "
                    "때만 현금 배분 유지 여부를 판단해 decision을 hold로 하고 data_gaps에 명시한다. "
                    "연구 항목은 source가 명시된 내용만 근거로 사용하고 사실과 요약을 구분한다. "
                    "충분한 근거가 있을 때만 현재 보유 종목 또는 eligible_for_proposal이 true인 "
                    "후보 종목에 한정한 최종 보유 목표 수량을 proposal로 제안한다. 입력에 없는 종목을 추가하지 "
                    "않는다. risk_constraints.require_source_attribution이 true이면 각 제안은 "
                    "입력에 있는 source URL을 근거로 포함한다. "
                    "제안이 없으면 proposal.status를 none, allocations를 빈 배열로 작성한다. "
                    "risk_feedback이 있으면 이전 제안이 사전 검사에서 막힌 이유다. 같은 위반을 반복하지 말고 "
                    "risk_constraints 안에서 목표 수량과 허용 가격 변동률을 수정한 새 제안을 작성한다. "
                    "proposal은 주문이 아니며 목표 보유 수량만 제안한다. 매수·매도 증감 수량이나 주문 유형을 생성하지 않는다. "
                    "proposal_required가 false일 때만 근거가 실제로 부족하면 hold를 선택할 수 있다. "
                    "결과는 한국어로 작성한다."
        )
        instructions += (
            " Treat request_mode=default as a complete planning request, not as a missing "
            "instruction. Respect user_request only when it does not conflict with account data, "
            "research context, or risk constraints. If format_feedback is present, "
            "correct the listed error and return the complete JSON response again. "
            "account_snapshot.position_columns describes each compact position row. "
            "Each allocation.symbol must exactly match a symbol in those rows and the "
            "response schema enum. Copy market and currency from the same row; do not "
            "infer or change them. Use only URLs listed in market_data_sources or the "
            "research context as source_urls. "
            "When risk_constraints.require_source_attribution is true, every allocation "
            "must include at least one verified source URL. "
            "A quote_status of deferred_until_selected means the symbol is still eligible; "
            "its live quote will be fetched automatically if selected and you will be "
            "asked once more to finalize its quantity using that refreshed quote. "
            "Never put cash, deposits, settlement products, or any symbol outside that "
            "list in allocations. Decide the final whole-share target_quantity for each "
            "selected symbol. Include every currently held symbol even when intentionally "
            "selling it; use target_quantity 0 to request a full sale. The application "
            "derives portfolio weights and remaining cash from quantities and KRW prices. "
            "Keep total target cost within total_evaluation_amount_krw and leave at least "
            "risk_constraints.min_cash_weight as derived cash. "
            "Treat percentages, asset-class shares, and per-position maximums stated in "
            "user_request and user_request_constraints as constraints for that request. "
            "If user_request_constraints includes target_buckets, choose eligible input "
            "symbols that best match each bucket and choose whole-share quantities whose "
            "derived values approximate every listed target_weight. "
            "If it includes max_individual_stock_weight, every ordinary stock allocation "
            "must be at or below that weight. If it includes minimum_individual_stock_count, "
            "include at least that many distinct ordinary stock symbols. Never duplicate "
            "an allocation symbol. For each allocation independently choose a "
            "max_price_deviation_rate between 0 and 1. It is the maximum acceptable "
            "upward or downward move from the supplied current_price before submission. "
            "If the user asks to hold a "
            "cash-like share through an ETF or another security, represent it once as an "
            "allocation. Before responding, verify that quantities are integers, every "
            "holding is explicit, and every allocation has a price deviation rate. If proposal_required "
            "is true, the task is not complete until proposal.status is proposed and "
            "allocations contains a valid target portfolio. Available KIS quotes are "
            "sufficient for a basic allocation proposal; report remaining data gaps "
            "without replacing the proposal with status none. Follow output_contract as a final "
            "checklist before responding. request_mode가 default이면 추가 질문이나 요청 거절 없이 "
            "planning_goal과 risk_constraints를 기준으로 스스로 종목과 비중을 선택한다."
        )
        response = self._request_json(
            {
                "model": self.settings.model,
                "stream": cancel_event is not None,
                "think": False,
                "format": response_schema,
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
                    "num_predict": self.settings.output_tokens,
                },
            },
            cancel_event,
        )
        text = self._extract_output_text(response)
        try:
            result = self._decode_analysis_json(text)
        except json.JSONDecodeError as exc:
            raise OllamaApiError("Ollama가 유효한 분석 JSON을 반환하지 않았습니다.") from exc
        self._normalize_proposal_instruments(result, allowed_positions)
        self._validate_analysis_result(
            result,
            snapshot,
            research_context,
            proposal_required,
            user_request_constraints,
            require_source_attribution=bool(
                (risk_constraints or {}).get("require_source_attribution", True)
            ),
        )
        response_id = response.get("created_at") or response.get("model")
        return {"response_id": response_id, "model": self.settings.model, "result": result}

    @staticmethod
    def _decode_analysis_json(text: str) -> Any:
        stripped = text.strip()
        fenced = re.fullmatch(
            r"```(?:json)?\s*(.*?)\s*```",
            stripped,
            flags=re.IGNORECASE | re.DOTALL,
        )
        return json.loads(fenced.group(1) if fenced else stripped)

    @staticmethod
    def _parse_user_request_constraints(user_request: str) -> dict[str, Any]:
        text = " ".join(str(user_request or "").lower().split())
        if not text:
            return {}

        target_buckets = []
        bucket_keywords = (
            ("s_and_p_500", ("s&p 500", "s&p500", "sp500", "snp500", "snp 500")),
            (
                "short_term_bond_etf",
                ("단기채 etf", "단기채권 etf", "short term bond", "short-term bond"),
            ),
            ("individual_stocks", ("개별주", "개별 종목", "individual stock")),
        )
        for bucket, keywords in bucket_keywords:
            weight = OllamaClient._weight_near_keywords(text, keywords)
            if weight is not None:
                target_buckets.append({"bucket": bucket, "target_weight": weight})

        constraints: dict[str, Any] = {}
        if target_buckets:
            constraints["target_buckets"] = target_buckets
            constraints["target_bucket_weight_sum"] = sum(
                item["target_weight"] for item in target_buckets
            )
        individual_cap = OllamaClient._individual_stock_cap(text)
        if individual_cap is not None:
            constraints["max_individual_stock_weight"] = individual_cap
            individual_target = next(
                (
                    item["target_weight"]
                    for item in target_buckets
                    if item["bucket"] == "individual_stocks"
                ),
                None,
            )
            if individual_target is not None and individual_cap > 0:
                constraints["minimum_individual_stock_count"] = math.ceil(
                    individual_target / individual_cap
                )
        if (
            "현재 가지고" in text
            or "현재 보유" in text
            or "보유 종목" in text
            or "current holding" in text
        ) and ("개별" in text or "individual" in text):
            constraints["include_current_holdings_in_bucket"] = "individual_stocks"
        return constraints

    @staticmethod
    def _weight_near_keywords(
        text: str,
        keywords: tuple[str, ...],
    ) -> float | None:
        for keyword in keywords:
            index = text.find(keyword)
            if index < 0:
                continue
            window = text[index : index + 80]
            match = _PERCENT_PATTERN.search(window)
            if match:
                return float(match.group(1)) / 100
        return None

    @staticmethod
    def _individual_stock_cap(text: str) -> float | None:
        cap_patterns = (
            r"각\s*개별주.{0,40}?(?:최대|한도).{0,20}?"
            r"(\d+(?:\.\d+)?)\s*(?:%|퍼센트|프로|percent)",
            r"(?:개별주|개별 종목|individual stock).{0,40}?(?:최대|한도).{0,20}?"
            r"(\d+(?:\.\d+)?)\s*(?:%|퍼센트|프로|percent)",
        )
        for pattern in cap_patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                return float(match.group(1)) / 100
        return None

    @staticmethod
    def _compact_account_snapshot(
        snapshot: dict[str, Any],
        allowed_positions: dict[str, dict[str, Any]],
    ) -> dict[str, Any]:
        try:
            total_value = float(snapshot.get("total_evaluation_amount") or 0)
        except (TypeError, ValueError):
            total_value = 0
        source_urls = sorted(
            {
                str(position.get("market_data", {}).get("source_url"))
                for position in allowed_positions.values()
                if isinstance(position.get("market_data"), dict)
                and position["market_data"].get("source_url")
            }
        )
        source_indexes = {url: index for index, url in enumerate(source_urls)}
        rows = []
        for symbol, position in sorted(allowed_positions.items()):
            market_data = (
                position.get("market_data")
                if isinstance(position.get("market_data"), dict)
                else {}
            )
            source_url = str(market_data.get("source_url") or "")
            name = str(position.get("prdt_name") or symbol)
            base_price = (
                market_data.get("price")
                if str(position.get("currency") or "KRW") == "KRW"
                else market_data.get("base_price")
            )
            try:
                base_price_krw = float(base_price or 0)
            except (TypeError, ValueError):
                base_price_krw = 0
            maximum_quantity = (
                math.floor(total_value / base_price_krw)
                if base_price_krw > 0 and total_value > 0
                else None
            )
            evaluation_amount = (
                position.get("krw_evaluation_amount")
                or position.get("evlu_amt")
                or "0"
            )
            try:
                current_weight = (
                    float(evaluation_amount) / total_value if total_value > 0 else 0.0
                )
            except (TypeError, ValueError):
                current_weight = 0.0
            rows.append(
                [
                    symbol,
                    name,
                    str(position.get("market") or ""),
                    str(position.get("currency") or ""),
                    "ETF" if "ETF" in name.upper() else "STOCK",
                    str(position.get("hldg_qty") or "0"),
                    str(evaluation_amount),
                    current_weight,
                    str(market_data.get("price") or ""),
                    str(base_price or ""),
                    maximum_quantity,
                    str(market_data.get("change_rate") or ""),
                    source_indexes.get(source_url),
                    str(market_data.get("quote_status") or "current"),
                ]
            )
        try:
            current_cash_weight = (
                float(snapshot.get("cash_evaluation_amount") or 0) / total_value
                if total_value > 0
                else 0.0
            )
        except (TypeError, ValueError):
            current_cash_weight = 0.0
        return {
            "id": snapshot.get("id"),
            "captured_at": snapshot.get("captured_at"),
            "environment": snapshot.get("environment"),
            "total_evaluation_amount_krw": snapshot.get("total_evaluation_amount"),
            "cash_evaluation_amount_krw": snapshot.get("cash_evaluation_amount"),
            "current_cash_weight": current_cash_weight,
            "weight_basis": "total assets including cash",
            "domestic_evaluation_amount_krw": snapshot.get(
                "domestic_evaluation_amount"
            ),
            "overseas_evaluation_amount_krw": snapshot.get(
                "overseas_evaluation_amount"
            ),
            "overseas_currencies": snapshot.get("overseas_currencies") or [],
            "position_columns": [
                "symbol",
                "name",
                "market",
                "currency",
                "instrument_kind",
                "held_quantity",
                "evaluation_amount_krw",
                "current_weight",
                "current_price",
                "base_price_krw",
                "maximum_affordable_quantity",
                "change_rate",
                "source_index",
                "quote_status",
            ],
            "position_rows": rows,
            "market_data_sources": source_urls,
        }

    @staticmethod
    def _normalize_proposal_instruments(
        result: Any, allowed_positions: dict[str, dict[str, Any]]
    ) -> None:
        if not isinstance(result, dict):
            return
        proposal = result.get("proposal")
        allocations = proposal.get("allocations") if isinstance(proposal, dict) else None
        if not isinstance(allocations, list):
            return
        for allocation in allocations:
            if not isinstance(allocation, dict):
                continue
            position = allowed_positions.get(str(allocation.get("symbol") or ""))
            if position is None:
                continue
            allocation["market"] = str(position.get("market") or "")
            allocation["currency"] = str(position.get("currency") or "")
            source_url = str(position.get("market_data", {}).get("source_url") or "")
            source_urls = allocation.get("source_urls")
            if source_url and (
                not isinstance(source_urls, list)
                or not source_urls
                or any(not isinstance(url, str) for url in source_urls)
            ):
                allocation["source_urls"] = [source_url]

    @staticmethod
    def _validate_analysis_result(
        result: Any,
        snapshot: dict[str, Any] | None = None,
        research_context: dict[str, Any] | None = None,
        proposal_required: bool = False,
        user_request_constraints: dict[str, Any] | None = None,
        require_source_attribution: bool = True,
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

        OllamaClient._reject_policy_compliance_claims(result)

        proposal = result.get("proposal")
        if proposal_required and (
            result.get("decision") != "review"
            or not isinstance(proposal, dict)
            or proposal.get("status") != "proposed"
        ):
            raise OllamaApiError(
                "목표 포트폴리오가 비어 있습니다. 허용 후보와 리스크 한도로 완전한 제안이 필요합니다."
            )
        if isinstance(proposal, dict) and proposal.get("status") == "proposed":
            if result["decision"] != "review":
                raise OllamaApiError("목표 포트폴리오 제안은 review 판단이어야 합니다.")
        OllamaClient._validate_proposal(
            proposal,
            snapshot or {},
            research_context,
            require_source_attribution=require_source_attribution,
        )
        OllamaClient._validate_user_request_constraints(
            proposal,
            snapshot or {},
            user_request_constraints or {},
        )

    @staticmethod
    def _reject_policy_compliance_claims(result: dict[str, Any]) -> None:
        narratives = [str(result.get("summary") or "")]
        narratives.extend(str(value) for value in result.get("risks") or [])
        for observation in result.get("observations") or []:
            narratives.extend(
                (
                    str(observation.get("title") or ""),
                    str(observation.get("detail") or ""),
                )
            )
        proposal = result.get("proposal")
        if isinstance(proposal, dict):
            narratives.extend(
                str(allocation.get("rationale") or "")
                for allocation in proposal.get("allocations") or []
                if isinstance(allocation, dict)
            )

        policy_terms = ("리스크 제약", "리스크 한도", "risk constraint", "risk limit")
        judgment_terms = (
            "위반",
            "위배",
            "초과",
            "준수",
            "violat",
            "breach",
            "compli",
        )
        for narrative in narratives:
            normalized = " ".join(narrative.lower().split())
            if any(term in normalized for term in policy_terms) and any(
                term in normalized for term in judgment_terms
            ):
                raise OllamaApiError(
                    "리스크 제약 위반 여부는 애플리케이션이 계산합니다. "
                    "정책 준수 단정을 제거하고 투자 위험만 설명하세요."
                )

    @staticmethod
    def _validate_proposal(
        proposal: Any,
        snapshot: dict[str, Any],
        research_context: dict[str, Any] | None,
        *,
        require_source_attribution: bool = True,
    ) -> None:
        if not isinstance(proposal, dict) or proposal.get("status") not in {
            "none",
            "proposed",
        }:
            raise OllamaApiError("Ollama 분석 proposal 형식이 올바르지 않습니다.")
        allocations = proposal.get("allocations")
        if not isinstance(allocations, list):
            raise OllamaApiError("Ollama 분석 proposal 수량 형식이 올바르지 않습니다.")
        if proposal["status"] == "none":
            if allocations:
                raise OllamaApiError("제안 없음 proposal에는 목표 수량을 포함할 수 없습니다.")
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
        for allocation in allocations:
            if not isinstance(allocation, dict):
                raise OllamaApiError("Ollama 분석 allocation 형식이 올바르지 않습니다.")
            symbol = str(allocation.get("symbol") or "")
            target_quantity = allocation.get("target_quantity")
            deviation_rate = allocation.get("max_price_deviation_rate")
            source_urls = allocation.get("source_urls")
            if symbol not in eligible_positions:
                raise OllamaApiError(f"허용된 투자 후보가 아닌 제안입니다: {symbol or '-'}")
            if symbol in symbols:
                raise OllamaApiError(f"목표 포트폴리오에 종목이 중복됐습니다: {symbol}")
            if (
                isinstance(target_quantity, bool)
                or not isinstance(target_quantity, int)
                or target_quantity < 0
            ):
                raise OllamaApiError(f"{symbol} 목표 수량이 0 이상의 정수가 아닙니다.")
            if (
                isinstance(deviation_rate, bool)
                or not isinstance(deviation_rate, (int, float))
                or not 0 <= deviation_rate <= 1
            ):
                raise OllamaApiError(
                    f"{symbol} 허용 가격 변동률이 0과 1 사이가 아닙니다."
                )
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
            if not isinstance(source_urls, list) or any(
                not isinstance(url, str) or url not in allowed_sources
                for url in source_urls
            ):
                raise OllamaApiError(f"{symbol} 제안에 확인되지 않은 출처가 있습니다.")
            if require_source_attribution and not source_urls:
                raise OllamaApiError(f"{symbol} 제안에 확인되지 않은 출처가 있습니다.")
            symbols.add(symbol)
        held_symbols = {
            symbol
            for symbol, position in eligible_positions.items()
            if float(position.get("hldg_qty") or 0) != 0
        }
        missing_holdings = sorted(held_symbols - symbols)
        if missing_holdings:
            raise OllamaApiError(
                "보유 종목의 목표 수량이 빠졌습니다: " + ", ".join(missing_holdings)
            )

    @staticmethod
    def _validate_user_request_constraints(
        proposal: Any,
        snapshot: dict[str, Any],
        constraints: dict[str, Any],
    ) -> None:
        if (
            not constraints
            or not isinstance(proposal, dict)
            or proposal.get("status") != "proposed"
        ):
            return
        allocations = proposal.get("allocations") or []
        positions = {
            str(position.get("pdno") or ""): position
            for position in snapshot.get("positions") or []
        }
        allocation_weights, one_share_weights = (
            OllamaClient._proposal_allocation_weights(
                allocations,
                positions,
                snapshot.get("total_evaluation_amount"),
            )
        )
        bucket_weights: dict[str, float] = {}
        bucket_tolerances: dict[str, float] = {}
        allocation_buckets: dict[str, str] = {}
        for allocation in allocations:
            if not isinstance(allocation, dict):
                continue
            symbol = str(allocation.get("symbol") or "")
            bucket = OllamaClient._allocation_bucket(
                symbol,
                positions.get(symbol, {}),
            )
            allocation_buckets[symbol] = bucket
            if symbol in allocation_weights:
                bucket_weights[bucket] = (
                    bucket_weights.get(bucket, 0.0) + allocation_weights[symbol]
                )
                bucket_tolerances[bucket] = (
                    bucket_tolerances.get(bucket, 0.0)
                    + one_share_weights.get(symbol, 0.0)
                )

        for target in constraints.get("target_buckets") or []:
            bucket = str(target.get("bucket") or "")
            target_weight = target.get("target_weight")
            if (
                isinstance(target_weight, bool)
                or not isinstance(target_weight, (int, float))
                or not bucket
            ):
                continue
            bucket_symbols = [
                symbol
                for symbol, allocation_bucket in allocation_buckets.items()
                if allocation_bucket == bucket
            ]
            if any(symbol not in allocation_weights for symbol in bucket_symbols):
                continue
            actual = bucket_weights.get(bucket, 0.0)
            tolerance = max(0.0001, bucket_tolerances.get(bucket, 0.0))
            if abs(actual - float(target_weight)) > tolerance:
                raise OllamaApiError(
                    f"{OllamaClient._bucket_label(bucket)} 목표 비중이 요청과 다릅니다: "
                    f"요청 {float(target_weight):.2%}, 제안 {actual:.2%}"
                )

        cap = constraints.get("max_individual_stock_weight")
        if not isinstance(cap, bool) and isinstance(cap, (int, float)):
            for allocation in allocations:
                symbol = str(allocation.get("symbol") or "")
                if allocation_buckets.get(symbol) != "individual_stocks":
                    continue
                if symbol not in allocation_weights:
                    continue
                weight = allocation_weights[symbol]
                if weight > float(cap) + 0.0001:
                    raise OllamaApiError(
                        f"{symbol} 개별주 목표 비중 {weight:.2%}가 요청 한도 "
                        f"{float(cap):.2%}를 초과합니다."
                    )

        include_bucket = constraints.get("include_current_holdings_in_bucket")
        if include_bucket:
            held_symbols = {
                str(position.get("pdno") or "")
                for position in snapshot.get("positions") or []
                if float(position.get("hldg_qty") or 0) != 0
            }
            missing = sorted(
                symbol
                for symbol in held_symbols
                if allocation_buckets.get(symbol) != include_bucket
            )
            if missing:
                raise OllamaApiError(
                    "현재 보유 종목이 요청한 자산군에 포함되지 않았습니다: "
                    + ", ".join(missing)
                )

    @staticmethod
    def _proposal_allocation_weights(
        allocations: list[dict[str, Any]],
        positions: dict[str, dict[str, Any]],
        total_value: Any,
    ) -> tuple[dict[str, float], dict[str, float]]:
        try:
            total = float(total_value or 0)
        except (TypeError, ValueError):
            return {}, {}
        if total <= 0:
            return {}, {}
        weights: dict[str, float] = {}
        one_share_weights: dict[str, float] = {}
        for allocation in allocations:
            symbol = str(allocation.get("symbol") or "")
            position = positions.get(symbol, {})
            market_data = position.get("market_data") or {}
            raw_price = (
                market_data.get("price")
                if str(position.get("currency") or "KRW") == "KRW"
                else market_data.get("base_price")
            )
            try:
                price = float(raw_price or 0)
                quantity = int(allocation.get("target_quantity"))
            except (TypeError, ValueError):
                continue
            if price <= 0 or quantity < 0:
                continue
            one_share_weights[symbol] = price / total
            weights[symbol] = price * quantity / total
        return weights, one_share_weights

    @staticmethod
    def _allocation_bucket(symbol: str, position: dict[str, Any]) -> str:
        name = str(position.get("prdt_name") or symbol).lower()
        normalized_symbol = symbol.upper()
        if normalized_symbol == "SPY" or "s&p 500" in name or "s&p500" in name:
            return "s_and_p_500"
        if (
            normalized_symbol == "SGOV"
            or "0-3 month" in name
            or "treasury" in name
            or "short-term bond" in name
            or "short term bond" in name
            or "단기채" in name
        ):
            return "short_term_bond_etf"
        return "other_etf" if "etf" in name else "individual_stocks"

    @staticmethod
    def _bucket_label(bucket: str) -> str:
        return {
            "s_and_p_500": "S&P 500",
            "short_term_bond_etf": "단기채 ETF",
            "individual_stocks": "개별주",
        }.get(bucket, bucket)

    @staticmethod
    def _extract_output_text(response: dict[str, Any]) -> str:
        message = response.get("message")
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            content = message["content"].strip()
            if content:
                return content
        raise OllamaApiError("Ollama 응답에 분석 텍스트가 없습니다.")

    def _request_json(
        self,
        payload: dict[str, Any],
        cancel_event: Event | None = None,
    ) -> dict[str, Any]:
        request = Request(
            f"{self.settings.base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise OllamaApiError("Ollama 요청이 취소되었습니다.")
            with urlopen(request, timeout=self.settings.timeout_seconds) as response:
                if cancel_event is not None:
                    return self._read_streaming_response(response, cancel_event)
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            try:
                detail = json.loads(exc.read().decode("utf-8"))
                error = detail.get("error")
                message = error if isinstance(error, str) else "HTTP 오류"
            except (UnicodeDecodeError, json.JSONDecodeError):
                message = "HTTP 오류"
            if 500 <= exc.code < 600:
                raise OllamaTransientError(
                    f"Ollama 서버가 일시적으로 응답하지 않습니다: HTTP {exc.code}"
                ) from exc
            raise OllamaApiError(f"Ollama API HTTP {exc.code}: {message}") from exc
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise OllamaTransientError(
                    "Ollama 응답이 제한 시간을 넘겼습니다."
                ) from exc
            raise OllamaApiError(
                f"Ollama API에 연결할 수 없습니다: {exc.reason}. Ollama가 실행 중인지 확인하세요."
            ) from exc
        except TimeoutError as exc:
            raise OllamaTransientError(
                "Ollama 응답이 제한 시간을 넘겼습니다."
            ) from exc
        except json.JSONDecodeError as exc:
            raise OllamaApiError("Ollama API가 유효한 JSON을 반환하지 않았습니다.") from exc

    @staticmethod
    def _read_streaming_response(response: Any, cancel_event: Event) -> dict[str, Any]:
        content_parts: list[str] = []
        final_response: dict[str, Any] = {}
        for raw_line in response:
            if cancel_event.is_set():
                response.close()
                raise OllamaApiError("Ollama 요청이 취소되었습니다.")
            if not raw_line.strip():
                continue
            chunk = json.loads(raw_line.decode("utf-8"))
            if not isinstance(chunk, dict):
                raise OllamaApiError("Ollama 스트리밍 응답 형식이 올바르지 않습니다.")
            message = chunk.get("message")
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                content_parts.append(message["content"])
            final_response = chunk
        if cancel_event.is_set():
            response.close()
            raise OllamaApiError("Ollama 요청이 취소되었습니다.")
        final_response["message"] = {
            "role": "assistant",
            "content": "".join(content_parts),
        }
        return final_response
