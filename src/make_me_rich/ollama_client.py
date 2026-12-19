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
from make_me_rich.risk import (
    _is_fund,
    instrument_country,
    project_account_after_plan,
)


class OllamaApiError(RuntimeError):
    pass


class OllamaConstraintError(OllamaApiError):
    pass


class OllamaTransientError(OllamaApiError):
    pass


_PERCENT_PATTERN = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|퍼센트|프로|percent)", re.IGNORECASE)


def _position_aliases(symbol: object, position: dict[str, Any]) -> set[str]:
    """The names a user might use for one position: its symbol and product name."""
    return {
        str(symbol or "").strip().lower(),
        str(position.get("prdt_name") or "").strip().lower(),
    }


def _request_alias_context(
    user_request: str,
    allowed_positions: dict[str, dict[str, Any]],
) -> tuple[str, set[str]]:
    """Normalize the request text and collect every alias worth matching in it.

    Aliases shorter than two characters are dropped because they match almost
    anything. Shared by the per-position constraint parsers so they all agree on
    what counts as a mention.
    """
    text = " ".join(str(user_request or "").lower().split())
    known_aliases = {
        alias
        for symbol, position in allowed_positions.items()
        for alias in _position_aliases(symbol, position)
        if len(alias) >= 2
    }
    return text, known_aliases


def _krw_basis_price(position: dict[str, Any]) -> float | None:
    """Unit price for valuing a position in the account's base currency.

    Domestic rows are already quoted in KRW; overseas rows carry a converted
    `base_price`. Returns None when no usable price is available.
    """
    market_data = position.get("market_data") or {}
    raw_price = (
        market_data.get("price")
        if str(position.get("currency") or "KRW") == "KRW"
        else market_data.get("base_price")
    )
    try:
        price = float(raw_price or 0)
    except (TypeError, ValueError):
        return None
    return price if price > 0 else None


#: The vocabulary the enforcement layer speaks. A readback naming anything else
#: is dropped rather than enforced as something it was not.
#: What a plan aims for when the user asked for nothing in particular.
#: Left with no number the model proposed holding still: a live run spent every
#: attempt returning the current quantities unchanged on an account that was
#: 81% cash, and failed after 22 minutes. A floor to aim at is what it lacked.
#:
#: Guidance, never a constraint. It travels in `planning_goal`, which is prompt
#: text, and is not added to `user_request_constraints`, which the application
#: enforces and would refuse a plan for missing. Sitting in cash through a
#: volatile market is a decision the model is supposed to be able to make; it
#: has to say why when it does.
DEFAULT_INVESTED_WEIGHT_FLOOR = 0.60

_UNDERSTOOD_BUCKETS = {"s_and_p_500", "short_term_bond_etf", "individual_stocks"}
_UNDERSTOOD_COUNTRIES = {"KR", "US"}
#: A cash constraint may name the currency it applies to. "원화 예수금 30%" and
#: "현금 30%" are different requests in an account holding more than one
#: currency, and only the first is answered by selling or buying KRX symbols.
_CASH_KINDS = {
    "cash_weight": "target",
    "min_cash_weight": "minimum",
    "max_cash_weight": "maximum",
}

#: The sizing note this module adds to an allocation's rationale, so a later
#: pass can replace its own note instead of stacking another one after it.
_QUANTITY_ADJUSTMENT_NOTE = re.compile(
    r"\s*애플리케이션이 [^.]*?에 맞춰 목표 수량을 \d+주로 조정했습니다\."
)


def _held_quantity(position: dict[str, Any]) -> int:
    """Shares currently held, or 0 when the row is a candidate rather than a holding."""
    try:
        return max(0, int(float(position.get("hldg_qty") or 0)))
    except (TypeError, ValueError):
        return 0


def _proposal_context(
    proposal: Any, snapshot: dict[str, Any]
) -> tuple[list[Any], float, dict[str, dict[str, Any]]] | None:
    """Unpack the allocations, account value, and positions a rule needs.

    Returns None when the proposal or snapshot cannot support a weight
    calculation, so callers can bail out without re-checking each part.
    """
    allocations = proposal.get("allocations") if isinstance(proposal, dict) else None
    if not isinstance(allocations, list):
        return None
    try:
        total_value = float(snapshot.get("total_evaluation_amount") or 0)
    except (TypeError, ValueError):
        return None
    if total_value <= 0:
        return None
    positions = {
        str(position.get("pdno") or ""): position
        for position in snapshot.get("positions") or []
    }
    return allocations, total_value, positions

# System prompt for `OllamaClient.analyze_snapshot`. Pure static text: it takes no
# runtime values, so it lives here rather than being rebuilt on every call.
_ANALYSIS_INSTRUCTIONS = (
    "응답은 제공된 format JSON schema를 만족하는 JSON 객체 하나만 반환한다. Markdown 코드 블록이나 JSON 밖의 설명을 절대 "
    "추가하지 않는다. 당신은 읽기 전용 포트폴리오 리스크 분석가다. 제공된 계좌 스냅샷만 사용한다. 자료에 없는 시장 상황, 뉴스, 가격 전망을 만들지 "
    "않는다. 주문이나 매수·매도 지시를 생성하지 않는다. proposal_required가 false인 분석에서는 hold 또는 review 중 하나를 "
    "결정한다. 보유 주식이 없으면 이를 포지션 부재가 아니라 현금 100% 배분으로 해석한다. 현재 비중은 현금을 포함한 "
    "total_evaluation_amount_krw를 분모로 계산한다. 주식만 놓고 계산한 비중을 전체 자산 비중이라고 표현하지 않는다. 리스크 정책 위반 "
    "여부는 애플리케이션이 계산하므로 요약, 관찰, 위험, 제안 근거에서 정책 위반·준수 여부를 단정하지 않는다. 투자 제한 조건이나 시장 참여 제한을 만들지 "
    "않고 투자 위험만 설명한다. analysis_mode가 initial_portfolio이면 보유 종목이 없다는 이유만으로 hold하지 않는다. 후보 종목별 "
    "시세와 출처가 있으면 risk_constraints를 지키는 첫 목표 포트폴리오를 구성하고 decision을 review, proposal.status를 "
    "proposed로 작성한다. 목표 수량에서 계산한 신규 투자액은 max_daily_turnover 한도를 넘지 않는다. proposal_required가 "
    "false이고 근거가 실제로 부족할 때만 현금 배분 유지 여부를 판단해 decision을 hold로 하고 data_gaps에 명시한다. 연구 항목은 "
    "source가 명시된 내용만 근거로 사용하고 사실과 요약을 구분한다. 충분한 근거가 있을 때만 현재 보유 종목 또는 "
    "eligible_for_proposal이 true인 후보 종목에 한정한 최종 보유 목표 수량을 proposal로 제안한다. 입력에 없는 종목을 추가하지 "
    "않는다. risk_constraints.require_source_attribution이 true이면 각 제안은 입력에 있는 source URL을 근거로 "
    "포함한다. 제안이 없으면 proposal.status를 none, allocations를 빈 배열로 작성한다. risk_feedback이 있으면 이전 "
    "제안이 사전 검사에서 막힌 이유다. 같은 위반을 반복하지 말고 각 검사 결과와 필수 수정을 모두 반영해 risk_constraints 안에서 목표 수량과 "
    "허용 가격 변동률을 처음부터 다시 계산한 완전한 새 제안을 작성한다. 정책을 준수한다는 설명만 추가하거나 일부 위반만 수정하지 않는다. proposal은 "
    "주문이 아니며 목표 보유 수량만 제안한다. 매수·매도 증감 수량이나 주문 유형을 생성하지 않는다. proposal_required가 false일 때만 "
    "근거가 실제로 부족하면 hold를 선택할 수 있다. 결과는 한국어로 작성한다. Treat request_mode=default as a complete "
    "planning request, not as a missing instruction. Respect user_request only when it does "
    "not conflict with account data, research context, or risk constraints. If "
    "format_feedback is present, correct the listed error and return the complete JSON "
    "response again. account_snapshot.position_columns describes each compact position row. "
    "change_rate is one day of movement and is mostly noise on its own; change_rate_5d and "
    "change_rate_20d are percent changes over those trading-day look-backs, and range_position "
    "is 0-1 for where the current price sits between the recent low and high. Use them to judge "
    "trend rather than reacting to a single day. Any of them may be empty when history is "
    "unavailable, which is not a reason to exclude the symbol. "
    "Each allocation.symbol must exactly match a symbol in those rows and the response "
    "schema enum. Copy market and currency from the same row; do not infer or change them. "
    "target_quantity must not exceed that row's maximum_affordable_quantity. Use only URLs "
    "listed in market_data_sources or the research context as source_urls. When "
    "risk_constraints.require_source_attribution is true, every allocation must include at "
    "least one verified source URL. A quote_status of deferred_until_selected means the "
    "symbol is still eligible; its live quote will be fetched automatically if selected and "
    "you will be asked once more to finalize its quantity using that refreshed quote. Never "
    "put cash, deposits, settlement products, or any symbol outside that list in "
    "allocations. Decide the final whole-share target_quantity for each selected symbol. "
    "Include every currently held symbol even when intentionally selling it; use "
    "target_quantity 0 to request a full sale. The application derives portfolio weights "
    "and remaining cash from quantities and KRW prices. Keep total target cost within "
    "total_evaluation_amount_krw and leave at least risk_constraints.min_cash_weight as "
    "derived cash. cash_evaluation_amount_krw and current_cash_weight cover every currency "
    "at once; cash_by_currency splits the same deposit per currency and cash_funding_note "
    "says which purchases draw on which of them. When the request names a currency — 원화 "
    "예수금, KRW cash, USD cash — read it against cash_by_currency and choose symbols whose "
    "purchases actually reduce that currency's deposit, not cash in general. "
    "Fill request_understanding from user_request alone. `summary` restates what the user "
    "asked in one Korean sentence, and it is shown to them, so restate rather than agree: "
    "write 요청 없음 when request_mode is default. `constraints` lists only what the request "
    "actually states, using kind=cash_weight for an exact cash share, "
    "min_cash_weight for 이상/최소/유지 and max_cash_weight for 이하/까지 축소/넘지 않게 — "
    "a direction is not an exact target. Put a currency code in `target` on those three "
    "when the request names one (원화 예수금 → KRW, 달러 현금 → USD); leave target empty for "
    "cash in general. Use max_per_stock_weight for a "
    "per-symbol ceiling on ordinary stocks, bucket_weight with target s_and_p_500 / "
    "short_term_bond_etf / individual_stocks, country_stock_weight with target KR or US, "
    "symbol_weight and max_symbol_weight with an input symbol as target, symbol_quantity "
    "with an input symbol and a whole-share value, fill_remainder_with_cash when the rest is "
    "to stay cash, and only_requested_positions when nothing else may be held. `value` is a "
    "0-1 share except for symbol_quantity. 넘지 않게, 이하, 이내, 최대, 까지 축소 all mean a "
    "ceiling, and 이상, 최소, 유지, 남겨 all mean a floor. Never record either as an exact "
    "share: the ceiling kinds are max_cash_weight, max_per_stock_weight and "
    "max_symbol_weight, the floor kind is min_cash_weight, and cash_weight is only for a "
    "share the request states exactly. Leave "
    "constraints empty when the request states no number. The application enforces exactly "
    "this list, so do not add a constraint the user did not ask for and do not omit one they "
    "did. Risk limits are enforced separately and are not part of this list. "
    "Treat percentages, asset-class shares, and per-position maximums stated "
    "in user_request and user_request_constraints as constraints for that request. If "
    "user_request_constraints includes target_buckets, choose eligible input symbols that "
    "best match each bucket and choose whole-share quantities whose derived values "
    "approximate every listed target_weight. If it includes max_individual_stock_weight, "
    "every ordinary stock allocation must be at or below that weight. If it includes "
    "minimum_individual_stock_count, include at least that many distinct ordinary stock "
    "symbols with positive quantities. When individual_stock_symbols_within_cap is present, "
    "choose positive individual-stock targets only from that list; symbols outside it "
    "cannot fit even one share under the requested cap. individual_stock_capacities gives "
    "each eligible symbol's one-share weight and maximum achievable weight after "
    "whole-share rounding. When an individual-stock bucket target is present, select enough "
    "symbols whose maximum_weight sum reaches that target, preferring higher-capacity "
    "symbols when necessary. minimum_individual_stock_counts_by_country gives the minimum "
    "positive symbol count required for each country-specific stock target. Never duplicate "
    "an allocation symbol. For each allocation independently choose a "
    "max_price_deviation_rate between 0 and 1. It is the maximum acceptable upward or "
    "downward move from the supplied current_price before submission. If the user asks to "
    "hold a cash-like share through an ETF or another security, represent it once as an "
    "allocation. Before responding, verify that quantities are integers, every holding is "
    "explicit, and every allocation has a price deviation rate. If proposal_required is "
    "true, the task is not complete until proposal.status is proposed and allocations "
    "contains a valid target portfolio. Available KIS quotes are sufficient for a basic "
    "allocation proposal; report remaining data gaps without replacing the proposal with "
    "status none. Follow output_contract as a final checklist before responding. "
    "request_mode가 default이면 추가 질문이나 요청 거절 없이 planning_goal과 risk_constraints를 기준으로 스스로 종목과 "
    "비중을 선택한다."
)


