from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Event, Thread
from typing import Any, Callable

from make_me_rich.account_sync import collect_account_snapshot as _collect_snapshot
from make_me_rich.config import ConfigError, KisSettings, OllamaSettings
from make_me_rich.dashboard import (
    APPROVAL_SNAPSHOT_MAX_AGE_MINUTES,
    create_dashboard_server,
)
from make_me_rich.execution import proposal_execution_violations
from make_me_rich.kis import KisApiError, KisClient
from make_me_rich.market_data import (
    add_fx_valuation as _add_fx_valuation,
    add_market_context as _add_market_context,
    add_price_trend as _add_price_trend,
    carry_price_trend as _carry_price_trend,
)
from make_me_rich.monitor import run_monitor_cycle
from make_me_rich.order_cleanup import reconcile_and_clear_in_flight_orders
from make_me_rich.ollama_client import (
    OllamaApiError,
    OllamaClient,
    OllamaConstraintError,
    OllamaTransientError,
    ensure_ollama_running,
)
from make_me_rich.official_sources import OfficialDataError, collect_official_context
from make_me_rich.risk import (
    RiskEngine,
    RiskPolicy,
    RiskPolicyError,
    build_proposal_risk_plan,
)
from make_me_rich.research import (
    ResearchContextError,
    ensure_research_context_fresh,
)
from make_me_rich.storage import SnapshotStore
from make_me_rich.universe import (
    UniverseError,
    add_universe_candidates,
    load_universe,
)


class PlanGenerationCanceled(RuntimeError):
    pass


