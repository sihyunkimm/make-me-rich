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
from make_me_rich.risk import MARKET_COUNTRIES


class OllamaApiError(RuntimeError):
    pass


class OllamaConstraintError(OllamaApiError):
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
        try:
            if candidate and candidate.exists():
                executable = str(candidate)
        except PermissionError as exc:
            raise OllamaApiError(
                "Ollama 실행 파일에 접근할 수 없어요. Windows 실행 권한을 확인해 주세요."
            ) from exc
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
        "summary": {"type": "string", "maxLength": 240},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "observations": {
            "type": "array",
            "maxItems": 4,
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "maxLength": 80},
                    "detail": {"type": "string", "maxLength": 320},
                },
                "required": ["title", "detail"],
                "additionalProperties": False,
            },
        },
        "risks": {
            "type": "array",
            "maxItems": 6,
            "items": {"type": "string", "maxLength": 240},
        },
        "data_gaps": {
            "type": "array",
            "maxItems": 6,
            "items": {"type": "string", "maxLength": 240},
        },
        "proposal": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["none", "proposed"]},
                "allocations": {
                    "type": "array",
                    "maxItems": 10,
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
                            "rationale": {"type": "string", "maxLength": 180},
                            "source_urls": {
                                "type": "array",
                                "maxItems": 3,
                                "items": {"type": "string", "maxLength": 500},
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
                and (position.get("market_data") or {}).get("price")
                not in (None, "")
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
        response_schema["properties"]["proposal"]["properties"]["allocations"][
            "maxItems"
        ] = max(10, len(held_positions))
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
        position_targets = self._position_target_constraints(
            normalized_user_request,
            allowed_positions,
        )
        position_weight_limits = self._position_weight_limit_constraints(
            normalized_user_request,
            allowed_positions,
        )
        quantity_targets = self._position_quantity_constraints(
            normalized_user_request,
            allowed_positions,
        )
        if position_targets:
            user_request_constraints["target_symbols"] = position_targets
        if position_weight_limits:
            user_request_constraints["max_symbol_weights"] = position_weight_limits
        if quantity_targets:
            user_request_constraints["target_quantities"] = quantity_targets
        if (
            user_request_constraints.get("fill_remainder_with_cash") is True
            and "target_cash_weight" not in user_request_constraints
            and not quantity_targets
        ):
            allocated_weight = self._explicit_portfolio_weight(
                user_request_constraints,
                allowed_positions,
            )
            if allocated_weight <= 1.0001:
                user_request_constraints["target_cash_weight"] = max(
                    0.0,
                    1.0 - allocated_weight,
                )
        explicit_portfolio_weight = self._explicit_portfolio_weight(
            user_request_constraints,
            allowed_positions,
        )
        if explicit_portfolio_weight > 1.0001:
            raise OllamaConstraintError(
                "요청한 목표 비중 합계가 "
                f"{explicit_portfolio_weight:.2%}로 100%를 초과합니다. "
                "종목·자산군·현금 비중의 합계를 100% 이하로 조정해 주세요."
            )
        if (
            (position_targets or quantity_targets)
            and not user_request_constraints.get("target_buckets")
            and not user_request_constraints.get("target_groups")
        ):
            focused_symbols = {
                str(position.get("pdno") or "")
                for position in held_positions
                if position.get("pdno")
            }
            focused_symbols.update(
                str(target.get("symbol") or "") for target in position_targets
            )
            focused_symbols.update(
                str(target.get("symbol") or "") for target in quantity_targets
            )
            allowed_positions = {
                symbol: position
                for symbol, position in allowed_positions.items()
                if symbol in focused_symbols
            }
            allowed_proposal_symbols = sorted(allowed_positions)
            response_schema["properties"]["proposal"]["properties"]["allocations"][
                "items"
            ]["properties"]["symbol"]["enum"] = allowed_proposal_symbols
        individual_cap = user_request_constraints.get("max_individual_stock_weight")
        if not isinstance(individual_cap, bool) and isinstance(
            individual_cap, (int, float)
        ):
            effective_individual_cap = float(individual_cap)
            risk_position_cap = (risk_constraints or {}).get("max_position_weight")
            if not isinstance(risk_position_cap, bool) and isinstance(
                risk_position_cap, (int, float)
            ):
                effective_individual_cap = min(
                    effective_individual_cap,
                    float(risk_position_cap),
                )
            try:
                total_value = float(snapshot.get("total_evaluation_amount") or 0)
            except (TypeError, ValueError):
                total_value = 0
            affordable_capacities = []
            for symbol, position in allowed_positions.items():
                if self._allocation_bucket(symbol, position) != "individual_stocks":
                    continue
                market_data = position.get("market_data") or {}
                raw_price = (
                    market_data.get("price")
                    if str(position.get("currency") or "KRW") == "KRW"
                    else market_data.get("base_price")
                )
                try:
                    one_share_weight = float(raw_price or 0) / total_value
                except (TypeError, ValueError, ZeroDivisionError):
                    continue
                if 0 < one_share_weight <= effective_individual_cap + 0.0001:
                    maximum_quantity = math.floor(
                        effective_individual_cap / one_share_weight
                    )
                    affordable_capacities.append(
                        {
                            "symbol": symbol,
                            "country": MARKET_COUNTRIES.get(
                                str(position.get("market") or ""),
                                "UNKNOWN",
                            ),
                            "one_share_weight": one_share_weight,
                            "maximum_weight": one_share_weight * maximum_quantity,
                        }
                    )
            affordable_capacities.sort(
                key=lambda value: value["maximum_weight"],
                reverse=True,
            )
            user_request_constraints["individual_stock_symbols_within_cap"] = sorted(
                item["symbol"] for item in affordable_capacities
            )
            user_request_constraints["individual_stock_capacities"] = [
                {
                    "symbol": item["symbol"],
                    "country": item["country"],
                    "one_share_weight": round(item["one_share_weight"], 6),
                    "maximum_weight": round(item["maximum_weight"], 6),
                }
                for item in affordable_capacities
            ]
            individual_target = next(
                (
                    float(target["target_weight"])
                    for target in user_request_constraints.get("target_buckets") or []
                    if target.get("bucket") == "individual_stocks"
                ),
                None,
            )
            if individual_target is not None:
                accumulated = 0.0
                required_count = 0
                for item in affordable_capacities:
                    accumulated += item["maximum_weight"]
                    required_count += 1
                    if accumulated + 0.0001 >= individual_target:
                        break
                if accumulated + 0.0001 >= individual_target:
                    user_request_constraints["minimum_individual_stock_count"] = max(
                        int(
                            user_request_constraints.get(
                                "minimum_individual_stock_count", 0
                            )
                        ),
                        required_count,
                    )
            country_minimums = []
            for target in user_request_constraints.get("target_groups") or []:
                if target.get("bucket") != "individual_stocks":
                    continue
                country = str(target.get("country") or "")
                target_weight = target.get("target_weight")
                if (
                    not country
                    or isinstance(target_weight, bool)
                    or not isinstance(target_weight, (int, float))
                ):
                    continue
                country_capacities = [
                    item
                    for item in affordable_capacities
                    if item["country"] == country
                ]
                maximum_weight = sum(
                    item["maximum_weight"] for item in country_capacities
                )
                tolerance = (
                    max(
                        (
                            item["one_share_weight"]
                            for item in country_capacities
                        ),
                        default=0.0,
                    )
                    / 2
                )
                if maximum_weight + tolerance + 0.0001 < float(target_weight):
                    raise OllamaConstraintError(
                        f"현재 허용 후보로는 {country} 개별주 목표를 종목별 상한 안에서 "
                        f"구성할 수 없습니다: 요청 {float(target_weight):.2%}, "
                        f"정수 주식 기준 최대 {maximum_weight:.2%}."
                    )
                accumulated = 0.0
                required_count = 0
                for item in country_capacities:
                    accumulated += item["maximum_weight"]
                    required_count += 1
                    if accumulated + tolerance + 0.0001 >= float(target_weight):
                        break
                country_minimums.append(
                    {
                        "country": country,
                        "minimum_count": required_count,
                    }
                )
            if country_minimums:
                user_request_constraints[
                    "minimum_individual_stock_counts_by_country"
                ] = country_minimums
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
                    "never exceed each row's maximum_affordable_quantity",
                    "set max_price_deviation_rate for every allocation",
                    "keep total target cost within account value and the risk cash reserve",
                    "when proposal_required is true, change at least one target quantity",
                    "apply every required correction in risk_feedback before claiming completion",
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
                    "단정하지 않는다. 투자 제한 조건이나 시장 참여 제한을 만들지 않고 투자 위험만 설명한다. "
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
                    "각 검사 결과와 필수 수정을 모두 반영해 risk_constraints 안에서 목표 수량과 허용 가격 "
                    "변동률을 처음부터 다시 계산한 완전한 새 제안을 작성한다. 정책을 준수한다는 설명만 "
                    "추가하거나 일부 위반만 수정하지 않는다. "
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
            "infer or change them. target_quantity must not exceed that row's "
            "maximum_affordable_quantity. Use only URLs listed in market_data_sources or the "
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
            "include at least that many distinct ordinary stock symbols with positive quantities. "
            "When individual_stock_symbols_within_cap is present, choose positive individual-stock "
            "targets only from that list; symbols outside it cannot fit even one share under the "
            "requested cap. individual_stock_capacities gives each eligible symbol's one-share "
            "weight and maximum achievable weight after whole-share rounding. When an individual-stock "
            "bucket target is present, select enough symbols whose maximum_weight sum reaches that "
            "target, preferring higher-capacity symbols when necessary. "
            "minimum_individual_stock_counts_by_country gives the minimum positive symbol count "
            "required for each country-specific stock target. Never duplicate "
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
        self._ensure_held_positions_in_proposal(result, held_positions)
        self._deduplicate_proposal_allocations(result)
        self._normalize_user_request_quantities(
            result,
            snapshot,
            user_request_constraints,
        )
        self._normalize_proposal_quantities(result, snapshot, risk_constraints)
        self._apply_requested_max_symbol_weights(
            result,
            snapshot,
            user_request_constraints,
        )
        self._apply_requested_target_quantities(
            result,
            snapshot,
            user_request_constraints,
        )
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
            (
                "s_and_p_500",
                (
                    "s&p 500",
                    "s&p500",
                    "s&p etf",
                    "s&p 지수 etf",
                    "sp500",
                    "snp500",
                    "snp 500",
                ),
            ),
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

        target_groups = []
        for country, keywords in (
            ("KR", ("한국 개별주", "국내 개별주", "korean stocks")),
            ("US", ("미국 개별주", "미국 주식", "us stocks")),
        ):
            weight = OllamaClient._weight_near_keywords(text, keywords)
            if weight is not None:
                target_groups.append(
                    {
                        "country": country,
                        "bucket": "individual_stocks",
                        "target_weight": weight,
                    }
                )
        if target_groups:
            target_buckets = [
                target
                for target in target_buckets
                if target["bucket"] != "individual_stocks"
            ]

        constraints: dict[str, Any] = {}
        if target_buckets:
            constraints["target_buckets"] = target_buckets
            constraints["target_bucket_weight_sum"] = sum(
                item["target_weight"] for item in target_buckets
            )
        if target_groups:
            constraints["target_groups"] = target_groups
        cash_weight = OllamaClient._weight_near_keywords(
            text,
            ("현금", "cash"),
        )
        if re.search(r"(?:나머지|잔여).{0,12}(?:현금|cash)", text):
            constraints["fill_remainder_with_cash"] = True
        elif cash_weight is not None:
            constraints["target_cash_weight"] = cash_weight
        elif re.search(r"(?:전부|모두|완전(?:히)?).{0,12}(?:현금|cash)", text):
            constraints["target_cash_weight"] = 1.0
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
        if re.search(
            r"만\s*(?:보유|유지|매수|사(?:줘|기|고|서)?|남(?:겨|기))|\bonly\b",
            text,
        ):
            constraints["only_requested_positions"] = True
        return constraints

    @staticmethod
    def _position_target_constraints(
        user_request: str,
        allowed_positions: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        text = " ".join(str(user_request or "").lower().split())
        targets = []
        known_aliases = {
            alias
            for symbol, position in allowed_positions.items()
            for alias in (
                str(symbol or "").strip().lower(),
                str(position.get("prdt_name") or "").strip().lower(),
            )
            if len(alias) >= 2
        }
        for symbol, position in sorted(allowed_positions.items()):
            aliases = {
                str(symbol or "").strip().lower(),
                str(position.get("prdt_name") or "").strip().lower(),
            }
            weight = None
            for alias in sorted(aliases, key=len, reverse=True):
                if len(alias) < 2:
                    continue
                full_sale = re.search(
                    rf"(?<![0-9a-z]){re.escape(alias)}(?![0-9a-z])"
                    r"(?P<between>.{0,16}?)"
                    r"(?:전량|전부|모두)\s*매도",
                    text,
                    re.IGNORECASE,
                )
                if full_sale:
                    between = full_sale.group("between").lower()
                    crosses_other_alias = any(
                        other_alias not in aliases and other_alias in between
                        for other_alias in known_aliases
                    )
                    shared_sale = bool(re.match(r"\s*(?:와|과|,|및)\s*", between))
                    if crosses_other_alias and not shared_sale:
                        continue
                    weight = 0.0
                    break
                match = re.search(
                    rf"(?<![0-9a-z]){re.escape(alias)}(?![0-9a-z])"
                    rf"(?P<between>.{{0,40}}?){_PERCENT_PATTERN.pattern}"
                    r"(?:\s*씩)?",
                    text,
                    re.IGNORECASE,
                )
                if match:
                    between = match.group("between").lower()
                    following = text[match.end() : match.end() + 8]
                    if any(
                        keyword in between or keyword in following
                        for keyword in ("최대", "이하", "한도", "at most")
                    ):
                        continue
                    if re.search(r"\d+\s*주", between):
                        continue
                    if "현금" in between or "cash" in between:
                        continue
                    if any(
                        keyword in between
                        for keyword in (
                            "s&p",
                            "sp500",
                            "snp500",
                            "단기채",
                            "개별주",
                            " etf",
                        )
                    ):
                        continue
                    crosses_other_alias = any(
                        other_alias not in aliases and other_alias in between
                        for other_alias in known_aliases
                    )
                    shared_weight = any(
                        keyword in between for keyword in ("각각", "모두", "전부")
                    ) or match.group(0).endswith("씩")
                    if crosses_other_alias and not shared_weight:
                        continue
                    weight = float(match.group(2)) / 100
                    break
            if weight is not None:
                targets.append({"symbol": symbol, "target_weight": weight})
        return targets

    @staticmethod
    def _position_weight_limit_constraints(
        user_request: str,
        allowed_positions: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        text = " ".join(str(user_request or "").lower().split())
        targets = []
        known_aliases = {
            alias
            for symbol, position in allowed_positions.items()
            for alias in (
                str(symbol or "").strip().lower(),
                str(position.get("prdt_name") or "").strip().lower(),
            )
            if len(alias) >= 2
        }
        for symbol, position in sorted(allowed_positions.items()):
            aliases = {
                str(symbol or "").strip().lower(),
                str(position.get("prdt_name") or "").strip().lower(),
            }
            maximum = None
            for alias in sorted(aliases, key=len, reverse=True):
                if len(alias) < 2:
                    continue
                match = re.search(
                    rf"(?<![0-9a-z]){re.escape(alias)}(?![0-9a-z])"
                    rf"(?P<between>.{{0,40}}?){_PERCENT_PATTERN.pattern}"
                    r"(?P<suffix>\s*(?:이하|한도))?",
                    text,
                    re.IGNORECASE,
                )
                if not match:
                    continue
                between = match.group("between").lower()
                suffix = str(match.group("suffix") or "").lower()
                if not any(
                    keyword in between or keyword in suffix
                    for keyword in ("최대", "이하", "한도", "at most")
                ):
                    continue
                if "현금" in between or "cash" in between:
                    continue
                crosses_other_alias = any(
                    other_alias not in aliases and other_alias in between
                    for other_alias in known_aliases
                )
                shared_limit = any(
                    keyword in between for keyword in ("각각", "모두", "전부")
                )
                if crosses_other_alias and not shared_limit:
                    continue
                maximum = float(match.group(2)) / 100
                break
            if maximum is not None:
                targets.append({"symbol": symbol, "max_weight": maximum})
        return targets

    @staticmethod
    def _position_quantity_constraints(
        user_request: str,
        allowed_positions: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        text = " ".join(str(user_request or "").lower().split())
        targets = []
        known_aliases = {
            alias
            for symbol, position in allowed_positions.items()
            for alias in (
                str(symbol or "").strip().lower(),
                str(position.get("prdt_name") or "").strip().lower(),
            )
            if len(alias) >= 2
        }
        for symbol, position in sorted(allowed_positions.items()):
            aliases = {
                str(symbol or "").strip().lower(),
                str(position.get("prdt_name") or "").strip().lower(),
            }
            quantity = None
            for alias in sorted(aliases, key=len, reverse=True):
                if len(alias) < 2:
                    continue
                match = re.search(
                    rf"(?<![0-9a-z]){re.escape(alias)}(?![0-9a-z])"
                    r"(?P<between>.{0,20}?)(\d+)\s*주(?:씩)?",
                    text,
                    re.IGNORECASE,
                )
                if match:
                    between = match.group("between").lower()
                    if "현금" in between or "cash" in between:
                        continue
                    if any(
                        keyword in between
                        for keyword in (
                            "s&p",
                            "sp500",
                            "snp500",
                            "단기채",
                            "개별주",
                            " etf",
                        )
                    ):
                        continue
                    crosses_other_alias = any(
                        other_alias not in aliases and other_alias in between
                        for other_alias in known_aliases
                    )
                    shared_quantity = any(
                        keyword in between for keyword in ("각각", "모두", "전부")
                    ) or match.group(0).endswith("주씩")
                    if crosses_other_alias and not shared_quantity:
                        continue
                    quantity = int(match.group(2))
                    break
            if quantity is None:
                for alias in sorted(aliases, key=len, reverse=True):
                    if len(alias) < 2:
                        continue
                    keep_match = re.search(
                        rf"(?<![0-9a-z]){re.escape(alias)}(?![0-9a-z])"
                        r"(?P<between>.{0,20}?)(?:유지|그대로)",
                        text,
                        re.IGNORECASE,
                    )
                    if not keep_match:
                        continue
                    between = keep_match.group("between").lower()
                    if any(
                        other_alias not in aliases and other_alias in between
                        for other_alias in known_aliases
                    ):
                        continue
                    try:
                        current_quantity = float(position.get("hldg_qty") or 0)
                    except (TypeError, ValueError):
                        continue
                    if current_quantity > 0 and current_quantity.is_integer():
                        quantity = int(current_quantity)
                        break
            if quantity is not None:
                targets.append({"symbol": symbol, "target_quantity": quantity})
        return targets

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
    def _ensure_held_positions_in_proposal(
        result: Any,
        held_positions: list[dict[str, Any]],
    ) -> None:
        if not isinstance(result, dict):
            return
        proposal = result.get("proposal")
        if not isinstance(proposal, dict) or proposal.get("status") != "proposed":
            return
        allocations = proposal.get("allocations") if isinstance(proposal, dict) else None
        if not isinstance(allocations, list):
            return
        proposed_symbols = {
            str(allocation.get("symbol") or "")
            for allocation in allocations
            if isinstance(allocation, dict)
        }
        for position in held_positions:
            symbol = str(position.get("pdno") or "")
            if not symbol or symbol in proposed_symbols:
                continue
            try:
                quantity = float(position.get("hldg_qty") or 0)
            except (TypeError, ValueError):
                continue
            if quantity <= 0 or not quantity.is_integer():
                continue
            source_url = str(position.get("market_data", {}).get("source_url") or "")
            allocations.append(
                {
                    "symbol": symbol,
                    "market": str(position.get("market") or ""),
                    "currency": str(position.get("currency") or ""),
                    "target_quantity": int(quantity),
                    "max_price_deviation_rate": 0.05,
                    "rationale": "누락된 현재 보유 종목을 기존 수량으로 유지합니다.",
                    "source_urls": [source_url] if source_url else [],
                }
            )
            proposed_symbols.add(symbol)

    @staticmethod
    def _deduplicate_proposal_allocations(result: Any) -> None:
        if not isinstance(result, dict):
            return
        proposal = result.get("proposal")
        allocations = proposal.get("allocations") if isinstance(proposal, dict) else None
        if not isinstance(allocations, list):
            return

        deduplicated = []
        indexes: dict[str, int] = {}
        for allocation in allocations:
            if not isinstance(allocation, dict):
                deduplicated.append(allocation)
                continue
            symbol = str(allocation.get("symbol") or "")
            if not symbol or symbol not in indexes:
                if symbol:
                    indexes[symbol] = len(deduplicated)
                deduplicated.append(allocation)
                continue

            index = indexes[symbol]
            existing = deduplicated[index]
            existing_quantity = existing.get("target_quantity")
            duplicate_quantity = allocation.get("target_quantity")
            use_duplicate = (
                isinstance(duplicate_quantity, int)
                and not isinstance(duplicate_quantity, bool)
                and (
                    not isinstance(existing_quantity, int)
                    or isinstance(existing_quantity, bool)
                    or duplicate_quantity > existing_quantity
                )
            )
            merged = deepcopy(allocation if use_duplicate else existing)
            deviations = [
                value
                for value in (
                    existing.get("max_price_deviation_rate"),
                    allocation.get("max_price_deviation_rate"),
                )
                if isinstance(value, (int, float)) and not isinstance(value, bool)
            ]
            if deviations:
                merged["max_price_deviation_rate"] = min(deviations)
            merged["source_urls"] = list(
                dict.fromkeys(
                    [
                        url
                        for item in (existing, allocation)
                        for url in item.get("source_urls") or []
                        if isinstance(url, str)
                    ]
                )
            )[:3]
            rationale = str(merged.get("rationale") or "").strip()
            merged["rationale"] = (
                f"{rationale} 동일 종목의 중복 제안을 하나의 최종 목표로 통합했습니다."
            ).strip()
            deduplicated[index] = merged

        proposal["allocations"] = deduplicated

    @staticmethod
    def _normalize_user_request_quantities(
        result: Any,
        snapshot: dict[str, Any],
        user_request_constraints: dict[str, Any],
    ) -> None:
        if not isinstance(result, dict) or not user_request_constraints:
            return
        proposal = result.get("proposal")
        if not isinstance(proposal, dict) or proposal.get("status") == "none":
            return
        allocations = proposal.get("allocations") if isinstance(proposal, dict) else None
        if not isinstance(allocations, list):
            return
        try:
            total_value = float(snapshot.get("total_evaluation_amount") or 0)
        except (TypeError, ValueError):
            return
        if total_value <= 0:
            return
        positions = {
            str(position.get("pdno") or ""): position
            for position in snapshot.get("positions") or []
        }
        target_sets = []
        for target in user_request_constraints.get("target_buckets") or []:
            bucket = str(target.get("bucket") or "")
            target_sets.append(
                (
                    target,
                    lambda symbol, position, expected=bucket: (
                        OllamaClient._allocation_bucket(symbol, position) == expected
                    ),
                )
            )
        for target in user_request_constraints.get("target_groups") or []:
            bucket = str(target.get("bucket") or "")
            country = str(target.get("country") or "")
            target_sets.append(
                (
                    target,
                    lambda symbol, position, expected_bucket=bucket, expected_country=country: (
                        OllamaClient._allocation_bucket(symbol, position)
                        == expected_bucket
                        and MARKET_COUNTRIES.get(
                            str(position.get("market") or ""), "UNKNOWN"
                        )
                        == expected_country
                    ),
                )
            )
        for target in user_request_constraints.get("target_symbols") or []:
            target_symbol = str(target.get("symbol") or "")
            target_sets.append(
                (
                    target,
                    lambda symbol, _position, expected=target_symbol: symbol == expected,
                )
            )

        proposed_symbols = {
            str(allocation.get("symbol") or "")
            for allocation in allocations
            if isinstance(allocation, dict)
        }
        capped_individual_symbols = set(
            user_request_constraints.get("individual_stock_symbols_within_cap") or []
        )
        for target, matches_target in target_sets:
            if any(
                symbol in positions and matches_target(symbol, positions[symbol])
                for symbol in proposed_symbols
            ):
                continue
            candidates = []
            for symbol, position in positions.items():
                if (
                    position.get("eligible_for_proposal") is False
                    and float(position.get("hldg_qty") or 0) == 0
                ):
                    continue
                if not matches_target(symbol, position):
                    continue
                if (
                    capped_individual_symbols
                    and OllamaClient._allocation_bucket(symbol, position)
                    == "individual_stocks"
                    and symbol not in capped_individual_symbols
                ):
                    continue
                market_data = position.get("market_data") or {}
                raw_price = (
                    market_data.get("price")
                    if str(position.get("currency") or "KRW") == "KRW"
                    else market_data.get("base_price")
                )
                try:
                    price = float(raw_price or 0)
                except (TypeError, ValueError):
                    continue
                if price > 0:
                    candidates.append((price, symbol, position))
            if not candidates:
                continue
            _price, symbol, position = min(candidates)
            source_url = str((position.get("market_data") or {}).get("source_url") or "")
            allocations.append(
                {
                    "symbol": symbol,
                    "market": str(position.get("market") or ""),
                    "currency": str(position.get("currency") or ""),
                    "target_quantity": 0,
                    "max_price_deviation_rate": 0.05,
                    "rationale": "사용자가 요청한 목표 자산군이 누락되지 않도록 포함했습니다.",
                    "source_urls": [source_url] if source_url else [],
                }
            )
            proposed_symbols.add(symbol)

        explicit_target_weight = OllamaClient._explicit_portfolio_weight(
            user_request_constraints,
            positions,
        )
        target_cash_weight = user_request_constraints.get("target_cash_weight")
        targets_cover_portfolio = (
            0.9999 <= explicit_target_weight <= 1.0001
            or user_request_constraints.get("fill_remainder_with_cash") is True
            or user_request_constraints.get("only_requested_positions") is True
        )
        if targets_cover_portfolio:
            for allocation in allocations:
                if not isinstance(allocation, dict):
                    continue
                symbol = str(allocation.get("symbol") or "")
                position = positions.get(symbol)
                if position and not any(
                    matches_target(symbol, position)
                    for _target, matches_target in target_sets
                ):
                    allocation["target_quantity"] = 0
        elif explicit_target_weight > 0 or user_request_constraints.get(
            "target_quantities"
        ):
            for allocation in allocations:
                if not isinstance(allocation, dict):
                    continue
                symbol = str(allocation.get("symbol") or "")
                position = positions.get(symbol)
                if not position or any(
                    matches_target(symbol, position)
                    for _target, matches_target in target_sets
                ):
                    continue
                try:
                    current_quantity = float(position.get("hldg_qty") or 0)
                except (TypeError, ValueError):
                    continue
                if current_quantity >= 0 and current_quantity.is_integer():
                    allocation["target_quantity"] = int(current_quantity)

        for target, matches_target in target_sets:
            target_weight = target.get("target_weight")
            if (
                isinstance(target_weight, bool)
                or not isinstance(target_weight, (int, float))
            ):
                continue
            priced_allocations = []
            for allocation in allocations:
                if not isinstance(allocation, dict):
                    continue
                symbol = str(allocation.get("symbol") or "")
                position = positions.get(symbol)
                if not position or not matches_target(symbol, position):
                    continue
                market_data = position.get("market_data") or {}
                raw_price = (
                    market_data.get("price")
                    if str(position.get("currency") or "KRW") == "KRW"
                    else market_data.get("base_price")
                )
                try:
                    price = float(raw_price or 0)
                except (TypeError, ValueError):
                    continue
                if price > 0:
                    priced_allocations.append((allocation, price))
            if not priced_allocations:
                continue
            target_notional = total_value * max(0.0, float(target_weight))
            OllamaClient._set_closest_target_quantities(
                priced_allocations,
                target_notional,
            )
            for allocation, price in priced_allocations:
                quantity = allocation["target_quantity"]
                rationale = str(allocation.get("rationale") or "").strip()
                adjustment = (
                    "애플리케이션이 사용자 요청 비중으로 목표 수량을 "
                    f"{quantity}주로 계산했습니다."
                )
                allocation["rationale"] = f"{rationale} {adjustment}".strip()

        individual_cap = user_request_constraints.get("max_individual_stock_weight")
        if not isinstance(individual_cap, bool) and isinstance(
            individual_cap, (int, float)
        ):
            for allocation in allocations:
                if not isinstance(allocation, dict):
                    continue
                symbol = str(allocation.get("symbol") or "")
                position = positions.get(symbol)
                if (
                    not position
                    or OllamaClient._allocation_bucket(symbol, position)
                    != "individual_stocks"
                ):
                    continue
                market_data = position.get("market_data") or {}
                raw_price = (
                    market_data.get("price")
                    if str(position.get("currency") or "KRW") == "KRW"
                    else market_data.get("base_price")
                )
                try:
                    price = float(raw_price or 0)
                except (TypeError, ValueError):
                    continue
                if price <= 0:
                    continue
                maximum_quantity = math.floor(
                    total_value * max(0.0, float(individual_cap)) / price
                )
                allocation["target_quantity"] = min(
                    int(allocation.get("target_quantity") or 0),
                    maximum_quantity,
                )

        if not isinstance(target_cash_weight, bool) and isinstance(
            target_cash_weight, (int, float)
        ):
            target_invested = max(0.0, 1.0 - float(target_cash_weight))
        elif targets_cover_portfolio:
            target_invested = 1.0
        else:
            target_invested = None
        if target_invested is not None:
            OllamaClient._reduce_target_overflow(
                allocations,
                positions,
                total_value,
                min(1.0, target_invested),
                target_sets,
                allow_nearest_overflow=(
                    target_invested < 1.0
                ),
                max_individual_stock_weight=individual_cap,
                restrict_additions_to_targets=targets_cover_portfolio,
            )

    @staticmethod
    def _apply_requested_max_symbol_weights(
        result: Any,
        snapshot: dict[str, Any],
        constraints: dict[str, Any],
    ) -> None:
        limits = constraints.get("max_symbol_weights") or []
        if not limits or not isinstance(result, dict):
            return
        proposal = result.get("proposal")
        allocations = proposal.get("allocations") if isinstance(proposal, dict) else None
        if not isinstance(allocations, list):
            return
        try:
            total_value = float(snapshot.get("total_evaluation_amount") or 0)
        except (TypeError, ValueError):
            return
        if total_value <= 0:
            return
        positions = {
            str(position.get("pdno") or ""): position
            for position in snapshot.get("positions") or []
        }
        allocations_by_symbol = {
            str(allocation.get("symbol") or ""): allocation
            for allocation in allocations
            if isinstance(allocation, dict)
        }
        for limit in limits:
            symbol = str(limit.get("symbol") or "")
            maximum = limit.get("max_weight")
            allocation = allocations_by_symbol.get(symbol)
            position = positions.get(symbol)
            if (
                allocation is None
                or position is None
                or isinstance(maximum, bool)
                or not isinstance(maximum, (int, float))
            ):
                continue
            market_data = position.get("market_data") or {}
            raw_price = (
                market_data.get("price")
                if str(position.get("currency") or "KRW") == "KRW"
                else market_data.get("base_price")
            )
            try:
                price = float(raw_price or 0)
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            maximum_quantity = math.floor(
                total_value * max(0.0, float(maximum)) / price
            )
            current_target = allocation.get("target_quantity")
            if (
                isinstance(current_target, int)
                and not isinstance(current_target, bool)
                and current_target > maximum_quantity
            ):
                allocation["target_quantity"] = maximum_quantity
                rationale = str(allocation.get("rationale") or "").strip()
                adjustment = (
                    "애플리케이션이 사용자 지정 종목 상한에 맞춰 목표 수량을 "
                    f"{maximum_quantity}주로 조정했습니다."
                )
                allocation["rationale"] = f"{rationale} {adjustment}".strip()

    @staticmethod
    def _apply_requested_target_quantities(
        result: Any,
        snapshot: dict[str, Any],
        constraints: dict[str, Any],
    ) -> None:
        targets = constraints.get("target_quantities") or []
        if not targets or not isinstance(result, dict):
            return
        proposal = result.get("proposal")
        if not isinstance(proposal, dict) or proposal.get("status") == "none":
            return
        allocations = proposal.get("allocations")
        if not isinstance(allocations, list):
            return
        positions = {
            str(position.get("pdno") or ""): position
            for position in snapshot.get("positions") or []
        }
        by_symbol = {
            str(allocation.get("symbol") or ""): allocation
            for allocation in allocations
            if isinstance(allocation, dict)
        }
        for target in targets:
            symbol = str(target.get("symbol") or "")
            quantity = target.get("target_quantity")
            position = positions.get(symbol)
            if (
                not position
                or isinstance(quantity, bool)
                or not isinstance(quantity, int)
                or quantity < 0
            ):
                continue
            allocation = by_symbol.get(symbol)
            if allocation is None:
                source_url = str(
                    (position.get("market_data") or {}).get("source_url") or ""
                )
                allocation = {
                    "symbol": symbol,
                    "market": str(position.get("market") or ""),
                    "currency": str(position.get("currency") or ""),
                    "target_quantity": quantity,
                    "max_price_deviation_rate": 0.05,
                    "rationale": "사용자가 지정한 목표 수량을 반영했습니다.",
                    "source_urls": [source_url] if source_url else [],
                }
                allocations.append(allocation)
                by_symbol[symbol] = allocation
            else:
                allocation["target_quantity"] = quantity

    @staticmethod
    def _set_closest_target_quantities(
        priced_allocations: list[tuple[dict[str, Any], float]],
        target_notional: float,
    ) -> None:
        target_per_allocation = target_notional / len(priced_allocations)
        for allocation, price in priced_allocations:
            allocation["target_quantity"] = max(
                0,
                math.floor(target_per_allocation / price + 0.5),
            )

        while True:
            current = sum(
                price * int(allocation["target_quantity"])
                for allocation, price in priced_allocations
            )
            current_error = abs(current - target_notional)
            best_change = None
            best_error = current_error
            for allocation, price in priced_allocations:
                quantity = int(allocation["target_quantity"])
                for delta in (-1, 1):
                    if quantity + delta < 0:
                        continue
                    candidate_error = abs(current + price * delta - target_notional)
                    if candidate_error + 1e-9 < best_error:
                        best_error = candidate_error
                        best_change = (allocation, quantity + delta)
            if best_change is None:
                return
            best_change[0]["target_quantity"] = best_change[1]

    @staticmethod
    def _reduce_target_overflow(
        allocations: list[dict[str, Any]],
        positions: dict[str, dict[str, Any]],
        total_value: float,
        target_invested_weight: float,
        target_sets: list[tuple[dict[str, Any], Any]],
        *,
        allow_nearest_overflow: bool,
        max_individual_stock_weight: Any = None,
        restrict_additions_to_targets: bool = False,
    ) -> None:
        priced = []
        for allocation in allocations:
            symbol = str(allocation.get("symbol") or "")
            position = positions.get(symbol)
            if not position:
                continue
            market_data = position.get("market_data") or {}
            raw_price = (
                market_data.get("price")
                if str(position.get("currency") or "KRW") == "KRW"
                else market_data.get("base_price")
            )
            try:
                price = float(raw_price or 0)
            except (TypeError, ValueError):
                continue
            if price > 0:
                priced.append((allocation, symbol, position, price))

        maximum_notional = total_value * target_invested_weight

        def notional() -> float:
            return sum(
                price * int(allocation.get("target_quantity") or 0)
                for allocation, _symbol, _position, price in priced
            )

        def request_error() -> float:
            error = (notional() / total_value - target_invested_weight) ** 2
            for target, matches_target in target_sets:
                target_weight = float(target.get("target_weight") or 0)
                actual = sum(
                    price * int(allocation.get("target_quantity") or 0)
                    for allocation, symbol, position, price in priced
                    if matches_target(symbol, position)
                ) / total_value
                error += (actual - target_weight) ** 2
            return error

        def targets_within_tolerance() -> bool:
            for target, matches_target in target_sets:
                target_weight = float(target.get("target_weight") or 0)
                matching = [
                    (allocation, price)
                    for allocation, symbol, position, price in priced
                    if matches_target(symbol, position)
                ]
                actual = sum(
                    price * int(allocation.get("target_quantity") or 0)
                    for allocation, price in matching
                ) / total_value
                granularities = [price / total_value for _allocation, price in matching]
                factor = 0.5 if target.get("symbol") else 1.5
                tolerance = max(granularities, default=0.0) * factor + 0.0001
                if abs(actual - target_weight) > tolerance:
                    return False
            return True

        while notional() > maximum_notional + 1e-6:
            best_allocation = None
            best_quantity = None
            best_error = request_error() if allow_nearest_overflow else float("inf")
            best_distance = abs(notional() - maximum_notional)
            overflow = notional() - maximum_notional
            for allocation, _symbol, _position, price in priced:
                quantity = int(allocation.get("target_quantity") or 0)
                if quantity <= 0:
                    continue
                reduction = (
                    1
                    if allow_nearest_overflow
                    else min(quantity, max(1, math.ceil(overflow / price)))
                )
                allocation["target_quantity"] = quantity - reduction
                candidate_error = request_error()
                candidate_is_valid = targets_within_tolerance()
                allocation["target_quantity"] = quantity
                if not candidate_is_valid:
                    continue
                candidate_distance = abs(
                    notional() - price * reduction - maximum_notional
                )
                if (
                    allow_nearest_overflow
                    and candidate_distance + 1e-6 < best_distance
                ) or (
                    not allow_nearest_overflow
                    and candidate_error < best_error
                ):
                    best_distance = candidate_distance
                    best_error = candidate_error
                    best_allocation = allocation
                    best_quantity = quantity - reduction
            if best_allocation is None:
                break
            best_allocation["target_quantity"] = best_quantity

        while True:
            current_error = request_error()
            current_distance = abs(notional() - maximum_notional)
            best_allocation = None
            best_error = current_error
            best_distance = current_distance
            for allocation, symbol, position, price in priced:
                if restrict_additions_to_targets and not any(
                    matches_target(symbol, position)
                    for _target, matches_target in target_sets
                ):
                    continue
                candidate_notional = notional() + price
                if (
                    candidate_notional > maximum_notional + 1e-6
                    and (
                        not allow_nearest_overflow
                        or candidate_notional - maximum_notional > price / 2 + 1e-6
                    )
                ):
                    continue
                quantity = int(allocation.get("target_quantity") or 0)
                if (
                    OllamaClient._allocation_bucket(symbol, position)
                    == "individual_stocks"
                    and not isinstance(max_individual_stock_weight, bool)
                    and isinstance(max_individual_stock_weight, (int, float))
                    and price * (quantity + 1) / total_value
                    > float(max_individual_stock_weight) + 0.0001
                ):
                    continue
                allocation["target_quantity"] = quantity + 1
                candidate_error = request_error()
                candidate_is_valid = targets_within_tolerance()
                allocation["target_quantity"] = quantity
                if not candidate_is_valid:
                    continue
                candidate_distance = abs(candidate_notional - maximum_notional)
                if allow_nearest_overflow:
                    better_candidate = candidate_distance + 1e-6 < best_distance
                else:
                    better_candidate = (
                        candidate_error + 1e-12 < best_error
                        or (
                            abs(candidate_error - best_error) <= 1e-12
                            and candidate_distance + 1e-6 < best_distance
                        )
                    )
                if better_candidate:
                    best_distance = candidate_distance
                    best_error = candidate_error
                    best_allocation = allocation
            if best_allocation is None:
                return
            best_allocation["target_quantity"] = (
                int(best_allocation.get("target_quantity") or 0) + 1
            )

    @staticmethod
    def _normalize_proposal_quantities(
        result: Any,
        snapshot: dict[str, Any],
        risk_constraints: dict[str, Any] | None,
    ) -> None:
        if not isinstance(result, dict) or not isinstance(risk_constraints, dict):
            return
        proposal = result.get("proposal")
        allocations = proposal.get("allocations") if isinstance(proposal, dict) else None
        if not isinstance(allocations, list):
            return
        try:
            total_value = float(snapshot.get("total_evaluation_amount") or 0)
            max_position_weight = float(
                risk_constraints.get("max_position_weight", 1)
            )
            max_country_weight = float(
                risk_constraints.get("max_country_weight", 1)
            )
            max_currency_weight = float(
                risk_constraints.get("max_currency_weight", 1)
            )
            min_cash_weight = float(risk_constraints.get("min_cash_weight", 0))
        except (TypeError, ValueError):
            return
        if total_value <= 0:
            return

        positions = {
            str(position.get("pdno") or ""): position
            for position in snapshot.get("positions") or []
        }
        entries = []
        for allocation in allocations:
            if not isinstance(allocation, dict):
                continue
            symbol = str(allocation.get("symbol") or "")
            position = positions.get(symbol)
            quantity = allocation.get("target_quantity")
            if (
                not position
                or isinstance(quantity, bool)
                or not isinstance(quantity, int)
                or quantity < 0
            ):
                continue
            market_data = position.get("market_data") or {}
            raw_price = (
                market_data.get("price")
                if str(position.get("currency") or "KRW") == "KRW"
                else market_data.get("base_price")
            )
            try:
                price = float(raw_price or 0)
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            maximum_quantity = math.floor(
                total_value * max(0.0, max_position_weight) / price
            )
            capped_quantity = min(quantity, maximum_quantity)
            allocation["target_quantity"] = capped_quantity
            entries.append(
                {
                    "allocation": allocation,
                    "original_quantity": quantity,
                    "quantity": capped_quantity,
                    "price": price,
                    "country": MARKET_COUNTRIES.get(
                        str(position.get("market") or ""), "UNKNOWN"
                    ),
                    "currency": str(position.get("currency") or "UNKNOWN"),
                }
            )
        if not entries:
            return

        scales = [1.0] * len(entries)
        total_notional = sum(
            entry["price"] * entry["quantity"] for entry in entries
        )
        investable = total_value * max(0.0, 1.0 - min_cash_weight)
        if total_notional > investable and total_notional > 0:
            total_scale = investable / total_notional
            scales = [min(scale, total_scale) for scale in scales]

        for group_key, group_limit in (
            ("country", max_country_weight),
            ("currency", max_currency_weight),
        ):
            group_totals: dict[str, float] = {}
            for entry in entries:
                group = str(entry[group_key])
                group_totals[group] = group_totals.get(group, 0.0) + (
                    entry["price"] * entry["quantity"]
                )
            for group, group_total in group_totals.items():
                maximum = total_value * max(0.0, group_limit)
                if group_total <= maximum or group_total <= 0:
                    continue
                group_scale = maximum / group_total
                for index, entry in enumerate(entries):
                    if entry[group_key] == group:
                        scales[index] = min(scales[index], group_scale)

        for entry, scale in zip(entries, scales):
            quantity = math.floor(entry["quantity"] * max(0.0, scale))
            allocation = entry["allocation"]
            allocation["target_quantity"] = quantity
            if quantity == entry["original_quantity"]:
                continue
            rationale = str(allocation.get("rationale") or "").strip()
            adjustment = (
                "애플리케이션이 계좌 총자산과 리스크 한도로 목표 수량을 "
                f"{quantity}주로 조정했습니다."
            )
            allocation["rationale"] = f"{rationale} {adjustment}".strip()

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

        proposal = result.get("proposal")
        if OllamaClient._sanitize_policy_compliance_claims(result):
            OllamaClient._preserve_reduced_holdings(
                proposal,
                snapshot or {},
                user_request_constraints or {},
            )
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
        if proposal_required and not OllamaClient._proposal_changes_quantities(
            proposal,
            snapshot or {},
        ):
            raise OllamaApiError(
                "모든 목표 수량이 현재 보유 수량과 모두 같습니다. "
                "허용 후보와 시세를 사용해 실제 수량 변경이 있는 새 제안을 작성하세요."
            )
        OllamaClient._validate_user_request_constraints(
            proposal,
            snapshot or {},
            user_request_constraints or {},
        )

    @staticmethod
    def _proposal_changes_quantities(
        proposal: Any,
        snapshot: dict[str, Any],
    ) -> bool:
        if not isinstance(proposal, dict):
            return False
        current_quantities = {}
        for position in snapshot.get("positions") or []:
            try:
                current_quantities[str(position.get("pdno") or "")] = int(
                    float(position.get("hldg_qty") or 0)
                )
            except (TypeError, ValueError):
                continue
        return any(
            isinstance(allocation, dict)
            and isinstance(allocation.get("target_quantity"), int)
            and not isinstance(allocation.get("target_quantity"), bool)
            and allocation["target_quantity"]
            != current_quantities.get(str(allocation.get("symbol") or ""), 0)
            for allocation in proposal.get("allocations") or []
        )

    @staticmethod
    def _sanitize_policy_compliance_claims(result: dict[str, Any]) -> bool:
        removed_claim = False
        summary = str(result.get("summary") or "")
        result["summary"] = OllamaClient._without_policy_compliance_claims(
            summary,
            "투자 위험과 목표 포트폴리오를 검토했습니다.",
        )
        removed_claim = result["summary"] != summary.strip()
        for observation in result.get("observations") or []:
            title = str(observation.get("title") or "")
            detail = str(observation.get("detail") or "")
            observation["title"] = OllamaClient._without_policy_compliance_claims(
                title,
                "투자 위험 검토",
            )
            observation["detail"] = OllamaClient._without_policy_compliance_claims(
                detail,
                "정책 판단과 별도로 투자 위험을 검토했습니다.",
            )
            removed_claim = removed_claim or observation["title"] != title.strip()
            removed_claim = removed_claim or observation["detail"] != detail.strip()
        for field in ("risks", "data_gaps"):
            sanitized_values = []
            for value in result.get(field) or []:
                original = str(value)
                sanitized = OllamaClient._without_policy_compliance_claims(
                    original, ""
                )
                removed_claim = removed_claim or sanitized != original.strip()
                if sanitized:
                    sanitized_values.append(sanitized)
            result[field] = sanitized_values
        proposal = result.get("proposal")
        if isinstance(proposal, dict):
            for allocation in proposal.get("allocations") or []:
                if isinstance(allocation, dict):
                    rationale = str(allocation.get("rationale") or "")
                    allocation["rationale"] = (
                        OllamaClient._without_policy_compliance_claims(
                            rationale,
                            "투자 위험과 목표 포트폴리오 구성을 고려했습니다.",
                        )
                    )
                    removed_claim = (
                        removed_claim
                        or allocation["rationale"] != rationale.strip()
                    )
        return removed_claim

    @staticmethod
    def _preserve_reduced_holdings(
        proposal: Any,
        snapshot: dict[str, Any],
        user_request_constraints: dict[str, Any] | None = None,
    ) -> None:
        if not isinstance(proposal, dict):
            return
        constraints = user_request_constraints or {}
        positions = {
            str(position.get("pdno") or ""): position
            for position in snapshot.get("positions") or []
        }
        if (
            constraints.get("only_requested_positions") is True
            or constraints.get("fill_remainder_with_cash") is True
            or OllamaClient._explicit_portfolio_weight(constraints, positions)
            >= 0.9999
        ):
            return
        explicit_symbols = {
            str(target.get("symbol") or "")
            for key in ("target_symbols", "target_quantities")
            for target in constraints.get(key) or []
            if target.get("symbol")
        }
        current_quantities = {}
        for position in snapshot.get("positions") or []:
            try:
                quantity = float(position.get("hldg_qty") or 0)
            except (TypeError, ValueError):
                continue
            if quantity > 0 and quantity.is_integer():
                current_quantities[str(position.get("pdno") or "")] = int(quantity)
        for allocation in proposal.get("allocations") or []:
            if not isinstance(allocation, dict):
                continue
            current_quantity = current_quantities.get(
                str(allocation.get("symbol") or "")
            )
            if str(allocation.get("symbol") or "") in explicit_symbols:
                continue
            target_quantity = allocation.get("target_quantity")
            if (
                current_quantity is not None
                and isinstance(target_quantity, int)
                and not isinstance(target_quantity, bool)
                and target_quantity < current_quantity
            ):
                allocation["target_quantity"] = current_quantity
                allocation["rationale"] = (
                    "AI의 정책 준수 단정을 제거하여 현재 보유 수량을 유지합니다."
                )

    @staticmethod
    def _without_policy_compliance_claims(text: str, fallback: str) -> str:
        policy_terms = (
            "리스크 제약",
            "리스크 한도",
            "리스크 관리 기준",
            "투자 제한 조건",
            "시장 참여 제한",
            "risk constraint",
            "risk limit",
            "risk policy",
            "investment restriction",
        )
        judgment_terms = (
            "위반",
            "위배",
            "초과",
            "준수",
            "제한",
            "불가",
            "금지",
            "violat",
            "breach",
            "compli",
            "restrict",
            "prohibit",
        )
        sentences = re.split(r"(?<=[.!?])\s+|[\r\n]+", text.strip())
        kept = []
        for sentence in sentences:
            normalized = " ".join(sentence.lower().split())
            is_policy_judgment = any(
                term in normalized for term in policy_terms
            ) and any(
                term in normalized for term in judgment_terms
            )
            if normalized and not is_policy_judgment:
                kept.append(sentence.strip())
        return " ".join(kept).strip() or fallback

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
        allocations_by_symbol = {
            str(allocation.get("symbol") or ""): allocation
            for allocation in allocations
            if isinstance(allocation, dict)
        }
        for target in constraints.get("target_quantities") or []:
            symbol = str(target.get("symbol") or "")
            target_quantity = target.get("target_quantity")
            allocation = allocations_by_symbol.get(symbol)
            if not allocation:
                raise OllamaApiError(
                    f"요청한 종목이 목표 포트폴리오에서 빠졌습니다: {symbol}"
                )
            if allocation.get("target_quantity") != target_quantity:
                raise OllamaApiError(
                    f"{symbol} 목표 수량이 요청과 다릅니다: "
                    f"요청 {target_quantity}주, 제안 "
                    f"{allocation.get('target_quantity')}주"
                )
        if constraints.get("only_requested_positions") is True:
            direct_symbols = {
                str(target.get("symbol") or "")
                for key in ("target_symbols", "target_quantities")
                for target in constraints.get(key) or []
                if target.get("symbol")
            }
            requested_buckets = {
                str(target.get("bucket") or "")
                for target in constraints.get("target_buckets") or []
                if target.get("bucket")
            }
            requested_groups = {
                (
                    str(target.get("country") or ""),
                    str(target.get("bucket") or ""),
                )
                for target in constraints.get("target_groups") or []
                if target.get("country") and target.get("bucket")
            }
            for symbol, allocation in allocations_by_symbol.items():
                if int(allocation.get("target_quantity") or 0) <= 0:
                    continue
                position = positions.get(symbol, {})
                bucket = OllamaClient._allocation_bucket(symbol, position)
                country = MARKET_COUNTRIES.get(
                    str(position.get("market") or ""), "UNKNOWN"
                )
                if (
                    symbol in direct_symbols
                    or bucket in requested_buckets
                    or (country, bucket) in requested_groups
                ):
                    continue
                raise OllamaApiError(
                    f"'만 보유' 요청에 포함되지 않은 종목의 목표 수량이 0이 아닙니다: {symbol}"
                )
        allocation_weights, one_share_weights = (
            OllamaClient._proposal_allocation_weights(
                allocations,
                positions,
                snapshot.get("total_evaluation_amount"),
            )
        )
        for limit in constraints.get("max_symbol_weights") or []:
            symbol = str(limit.get("symbol") or "")
            maximum = limit.get("max_weight")
            if (
                not symbol
                or isinstance(maximum, bool)
                or not isinstance(maximum, (int, float))
            ):
                continue
            actual = allocation_weights.get(symbol, 0.0)
            if actual > float(maximum) + 0.0001:
                raise OllamaApiError(
                    f"{symbol} 목표 비중이 사용자 지정 상한을 초과합니다: "
                    f"상한 {float(maximum):.2%}, 제안 {actual:.2%}"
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
                    max(
                        bucket_tolerances.get(bucket, 0.0),
                        one_share_weights.get(symbol, 0.0),
                    )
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
            tolerance = max(
                0.0001,
                bucket_tolerances.get(bucket, 0.0) * 1.5 + 0.0001,
            )
            if abs(actual - float(target_weight)) > tolerance:
                raise OllamaApiError(
                    f"{OllamaClient._bucket_label(bucket)} 목표 비중이 요청과 다릅니다: "
                    f"요청 {float(target_weight):.2%}, 제안 {actual:.2%}"
                )

        for target in constraints.get("target_groups") or []:
            country = str(target.get("country") or "")
            bucket = str(target.get("bucket") or "")
            target_weight = target.get("target_weight")
            if (
                not country
                or not bucket
                or isinstance(target_weight, bool)
                or not isinstance(target_weight, (int, float))
            ):
                continue
            group_symbols = [
                symbol
                for symbol, allocation_bucket in allocation_buckets.items()
                if allocation_bucket == bucket
                and MARKET_COUNTRIES.get(
                    str(positions.get(symbol, {}).get("market") or ""), "UNKNOWN"
                )
                == country
            ]
            actual = sum(allocation_weights.get(symbol, 0.0) for symbol in group_symbols)
            granularities = [
                one_share_weights[symbol]
                for symbol in group_symbols
                if symbol in one_share_weights
            ]
            tolerance = max(
                0.0001,
                (max(granularities) * 1.5 + 0.0001)
                if granularities
                else 0.0001,
            )
            if abs(actual - float(target_weight)) > tolerance:
                raise OllamaApiError(
                    f"{country} {OllamaClient._bucket_label(bucket)} 목표 비중이 요청과 다릅니다: "
                    f"요청 {float(target_weight):.2%}, 제안 {actual:.2%}"
                )

        for target in constraints.get("target_symbols") or []:
            symbol = str(target.get("symbol") or "")
            target_weight = target.get("target_weight")
            if (
                not symbol
                or isinstance(target_weight, bool)
                or not isinstance(target_weight, (int, float))
            ):
                continue
            if symbol not in allocation_weights:
                raise OllamaApiError(f"요청한 종목이 목표 포트폴리오에서 빠졌습니다: {symbol}")
            actual = allocation_weights[symbol]
            tolerance = max(0.0001, one_share_weights[symbol] / 2 + 0.0001)
            if abs(actual - float(target_weight)) > tolerance:
                raise OllamaApiError(
                    f"{symbol} 목표 비중이 요청과 다릅니다: "
                    f"요청 {float(target_weight):.2%}, 제안 {actual:.2%}"
                )

        individual_cap = constraints.get("max_individual_stock_weight")
        individual_target = next(
            (
                float(target.get("target_weight"))
                for target in constraints.get("target_buckets") or []
                if target.get("bucket") == "individual_stocks"
                and not isinstance(target.get("target_weight"), bool)
                and isinstance(target.get("target_weight"), (int, float))
            ),
            None,
        )
        if (
            individual_target is not None
            and not isinstance(individual_cap, bool)
            and isinstance(individual_cap, (int, float))
        ):
            selected_individual_symbols = [
                symbol
                for symbol, bucket in allocation_buckets.items()
                if bucket == "individual_stocks" and symbol in one_share_weights
            ]
            selected_capacities = [
                one_share_weights[symbol]
                * math.floor(float(individual_cap) / one_share_weights[symbol])
                for symbol in selected_individual_symbols
                if 0 < one_share_weights[symbol] <= float(individual_cap) + 0.0001
            ]
            selected_maximum = sum(selected_capacities)
            selected_tolerance = (
                max(
                    (
                        one_share_weights[symbol]
                        for symbol in selected_individual_symbols
                        if symbol in one_share_weights
                    ),
                    default=0.0,
                )
                / 2
            )
            if selected_maximum + selected_tolerance + 0.0001 < individual_target:
                try:
                    total_value = float(snapshot.get("total_evaluation_amount") or 0)
                except (TypeError, ValueError):
                    total_value = 0.0
                candidate_capacities = []
                if total_value > 0:
                    for symbol, position in positions.items():
                        if (
                            OllamaClient._allocation_bucket(symbol, position)
                            != "individual_stocks"
                        ):
                            continue
                        market_data = position.get("market_data") or {}
                        raw_price = (
                            market_data.get("price")
                            if str(position.get("currency") or "KRW") == "KRW"
                            else market_data.get("base_price")
                        )
                        try:
                            one_share = float(raw_price or 0) / total_value
                        except (TypeError, ValueError, ZeroDivisionError):
                            continue
                        if not 0 < one_share <= float(individual_cap) + 0.0001:
                            continue
                        maximum = one_share * math.floor(
                            float(individual_cap) / one_share
                        )
                        candidate_capacities.append((maximum, symbol))
                suggestions = ", ".join(
                    f"{symbol}({maximum:.2%})"
                    for maximum, symbol in sorted(
                        candidate_capacities,
                        reverse=True,
                    )[:8]
                )
                raise OllamaApiError(
                    "선택한 개별주만으로는 종목별 상한을 지키며 목표 비중을 채울 수 "
                    f"없습니다: 목표 {individual_target:.2%}, 선택 종목의 최대 합계 "
                    f"{selected_maximum:.2%}. 최대 가능 비중이 큰 허용 후보를 "
                    f"추가하거나 교체하세요: {suggestions}"
                )

        cash_target = constraints.get("target_cash_weight")
        if not isinstance(cash_target, bool) and isinstance(cash_target, (int, float)):
            actual_cash = 1.0 - sum(allocation_weights.values())
            granularities = list(one_share_weights.values())
            target_set_count = sum(
                len(constraints.get(key) or [])
                for key in ("target_buckets", "target_groups", "target_symbols")
            )
            cash_granularity_factor = 1.0 if target_set_count > 1 else 0.5
            tolerance = max(
                0.0001,
                (min(granularities) * cash_granularity_factor + 0.0001)
                if granularities
                else 0.0001,
            )
            cash_error = abs(actual_cash - float(cash_target))
            locally_closest = OllamaClient._cash_target_is_locally_closest(
                allocations,
                allocation_weights,
                one_share_weights,
                allocation_buckets,
                float(cash_target),
                constraints.get("max_individual_stock_weight"),
                constraints,
                positions,
            )
            if cash_error > tolerance and not locally_closest:
                raise OllamaApiError(
                    "현금 목표 비중이 요청과 다릅니다: "
                    f"요청 {float(cash_target):.2%}, 제안 {actual_cash:.2%}"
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

        minimum_individual_count = constraints.get("minimum_individual_stock_count")
        if (
            not isinstance(minimum_individual_count, bool)
            and isinstance(minimum_individual_count, int)
        ):
            positive_individual_count = sum(
                1
                for allocation in allocations
                if isinstance(allocation, dict)
                and allocation_buckets.get(str(allocation.get("symbol") or ""))
                == "individual_stocks"
                and isinstance(allocation.get("target_quantity"), int)
                and not isinstance(allocation.get("target_quantity"), bool)
                and allocation["target_quantity"] > 0
            )
            if positive_individual_count < minimum_individual_count:
                raise OllamaApiError(
                    "개별주 종목 수가 요청을 충족하지 못합니다: "
                    f"최소 {minimum_individual_count}개, 제안 {positive_individual_count}개"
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
    def _cash_target_is_locally_closest(
        allocations: list[dict[str, Any]],
        allocation_weights: dict[str, float],
        one_share_weights: dict[str, float],
        allocation_buckets: dict[str, str],
        cash_target: float,
        individual_cap: Any,
        constraints: dict[str, Any] | None = None,
        positions: dict[str, dict[str, Any]] | None = None,
    ) -> bool:
        actual_cash = 1.0 - sum(allocation_weights.values())
        current_error = abs(actual_cash - cash_target)
        explicit_target_weight = OllamaClient._explicit_portfolio_weight(
            constraints or {},
            positions or {},
        )
        targets_cover_portfolio = 0.9999 <= explicit_target_weight <= 1.0001

        def is_explicitly_targeted(symbol: str) -> bool:
            if any(
                str(target.get("symbol") or "") == symbol
                for target in (constraints or {}).get("target_symbols") or []
            ):
                return True
            bucket = allocation_buckets.get(symbol)
            if any(
                str(target.get("bucket") or "") == bucket
                for target in (constraints or {}).get("target_buckets") or []
            ):
                return True
            country = MARKET_COUNTRIES.get(
                str((positions or {}).get(symbol, {}).get("market") or ""),
                "UNKNOWN",
            )
            return any(
                str(target.get("bucket") or "") == bucket
                and str(target.get("country") or "") == country
                for target in (constraints or {}).get("target_groups") or []
            )

        for allocation in allocations:
            if not isinstance(allocation, dict):
                continue
            symbol = str(allocation.get("symbol") or "")
            granularity = one_share_weights.get(symbol)
            if not granularity:
                continue
            quantity = allocation.get("target_quantity")
            if (
                not isinstance(quantity, int)
                or isinstance(quantity, bool)
                or quantity < 0
            ):
                continue
            for delta in (-1, 1):
                if quantity + delta < 0:
                    continue
                if (
                    delta > 0
                    and targets_cover_portfolio
                    and not is_explicitly_targeted(symbol)
                ):
                    continue
                candidate_weight = allocation_weights.get(symbol, 0.0) + (
                    granularity * delta
                )
                if candidate_weight < -0.0001:
                    continue
                if (
                    delta > 0
                    and allocation_buckets.get(symbol) == "individual_stocks"
                    and not isinstance(individual_cap, bool)
                    and isinstance(individual_cap, (int, float))
                    and candidate_weight > float(individual_cap) + 0.0001
                ):
                    continue
                candidate_cash = actual_cash - granularity * delta
                if abs(candidate_cash - cash_target) + 1e-9 < current_error:
                    candidate_weights = dict(allocation_weights)
                    candidate_weights[symbol] = candidate_weight
                    if not OllamaClient._allocation_weights_meet_targets(
                        candidate_weights,
                        one_share_weights,
                        allocation_buckets,
                        positions or {},
                        constraints or {},
                    ):
                        continue
                    return False
        return True

    @staticmethod
    def _explicit_portfolio_weight(
        constraints: dict[str, Any],
        positions: dict[str, dict[str, Any]],
    ) -> float:
        total = 0.0
        cash_weight = constraints.get("target_cash_weight")
        if not isinstance(cash_weight, bool) and isinstance(
            cash_weight, (int, float)
        ):
            total += float(cash_weight)

        bucket_targets = {
            str(target.get("bucket") or "")
            for target in constraints.get("target_buckets") or []
        }
        group_targets = {
            (
                str(target.get("country") or ""),
                str(target.get("bucket") or ""),
            )
            for target in constraints.get("target_groups") or []
        }
        for key in ("target_buckets", "target_groups"):
            total += sum(
                float(target.get("target_weight") or 0)
                for target in constraints.get(key) or []
            )
        for target in constraints.get("target_symbols") or []:
            symbol = str(target.get("symbol") or "")
            position = positions.get(symbol, {})
            bucket = OllamaClient._allocation_bucket(symbol, position)
            country = MARKET_COUNTRIES.get(
                str(position.get("market") or ""),
                "UNKNOWN",
            )
            if bucket in bucket_targets or (country, bucket) in group_targets:
                continue
            total += float(target.get("target_weight") or 0)
        return total

    @staticmethod
    def _allocation_weights_meet_targets(
        allocation_weights: dict[str, float],
        one_share_weights: dict[str, float],
        allocation_buckets: dict[str, str],
        positions: dict[str, dict[str, Any]],
        constraints: dict[str, Any],
    ) -> bool:
        for target in constraints.get("target_buckets") or []:
            bucket = str(target.get("bucket") or "")
            target_weight = float(target.get("target_weight") or 0)
            symbols = [
                symbol
                for symbol, allocation_bucket in allocation_buckets.items()
                if allocation_bucket == bucket
            ]
            actual = sum(allocation_weights.get(symbol, 0.0) for symbol in symbols)
            tolerance = (
                max(
                    (one_share_weights.get(symbol, 0.0) for symbol in symbols),
                    default=0.0,
                )
                * 1.5
                + 0.0001
            )
            if abs(actual - target_weight) > tolerance:
                return False
        for target in constraints.get("target_groups") or []:
            bucket = str(target.get("bucket") or "")
            country = str(target.get("country") or "")
            target_weight = float(target.get("target_weight") or 0)
            symbols = [
                symbol
                for symbol, allocation_bucket in allocation_buckets.items()
                if allocation_bucket == bucket
                and MARKET_COUNTRIES.get(
                    str(positions.get(symbol, {}).get("market") or ""),
                    "UNKNOWN",
                )
                == country
            ]
            actual = sum(allocation_weights.get(symbol, 0.0) for symbol in symbols)
            tolerance = (
                max(
                    (one_share_weights.get(symbol, 0.0) for symbol in symbols),
                    default=0.0,
                )
                * 1.5
                + 0.0001
            )
            if abs(actual - target_weight) > tolerance:
                return False
        for target in constraints.get("target_symbols") or []:
            symbol = str(target.get("symbol") or "")
            target_weight = float(target.get("target_weight") or 0)
            tolerance = one_share_weights.get(symbol, 0.0) / 2 + 0.0001
            if abs(allocation_weights.get(symbol, 0.0) - target_weight) > tolerance:
                return False
        return True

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
            normalized_symbol in {"BIL", "SGOV"}
            or "0-3 month" in name
            or "1-3 month" in name
            or "t-bill" in name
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
        except OSError as exc:
            raise OllamaTransientError(
                f"Ollama 연결이 응답 도중 끊겼습니다: {exc}"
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