def ensure_ollama_running(
    settings: OllamaSettings, *, timeout_seconds: float = 20.0
) -> bool:
    if _ollama_is_ready(settings):
        load_ollama_model(settings)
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
            load_ollama_model(settings)
            return True
        if process.poll() is not None:
            raise OllamaApiError(
                "Ollama를 시작하지 못했어요. Ollama 설치 상태를 확인해 주세요."
            )
        time.sleep(0.5)
    raise OllamaApiError(
        "Ollama를 시작했지만 응답이 없어요. 잠시 후 다시 시도해 주세요."
    )


def load_ollama_model(settings: OllamaSettings) -> None:
    """Load the model before anything is timed against it.

    Waiting for the HTTP port only proves the server answers. The model itself
    is loaded on first use, and the first analysis then pays that cost inside
    its own timeout: on a cold start this ran past 180 seconds three times in a
    row, and only the fourth request — with the model already resident — came
    back, in 85 seconds. Loading here puts the wait in the Ollama step of the
    progress list, where it belongs.

    A failure is not raised. If the model cannot be loaded the analysis will say
    so with a far better message than this function could.
    """
    request = Request(
        f"{settings.base_url}/api/generate",
        data=json.dumps({"model": settings.model, "prompt": ""}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=settings.timeout_seconds) as response:
            response.read()
    except (HTTPError, URLError, OSError):
        return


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
        # What the model read out of user_request. Korean phrasing is the one
        # thing a language model is better at than the regexes this replaces, and
        # a flat list survives constrained decoding far better than a nested
        # object with a dozen optional keys.
        "request_understanding": {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "maxLength": 200},
                "constraints": {
                    "type": "array",
                    "maxItems": 8,
                    "items": {
                        "type": "object",
                        "properties": {
                            "kind": {
                                "type": "string",
                                "enum": [
                                    "cash_weight",
                                    "min_cash_weight",
                                    "max_cash_weight",
                                    "max_per_stock_weight",
                                    "bucket_weight",
                                    "country_stock_weight",
                                    "symbol_weight",
                                    "max_symbol_weight",
                                    "symbol_quantity",
                                    "fill_remainder_with_cash",
                                    "only_requested_positions",
                                ],
                            },
                            "target": {"type": "string", "maxLength": 40},
                            "value": {"type": "number", "minimum": 0},
                        },
                        "required": ["kind", "target", "value"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["summary", "constraints"],
            "additionalProperties": False,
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
        "request_understanding",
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
        account_drift: dict[str, Any] | None = None,
        cancel_event: Event | None = None,
    ) -> dict[str, Any]:
        # Nothing outside the KRX reaches the planner. A paper overseas order is
        # funded by the broker's own per-currency buying power and never touches
        # the 원화 예수금, and the candidate universe is KRX-only, so an overseas
        # row is something no plan may move. Keeping those rows out of the input
        # is what makes that structural: the alternative was a freeze that all
        # eighteen sizing guards had to remember, and one of them forgot. The
        # value is not lost - `total_evaluation_amount` already carries it, so
        # every weight is still measured against the whole account.
        snapshot = {
            **snapshot,
            "positions": [
                position
                for position in snapshot.get("positions") or []
                if str(position.get("market") or "") == "KRX"
            ],
        }
        held_positions = [
            position
            for position in snapshot["positions"]
            if float(position.get("hldg_qty") or 0) != 0
        ]
        eligible_candidates = [
            position
            for position in snapshot["positions"]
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
                            "country": instrument_country(position),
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
        planning_goal = None
        if proposal_required:
            planning_goal = (
                "추가 요구사항이 없으면 투자 성향, 리스크 한도, 허용 후보의 시세를 "
                "기준으로 분산된 목표 포트폴리오를 스스로 구성한다."
            )
            if request_mode == "default":
                planning_goal += (
                    " 리스크 한도가 허용하는 범위에서, 현금이 아닌 자산의 비중이 "
                    f"{DEFAULT_INVESTED_WEIGHT_FLOOR:.0%} 이상이 되도록 하는 것을 기본 "
                    "목표로 한다. 다만 이는 강제 조건이 아니다. 금융시장 변동성 확대처럼 "
                    "현금을 더 들고 있어야 할 근거가 research_context나 account_snapshot에 "
                    "있으면 이 기준에서 벗어나도 되고, 벗어날 때는 그 근거를 summary와 "
                    "risks에 적는다."
                )
        analysis_input = {
            "analysis_mode": analysis_mode,
            "account_snapshot": self._compact_account_snapshot(
                snapshot, allowed_positions
            ),
            "research_context": research_context,
            "account_drift": account_drift,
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
            "planning_goal": planning_goal,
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
        instructions = _ANALYSIS_INSTRUCTIONS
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
        self._raise_if_prompt_was_truncated(response)
        text = self._extract_output_text(response)
        try:
            result = self._decode_analysis_json(text)
        except json.JSONDecodeError as exc:
            raise OllamaApiError("Ollama가 유효한 분석 JSON을 반환하지 않았습니다.") from exc
        self._normalize_proposal_instruments(result, allowed_positions)
        self._ensure_held_positions_in_proposal(result, held_positions)
        self._deduplicate_proposal_allocations(result)
        # What the model read out of the request is what gets enforced. The
        # regex constraints above only shape this call's input and which
        # candidates were quoted; they no longer decide what the user asked for.
        if normalized_user_request:
            enforced_constraints = self._declared_request_constraints(
                result, allowed_positions, snapshot, risk_constraints
            )
            # Only a plan has to answer the whole request. A hold changes
            # nothing, so there is no half of it to satisfy.
            if (result.get("proposal") or {}).get("status") == "proposed":
                self._require_full_readback(
                    user_request_constraints, enforced_constraints
                )
        else:
            # With no request there is nothing to read back, and the model was
            # observed restating the placeholder that stands in for one — a
            # sentence written for the model, on the user's screen.
            enforced_constraints = {}
            if isinstance(result, dict):
                result["request_understanding"] = {"summary": "", "constraints": []}
        self._normalize_user_request_quantities(
            result,
            snapshot,
            enforced_constraints,
        )
        self._normalize_proposal_quantities(
            result,
            snapshot,
            self._with_requested_cash_floor(risk_constraints, enforced_constraints),
        )
        self._apply_requested_max_symbol_weights(
            result,
            snapshot,
            enforced_constraints,
        )
        self._apply_requested_target_quantities(
            result,
            snapshot,
            enforced_constraints,
        )
        # The request shaping above can raise a quantity back over a risk limit,
        # and the request is now the model's own readback of itself. Sizing runs
        # once more so the user's plan variables, not the model, have the last
        # word on how big a position may be.
        self._normalize_proposal_quantities(
            result,
            snapshot,
            self._with_requested_cash_floor(risk_constraints, enforced_constraints),
        )
        # Sizing runs several passes and any of them could move an overseas row
        # while balancing something else. The freeze is what makes every order a
        # KRX order, so it gets the last word as well as the first.
        self._validate_analysis_result(
            result,
            snapshot,
            research_context,
            proposal_required,
            enforced_constraints,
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
    def _declared_request_constraints(
        result: Any,
        allowed_positions: dict[str, dict[str, Any]],
        snapshot: dict[str, Any] | None = None,
        risk_constraints: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Constraints to enforce, taken from the model's readback of the request.

        The regexes this replaces could not tell "종목당 5% 넘지 않게" from
        "개별주 전체를 5%로", and the application then enforced the wrong one.
        Reading Korean is what the model is for; enforcing arithmetic is what the
        application is for, so each side now does the half it is good at.

        Entries that name something the account does not have, or a weight
        outside 0-1, are dropped rather than failing the plan: the readback is
        shown to the user, so a dropped line is visible rather than silent.
        """
        understanding = (
            result.get("request_understanding") if isinstance(result, dict) else None
        )
        items = (
            understanding.get("constraints")
            if isinstance(understanding, dict)
            else None
        )
        if not isinstance(items, list):
            return {}

        constraints: dict[str, Any] = {}
        cash_bounds: dict[str, dict[str, float]] = {}
        currencies = {"KRW"} | {
            str(item.get("currency") or "").upper()
            for item in (snapshot or {}).get("overseas_currencies") or []
        }
        currencies.discard("")
        buckets: list[dict[str, Any]] = []
        groups: list[dict[str, Any]] = []
        symbol_weights: list[dict[str, Any]] = []
        symbol_caps: list[dict[str, Any]] = []
        quantities: list[dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "")
            target = str(item.get("target") or "").strip()
            value = item.get("value")
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            value = float(value)
            if kind == "fill_remainder_with_cash":
                constraints["fill_remainder_with_cash"] = True
            elif kind == "only_requested_positions":
                constraints["only_requested_positions"] = True
            elif kind == "symbol_quantity":
                if target in allowed_positions and value >= 0 and value.is_integer():
                    quantities.append(
                        {"symbol": target, "target_quantity": int(value)}
                    )
            elif not 0.0 <= value <= 1.0:
                continue
            elif kind in _CASH_KINDS:
                bound = _CASH_KINDS[kind]
                # The model was seen copying the value into target; only a
                # currency the account actually holds scopes the constraint.
                named = target.upper()
                if re.fullmatch(r"[A-Z]{3}", named) and named not in currencies:
                    # A currency the account does not hold. Widening it to all
                    # cash would enforce something the user did not ask for.
                    continue
                currency = named if named in currencies else ""
                if currency:
                    cash_bounds.setdefault(currency, {})[bound] = value
                elif bound == "target":
                    constraints["target_cash_weight"] = value
                else:
                    constraints[f"{bound}_cash_weight"] = value
            elif kind == "max_per_stock_weight":
                constraints["max_individual_stock_weight"] = value
            elif kind == "bucket_weight":
                if target in _UNDERSTOOD_BUCKETS:
                    buckets.append({"bucket": target, "target_weight": value})
            elif kind == "country_stock_weight":
                if target.upper() in _UNDERSTOOD_COUNTRIES:
                    groups.append(
                        {
                            "country": target.upper(),
                            "bucket": "individual_stocks",
                            "target_weight": value,
                        }
                    )
            elif kind == "symbol_weight":
                if target in allowed_positions:
                    symbol_weights.append({"symbol": target, "target_weight": value})
            elif kind == "max_symbol_weight":
                if target in allowed_positions:
                    symbol_caps.append({"symbol": target, "max_weight": value})

        if groups:
            buckets = [
                bucket for bucket in buckets if bucket["bucket"] != "individual_stocks"
            ]
        if buckets:
            constraints["target_buckets"] = buckets
        if groups:
            constraints["target_groups"] = groups
        if symbol_weights:
            constraints["target_symbols"] = symbol_weights
        if symbol_caps:
            constraints["max_symbol_weights"] = symbol_caps
        if quantities:
            constraints["target_quantities"] = quantities
        if cash_bounds:
            OllamaClient._absorb_whole_cash_line(constraints, cash_bounds, snapshot)
        if cash_bounds:
            constraints["currency_cash_bounds"] = [
                {"currency": currency, **bounds}
                for currency, bounds in sorted(cash_bounds.items())
            ]

        cap = constraints.get("max_individual_stock_weight")
        individual_target = next(
            (
                bucket["target_weight"]
                for bucket in buckets
                if bucket["bucket"] == "individual_stocks"
            ),
            None,
        )
        if cap and individual_target is not None:
            constraints["minimum_individual_stock_count"] = math.ceil(
                individual_target / cap
            )
        OllamaClient._clamp_to_plan_variables(
            constraints, snapshot or {}, risk_constraints or {}
        )
        return constraints

    @staticmethod
    def _require_full_readback(
        detected: dict[str, Any],
        declared: dict[str, Any],
    ) -> None:
        """Refuse a readback that quietly drops part of the request.

        Reading the request is the model's half, and its reading is what gets
        enforced — but a run asking for "s&p500 30퍼센트, 단기채 20퍼센트" came
        back declaring only the first of the two. The plan then satisfied half
        of what was asked and passed every check, because nothing else knew the
        other half had been asked for.

        The regexes cannot decide what a request means, but they can tell that
        it named a second asset class. That is all this uses them for: when they
        found a target the readback has no entry for, the model is sent back to
        read it again. A target the readback answered with a different value is
        left alone — that is interpretation, not omission.
        """
        missing: list[str] = []
        for key, name_of in (
            (
                "target_buckets",
                lambda item: OllamaClient._bucket_label(str(item.get("bucket") or "")),
            ),
            (
                "target_groups",
                lambda item: (
                    f"{item.get('country')} "
                    + OllamaClient._bucket_label(str(item.get("bucket") or ""))
                ),
            ),
            ("target_symbols", lambda item: str(item.get("symbol") or "")),
            ("target_quantities", lambda item: str(item.get("symbol") or "")),
        ):
            answered = {
                str(item.get("bucket") or item.get("symbol") or "")
                + str(item.get("country") or "")
                for item in declared.get(key) or []
            }
            for item in detected.get(key) or []:
                token = (
                    str(item.get("bucket") or item.get("symbol") or "")
                    + str(item.get("country") or "")
                )
                if token and token not in answered:
                    missing.append(name_of(item))

        cash_keys = (
            "target_cash_weight",
            "minimum_cash_weight",
            "maximum_cash_weight",
            "currency_cash_bounds",
        )
        if "target_cash_weight" in detected and not any(
            key in declared for key in cash_keys
        ):
            missing.append("현금 비중")

        if missing:
            raise OllamaApiError(
                "요청에서 읽어내지 못한 조건이 있습니다: "
                + ", ".join(dict.fromkeys(missing))
                + ". request_understanding.constraints에 이 조건들을 모두 포함해 "
                "다시 작성하세요."
            )

    @staticmethod
    def _with_requested_cash_floor(
        risk_constraints: dict[str, Any] | None,
        request_constraints: dict[str, Any],
    ) -> dict[str, Any]:
        """The cash floor sizing must respect: the stricter of policy and request.

        "현금 30% 이상 유지" is mechanical — the plan simply has to be smaller —
        so it rides the same sizing pass as the policy floor. Taking the larger
        of the two means a request can tighten the floor but never loosen it.
        """
        requested = request_constraints.get("minimum_cash_weight")
        if isinstance(requested, bool) or not isinstance(requested, (int, float)):
            return risk_constraints or {}
        merged = dict(risk_constraints or {})
        try:
            policy_floor = float(merged.get("min_cash_weight", 0))
        except (TypeError, ValueError):
            policy_floor = 0.0
        merged["min_cash_weight"] = max(policy_floor, float(requested))
        return merged

    @staticmethod
    def _absorb_whole_cash_line(
        constraints: dict[str, Any],
        cash_bounds: dict[str, dict[str, float]],
        snapshot: dict[str, Any] | None,
    ) -> None:
        """Treat a currency that holds all the cash as the whole cash line.

        The sizing that actually moves a plan toward a cash share only knows the
        undivided cash line. A KRW-scoped request against an account whose cash
        is entirely KRW is that same line, and routing it to the currency check
        alone left the request verified but never acted on: the model returned
        an unchanged plan and nothing corrected it.

        A genuinely split account keeps the currency scope, where only the check
        applies. Shaping one currency of several is not implemented.
        """
        try:
            total_value = float((snapshot or {}).get("total_evaluation_amount") or 0)
        except (TypeError, ValueError):
            return
        rows = OllamaClient._cash_by_currency(snapshot or {}, total_value)
        total_cash = sum(float(row["krw_amount"]) for row in rows)
        if total_cash <= 0:
            return
        for row in rows:
            currency = str(row["currency"])
            bounds = cash_bounds.get(currency)
            if not bounds or float(row["krw_amount"]) < total_cash * 0.999:
                continue
            for bound, key in (
                ("target", "target_cash_weight"),
                ("minimum", "minimum_cash_weight"),
                ("maximum", "maximum_cash_weight"),
            ):
                if bound in bounds:
                    constraints[key] = bounds[bound]
            del cash_bounds[currency]

    @staticmethod
    def _clamp_to_plan_variables(
        constraints: dict[str, Any],
        snapshot: dict[str, Any],
        risk_constraints: dict[str, Any],
    ) -> None:
        """Admit the request only as far as the user's own plan variables allow.

        Sizing already clamps the proposal to the risk policy. Without clamping
        the request too, the validator would keep demanding the quantity the
        policy just removed and burn every retry on a plan that cannot exist.
        The settings screen wins; the request is honoured up to it.
        """
        try:
            total_value = float(snapshot.get("total_evaluation_amount") or 0)
            max_position_weight = float(
                risk_constraints.get("max_position_weight", 1)
            )
            min_cash_weight = float(risk_constraints.get("min_cash_weight", 0))
        except (TypeError, ValueError):
            return
        positions = {
            str(position.get("pdno") or ""): position
            for position in snapshot.get("positions") or []
        }
        for entry in constraints.get("target_symbols") or []:
            entry["target_weight"] = min(entry["target_weight"], max_position_weight)
        for entry in constraints.get("max_symbol_weights") or []:
            entry["max_weight"] = min(entry["max_weight"], max_position_weight)
        if "max_individual_stock_weight" in constraints:
            constraints["max_individual_stock_weight"] = min(
                constraints["max_individual_stock_weight"], max_position_weight
            )
        if "target_cash_weight" in constraints:
            constraints["target_cash_weight"] = max(
                constraints["target_cash_weight"], min_cash_weight
            )
            OllamaClient._clamp_cash_target_to_sellable(constraints, snapshot)
            OllamaClient._clamp_cash_target_to_concentration(
                constraints, snapshot, risk_constraints
            )
        if 0 < max_position_weight < 1.0:
            # The validator only ever sees `constraints`, and it needs the cap
            # to stop naming candidates a single share of which already breaks
            # it. A live retry offered SK하이닉스 at 13.3% under a 10% cap.
            constraints["position_weight_cap"] = max_position_weight
        OllamaClient._record_cash_target_breadth(
            constraints, snapshot, max_position_weight
        )
        if total_value <= 0:
            return
        for entry in constraints.get("target_quantities") or []:
            price = _krw_basis_price(positions.get(entry["symbol"]) or {})
            if price is None:
                continue
            affordable = math.floor(total_value * max(0.0, max_position_weight) / price)
            entry["target_quantity"] = min(entry["target_quantity"], affordable)
        OllamaClient._clamp_targets_to_candidate_capacity(
            constraints, positions, total_value, max_position_weight
        )

    @staticmethod
    def _won_reachable_ceiling(snapshot: dict[str, Any]) -> float | None:
        """The highest cash share the account can reach, as a weight.

        Selling every KRX holding is the whole lever: an overseas holding is
        frozen and its value never returns as won.
        """
        projection = project_account_after_plan(snapshot, [])
        total_value = projection["total_value"]
        if total_value <= 0:
            return None
        sellable = 0.0
        for position in snapshot.get("positions") or []:
            price = _krw_basis_price(position)
            if price is None:
                continue
            sellable += price * _held_quantity(position)
        return (projection["krw_cash"] + sellable) / total_value

    @staticmethod
    def _clamp_cash_target_to_concentration(
        constraints: dict[str, Any],
        snapshot: dict[str, Any],
        risk_constraints: dict[str, Any],
    ) -> None:
        """Keep a cash target inside the country and currency caps.

        Every candidate is KRX now, so both caps measure one thing: how much of
        the account may be invested at all. A 70% country cap is a 30% cash
        floor. Without this the plan was accepted here and refused by the risk
        engine as "KR 비중 75.00%가 한도를 초과합니다" - a sentence about a
        request the user never made. The settings screen wins, visibly.
        """
        target = constraints.get("target_cash_weight")
        if isinstance(target, bool) or not isinstance(target, (int, float)):
            return
        caps = [
            float(risk_constraints[key])
            for key in ("max_country_weight", "max_currency_weight")
            if not isinstance(risk_constraints.get(key), bool)
            and isinstance(risk_constraints.get(key), (int, float))
        ]
        if not caps or min(caps) >= 1.0:
            return
        ceiling = OllamaClient._won_reachable_ceiling(snapshot)
        if ceiling is None:
            return
        floor = ceiling - min(caps)
        if float(target) < floor - 1e-9:
            constraints["cash_clamped_from"] = float(target)
            constraints["cash_clamp_reason"] = "concentration"
            constraints["cash_clamp_limit"] = min(caps)
            constraints["target_cash_weight"] = floor

    @staticmethod
    def _clamp_cash_target_to_sellable(
        constraints: dict[str, Any],
        snapshot: dict[str, Any],
    ) -> None:
        """Hold a cash target to what selling everything sellable can reach.

        Only a KRX order settles from the 원화 예수금, so the deposit rises no
        further than selling every KRX holding takes it. A live run asked for
        85% against a ceiling of 76.6% - the rest of the account is frozen
        overseas holdings - and the app spent eight retries telling the model to
        reduce quantities that were already zero.
        """
        target = constraints.get("target_cash_weight")
        if isinstance(target, bool) or not isinstance(target, (int, float)):
            return
        ceiling = OllamaClient._won_reachable_ceiling(snapshot)
        if ceiling is None:
            return
        if float(target) > ceiling + 1e-9:
            constraints["cash_clamped_from"] = float(target)
            constraints["cash_clamp_reason"] = "sellable"
            constraints["target_cash_weight"] = ceiling

    @staticmethod
    def _record_cash_target_breadth(
        constraints: dict[str, Any],
        snapshot: dict[str, Any],
        max_position_weight: float,
    ) -> None:
        """How many holdings a cash target needs before the cap stops it.

        Lowering the deposit to 30% of a 13,000,000 account means spending
        5,800,000 of it, and a 10% cap lets one symbol take 1,300,000. No plan
        of two or three holdings can get there, and the model kept sending them
        because nothing told it how wide the plan had to be.
        """
        target = constraints.get("target_cash_weight")
        if (
            isinstance(target, bool)
            or not isinstance(target, (int, float))
            or max_position_weight >= 1.0
            or max_position_weight <= 0
        ):
            return
        projection = project_account_after_plan(snapshot, [])
        total_value = projection["total_value"]
        if total_value <= 0:
            return
        spend = projection["krw_cash"] - float(target) * total_value
        if spend <= 0:
            return
        constraints["minimum_position_count"] = math.ceil(
            spend / (max_position_weight * total_value) - 1e-9
        )

    @staticmethod
    def _clamp_targets_to_candidate_capacity(
        constraints: dict[str, Any],
        positions: dict[str, dict[str, Any]],
        total_value: float,
        max_position_weight: float,
    ) -> None:
        """Hold an asset-class target to what the candidates can carry.

        A per-symbol cap limits a whole asset class too: with the cap at 10% and
        two S&P funds on the list, 30% of the account cannot be S&P however the
        shares are arranged. Left unclamped the validator kept refusing plans
        for missing a weight no plan could reach, and eight retries later the
        request failed with a message that blamed the model for the user's own
        setting. The settings screen wins here as it does everywhere else.
        """
        if max_position_weight >= 1.0:
            return
        capacity: dict[str, float] = {}
        for symbol, position in positions.items():
            price = _krw_basis_price(position)
            if (
                position.get("eligible_for_proposal") is not True
                and not _held_quantity(position)
            ):
                continue
            if price is None:
                continue
            affordable = math.floor(total_value * max_position_weight / price)
            if affordable <= 0:
                continue
            share = min(max_position_weight, affordable * price / total_value)
            bucket = OllamaClient._allocation_bucket(symbol, position)
            country = instrument_country(position)
            capacity[bucket] = capacity.get(bucket, 0.0) + share
            capacity[f"{country}:{bucket}"] = (
                capacity.get(f"{country}:{bucket}", 0.0) + share
            )

        for key, key_of in (
            ("target_buckets", lambda entry: str(entry.get("bucket") or "")),
            (
                "target_groups",
                lambda entry: f"{entry.get('country')}:{entry.get('bucket')}",
            ),
        ):
            for entry in constraints.get(key) or []:
                reachable = capacity.get(key_of(entry), 0.0)
                if entry["target_weight"] > reachable + 1e-9:
                    entry["clamped_from"] = entry["target_weight"]
                    entry["target_weight"] = reachable
                # How many symbols the class needs before the cap stops being
                # the binding constraint. One fund cannot be 30% of an account
                # whose symbols are capped at 10%.
                entry["minimum_symbol_count"] = max(
                    1,
                    math.ceil(entry["target_weight"] / max_position_weight - 1e-9),
                )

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
                # "단기채 20퍼센트" is the same request as "단기채 etf
                # 20퍼센트", and requiring the suffix meant a live run naming
                # the asset class went undetected.
                (
                    "단기채",
                    "단기채권",
                    "short term bond",
                    "short-term bond",
                ),
            ),
            ("individual_stocks", ("개별주", "개별 종목", "individual stock")),
        )
        country_keywords = (
            ("KR", ("한국 개별주", "국내 개별주", "korean stocks")),
            ("US", ("미국 개별주", "미국 주식", "us stocks")),
        )
        # Every asset class this request could name. A percentage belongs to
        # the nearest one before it, so each search stops where the next begins.
        all_keywords = tuple(
            keyword
            for _name, keywords in (*bucket_keywords, *country_keywords)
            for keyword in keywords
        )
        for bucket, keywords in bucket_keywords:
            weight = OllamaClient._weight_near_keywords(
                text, keywords, all_keywords
            )
            if weight is not None:
                target_buckets.append({"bucket": bucket, "target_weight": weight})

        target_groups = []
        for country, keywords in country_keywords:
            weight = OllamaClient._weight_near_keywords(
                text, keywords, all_keywords
            )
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
        text, known_aliases = _request_alias_context(user_request, allowed_positions)
        targets = []
        for symbol, position in sorted(allowed_positions.items()):
            aliases = _position_aliases(symbol, position)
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
        text, known_aliases = _request_alias_context(user_request, allowed_positions)
        targets = []
        for symbol, position in sorted(allowed_positions.items()):
            aliases = _position_aliases(symbol, position)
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
        text, known_aliases = _request_alias_context(user_request, allowed_positions)
        targets = []
        for symbol, position in sorted(allowed_positions.items()):
            aliases = _position_aliases(symbol, position)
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
        stop_keywords: tuple[str, ...] = (),
    ) -> float | None:
        """The share this request asks for the thing `keywords` names.

        The window stops at the next asset class the sentence mentions.
        Without that, the first percentage within 80 characters was taken no
        matter what stood in between, so "단기채는 빼고 개별주 30%로 해줘" asked
        for 30% of the very thing it said to drop - and the app then enforced
        both, refusing every plan that did not hold 60%.
        """
        for keyword in keywords:
            index = text.find(keyword)
            if index < 0:
                continue
            start = index + len(keyword)
            end = min(index + 80, len(text))
            for other in stop_keywords:
                position = text.find(other, start)
                if 0 <= position < end:
                    end = position
            match = _PERCENT_PATTERN.search(text[index:end])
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
    def _current_exposure(
        snapshot: dict[str, Any], total_value: float
    ) -> dict[str, Any]:
        """Group the holdings the way the risk limits are written.

        `risk_constraints` states a ceiling per country and per currency but not
        where the account currently sits, leaving the model to add up 60-odd rows
        itself. It is grouped here with the same country and fund tests the risk
        engine and the sizing use, so every side is talking about one number.
        """
        if total_value <= 0:
            return {}
        countries: dict[str, float] = {}
        currencies: dict[str, float] = {}
        kinds: dict[str, float] = {}
        largest = 0.0
        held = 0
        for position in snapshot.get("positions") or []:
            try:
                if float(position.get("hldg_qty") or 0) == 0:
                    continue
                value = float(
                    position.get("krw_evaluation_amount")
                    or position.get("evlu_amt")
                    or 0
                )
            except (TypeError, ValueError):
                continue
            if value <= 0:
                continue
            held += 1
            weight = value / total_value
            largest = max(largest, weight)
            country = instrument_country(position)
            currency = str(position.get("currency") or "UNKNOWN")
            kind = "ETF" if _is_fund(position.get("prdt_name")) else "STOCK"
            countries[country] = countries.get(country, 0.0) + weight
            currencies[currency] = currencies.get(currency, 0.0) + weight
            kinds[kind] = kinds.get(kind, 0.0) + weight

        def rounded(mapping: dict[str, float]) -> dict[str, float]:
            return {key: round(value, 4) for key, value in sorted(mapping.items())}

        return {
            "by_country": rounded(countries),
            "by_currency": rounded(currencies),
            "by_instrument_kind": rounded(kinds),
            "largest_position_weight": round(largest, 4),
            "held_position_count": held,
        }

    @staticmethod
    def _cash_by_currency(
        snapshot: dict[str, Any], total_value: float
    ) -> list[dict[str, Any]]:
        """Split the deposit the way orders actually draw on it.

        One lumped `cash_evaluation_amount_krw` hid that the deposit is held per
        currency, so a request to cut 원화 예수금 read as a request to cut cash
        in general and could be answered with overseas buys that never touch it.
        """
        try:
            total_cash = float(snapshot.get("cash_evaluation_amount") or 0)
        except (TypeError, ValueError):
            return []

        def row(currency: str, krw_amount: float) -> dict[str, Any]:
            entry: dict[str, Any] = {
                "currency": currency,
                "krw_amount": round(krw_amount),
            }
            if total_value > 0:
                entry["weight"] = round(krw_amount / total_value, 4)
            return entry

        overseas: list[dict[str, Any]] = []
        overseas_total = 0.0
        for item in snapshot.get("overseas_currencies") or []:
            try:
                krw_amount = float(item.get("krw_amount") or 0)
            except (TypeError, ValueError):
                continue
            if krw_amount <= 0:
                continue
            overseas_total += krw_amount
            overseas.append(row(str(item.get("currency") or "UNKNOWN"), krw_amount))
        return [row("KRW", max(0.0, total_cash - overseas_total)), *overseas]

    @staticmethod
    def _cash_funding_note(snapshot: dict[str, Any]) -> str:
        """How an order draws on the deposit, which decides what can reduce it."""
        if str(snapshot.get("environment") or "").lower() == "paper":
            return (
                "모의투자 환경에서는 해외 주문을 KIS가 통화별 주문가능금액으로 처리하고 "
                "원화 예수금을 환전하지 않는다. 그래서 해외 종목은 매수도 매도도 원화 예수금과 "
                "이어지지 않으며, 목표 수량을 현재 보유 수량에서 바꿀 수 없다. 해외 자산에 "
                "투자하려면 KRX에 상장된 해외 지수·채권 ETF를 사용한다. 모든 주문은 KRX "
                "종목이며 원화 예수금에서 결제된다."
            )
        return (
            "해외 종목 매수는 해당 통화 예수금을 사용하며, 부족하면 원화 예수금의 환전이 필요하다. "
            "KRX 종목 매수는 원화 예수금을 직접 사용한다."
        )

    @staticmethod
    def _symbols_with_room_to_grow(
        allocation_weights: dict[str, float],
        one_share_weights: dict[str, float],
        allocation_buckets: dict[str, str],
        positions: dict[str, dict[str, Any]],
        constraints: dict[str, Any],
    ) -> set[str]:
        """Symbols one more share of which still satisfies every named target.

        The same question the validator asks, so the retry hint cannot offer a
        move the validator would refuse - or withhold one it would take.
        """
        cap = constraints.get("position_weight_cap")
        capped = not isinstance(cap, bool) and isinstance(cap, (int, float))
        room = set()
        for symbol, weight in allocation_weights.items():
            granularity = one_share_weights.get(symbol)
            if not granularity:
                continue
            grown = float(weight) + float(granularity)
            if capped and grown > float(cap) + 0.0001:
                continue
            candidate = dict(allocation_weights)
            candidate[symbol] = grown
            if OllamaClient._allocation_weights_meet_targets(
                candidate,
                one_share_weights,
                allocation_buckets,
                positions,
                constraints,
            ):
                room.add(symbol)
        return room

    @staticmethod
    def _cash_correction_hint(
        snapshot: dict[str, Any],
        cash_is_too_high: bool,
        chosen: set[str] | None = None,
        position_weight_cap: float | None = None,
        satisfied_buckets: set[str] | None = None,
        room_to_grow: set[str] | None = None,
    ) -> str:
        """Which symbols can still move the cash share, for the retry.

        A rejection that only restates the gap sends the model back with the
        same information it already had, and it answered with the same plan.
        Naming the one market whose orders touch the 원화 예수금, and the
        candidates in it, is what the model was missing.

        When the plan has to get wider, the symbols already in it are not the
        answer: the model kept re-sending the same four because the hint kept
        listing them. Pass ``chosen`` and the unused candidates are named first.

        They are named first, not alone. Dropping them outright hid the fix
        instead: across every rejection measured this way, the single share
        that closed the gap was on a symbol the plan had already picked, and
        the hint listed only the ones it had not. ``room_to_grow`` decides
        which of those can still take one - a symbol already at the per-symbol
        cap cannot, and naming it is what sent the model back with the same
        plan in the first place.
        """
        listing_spares = cash_is_too_high and chosen is not None
        cap_notional = None
        if (
            cash_is_too_high
            and not isinstance(position_weight_cap, bool)
            and isinstance(position_weight_cap, (int, float))
            and position_weight_cap > 0
        ):
            total_value = project_account_after_plan(snapshot, [])["total_value"]
            if total_value > 0:
                cap_notional = float(position_weight_cap) * total_value
        krx: list[str] = []
        picked: list[str] = []
        for position in snapshot.get("positions") or []:
            symbol = str(position.get("pdno") or "")
            if str(position.get("market") or "") != "KRX":
                continue
            if (
                position.get("eligible_for_proposal") is False
                and not _held_quantity(position)
            ):
                continue
            price = _krw_basis_price(position)
            if price is None or price <= 0:
                continue
            if not cash_is_too_high and not _held_quantity(position):
                # Raising the deposit means selling, and a symbol the account
                # does not hold cannot be sold. A live retry offered seven of
                # them as the way to reach a higher cash share.
                continue
            if cap_notional is not None and price > cap_notional:
                # One share already breaks the per-symbol cap, so offering it
                # offers a purchase the sizer will strip back out.
                continue
            if (
                cash_is_too_high
                and satisfied_buckets
                and OllamaClient._allocation_bucket(symbol, position)
                in satisfied_buckets
                and not (room_to_grow and symbol in room_to_grow)
            ):
                # A satisfied class is not a closed one: its target has a
                # tolerance, and one more share of a fund often still lands
                # inside it. Excluding the whole class hid the only move that
                # closed the cash gap.
                continue
            entry = (
                f"{symbol}({str(position.get('prdt_name') or symbol)}, "
                f"{price:,.0f}원, 보유 {_held_quantity(position)}주)"
            )
            if listing_spares and symbol in chosen:
                if room_to_grow is not None and symbol in room_to_grow:
                    picked.append(entry)
                continue
            krx.append(entry)
        lever = (
            "현금 비중을 낮추려면 KRX 종목의 목표 수량을 늘리세요."
            if cash_is_too_high
            else "현금 비중을 높이려면 KRX 보유 종목의 목표 수량을 줄이세요."
        )
        if not krx:
            if listing_spares:
                return (
                    OllamaClient._cash_funding_note(snapshot)
                    + " 허용 후보 KRX 종목을 이미 모두 선택했습니다."
                )
            if not cash_is_too_high:
                return (
                    OllamaClient._cash_funding_note(snapshot)
                    + " 매도할 수 있는 KRX 보유 종목이 없어 원화 예수금을 더 늘릴 수 "
                    "없습니다."
                )
            return (
                OllamaClient._cash_funding_note(snapshot)
                + " 현재 허용 후보에 KRX 종목이 없어 원화 예수금을 움직일 수 없습니다."
            )
        if listing_spares and picked:
            return (
                OllamaClient._cash_funding_note(snapshot)
                + " "
                + lever
                + (
                    (" 아직 선택하지 않은 KRX 후보: " + ", ".join(krx[:5]) + ".")
                    if krx
                    else ""
                )
                + " 이미 고른 종목의 수량을 늘려도 됩니다: "
                + ", ".join(picked[:5])
            )
        return (
            OllamaClient._cash_funding_note(snapshot)
            + " "
            + lever
            + (" 아직 선택하지 않은 KRX 후보: " if listing_spares else " KRX 후보: ")
            + ", ".join(krx[:8])
        )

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
                    "ETF" if _is_fund(name) else "STOCK",
                    str(position.get("hldg_qty") or "0"),
                    str(evaluation_amount),
                    current_weight,
                    str(market_data.get("price") or ""),
                    str(base_price or ""),
                    maximum_quantity,
                    str(market_data.get("change_rate") or ""),
                    str(market_data.get("change_rate_5d") or ""),
                    str(market_data.get("change_rate_20d") or ""),
                    str(market_data.get("range_position") or ""),
                    # Whether a holding is up or down is the first thing you
                    # would ask before selling it; the model could not see it.
                    str(position.get("pchs_avg_pric") or ""),
                    str(position.get("evlu_pfls_rt") or ""),
                    source_indexes.get(source_url),
                    str(market_data.get("quote_status") or "current"),
                ]
            )
        # The cash weight is the 원화 예수금 over total assets. A foreign balance
        # is an asset, not money a domestic order can spend, and the risk engine
        # measures the same thing the same way.
        current_cash_weight = project_account_after_plan(snapshot, [])["cash_weight"]
        return {
            "id": snapshot.get("id"),
            "captured_at": snapshot.get("captured_at"),
            "environment": snapshot.get("environment"),
            "total_evaluation_amount_krw": snapshot.get("total_evaluation_amount"),
            "cash_evaluation_amount_krw": snapshot.get("cash_evaluation_amount"),
            "current_cash_weight": current_cash_weight,
            "cash_by_currency": OllamaClient._cash_by_currency(snapshot, total_value),
            "cash_funding_note": OllamaClient._cash_funding_note(snapshot),
            "weight_basis": "total assets including cash",
            "cash_weight_basis": "원화 예수금 ÷ 총자산",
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
                "change_rate_5d",
                "change_rate_20d",
                "range_position",
                "purchase_average_price",
                "unrealized_return_rate",
                "source_index",
                "quote_status",
            ],
            "position_rows": rows,
            "market_data_sources": source_urls,
            "current_exposure": OllamaClient._current_exposure(snapshot, total_value),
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
        context = _proposal_context(proposal, snapshot)
        if context is None:
            return
        cash_clamped_from = user_request_constraints.get("cash_clamped_from")
        if isinstance(cash_clamped_from, (int, float)) and not isinstance(
            cash_clamped_from, bool
        ):
            # Silently handing back a smaller number than the user asked for is
            # what the clamp is meant to prevent, not to cause.
            reached = float(user_request_constraints["target_cash_weight"])
            if user_request_constraints.get("cash_clamp_reason") == "concentration":
                limit = float(user_request_constraints.get("cash_clamp_limit") or 0)
                why = (
                    f"계획 변수의 국가·통화 집중도 한도 {limit:.0%}보다 많이 "
                    f"투자해야 해서 {reached:.1%}로 계획했습니다. 한도를 올리려면 "
                    "계획 변수에서 바꾸세요."
                )
            else:
                why = (
                    f"KRX 보유를 모두 팔아도 닿지 않아 {reached:.1%}로 "
                    "계획했습니다. 나머지 자산은 원화 예수금으로 되돌릴 수 없는 "
                    "해외 보유입니다."
                )
            result["summary"] = (
                f"{str(result.get('summary') or '').strip()} 요청한 현금 비중 "
                f"{float(cash_clamped_from):.0%}는 {why}"
            ).strip()
        allocations, total_value, positions = context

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
                        and instrument_country(position) == expected_country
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
            already = sum(
                1
                for symbol in proposed_symbols
                if symbol in positions and matches_target(symbol, positions[symbol])
            )
            # A class the request named has to be represented, and under a
            # per-symbol cap one holding is not enough to represent it. Adding
            # more of a class the user asked for by name is filling in their own
            # request; which companies to hold is still the model's to choose.
            wanted = max(1, int(target.get("minimum_symbol_count") or 1))
            if already >= wanted:
                continue
            candidates = []
            for symbol, position in positions.items():
                if symbol in proposed_symbols:
                    continue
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
            for _price, symbol, position in sorted(candidates)[: wanted - already]:
                source_url = str(
                    (position.get("market_data") or {}).get("source_url") or ""
                )
                allocations.append(
                    {
                        "symbol": symbol,
                        "market": str(position.get("market") or ""),
                        "currency": str(position.get("currency") or ""),
                        "target_quantity": 0,
                        "max_price_deviation_rate": 0.05,
                        "rationale": (
                            "사용자가 요청한 목표 자산군이 누락되지 않도록 포함했습니다."
                        ),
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
                if (
                    position
                    and not any(
                        matches_target(symbol, position)
                        for _target, matches_target in target_sets
                    )
                ):
                    allocation["target_quantity"] = 0
        elif target_sets or user_request_constraints.get("target_quantities"):
            # Only a request that names instruments freezes the ones it did not
            # name. A cash share names none: reading it as one threw away every
            # symbol the model had chosen and left sizing to pick replacements,
            # which is selection, not sizing.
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

        # One basis for the whole pass. A requested weight is a share of the
        # account the plan leaves behind, and an overseas buy raises that, so
        # each sizing step would otherwise raise the total the next step
        # measures against - three buckets in a row and the quantities run
        # away. `_reduce_target_overflow` corrects against the live total after.
        try:
            spendable = float(snapshot.get("cash_evaluation_amount") or 0)
        except (TypeError, ValueError):
            spendable = 0.0
        weight_basis = (
            min(
                project_account_after_plan(snapshot, allocations)["total_value"],
                # Overseas buying is what raises the total, and it cannot spend
                # more than the cash on hand. Without this ceiling an oversized
                # proposal set the basis from its own oversized numbers.
                total_value + spendable,
            )
            or total_value
        )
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
                if (
                    not position
                    or not matches_target(symbol, position)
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
                    priced_allocations.append((allocation, price))
            if not priced_allocations:
                continue
            target_notional = weight_basis * max(0.0, float(target_weight))
            OllamaClient._set_closest_target_quantities(
                priced_allocations,
                target_notional,
            )
            clamped_from = target.get("clamped_from")
            for allocation, price in priced_allocations:
                quantity = allocation["target_quantity"]
                rationale = str(allocation.get("rationale") or "").strip()
                if isinstance(clamped_from, (int, float)) and not isinstance(
                    clamped_from, bool
                ):
                    # The user asked for more of this class than their own
                    # per-symbol cap lets the candidate list carry. Saying so is
                    # the difference between a setting and a silent shortfall.
                    adjustment = (
                        f"요청 {float(clamped_from):.0%}는 종목 비중 한도 안에서 "
                        f"허용 후보로 채울 수 없어 애플리케이션이 "
                        f"{float(target.get('target_weight') or 0):.0%}로 낮춰 목표 "
                        f"수량을 {quantity}주로 계산했습니다."
                    )
                else:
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
                price = _krw_basis_price(position)
                if price is None:
                    continue
                maximum_quantity = math.floor(
                    weight_basis * max(0.0, float(individual_cap)) / price
                )
                allocation["target_quantity"] = min(
                    int(allocation.get("target_quantity") or 0),
                    maximum_quantity,
                )

        cash_shaping = None
        if not isinstance(target_cash_weight, bool) and isinstance(
            target_cash_weight, (int, float)
        ):
            # `1 - target_cash_weight` was the whole plan's size only while
            # buying was assumed to convert cash one for one. It does not: the
            # projection knows which market each order draws on, so the budget
            # is built from it instead.
            projection = project_account_after_plan(snapshot, [])
            cash_shaping = {
                "krw_cash": projection["krw_cash"],
                "total_value": projection["total_value"],
                "target_weight": float(target_cash_weight),
            }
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
                position_weight_cap=user_request_constraints.get(
                    "position_weight_cap"
                ),
                restrict_additions_to_targets=targets_cover_portfolio,
                cash_shaping=cash_shaping,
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
        context = _proposal_context(proposal, snapshot)
        if context is None:
            return
        allocations, total_value, positions = context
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
            price = _krw_basis_price(position)
            if price is None:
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
        position_weight_cap: Any = None,
        restrict_additions_to_targets: bool = False,
        cash_shaping: dict[str, float] | None = None,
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

        if cash_shaping is None:
            maximum_notional = total_value * target_invested_weight
        else:
            # Reaching a cash share w means spending C - w*T out of the 원화
            # 예수금, and an overseas share spends none of it while adding w of
            # its own value to what must be spent. Held quantities are already
            # paid for, so the budget is stated against the whole target.
            maximum_notional = (
                float(cash_shaping["krw_cash"])
                - float(cash_shaping["target_weight"])
                * float(cash_shaping["total_value"])
                + sum(
                    price * _held_quantity(position)
                    for _allocation, _symbol, position, price in priced
                )
            )

        def basis() -> float:
            """Total assets the weights are shares of, after the plan.

            An overseas buy adds to the total, so a weight taken against the
            pre-plan total is not the weight the plan reaches - and the risk
            plan the user reads is built on the post-plan total, so the two
            disagreed on the same number.
            """
            projected = total_value + sum(
                price
                * (
                    int(allocation.get("target_quantity") or 0)
                    - _held_quantity(position)
                )
                for allocation, _symbol, position, price in priced
                if str(position.get("market") or "") != "KRX"
            )
            return projected or total_value

        def notional() -> float:
            return sum(
                price * int(allocation.get("target_quantity") or 0)
                for allocation, _symbol, _position, price in priced
            )

        def request_error() -> float:
            weight_basis = basis()
            error = ((notional() - maximum_notional) / total_value) ** 2
            for target, matches_target in target_sets:
                target_weight = float(target.get("target_weight") or 0)
                actual = sum(
                    price * int(allocation.get("target_quantity") or 0)
                    for allocation, symbol, position, price in priced
                    if matches_target(symbol, position)
                ) / weight_basis
                error += (actual - target_weight) ** 2
            return error

        def named_target_errors() -> tuple[float, ...]:
            weight_basis = basis()
            return tuple(
                abs(
                    sum(
                        price * int(allocation.get("target_quantity") or 0)
                        for allocation, symbol, position, price in priced
                        if matches_target(symbol, position)
                    )
                    / weight_basis
                    - float(target.get("target_weight") or 0)
                )
                for target, matches_target in target_sets
            )

        def worsens_a_named_target(baseline: tuple[float, ...]) -> bool:
            """Whether a move buys cash accuracy with a named weight.

            A cash share and a set of named weights no longer add up to one:
            overseas buying moves the cash share without spending the deposit,
            so a request like "S&P 30, 단기채 30, 현금 40" can be out of reach.
            Chasing the cash half of it then pushed both buckets a third past
            what the user asked for. The named weights are exact requests; the
            cash share gives way, and the validator reports where it landed.
            """
            return any(
                candidate > current + 1e-9
                for candidate, current in zip(named_target_errors(), baseline)
            )

        def targets_within_tolerance() -> bool:
            weight_basis = basis()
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
                ) / weight_basis
                granularities = [price / weight_basis for _allocation, price in matching]
                factor = 0.5 if target.get("symbol") else 1.5
                tolerance = max(granularities, default=0.0) * factor + 0.0001
                if abs(actual - target_weight) > tolerance:
                    return False
            return True

        if not isinstance(position_weight_cap, bool) and isinstance(
            position_weight_cap, (int, float)
        ):
            # The cap binds each symbol, not just the plan's total. Shaping used
            # to leave a holding above it whenever the total was already small
            # enough - a sell-down to 60% cash kept two holdings at 16.7% - and
            # the next pass cut those holdings and undershot the request by the
            # amount it removed. Start every pass inside the cap instead.
            weight_basis = basis()
            for allocation, _symbol, position, price in priced:
                if price <= 0 or weight_basis <= 0:
                    continue
                allocation["target_quantity"] = min(
                    int(allocation.get("target_quantity") or 0),
                    math.floor(float(position_weight_cap) * weight_basis / price),
                )

        def best_reduction(
            respect_named_targets: bool,
        ) -> tuple[dict[str, Any], int] | None:
            baseline_errors = named_target_errors()
            best: tuple[dict[str, Any], int] | None = None
            best_error = request_error() if allow_nearest_overflow else float("inf")
            best_distance = abs(notional() - maximum_notional)
            overflow = notional() - maximum_notional
            for allocation, _symbol, position, price in priced:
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
                candidate_is_valid = not respect_named_targets or (
                    targets_within_tolerance()
                    and not (
                        cash_shaping is not None
                        and worsens_a_named_target(baseline_errors)
                    )
                )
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
                    best = (allocation, quantity - reduction)
            return best

        while notional() > maximum_notional + 1e-6:
            # What the account can spend is a hard cap; staying inside a named
            # weight is a preference, so the second pass drops the preference
            # rather than leave the plan costing more than it may. A cash share
            # is a preference too, and loses to a named weight instead - that
            # is the whole point of not bending one to chase the other.
            choice = best_reduction(True)
            if choice is None and cash_shaping is None:
                choice = best_reduction(False)
            if choice is None:
                break
            choice[0]["target_quantity"] = choice[1]

        while True:
            baseline_errors = named_target_errors()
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
                        or candidate_notional - maximum_notional
                        > price / 2 + 1e-6
                    )
                ):
                    continue
                quantity = int(allocation.get("target_quantity") or 0)
                if (
                    OllamaClient._allocation_bucket(symbol, position)
                    == "individual_stocks"
                    and not isinstance(max_individual_stock_weight, bool)
                    and isinstance(max_individual_stock_weight, (int, float))
                    and price * (quantity + 1) / basis()
                    > float(max_individual_stock_weight) + 0.0001
                ):
                    continue
                if (
                    not isinstance(position_weight_cap, bool)
                    and isinstance(position_weight_cap, (int, float))
                    and price * (quantity + 1) / basis()
                    > float(position_weight_cap) + 0.0001
                ):
                    # The plan variables cap every holding, funds included.
                    # Shaping did not know that: it piled a whole cash errand
                    # onto one symbol at 58% of the account, and the next pass
                    # could only shred the plan back to a quarter of the target.
                    continue
                allocation["target_quantity"] = quantity + 1
                candidate_error = request_error()
                candidate_is_valid = targets_within_tolerance() and not (
                    cash_shaping is not None
                    and worsens_a_named_target(baseline_errors)
                )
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
        unpriced = []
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
            price = _krw_basis_price(position)
            if price is None:
                # Skipping these left the model's number in place: the symbol was
                # capped by nothing, counted toward no budget, and then made the
                # risk engine refuse to price the plan at all, which hid every
                # other violation. Only drop the ones whose quote was actually
                # tried and failed — a deferred candidate is priced later, and a
                # holding must stay listed so the refusal is visible.
                quote_status = str(
                    (position.get("market_data") or {}).get("quote_status") or ""
                )
                if quote_status == "unavailable" and not _held_quantity(position):
                    unpriced.append(allocation)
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
                    "reason": (
                        "종목 비중 한도"
                        if max_position_weight < 1
                        else "계좌 총자산"
                    ),
                    "country": instrument_country(position),
                    "currency": str(position.get("currency") or "UNKNOWN"),
                    "market": str(position.get("market") or ""),
                    "held": _held_quantity(position),
                }
            )
        if unpriced:
            dropped = {id(allocation) for allocation in unpriced}
            proposal["allocations"] = [
                item
                for item in allocations
                if not (isinstance(item, dict) and id(item) in dropped)
            ]
        if not entries:
            return

        scales = [1.0] * len(entries)
        total_notional = sum(
            entry["price"] * entry["quantity"] for entry in entries
        )
        # Total assets are the holdings the account already has plus its cash,
        # so holding more than that after the plan means buying more than the
        # cash on hand. The cash floor is not folded in here any more: it is a
        # statement about the 원화 예수금, which only KRX orders draw on, and
        # charging an overseas buy against it withheld a plan that never
        # touched the deposit.
        if total_notional > total_value and total_notional > 0:
            total_scale = total_value / total_notional
            for index, scale in enumerate(scales):
                if total_scale < scale:
                    scales[index] = total_scale
                    entries[index]["reason"] = "계좌 총자산"

        for group_key, group_limit, group_reason in (
            ("country", max_country_weight, "국가 비중 한도"),
            ("currency", max_currency_weight, "통화 비중 한도"),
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
                    if entry[group_key] == group and group_scale < scales[index]:
                        scales[index] = group_scale
                        entry["reason"] = group_reason

        for entry, scale in zip(entries, scales):
            entry["quantity"] = math.floor(entry["quantity"] * max(0.0, scale))
        OllamaClient._cap_domestic_spending(
            entries, snapshot, total_value, min_cash_weight
        )

        for entry in entries:
            quantity = entry["quantity"]
            allocation = entry["allocation"]
            allocation["target_quantity"] = quantity
            if quantity == entry["original_quantity"]:
                continue
            # Sizing runs again once the selected symbols get fresh quotes, and
            # appending a second note left two sentences claiming two different
            # quantities. Only the latest one is true.
            rationale = _QUANTITY_ADJUSTMENT_NOTE.sub(
                "", str(allocation.get("rationale") or "")
            ).strip()
            adjustment = (
                f"애플리케이션이 {entry['reason']}에 맞춰 목표 수량을 "
                f"{quantity}주로 조정했습니다."
            )
            allocation["rationale"] = f"{rationale} {adjustment}".strip()

    @staticmethod
    def _cap_domestic_spending(
        entries: list[dict[str, Any]],
        snapshot: dict[str, Any],
        total_value: float,
        min_cash_weight: float,
    ) -> None:
        """Hold KRX buying to what the 원화 예수금 can pay and leave.

        Two things bound it, and both are about that one deposit. It cannot
        spend money it does not have, and it has to be left holding whatever
        share of the account the cash floor asks for. Neither bound applies to
        an overseas order: the broker funds those per currency, so they are
        priced into the floor only through the total they add to.
        """
        domestic = [entry for entry in entries if entry["market"] == "KRX"]
        if not domestic:
            return
        krw_cash = project_account_after_plan(snapshot, [])["krw_cash"]
        held_value = sum(entry["price"] * entry["held"] for entry in domestic)
        overseas_spend = sum(
            entry["price"] * (entry["quantity"] - entry["held"])
            for entry in entries
            if entry["market"] != "KRX"
        )
        floor_budget = (
            krw_cash
            - max(0.0, min_cash_weight) * (total_value + overseas_spend)
            + held_value
        )
        maximum, reason = min(
            ((krw_cash + held_value, "원화 예수금"), (floor_budget, "현금 하한")),
            key=lambda option: option[0],
        )
        domestic_total = sum(entry["price"] * entry["quantity"] for entry in domestic)
        if domestic_total <= maximum or domestic_total <= 0:
            return
        scale = max(0.0, maximum) / domestic_total
        for entry in domestic:
            entry["quantity"] = math.floor(entry["quantity"] * scale)
            entry["reason"] = reason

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
    def _validate_cash_bounds(
        proposal: dict[str, Any],
        snapshot: dict[str, Any],
        constraints: dict[str, Any],
    ) -> None:
        """Check the cash the plan leaves against the bounds the request set.

        "현금 30% 이상 유지" and "현금 30%까지 축소" are opposite requests that a
        single exact target could not tell apart. A currency-scoped bound is
        checked against that currency's own deposit, because in the paper
        environment an overseas buy is funded by the broker and leaves the 원화
        예수금 exactly where it was.
        """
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
        by_currency = {
            str(row["currency"]): float(row["krw_amount"])
            for row in OllamaClient._cash_by_currency(snapshot, total_value)
        }
        allocations = [
            item for item in proposal.get("allocations") or [] if isinstance(item, dict)
        ]
        projected = project_account_after_plan(snapshot, allocations)
        spent = {"KRW": by_currency.get("KRW", 0.0) - projected["krw_cash"]}
        remaining_total = projected["krw_cash"] + sum(
            amount for currency, amount in by_currency.items() if currency != "KRW"
        )
        total_value = projected["total_value"] or total_value
        for key, label, worse in (
            ("minimum_cash_weight", "하한", lambda actual, bound: actual < bound),
            ("maximum_cash_weight", "상한", lambda actual, bound: actual > bound),
        ):
            bound = constraints.get(key)
            if isinstance(bound, bool) or not isinstance(bound, (int, float)):
                continue
            actual = remaining_total / total_value
            if worse(actual + (0.0001 if label == "하한" else -0.0001), float(bound)):
                raise OllamaApiError(
                    f"현금 비중이 요청 {label}을 벗어났습니다: "
                    f"요청 {float(bound):.2%} {label}, 제안 {actual:.2%}. "
                    + OllamaClient._cash_correction_hint(
                        snapshot, label == "상한"
                    )
                )

        for entry in constraints.get("currency_cash_bounds") or []:
            currency = str(entry.get("currency") or "")
            if currency not in by_currency:
                continue
            actual = (by_currency[currency] - spent.get(currency, 0.0)) / total_value
            minimum = entry.get("minimum")
            maximum = entry.get("maximum")
            target = entry.get("target")
            for bound, label, violated in (
                (minimum, "하한", actual + 0.0001 < (minimum or 0)),
                (maximum, "상한", actual - 0.0001 > (maximum or 0)),
                (target, "목표", abs(actual - (target or 0)) > 0.01),
            ):
                if isinstance(bound, (int, float)) and not isinstance(bound, bool):
                    if violated:
                        message = (
                            f"{currency} 현금 비중이 요청 {label}과 다릅니다: "
                            f"요청 {float(bound):.2%}, 제안 {actual:.2%}"
                        )
                        if currency == "KRW":
                            message += ". " + OllamaClient._cash_correction_hint(
                                snapshot, actual > float(bound)
                            )
                        raise OllamaApiError(message)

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
        OllamaClient._validate_cash_bounds(proposal, snapshot, constraints)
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
                country = instrument_country(position)
                if (
                    symbol in direct_symbols
                    or bucket in requested_buckets
                    or (country, bucket) in requested_groups
                ):
                    continue
                raise OllamaApiError(
                    f"'만 보유' 요청에 포함되지 않은 종목의 목표 수량이 0이 아닙니다: {symbol}"
                )
        # A requested weight is a share of the account the plan leaves behind,
        # which is the same total the risk plan reports it against. Checking it
        # against the pre-plan total enforced one number and displayed another.
        allocation_weights, one_share_weights = (
            OllamaClient._proposal_allocation_weights(
                allocations,
                positions,
                project_account_after_plan(snapshot, allocations)["total_value"],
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
                    + OllamaClient._bucket_capacity_hint(
                        bucket,
                        float(target_weight),
                        actual,
                        allocations,
                        positions,
                    )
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
                and instrument_country(positions.get(symbol, {})) == country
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
            # Not `1 - invested`: an overseas buy leaves the 원화 예수금 where it
            # was and raises the total the share is measured against, so
            # subtracting the holdings describes a cash share the account never
            # reaches.
            actual_cash = project_account_after_plan(snapshot, allocations)[
                "cash_weight"
            ]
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
                snapshot,
                allocation_weights,
                one_share_weights,
                allocation_buckets,
                float(cash_target),
                constraints.get("max_individual_stock_weight"),
                constraints,
                positions,
            )
            if cash_error > tolerance and not locally_closest:
                held_count = sum(
                    1
                    for allocation in allocations
                    if isinstance(allocation, dict)
                    and int(allocation.get("target_quantity") or 0) > 0
                )
                # "목표 수량을 늘리세요" left the model to work out how much
                # from two percentages. A live run answered seven retries with
                # enough symbols but a quarter of the spending; the amount is
                # what it was missing.
                projection = project_account_after_plan(snapshot, allocations)
                gap_won = (actual_cash - float(cash_target)) * projection["total_value"]
                planned = (
                    project_account_after_plan(snapshot, [])["krw_cash"]
                    - projection["krw_cash"]
                )
                shortfall = (
                    f" 원화 예수금 {abs(gap_won):,.0f}원어치를 "
                    + ("더 매수해야" if gap_won > 0 else "더 매도해야")
                    + f" 합니다. 현재 계획의 KRX 매수액은 {planned:,.0f}원입니다."
                )
                # A class already at the weight the user named is not where the
                # remaining money can go: buying more of it would push a named
                # target past the request. Offering those candidates sent the
                # model looking in the one place that was already full.
                satisfied_buckets = set()
                for entry in constraints.get("target_buckets") or []:
                    bucket = str(entry.get("bucket") or "")
                    if not bucket:
                        continue
                    actual = sum(
                        weight
                        for symbol, weight in allocation_weights.items()
                        if allocation_buckets.get(symbol) == bucket
                    )
                    if actual + 1e-9 >= float(entry.get("target_weight") or 0):
                        satisfied_buckets.add(bucket)
                wanted = constraints.get("minimum_position_count")
                breadth = ""
                if (
                    isinstance(wanted, int)
                    and not isinstance(wanted, bool)
                    and held_count < wanted
                ):
                    breadth = (
                        f" 종목당 비중 한도 때문에 KRX 종목 {wanted}개 이상이어야 "
                        f"이 현금 비중에 닿습니다. 현재 {held_count}개이니 "
                        f"{wanted - held_count}개를 더 선택하세요."
                    )
                raise OllamaApiError(
                    "현금 목표 비중이 요청과 다릅니다: "
                    f"요청 {float(cash_target):.2%}, 제안 {actual_cash:.2%}. "
                    + OllamaClient._cash_correction_hint(
                        snapshot,
                        actual_cash > float(cash_target),
                        {
                            str(allocation.get("symbol") or "")
                            for allocation in allocations
                            if isinstance(allocation, dict)
                            and int(allocation.get("target_quantity") or 0) > 0
                        },
                        constraints.get("position_weight_cap"),
                        satisfied_buckets,
                        OllamaClient._symbols_with_room_to_grow(
                            allocation_weights,
                            one_share_weights,
                            allocation_buckets,
                            positions,
                            constraints,
                        ),
                    )
                    + shortfall
                    + breadth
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
    def _bucket_capacity_hint(
        bucket: str,
        target_weight: float,
        actual: float,
        allocations: list[dict[str, Any]],
        positions: dict[str, dict[str, Any]],
    ) -> str:
        """Name the candidates that could close an asset-class shortfall.

        Repeating the gap sent the model back with nothing it did not already
        have, and it answered with the same one fund until the retries ran out.
        This text is handed to the model verbatim as retry feedback, so it says
        what is true of every shortfall - there are candidates left - and not
        why, which this cannot see: it used to blame the per-symbol cap even
        when no cap was set and the model had simply not picked the fund.
        """
        if actual >= target_weight:
            return ""
        chosen = {
            str(allocation.get("symbol") or "")
            for allocation in allocations
            if isinstance(allocation, dict)
            and int(allocation.get("target_quantity") or 0) > 0
        }
        spare = []
        for symbol, position in sorted(positions.items()):
            if symbol in chosen:
                continue
            if (
                position.get("eligible_for_proposal") is not True
                and not _held_quantity(position)
            ):
                continue
            if OllamaClient._allocation_bucket(symbol, position) != bucket:
                continue
            spare.append(f"{symbol}({str(position.get('prdt_name') or symbol)})")
        if not spare:
            return (
                f". 허용 후보 중 {OllamaClient._bucket_label(bucket)}에 해당하는 종목을 "
                "이미 모두 선택했습니다."
            )
        return (
            f". 이미 고른 종목의 수량만으로 채울 수 없으면 "
            f"{OllamaClient._bucket_label(bucket)} 후보를 더 선택하세요: "
            + ", ".join(spare[:8])
        )

    @staticmethod
    def _cash_target_is_locally_closest(
        allocations: list[dict[str, Any]],
        snapshot: dict[str, Any],
        allocation_weights: dict[str, float],
        one_share_weights: dict[str, float],
        allocation_buckets: dict[str, str],
        cash_target: float,
        individual_cap: Any,
        constraints: dict[str, Any] | None = None,
        positions: dict[str, dict[str, Any]] | None = None,
    ) -> bool:
        def cash_weight() -> float:
            return project_account_after_plan(snapshot, allocations)["cash_weight"]

        actual_cash = cash_weight()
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
            country = instrument_country((positions or {}).get(symbol, {}))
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
                quantity_before = allocation["target_quantity"]
                allocation["target_quantity"] = quantity + delta
                candidate_cash = cash_weight()
                allocation["target_quantity"] = quantity_before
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
            country = instrument_country(position)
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
                and instrument_country(positions.get(symbol, {})) == country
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
        return "other_etf" if _is_fund(name) else "individual_stocks"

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

    def _raise_if_prompt_was_truncated(self, response: dict[str, Any]) -> None:
        """Refuse an answer the model gave after the input was cut off.

        Ollama does not fail on an oversized prompt: it silently drops the front
        of it to fit num_ctx and answers anyway. The account snapshot sits at the
        front, so the run comes back confident about a portfolio it never read.
        `prompt_eval_count` is what the model actually took in; filling the
        window is the signature of a prompt that no longer fits.

        Retrying cannot help — the input is the same every time — so this is a
        constraint error rather than a format error.
        """
        counted = response.get("prompt_eval_count")
        if not isinstance(counted, int) or isinstance(counted, bool) or counted <= 0:
            return
        budget = self.settings.context_length - self.settings.output_tokens
        if counted < budget:
            return
        raise OllamaConstraintError(
            f"분석 입력이 AI가 한 번에 읽을 수 있는 크기를 넘었습니다. "
            f"({counted} 토큰, 한도 {budget} 토큰) "
            f".env의 OLLAMA_CONTEXT_LENGTH를 늘리거나 후보 종목 수를 줄여 주세요."
        )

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