def _raise_if_plan_canceled(cancel_event: Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise PlanGenerationCanceled("사용자가 계획 생성을 취소했습니다.")


def _run_cancellable(
    action: Callable[[], Any],
    cancel_event: Event | None,
) -> Any:
    if cancel_event is None:
        return action()

    completed = Event()
    result: list[Any] = []
    failure: list[BaseException] = []

    def run() -> None:
        try:
            result.append(action())
        except BaseException as exc:
            failure.append(exc)
        finally:
            completed.set()

    Thread(target=run, daemon=True).start()
    while not completed.wait(0.1):
        _raise_if_plan_canceled(cancel_event)
    _raise_if_plan_canceled(cancel_event)
    if failure:
        raise failure[0]
    return result[0] if result else None


def _number(value: Any) -> str:
    try:
        return f"{int(float(str(value))):,}"
    except (TypeError, ValueError):
        return str(value or "0")


ANALYSIS_FORMAT_ATTEMPTS = 8
ANALYSIS_TRANSPORT_ATTEMPTS = 2
ANALYSIS_RISK_ATTEMPTS = 8
ANALYSIS_STALLED_RISK_ATTEMPTS = 3
#: How many identical refusals in a row mean the model is not going to move.
#: The risk loop has always stopped early on a repeat; the format loop spent
#: every attempt instead, and a live run took 22 minutes to report a refusal it
#: had already received eight times in the same words.
ANALYSIS_STALLED_FORMAT_ATTEMPTS = 3
#: How many unheld candidates a plan pays a quote for. The two pools below
#: split it evenly, so this is twice the number of single companies the model
#: gets to choose from. Quotes are the slow part of planning - one KIS call per
#: candidate plus one for its price history, against a paper rate limit of one
#: request per 1.25s - so raising it buys breadth with wall-clock time: 40
#: costs about 100s on the day's first run and about 50s once the daily closes
#: are cached.
PLANNING_QUOTE_CANDIDATE_LIMIT = 40
#: How old the account snapshot under a new plan may be. A plan stops being
#: approvable once its snapshot passes the dashboard's approval window, and the
#: run itself takes minutes, so reusing one right up to that window produced
#: plans that expired before they could be read: a snapshot captured at 05:45
#: still counted as reusable at 06:08, and the resulting plan was refused seven
#: minutes later while the page still announced it as ready. A third of the
#: window leaves the rest for reading and approving.
PLANNING_SNAPSHOT_MAX_AGE_MINUTES = APPROVAL_SNAPSHOT_MAX_AGE_MINUTES // 3
KIS_MARKET_DATA_SOURCE_URL = "https://apiportal.koreainvestment.com/"


def _planning_quote_positions(
    positions: list[dict[str, Any]],
    user_request: str = "",
    *,
    candidate_limit: int = PLANNING_QUOTE_CANDIDATE_LIMIT,
) -> list[dict[str, Any]]:
    held = [
        position
        for position in positions
        if float(position.get("hldg_qty") or 0) != 0
    ]
    candidates = [
        position
        for position in positions
        if position.get("eligible_for_proposal") is True
        and float(position.get("hldg_qty") or 0) == 0
    ]
    by_symbol = {
        str(position.get("pdno") or ""): position
        for position in candidates
    }
    constraints = OllamaClient._parse_user_request_constraints(user_request)
    requested_buckets = {
        str(item.get("bucket") or "")
        for item in constraints.get("target_buckets") or []
    }
    priority_symbols = [
        str(item.get("symbol") or "")
        for item in [
            *OllamaClient._position_target_constraints(user_request, by_symbol),
            *OllamaClient._position_weight_limit_constraints(user_request, by_symbol),
            *OllamaClient._position_quantity_constraints(user_request, by_symbol),
        ]
        if item.get("symbol")
    ]

    selected: list[dict[str, Any]] = []
    selected_symbols = {
        str(position.get("pdno") or "")
        for position in held
    }
    for symbol in priority_symbols:
        position = by_symbol.get(symbol)
        if position and symbol not in selected_symbols:
            selected.append(position)
            selected_symbols.add(symbol)

    # Funds and single companies compete for the same quote budget, and the
    # universe lists every company before every fund, so taking candidates in
    # order never reached a fund at all - no plan could hold an ETF without the
    # model picking one it had no price for. Drawing from both in turn is what
    # makes one proposable without paying for a quote on every candidate.
    buckets = {
        id(item): OllamaClient._allocation_bucket(
            str(item.get("pdno") or ""), item
        )
        for item in candidates
    }

    def requested_first(item: dict[str, Any]) -> int:
        # A bucket request is a request for whatever the classifier puts in that
        # bucket. Naming the tickers here instead is how this reached for SPY
        # and BIL long after the account stopped being able to buy either.
        return 0 if buckets[id(item)] in requested_buckets else 1

    pools = tuple(
        sorted(
            (item for item in candidates if (buckets[id(item)] == "individual_stocks") is stocks),
            key=requested_first,
        )
        for stocks in (True, False)
    )
    for index in range(max((len(pool) for pool in pools), default=0)):
        for pool in pools:
            if index >= len(pool) or len(selected) >= candidate_limit:
                continue
            position = pool[index]
            symbol = str(position.get("pdno") or "")
            if symbol and symbol not in selected_symbols:
                selected.append(position)
                selected_symbols.add(symbol)
        if len(selected) >= candidate_limit:
            break
    return [*held, *selected]


def _prepare_planning_market_context(
    client: KisClient,
    positions: list[dict[str, Any]],
    user_request: str = "",
) -> None:
    quoted = _planning_quote_positions(positions, user_request)
    held = [
        position
        for position in quoted
        if float(position.get("hldg_qty") or 0) != 0
    ]
    candidates = [position for position in quoted if position not in held]
    if held:
        _add_market_context(client, held)
    for position in candidates:
        try:
            _add_market_context(client, [position])
        except KisApiError:
            continue
    # One extra call per quoted symbol. Affordable because planning runs on
    # demand, and it replaces a single day of noise with a real trend.
    _add_price_trend(client, quoted)
    quoted_symbols = {
        str(position.get("pdno") or "")
        for position in quoted
        if isinstance(position.get("market_data"), dict)
        and position["market_data"].get("price") not in (None, "")
    }
    captured_at = datetime.now(timezone.utc).isoformat()
    for position in positions:
        symbol = str(position.get("pdno") or "")
        if symbol in quoted_symbols or position.get("eligible_for_proposal") is not True:
            continue
        position["market_data"] = {
            "source": "KIS Open API candidate universe",
            "source_url": KIS_MARKET_DATA_SOURCE_URL,
            "captured_at": captured_at,
            "quote_status": "deferred_until_selected",
        }


def _account_drift(
    store: SnapshotStore, snapshot: dict[str, Any]
) -> dict[str, Any] | None:
    """How the account moved since the collection before this one.

    Each analysis starts with no memory of the last one, so without this the
    model cannot tell a portfolio that just dropped from one that has been flat
    for a week. Return rate is measured against cost basis, which a KIS paper
    account cannot inflate by simply buying more.
    """
    history = store.history(2)
    previous = next(
        (item for item in history if item["id"] != snapshot.get("id")), None
    )
    if previous is None:
        return None
    drift: dict[str, Any] = {"previous_captured_at": previous["captured_at"]}
    try:
        before = Decimal(str(previous["total_evaluation_amount"]))
        now = Decimal(str(snapshot["total_evaluation_amount"]))
        if before > 0:
            drift["total_change_rate"] = float(
                round((now - before) / before * 100, 2)
            )
    except (InvalidOperation, KeyError, TypeError, ValueError):
        pass
    for key, source in (
        ("previous_return_rate", previous),
        ("current_return_rate", snapshot),
    ):
        rate = source.get("position_return_rate")
        if rate is not None:
            drift[key] = round(float(rate) * 100, 2)
    # Total assets rises on a paper account just by buying, so say which number
    # actually measures performance.
    drift["return_rate_basis"] = "purchase cost of current holdings"
    return drift


def _recalculate_after_quote_refresh(
    store: SnapshotStore,
    analysis_id: int,
    analysis: dict[str, Any],
    snapshot: dict[str, Any],
    policy: RiskPolicy,
) -> None:
    """Resize the proposal against refreshed quotes and store the result."""
    result = analysis.get("result")
    proposal = result.get("proposal") if isinstance(result, dict) else None
    if not isinstance(proposal, dict) or proposal.get("status") != "proposed":
        return
    before = json.dumps(proposal, ensure_ascii=False, sort_keys=True)
    OllamaClient._normalize_proposal_quantities(
        result, snapshot, _risk_constraints(policy)
    )
    if json.dumps(proposal, ensure_ascii=False, sort_keys=True) != before:
        store.update_analysis_result(analysis_id, result)


def _risk_constraints(policy: RiskPolicy) -> dict[str, Any]:
    """The policy fields the model is shown and the quantity sizing obeys."""
    return {
        "max_position_weight": policy.max_position_weight,
        "max_country_weight": policy.max_country_weight,
        "max_currency_weight": policy.max_currency_weight,
        "min_cash_weight": policy.min_cash_weight,
        "max_daily_turnover": policy.max_daily_turnover,
        "max_orders_per_trading_day": policy.max_orders_per_trading_day,
        "require_fresh_quote": policy.require_fresh_quote,
        "max_quote_age_minutes": policy.max_quote_age_minutes,
        "require_source_attribution": policy.require_source_attribution,
    }


def _save_analysis(
    store: SnapshotStore,
    snapshot: dict[str, Any],
    env_file: Path,
    max_context_age_minutes: int,
    risk_policy_path: Path | None = None,
    risk_feedback: list[dict[str, str]] | None = None,
    user_request: str = "",
    on_format_retry: Callable[[int, OllamaApiError], None] | None = None,
    on_transport_retry: Callable[[int, OllamaTransientError], None] | None = None,
    require_proposal: bool = False,
    quoted_candidates_only: bool = False,
    use_research_context: bool = True,
    cancel_event: Event | None = None,
) -> tuple[int, dict[str, Any]]:
    ollama_settings = OllamaSettings.from_env(env_file)
    stored_context = store.latest_research_context() if use_research_context else None
    research_context = None
    if stored_context:
        research_context = stored_context["content"]
        try:
            ensure_research_context_fresh(research_context, max_context_age_minutes)
        except ResearchContextError:
            research_context = None
    risk_constraints = None
    if risk_policy_path is not None:
        risk_constraints = _risk_constraints(RiskPolicy.from_toml(risk_policy_path))
    client = OllamaClient(ollama_settings)
    format_feedback: list[dict[str, str]] | None = None
    format_attempt = 0
    transport_attempt = 0
    previous_refusal: str | None = None
    repeated_refusals = 0
    while True:
        _raise_if_plan_canceled(cancel_event)
        try:
            analysis_arguments = {
                "user_request": user_request,
                "format_feedback": format_feedback,
                "proposal_required": require_proposal,
                "account_drift": _account_drift(store, snapshot),
            }
            if quoted_candidates_only or transport_attempt:
                analysis_arguments["quoted_candidates_only"] = True
            if cancel_event is not None:
                analysis_arguments["cancel_event"] = cancel_event
            analysis = _run_cancellable(
                lambda: client.analyze_snapshot(
                    snapshot,
                    research_context,
                    risk_constraints,
                    risk_feedback,
                    **analysis_arguments,
                ),
                cancel_event,
            )
            proposal = analysis.get("result", {}).get("proposal", {})
            if require_proposal and proposal.get("status") != "proposed":
                raise OllamaApiError(
                    "목표 포트폴리오가 비어 있습니다. 데이터 부족은 data_gaps에 기록하고, "
                    "추가 요구사항이 없어도 허용 후보와 리스크 한도로 완전한 제안을 작성하세요."
                )
            break
        except OllamaConstraintError:
            raise
        except OllamaTransientError as exc:
            transport_attempt += 1
            if transport_attempt >= ANALYSIS_TRANSPORT_ATTEMPTS:
                raise
            if on_transport_retry:
                on_transport_retry(transport_attempt, exc)
            if cancel_event is None:
                time.sleep(2.0 * transport_attempt)
            elif cancel_event.wait(2.0 * transport_attempt):
                _raise_if_plan_canceled(cancel_event)
        except OllamaApiError as exc:
            transport_attempt = 0
            format_attempt += 1
            refusal = str(exc)
            if refusal == previous_refusal:
                repeated_refusals += 1
            else:
                previous_refusal = refusal
                repeated_refusals = 1
            if format_attempt >= ANALYSIS_FORMAT_ATTEMPTS:
                raise
            if repeated_refusals >= ANALYSIS_STALLED_FORMAT_ATTEMPTS:
                raise OllamaApiError(
                    f"{refusal} 같은 이유로 {ANALYSIS_STALLED_FORMAT_ATTEMPTS}회 "
                    "거절되어 추가 재요청을 중단했습니다."
                ) from exc
            if on_format_retry:
                on_format_retry(format_attempt, exc)
            if format_feedback is None:
                format_feedback = []
            format_feedback.append(
                {
                    "code": "invalid_analysis_response",
                    "message": str(exc),
                }
            )
    _raise_if_plan_canceled(cancel_event)
    analysis_id = store.save_analysis(
        snapshot["id"],
        analysis["model"],
        analysis["response_id"],
        analysis["result"],
    )
    return analysis_id, analysis


def _ensure_snapshot_fresh(
    snapshot: dict[str, Any],
    max_age_minutes: int,
    now: datetime | None = None,
) -> None:
    if max_age_minutes < 1:
        raise OllamaApiError("스냅샷 최대 허용 시간은 1분 이상이어야 합니다.")
    try:
        captured_at = datetime.fromisoformat(str(snapshot["captured_at"]))
        if captured_at.tzinfo is None:
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise OllamaApiError("스냅샷 수집 시각이 올바르지 않습니다.") from exc

    current_time = now or datetime.now(timezone.utc)
    age = current_time.astimezone(timezone.utc) - captured_at.astimezone(timezone.utc)
    if age > timedelta(minutes=max_age_minutes):
        raise OllamaApiError(
            f"스냅샷이 {max_age_minutes}분보다 오래되어 재사용할 수 없습니다."
        )


def _reusable_snapshot(
    store: SnapshotStore,
    max_age_minutes: int,
) -> dict[str, Any] | None:
    snapshot = store.latest()
    if not snapshot:
        return None
    try:
        _ensure_snapshot_fresh(snapshot, max_age_minutes)
    except OllamaApiError:
        return None
    return snapshot


def _ensure_planning_research_context(
    store: SnapshotStore,
    args: argparse.Namespace,
    operation_id: int,
    cancel_event: Event | None,
) -> None:
    stored_context = store.latest_research_context()
    if stored_context:
        try:
            ensure_research_context_fresh(
                stored_context["content"], args.max_context_age_minutes
            )
            return
        except ResearchContextError:
            pass
    if not args.official_research_config.exists():
        return

    store.update_operation(operation_id, "collecting_research")
    context = _run_cancellable(
        lambda: collect_official_context(
            args.official_research_config, args.env_file
        ),
        cancel_event,
    )
    _raise_if_plan_canceled(cancel_event)
    store.save_research_context(context)


def _refresh_proposal_market_context(
    store: SnapshotStore,
    client: KisClient,
    snapshot: dict[str, Any],
    proposal: dict[str, Any],
) -> dict[str, Any]:
    symbols = {
        str(allocation.get("symbol") or "")
        for allocation in proposal.get("allocations") or []
        if str(allocation.get("symbol") or "")
    }
    symbols.update(
        str(position.get("pdno") or "")
        for position in snapshot.get("positions") or []
        if float(position.get("hldg_qty") or 0) != 0
    )
    if not symbols:
        return snapshot

    selected_positions = [
        position
        for position in snapshot.get("positions") or []
        if str(position.get("pdno") or "") in symbols
    ]
    if not selected_positions:
        return snapshot

    exchange_rates = list(snapshot.get("overseas_currencies") or [])
    for position in selected_positions:
        market_data = position.get("market_data") or {}
        if market_data.get("fx_rate") and position.get("currency"):
            exchange_rates.append(
                {
                    "currency": position["currency"],
                    "exchange_rate": market_data["fx_rate"],
                }
            )
    for position in selected_positions:
        # The refresh replaces market_data wholesale; the daily trend collected
        # for this run is still valid and has to survive it.
        previous = position.get("market_data")
        try:
            _add_market_context(client, [position])
        except KisApiError:
            position["market_data"] = {
                "source": "KIS Open API candidate universe",
                "source_url": KIS_MARKET_DATA_SOURCE_URL,
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "quote_status": "unavailable",
            }
        _carry_price_trend(previous, position.get("market_data"))
    stored_context = store.latest_research_context()
    _add_fx_valuation(
        selected_positions,
        stored_context["content"] if stored_context else None,
        exchange_rates,
    )
    store.update_snapshot_positions(
        snapshot["id"],
        snapshot["positions"],
        reason="proposal_market_data_refresh",
    )
    refreshed = store.get_snapshot(snapshot["id"])
    if not refreshed:
        raise OllamaApiError("시세를 갱신한 계좌 스냅샷을 읽을 수 없습니다.")
    return refreshed


def _proposal_uses_deferred_quote(
    snapshot: dict[str, Any],
    proposal: dict[str, Any],
) -> bool:
    selected = {
        str(allocation.get("symbol") or "")
        for allocation in proposal.get("allocations") or []
    }
    return any(
        str(position.get("pdno") or "") in selected
        and (
            (position.get("market_data") or {}).get("quote_status")
            == "deferred_until_selected"
            or not (position.get("market_data") or {}).get("price")
        )
        for position in snapshot.get("positions") or []
    )


def _risk_retry_feedback(
    violations: list[dict[str, Any]],
    policy: RiskPolicy,
    retry_number: int,
    used_deferred_quote: bool,
) -> list[dict[str, str]]:
    corrections = {
        "max_position_weight": (
            "각 allocation의 target_quantity를 다시 계산해 종목별 목표 비중을 "
            f"{policy.max_position_weight:.2%} 이하로 낮추세요."
        ),
        "max_country_weight": (
            "같은 국가 종목의 target_quantity 합계를 줄여 국가별 목표 비중을 "
            f"{policy.max_country_weight:.2%} 이하로 낮추세요."
        ),
        "max_currency_weight": (
            "같은 통화 종목의 target_quantity 합계를 줄여 통화별 목표 비중을 "
            f"{policy.max_currency_weight:.2%} 이하로 낮추세요."
        ),
        "min_cash_weight": (
            "전체 매수 목표 수량을 줄여 계산 후 남는 현금 비중을 "
            f"{policy.min_cash_weight:.2%} 이상으로 확보하세요."
        ),
        "cash_weight_range": (
            "모든 target_quantity의 원화 평가금액 합계를 총자산 이하로 줄이고 "
            f"현금을 {policy.min_cash_weight:.2%} 이상 남기세요."
        ),
        "allocation_total": (
            "모든 보유 종목의 최종 target_quantity를 빠짐없이 명시하고, "
            "목표 평가금액과 잔여 현금의 합이 총자산과 일치하도록 다시 계산하세요."
        ),
        "max_orders": (
            "현재 수량과 다른 target_quantity를 가진 종목 수를 "
            f"{policy.max_orders_per_trading_day}개 이하로 줄이세요. 같은 자산군의 "
            "여러 종목은 더 적은 종목으로 통합하고, 현재 보유종목이 요청 자산군에 "
            "해당하면 그 종목을 우선 사용해 매도와 신규매수를 동시에 만들지 마세요."
        ),
        "max_turnover": (
            "현재 수량 대비 매수·매도 평가금액 합계를 총자산의 "
            f"{policy.max_daily_turnover:.2%} 이하로 줄이세요. 목표 비중을 유지할 수 없는 "
            "경우 기존 보유 수량에 더 가까운 정수 target_quantity를 선택하세요."
        ),
        "stale_quote": (
            "현재 입력에 갱신된 시세가 있는 종목만 선택하고 그 가격으로 "
            "target_quantity를 다시 계산하세요."
        ),
        "source_attribution": (
            "각 allocation.source_urls에 입력으로 제공된 검증 가능한 URL을 "
            "하나 이상 포함하세요."
        ),
        "quantity_proposal_required": (
            "해당 종목에 정수 target_quantity와 0~1 범위의 "
            "max_price_deviation_rate를 모두 명시하세요."
        ),
        "invalid_quantity_proposal": (
            "target_quantity는 0 이상의 정수로, max_price_deviation_rate는 "
            "0~1 범위 숫자로 다시 작성하세요."
        ),
        "proposal_symbol_missing": (
            "계좌 스냅샷의 허용 후보에 있는 symbol만 사용하고 market과 currency를 "
            "같은 입력 행에서 그대로 복사하세요."
        ),
        "explicit_holding_target_required": (
            "현재 보유 종목을 allocations에서 누락하지 말고, 전량 매도하려면 "
            "target_quantity를 0으로 명시하세요."
        ),
        "quantity_after_quote_refresh": (
            "이번 입력에 갱신된 현재가와 원화 환산 가격을 사용해 모든 "
            "target_quantity와 허용 가격 변동률을 다시 계산하세요."
        ),
        "proposal_market_data_unavailable": (
            "현재가 또는 원화 환산 가격이 비어 있는 종목은 allocations에서 제외하고, "
            "같은 요청 자산군에 속하면서 market_data.price와 base_price가 모두 있는 "
            "다른 허용 후보를 선택해 전체 목표 수량을 다시 계산하세요."
        ),
    }
    feedback = [
        {
            "code": "risk_retry_context",
            "message": (
                f"리스크 검사 수정 요청 {retry_number}/{ANALYSIS_RISK_ATTEMPTS - 1}. "
                "아래 모든 위반을 동시에 수정한 완전한 새 제안을 반환하세요. "
                "정책 준수 문구만 추가하지 말고 target_quantity를 실제로 다시 계산하세요. "
                "통과 여부는 애플리케이션이 재검사합니다."
            ),
        }
    ]
    for item in violations:
        code = str(item.get("code") or "risk_violation")
        message = str(item.get("message") or "리스크 기준 위반")
        correction = corrections.get(
            code,
            "위반 원인이 없어지도록 전체 목표 수량과 제안 필드를 다시 계산하세요.",
        )
        feedback.append(
            {
                "code": code,
                "message": f"검사 결과: {message} 필수 수정: {correction}",
            }
        )
    if used_deferred_quote:
        feedback.append(
            {
                "code": "quantity_after_quote_refresh",
                "message": (
                    "검사 결과: 선택 종목의 현재가와 원화 환산 가격이 갱신되었습니다. "
                    f"필수 수정: {corrections['quantity_after_quote_refresh']}"
                ),
            }
        )
    if len(feedback) == 1:
        feedback.append(
            {
                "code": "risk_evaluation_missing",
                "message": (
                    "검사 결과를 확인할 수 없습니다. 필수 수정: risk_constraints를 "
                    "처음부터 다시 적용해 전체 목표 포트폴리오를 재계산하세요."
                ),
            }
        )
    return feedback


def _risk_failure_fingerprint(
    proposal: dict[str, Any],
    evaluation: dict[str, Any] | None,
    used_deferred_quote: bool,
) -> str:
    allocations = sorted(
        (
            str(item.get("symbol") or ""),
            item.get("target_quantity"),
        )
        for item in proposal.get("allocations", [])
        if isinstance(item, dict)
    )
    violations = sorted(
        (
            str(item.get("code") or ""),
            str(item.get("message") or ""),
        )
        for item in (evaluation or {}).get("violations", [])
        if isinstance(item, dict)
    )
    return json.dumps(
        {
            "allocations": allocations,
            "violations": violations,
            "used_deferred_quote": used_deferred_quote,
        },
        ensure_ascii=False,
        sort_keys=True,
    )


def _risk_failure_message(
    evaluation: dict[str, Any] | None,
    *,
    attempt_count: int | None = None,
    stalled: bool = False,
) -> str:
    reasons = " · ".join(
        str(item.get("message") or "")
        for item in (evaluation or {}).get("violations", [])
        if item.get("message")
    )
    attempts = attempt_count or ANALYSIS_RISK_ATTEMPTS
    message = f"AI 제안이 {attempts}회의 리스크 검사를 통과하지 못해 주문 계획을 준비하지 못했습니다."
    if stalled:
        message += (
            f" 동일한 목표 수량과 위반이 {ANALYSIS_STALLED_RISK_ATTEMPTS}회 "
            "반복되어 추가 재요청을 중단했습니다."
        )
    return f"{message} 마지막 위반: {reasons}" if reasons else message


def _run_shadow(
    args: argparse.Namespace,
    user_request: str = "",
    cancel_event: Event | None = None,
) -> None:
    store = SnapshotStore(args.db)
    snapshot = _reusable_snapshot(store, args.max_snapshot_age_minutes)
    if snapshot is None:
        _run_shadow_with_fresh_snapshot(args, user_request, cancel_event)
        return

    operation_id = store.start_operation("shadow-run")
    try:
        store.update_operation(operation_id, "starting_ollama")
        _run_cancellable(
            lambda: ensure_ollama_running(OllamaSettings.from_env(args.env_file)),
            cancel_event,
        )
        _ensure_planning_research_context(
            store, args, operation_id, cancel_event
        )
        _raise_if_plan_canceled(cancel_event)
        planning_client = None
        universe_config = getattr(args, "universe_config", None)
        if isinstance(universe_config, Path) and universe_config.exists():
            store.update_operation(
                operation_id, "enriching_market_data", snapshot_id=snapshot["id"]
            )
            add_universe_candidates(
                snapshot["positions"], load_universe(universe_config)
            )
            planning_client = KisClient(
                KisSettings.from_env(args.env_file), cancel_event=cancel_event
            )
            _run_cancellable(
                lambda: _prepare_planning_market_context(
                    planning_client,
                    snapshot["positions"],
                    user_request,
                ),
                cancel_event,
            )
            stored_context = store.latest_research_context()
            _add_fx_valuation(
                snapshot["positions"],
                stored_context["content"] if stored_context else None,
                snapshot.get("overseas_currencies") or [],
            )
            store.update_snapshot_positions(
                snapshot["id"],
                snapshot["positions"],
                reason="reused_snapshot_universe_merge",
            )
            refreshed_snapshot = store.get_snapshot(snapshot["id"])
            if not refreshed_snapshot:
                raise OllamaApiError("후보군을 병합한 계좌 스냅샷을 읽을 수 없습니다.")
            snapshot = refreshed_snapshot
        store.update_operation(operation_id, "analyzing", snapshot_id=snapshot["id"])
        analysis_id, analysis, snapshot = _resolve_risk_approved_analysis(
            store,
            args,
            snapshot=snapshot,
            operation_id=operation_id,
            user_request=user_request,
            get_client=_planning_client_factory(
                planning_client, args.env_file, cancel_event
            ),
            cancel_event=cancel_event,
        )
        store.complete_operation(
            operation_id, snapshot_id=snapshot["id"], analysis_id=analysis_id
        )
    except PlanGenerationCanceled:
        store.cancel_operation(operation_id)
        raise
    except Exception as exc:
        store.fail_operation(operation_id, str(exc))
        raise

    print(f"기존 계좌 정보로 AI 분석을 다시 실행했습니다: 스냅샷 #{snapshot['id']}")
    print(f"AI 분석 저장 완료: #{analysis_id}")
    print(analysis["result"]["summary"])


def _run_shadow_with_fresh_snapshot(
    args: argparse.Namespace,
    user_request: str = "",
    cancel_event: Event | None = None,
) -> None:
    store = SnapshotStore(args.db)
    operation_id = store.start_operation("shadow-run")
    try:
        store.update_operation(operation_id, "starting_ollama")
        _run_cancellable(
            lambda: ensure_ollama_running(OllamaSettings.from_env(args.env_file)),
            cancel_event,
        )
        settings = KisSettings.from_env(args.env_file)
        client = KisClient(settings, cancel_event=cancel_event)
        store.update_operation(operation_id, "collecting_snapshot")
        balance = _run_cancellable(
            lambda: _collect_snapshot(client, settings.environment),
            cancel_event,
        )
        _ensure_planning_research_context(
            store, args, operation_id, cancel_event
        )
        if args.universe_config.exists():
            add_universe_candidates(
                balance["positions"], load_universe(args.universe_config)
            )
        store.update_operation(operation_id, "enriching_market_data")
        _run_cancellable(
            lambda: _prepare_planning_market_context(
                client,
                balance["positions"],
                user_request,
            ),
            cancel_event,
        )
        stored_context = store.latest_research_context()
        _add_fx_valuation(
            balance["positions"],
            stored_context["content"] if stored_context else None,
            balance.get("overseas_exchange_rates")
            or balance.get("overseas_cash")
            or [],
        )
        snapshot_id = store.save_balance(balance, settings.environment)
        _raise_if_plan_canceled(cancel_event)

        store.update_operation(
            operation_id, "analyzing", snapshot_id=snapshot_id
        )
        snapshot = store.latest()
        if not snapshot or snapshot["id"] != snapshot_id:
            raise OllamaApiError("방금 저장한 계좌 스냅샷을 읽을 수 없습니다.")
        analysis_id, analysis, snapshot = _resolve_risk_approved_analysis(
            store,
            args,
            snapshot=snapshot,
            operation_id=operation_id,
            user_request=user_request,
            get_client=_planning_client_factory(
                client, args.env_file, cancel_event
            ),
            cancel_event=cancel_event,
        )
        store.complete_operation(operation_id, analysis_id=analysis_id)
    except PlanGenerationCanceled:
        store.cancel_operation(operation_id)
        raise
    except Exception as exc:
        store.fail_operation(operation_id, str(exc))
        raise

    print(f"스냅샷 저장 완료: #{snapshot_id}")
    print(f"섀도 분석 저장 완료: #{analysis_id}")
    print(analysis["result"]["summary"])


def _planning_client_factory(
    client: KisClient | None,
    env_file: Path,
    cancel_event: Event | None = None,
) -> Callable[[], KisClient]:
    """Reuse an already-built KIS client, or build one on first use."""
    holder: dict[str, KisClient | None] = {"client": client}

    def get_client() -> KisClient:
        existing = holder["client"]
        if existing is None:
            existing = KisClient(
                KisSettings.from_env(env_file), cancel_event=cancel_event
            )
            holder["client"] = existing
        return existing

    return get_client


def _resolve_risk_approved_analysis(
    store: SnapshotStore,
    args: argparse.Namespace,
    *,
    snapshot: dict[str, Any],
    operation_id: int,
    user_request: str,
    get_client: Callable[[], KisClient],
    cancel_event: Event | None,
) -> tuple[int, dict[str, Any], dict[str, Any]]:
    """Produce an analysis whose proposal clears the risk engine.

    Runs the first analysis, then re-checks and revises it up to
    `ANALYSIS_RISK_ATTEMPTS` times, stopping early once the same failure repeats
    `ANALYSIS_STALLED_RISK_ATTEMPTS` times. Returns
    `(analysis_id, analysis, snapshot)` — the snapshot is returned because the
    market-data refresh reloads it on every round. Raises `OllamaApiError` if no
    proposal clears the risk engine.

    Shared by the reused-snapshot and fresh-snapshot shadow runs so the retry
    semantics that gate every proposal exist in exactly one place.
    """

    def record_format_retry(attempt: int, error: OllamaApiError) -> None:
        store.update_operation(
            operation_id, "revising_analysis", snapshot_id=snapshot["id"]
        )
        store.record_analysis_retry(operation_id, attempt, str(error), "format")

    def record_transport_retry(
        attempt: int, error: OllamaTransientError
    ) -> None:
        store.update_operation(
            operation_id, "waiting_ai_retry", snapshot_id=snapshot["id"]
        )
        store.record_analysis_retry(operation_id, attempt, str(error), "transport")

    analysis_id, analysis = _save_analysis(
        store,
        snapshot,
        args.env_file,
        args.max_context_age_minutes,
        args.risk_policy,
        user_request=user_request,
        on_format_retry=record_format_retry,
        on_transport_retry=record_transport_retry,
        require_proposal=True,
        cancel_event=cancel_event,
    )
    risk_policy = RiskPolicy.from_toml(args.risk_policy)
    previous_failure_fingerprint = None
    repeated_failure_count = 0
    risk_attempt_count = 0
    risk_retry_stalled = False
    for attempt in range(ANALYSIS_RISK_ATTEMPTS):
        risk_attempt_count = attempt + 1
        _raise_if_plan_canceled(cancel_event)
        proposal = analysis["result"].get("proposal", {})
        if proposal.get("status") != "proposed":
            break
        used_deferred_quote = _proposal_uses_deferred_quote(snapshot, proposal)
        store.update_operation(
            operation_id, "enriching_market_data", snapshot_id=snapshot["id"]
        )
        snapshot = _run_cancellable(
            lambda: _refresh_proposal_market_context(
                store,
                get_client(),
                snapshot,
                proposal,
            ),
            cancel_event,
        )
        # Quantities were sized against the quotes the model was shown. Those
        # quotes have just been replaced for exactly the selected symbols, so a
        # plan that fit the account a moment ago may no longer fit. Resize before
        # the risk check, and store it, because the order draft is built from the
        # stored analysis rather than from this object.
        _recalculate_after_quote_refresh(
            store, analysis_id, analysis, snapshot, risk_policy
        )
        proposal = analysis["result"].get("proposal", {})
        store.update_operation(operation_id, "risk_checking")
        _save_proposal_risk_evaluation(
            store,
            snapshot,
            proposal,
            args.risk_policy,
            analysis_id=analysis_id,
        )
        evaluation = store.latest_risk_evaluation()
        if evaluation and evaluation["passed"] and not used_deferred_quote:
            break
        failure_fingerprint = _risk_failure_fingerprint(
            proposal,
            evaluation,
            used_deferred_quote,
        )
        if failure_fingerprint == previous_failure_fingerprint:
            repeated_failure_count += 1
        else:
            previous_failure_fingerprint = failure_fingerprint
            repeated_failure_count = 1
        if repeated_failure_count >= ANALYSIS_STALLED_RISK_ATTEMPTS:
            risk_retry_stalled = True
            break
        if attempt == ANALYSIS_RISK_ATTEMPTS - 1:
            if used_deferred_quote:
                raise OllamaApiError(
                    "AI가 현재가 없는 후보를 반복해서 선택해 목표 수량을 "
                    f"{ANALYSIS_RISK_ATTEMPTS}회 안에 확정하지 못했습니다."
                )
            break
        violations = evaluation.get("violations", []) if evaluation else []
        store.update_operation(operation_id, "revising_analysis")
        store.record_analysis_retry(
            operation_id,
            attempt + 1,
            " · ".join(
                str(violation.get("message") or "") for violation in violations
            )
            or "리스크 검사 미통과",
            "risk",
        )
        analysis_id, analysis = _save_analysis(
            store,
            snapshot,
            args.env_file,
            args.max_context_age_minutes,
            args.risk_policy,
            risk_feedback=_risk_retry_feedback(
                violations,
                risk_policy,
                attempt + 1,
                used_deferred_quote,
            ),
            user_request=user_request,
            on_format_retry=record_format_retry,
            on_transport_retry=record_transport_retry,
            require_proposal=True,
            quoted_candidates_only=used_deferred_quote,
            cancel_event=cancel_event,
        )
    proposal = analysis["result"].get("proposal", {})
    evaluation = store.latest_risk_evaluation()
    if proposal.get("status") == "proposed" and (
        not evaluation
        or not evaluation["passed"]
        or evaluation.get("plan", {}).get("analysis_id") != analysis_id
    ):
        raise OllamaApiError(
            _risk_failure_message(
                evaluation,
                attempt_count=risk_attempt_count,
                stalled=risk_retry_stalled,
            )
        )
    return analysis_id, analysis, snapshot


def _save_proposal_risk_evaluation(
    store: SnapshotStore,
    snapshot: dict[str, Any],
    proposal: dict[str, Any],
    policy_path: Path,
    *,
    analysis_id: int | None = None,
) -> int:
    policy = RiskPolicy.from_toml(policy_path)
    try:
        plan = build_proposal_risk_plan(snapshot, proposal)
        violations = RiskEngine(policy).evaluate_proposal(plan)
        serialized_violations = [
            {"code": violation.code, "message": violation.message}
            for violation in violations
        ]
        serialized_violations.extend(
            proposal_execution_violations(snapshot, proposal)
        )
    except RiskPolicyError as exc:
        plan = {
            "evaluation_scope": "proposal",
            "allocations": list(proposal.get("allocations") or []),
        }
        serialized_violations = [
            {
                "code": "proposal_market_data_unavailable",
                "message": str(exc),
            }
        ]
    plan["snapshot_id"] = snapshot.get("id")
    if analysis_id is not None:
        plan["analysis_id"] = analysis_id
    policy_hash = hashlib.sha256(policy_path.read_bytes()).hexdigest()
    return store.save_risk_evaluation(policy_hash, plan, serialized_violations)


# `webbrowser.open_new` asks for a window and every mainstream browser answers
# with a tab in the window the user already has open, so the browser has to be
# started directly with its own new-window flag. Chrome first: it is what the
# flag was asked for.
_NEW_WINDOW_BROWSERS = (
    ("chrome.exe", "chrome", "google-chrome", "chromium", "chromium-browser"),
    ("msedge.exe", "msedge", "microsoft-edge"),
    ("brave.exe", "brave", "brave-browser"),
)
_FIREFOX = ("firefox.exe", "firefox")


def _browser_executable(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    if not sys.platform.startswith("win") or not name.endswith(".exe"):
        return None
    # Windows browsers are not on PATH; App Paths is where installers record
    # them, and it covers per-user installs as well as Program Files.
    import winreg

    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(
                root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}"
            ) as key:
                path = str(winreg.QueryValue(key, None)).strip('"')
        except OSError:
            continue
        if path and Path(path).is_file():
            return path
    return None


def _new_window_command(url: str) -> list[str] | None:
    """The command that opens `url` in a new window, or None if no browser fits."""
    for names in _NEW_WINDOW_BROWSERS:
        for name in names:
            executable = _browser_executable(name)
            if executable:
                return [executable, "--new-window", url]
    for name in _FIREFOX:
        executable = _browser_executable(name)
        if executable:
            # Firefox spells the same flag with one dash.
            return [executable, "-new-window", url]
    return None


def open_dashboard_window(url: str) -> bool:
    """Open the dashboard in its own browser window.

    Returns False when no browser could be started, so the caller can leave the
    printed link as the way in rather than pretending a window appeared.
    """
    command = _new_window_command(url)
    if command is not None:
        try:
            subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except OSError:
            pass
    try:
        # Nothing recognised on this machine; a tab in the default browser still
        # beats making the user copy the link by hand.
        return webbrowser.open_new(url)
    except webbrowser.Error:
        return False


def _seed_risk_policy(path: Path) -> None:
    """Give the user their own policy file, copied from the shipped defaults.

    The dashboard writes every settings change straight to this path. Pointing
    it at the tracked example made the user's own limits a repository change,
    which any checkout would quietly overwrite.
    """
    if path.exists():
        return
    example = path.with_name(f"{path.stem}.example{path.suffix}")
    if not example.exists():
        raise RiskPolicyError(f"리스크 정책 기본값 파일이 없습니다: {example}")
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(example, path)
    print(f"리스크 정책 파일을 만들었습니다: {path}")


def _run_application(args: argparse.Namespace) -> None:
    if args.monitor_interval_seconds < 30:
        raise KisApiError("모니터 간격은 30초 이상이어야 합니다.")
    _seed_risk_policy(args.risk_policy)
    startup_settings = KisSettings.from_env(args.env_file)
    cleanup = reconcile_and_clear_in_flight_orders(
        SnapshotStore(args.db),
        KisClient(startup_settings),
        startup_settings.environment,
    )
    if cleanup["discarded_order_count"] or cleanup["cancel_requested_order_count"]:
        print(
            "이전 실행 주문 정리: "
            f"미제출 취소 {cleanup['discarded_order_count']}건 · "
            f"KIS 취소 요청 {cleanup['cancel_requested_order_count']}건"
        )
    if cleanup["skipped_live_order_count"]:
        print(
            "실계좌 읽기 전용 모드: 활성 주문 "
            f"{cleanup['skipped_live_order_count']}건의 취소 요청을 건너뜁니다."
        )
    server = create_dashboard_server(
        args.db,
        args.host,
        args.port,
        args.risk_policy,
        args.env_file,
        shadow_runner=lambda user_request, cancel_event: _run_shadow(
            args, user_request, cancel_event
        ),
    )
    Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://{args.host}:{args.port}"
    print(f"관리 페이지와 백엔드 시작: {url}")
    if not args.no_browser and not open_dashboard_window(url):
        print("브라우저를 열지 못했습니다. 위 주소를 직접 열어 주세요.")
    # Planning and approval are driven from the dashboard by the user. All this
    # loop still owns is reconciling fills and sending orders whose market has
    # opened since approval.
    next_monitor_at = datetime.now(timezone.utc)
    try:
        while True:
            now = datetime.now(timezone.utc)
            if now >= next_monitor_at and not server.is_shadow_active():
                try:
                    settings = KisSettings.from_env(args.env_file)
                    result = run_monitor_cycle(
                        server.store, KisClient(settings), settings.environment
                    )
                    if result["snapshot_id"] is not None:
                        print(f"주문 체결 반영 · 계좌 스냅샷 #{result['snapshot_id']}")
                except Exception as exc:
                    print(f"백엔드 동기화 오류: {exc}", file=sys.stderr)
                next_monitor_at = datetime.now(timezone.utc) + timedelta(
                    seconds=args.monitor_interval_seconds
                )
            time.sleep(1)
    except KeyboardInterrupt:
        print("통합 프로그램 종료")
    finally:
        server.shutdown()
        server.server_close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="KIS 읽기 전용 계좌 관리 도구")
    parser.add_argument(
        "--universe-config",
        type=Path,
        default=Path("config/universe.toml"),
        help="AI가 검토할 투자 후보군 TOML 파일",
    )
    parser.add_argument(
        # The dashboard drives every operation, so the CLI only has to start the
        # application and verify credentials before the first run.
        "command",
        choices=("run", "token"),
        nargs="?",
        default="run",
    )
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--db", type=Path, default=Path("data/make-me-rich.db"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--max-snapshot-age-minutes",
        type=int,
        default=PLANNING_SNAPSHOT_MAX_AGE_MINUTES,
        help="AI 분석에 허용할 계좌 스냅샷 최대 나이(분)",
    )
    parser.add_argument(
        "--max-context-age-minutes",
        type=int,
        default=120,
        help="AI 분석에 허용할 연구 컨텍스트 최대 나이(분)",
    )
    parser.add_argument("--force-refresh", action="store_true", help="캐시를 무시하고 토큰 재발급")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="시작할 때 관리 페이지를 브라우저 창으로 열지 않음",
    )
    parser.add_argument(
        "--monitor-interval-seconds",
        type=int,
        default=60,
        help="계좌·주문 모니터 반복 간격(최소 30초)",
    )
    parser.add_argument(
        "--official-research-config",
        type=Path,
        default=Path("config/official-research.toml"),
        help="ECOS 공식 데이터 수집 TOML 파일",
    )
    parser.add_argument(
        "--risk-policy",
        type=Path,
        default=Path("config/risk-policy.toml"),
        help="리스크 정책 TOML 파일",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "token":
            settings = KisSettings.from_env(args.env_file)
            KisClient(settings).get_access_token(force_refresh=args.force_refresh)
            print(f"KIS 토큰 확인 성공 ({settings.environment})")
            return 0

        _run_application(args)
        return 0
    except (
        ConfigError,
        KisApiError,
        OllamaApiError,
        OfficialDataError,
        RiskPolicyError,
        ResearchContextError,
        UniverseError,
    ) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1
