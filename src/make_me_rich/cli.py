from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Event, Thread
from typing import Any, Callable

from make_me_rich.account_sync import (
    collect_account_snapshot as _collect_snapshot,
    normalize_overseas_positions as _normalize_overseas_positions,
)
from make_me_rich.config import ConfigError, KisSettings, OllamaSettings
from make_me_rich.automation import AutomationSettings
from make_me_rich.dashboard import create_dashboard_server, serve_dashboard
from make_me_rich.execution import proposal_execution_violations
from make_me_rich.kis import KisApiError, KisClient
from make_me_rich.market_data import (
    add_fx_valuation as _add_fx_valuation,
    add_market_context as _add_market_context,
)
from make_me_rich.monitor import run_monitor_cycle
from make_me_rich.order_cleanup import cancel_orders_from_previous_run
from make_me_rich.order_submission import submit_ready_orders, submit_ready_paper_orders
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
    validate_research_context,
)
from make_me_rich.reconciliation import (
    execution_state as _execution_state,
    reconcile_paper_orders,
)
from make_me_rich.scheduler import ScheduleError, ScheduleSettings, ShadowScheduler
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


def _print_balance(result: dict[str, Any]) -> None:
    positions = [item for item in result["positions"] if float(item.get("hldg_qty") or 0) != 0]
    print(f"KIS 연결 성공: 국내 보유 종목 {len(positions)}개")
    for item in positions:
        print(
            f"- {item.get('prdt_name') or item.get('pdno')} "
            f"({_number(item.get('hldg_qty'))}주, 평가금액 {_number(item.get('evlu_amt'))}원)"
        )

    if result["summary"]:
        summary = result["summary"][0]
        print(f"총 평가금액: {_number(summary.get('tot_evlu_amt'))}원")
        print(f"평가손익 합계: {_number(summary.get('evlu_pfls_smtl_amt'))}원")


def _print_overseas_balance(result: dict[str, Any]) -> None:
    positions = [
        item for item in result["positions"] if float(item.get("ovrs_cblc_qty") or 0) != 0
    ]
    currency = result["currency"]
    print(f"KIS 해외 잔고 조회 성공: {result['exchange']} 보유 종목 {len(positions)}개")
    for item in positions:
        symbol = item.get("ovrs_item_name") or item.get("ovrs_pdno") or "-"
        print(
            f"- {symbol} ({_number(item.get('ovrs_cblc_qty'))}주, "
            f"평가금액 {_number(item.get('ovrs_stck_evlu_amt'))} {currency})"
        )


ANALYSIS_FORMAT_ATTEMPTS = 8
ANALYSIS_TRANSPORT_ATTEMPTS = 2
ANALYSIS_RISK_ATTEMPTS = 8
ANALYSIS_STALLED_RISK_ATTEMPTS = 3
PLANNING_QUOTE_CANDIDATE_LIMIT = 20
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
    requested_countries = {
        str(item.get("country") or "")
        for item in constraints.get("target_groups") or []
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
    if "s_and_p_500" in requested_buckets:
        priority_symbols.append("SPY")
    if "short_term_bond_etf" in requested_buckets:
        priority_symbols.extend(("BIL", "SGOV"))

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

    domestic = [item for item in candidates if item.get("market") == "KRX"]
    overseas = [item for item in candidates if item.get("market") != "KRX"]
    if requested_countries == {"KR"}:
        pools = (domestic,)
    elif requested_countries == {"US"}:
        pools = (overseas,)
    else:
        pools = (domestic, overseas)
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
        policy = RiskPolicy.from_toml(risk_policy_path)
        risk_constraints = {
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
    client = OllamaClient(ollama_settings)
    format_feedback: list[dict[str, str]] | None = None
    format_attempt = 0
    transport_attempt = 0
    while True:
        _raise_if_plan_canceled(cancel_event)
        try:
            analysis_arguments = {
                "user_request": user_request,
                "format_feedback": format_feedback,
                "proposal_required": require_proposal,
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
            if format_attempt >= ANALYSIS_FORMAT_ATTEMPTS:
                raise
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


def _needs_initial_portfolio_run(snapshot: dict[str, Any]) -> bool:
    positions = snapshot.get("positions") or []
    has_holdings = any(float(item.get("hldg_qty") or 0) != 0 for item in positions)
    has_candidates = any(
        item.get("eligible_for_proposal") is True for item in positions
    )
    return not has_holdings and not has_candidates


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
            f"스냅샷이 {max_age_minutes}분보다 오래되었습니다. snapshot을 다시 실행하세요."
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
        try:
            _add_market_context(client, [position])
        except KisApiError:
            position["market_data"] = {
                "source": "KIS Open API candidate universe",
                "source_url": KIS_MARKET_DATA_SOURCE_URL,
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "quote_status": "unavailable",
            }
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
            planning_client = KisClient(KisSettings.from_env(args.env_file))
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

        def record_format_retry(_attempt: int, _error: OllamaApiError) -> None:
            store.update_operation(
                operation_id, "revising_analysis", snapshot_id=snapshot["id"]
            )

        def record_transport_retry(
            _attempt: int, _error: OllamaTransientError
        ) -> None:
            store.update_operation(
                operation_id, "waiting_ai_retry", snapshot_id=snapshot["id"]
            )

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
            if planning_client is None:
                planning_client = KisClient(KisSettings.from_env(args.env_file))
            snapshot = _run_cancellable(
                lambda: _refresh_proposal_market_context(
                    store,
                    planning_client,
                    snapshot,
                    proposal,
                ),
                cancel_event,
            )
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
        client = KisClient(settings)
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

        def record_format_retry(_attempt: int, _error: OllamaApiError) -> None:
            store.update_operation(
                operation_id, "revising_analysis", snapshot_id=snapshot_id
            )

        def record_transport_retry(
            _attempt: int, _error: OllamaTransientError
        ) -> None:
            store.update_operation(
                operation_id, "waiting_ai_retry", snapshot_id=snapshot_id
            )

        store.update_operation(
            operation_id, "analyzing", snapshot_id=snapshot_id
        )
        snapshot = store.latest()
        if not snapshot or snapshot["id"] != snapshot_id:
            raise OllamaApiError("방금 저장한 계좌 스냅샷을 읽을 수 없습니다.")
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
                operation_id, "enriching_market_data", snapshot_id=snapshot_id
            )
            snapshot = _run_cancellable(
                lambda: _refresh_proposal_market_context(
                    store,
                    client,
                    snapshot,
                    proposal,
                ),
                cancel_event,
            )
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


def _run_scheduler(args: argparse.Namespace) -> None:
    settings = ScheduleSettings.from_toml(args.schedule_config)
    scheduler = ShadowScheduler(settings)
    store = SnapshotStore(args.db)
    next_run = settings.next_run()
    print(
        f"섀도 스케줄러 시작: {settings.timezone_name} "
        f"{', '.join(settings.times)} (다음 실행 {next_run.isoformat()})"
    )

    def run_shadow() -> None:
        try:
            _run_shadow(args)
        except (
            ConfigError,
            KisApiError,
            OllamaApiError,
            ResearchContextError,
        ) as exc:
            print(f"예약 실행 오류: {exc}", file=sys.stderr)

    try:
        while True:
            current_time = datetime.now(timezone.utc)
            store.save_scheduler_status(
                "running", settings.next_run(current_time).isoformat()
            )
            slot = settings.due_slot(current_time)
            if slot:
                callback = run_shadow if store.claim_schedule_slot(slot) else lambda: None
                scheduler.run_pending(current_time, callback)
            time.sleep(settings.poll_interval_seconds)
    except KeyboardInterrupt:
        print("섀도 스케줄러 종료")
    finally:
        store.save_scheduler_status("stopped", None)


def _run_universe_check(args: argparse.Namespace) -> None:
    settings = KisSettings.from_env(args.env_file)
    client = KisClient(settings)
    positions: list[dict[str, Any]] = []
    add_universe_candidates(positions, load_universe(args.universe_config))
    _add_market_context(client, positions)
    stored_context = SnapshotStore(args.db).latest_research_context()
    _add_fx_valuation(
        positions,
        stored_context["content"] if stored_context else None,
    )
    print(f"투자 후보군 확인 성공: {len(positions)}개")
    for position in positions:
        market_data = position["market_data"]
        local_price = market_data.get("price") or "-"
        base_price = market_data.get("base_price")
        converted = f", 원화 환산 {base_price}원" if base_price else ""
        print(
            f"- {position['pdno']} {position['market']} "
            f"{local_price} {position['currency']}{converted}"
        )


def _run_paper_submit(args: argparse.Namespace) -> None:
    settings = KisSettings.from_env(args.env_file)
    if settings.environment != "paper":
        raise KisApiError("paper 환경에서만 paper-submit을 실행할 수 있습니다.")
    store = SnapshotStore(args.db)
    if not store.order_submission_control()["orders_enabled"]:
        raise KisApiError("신규 주문이 중지되어 paper-submit을 실행할 수 없습니다.")
    if store.unresolved_order_count() > 0:
        raise KisApiError("미확정 주문을 먼저 확인해야 paper-submit을 실행할 수 있습니다.")
    client = KisClient(settings)
    result = submit_ready_paper_orders(
        store,
        client,
        settings.environment,
        strict=True,
    )
    if (
        not result["submitted_orders"]
        and not result["waiting_orders"]
        and not result["price_blocked_orders"]
        and not result["funding_blocked_orders"]
    ):
        print("제출할 승인 주문이 없습니다.")
        return
    for order in result["waiting_orders"]:
        print(
            "시장 시간이 아니어서 제출 대기: "
            f"내부 #{order['id']} / {order['market']} {order['symbol']}"
        )
    for blocked in result["price_blocked_orders"]:
        order = blocked["order"]
        print(
            "AI 허용 가격 범위를 벗어나 제출 대기: "
            f"내부 #{order['id']} / {order['market']} {order['symbol']} · "
            f"{blocked['reason']}"
        )
    for blocked in result["funding_blocked_orders"]:
        order = blocked["order"]
        print(
            "KIS 주문가능금액 부족으로 제출 보류: "
            f"내부 #{order['id']} / {order['market']} {order['symbol']} · "
            f"{blocked['reason']}"
        )
    if not result["submitted_orders"]:
        print("지금 제출 가능한 승인 주문이 없습니다.")
        return
    for submitted in result["submitted_orders"]:
        order = submitted["order"]
        print(f"모의주문 제출 완료: 내부 #{order['id']} / KIS #{submitted['broker_order_number']}")


def _run_paper_reconcile(args: argparse.Namespace) -> None:
    settings = KisSettings.from_env(args.env_file)
    if settings.environment != "paper":
        raise KisApiError("paper 환경에서만 paper-reconcile을 실행할 수 있습니다.")
    store = SnapshotStore(args.db)
    result = reconcile_paper_orders(store, KisClient(settings))
    for order in result["quarantined_orders"]:
        print(f"중단된 제출 주문 격리: 내부 #{order['id']} / UNKNOWN")
    if result["active_order_count"] == 0:
        print("대조할 제출 주문이 없습니다.")
        return
    for updated in result["updates"]:
        print(
            f"체결 대조 완료: 내부 #{updated['id']} / {updated['state']} / "
            f"{updated['filled_quantity']}/{updated['quantity']}주"
        )
    print(
        f"체결 대조 결과: {result['matched_order_count']}/"
        f"{result['active_order_count']}건 일치"
    )


def _run_monitor(args: argparse.Namespace) -> None:
    if args.monitor_interval_seconds < 30:
        raise KisApiError("모니터 간격은 30초 이상이어야 합니다.")
    settings = KisSettings.from_env(args.env_file)
    store = SnapshotStore(args.db)
    client = KisClient(settings)

    def run_once() -> None:
        result = run_monitor_cycle(store, client, settings.environment)
        reconciliation = result["reconciliation"]
        detail = ""
        if reconciliation is not None:
            detail = (
                f", 체결 {reconciliation['matched_order_count']}/"
                f"{reconciliation['active_order_count']}건 대조"
            )
        submission = result.get("submission")
        if submission is not None:
            detail += (
                f", 제출 {len(submission['submitted_orders'])}건"
                f", 대기 {len(submission['waiting_orders'])}건"
            )
            if submission.get("skipped_reason"):
                detail += f", 제출 건너뜀({submission['skipped_reason']})"
        snapshot_detail = (
            f" · 계좌 스냅샷 #{result['snapshot_id']}"
            if result["snapshot_id"] is not None
            else ""
        )
        print(f"주문 감시 완료{snapshot_detail}{detail}")

    if args.once:
        run_once()
        return
    print(f"계좌·주문 모니터 시작: {args.monitor_interval_seconds}초 간격")
    try:
        while True:
            try:
                run_once()
            except KisApiError as exc:
                print(f"모니터 오류: {exc}", file=sys.stderr)
            except Exception:
                print(
                    "\ubaa8\ub2c8\ud130 \uc791\uc5c5\uc774 \uc7a0\uc2dc \uc9c0\uc5f0\ub410\uc5b4\uc694. \ub2e4\uc74c \uc8fc\uae30\uc5d0 \uc790\ub3d9\uc73c\ub85c \ub2e4\uc2dc \uc2dc\ub3c4\ud569\ub2c8\ub2e4.",
                    file=sys.stderr,
                )
            time.sleep(args.monitor_interval_seconds)
    except KeyboardInterrupt:
        print("계좌·주문 모니터 종료")


def _run_automated_cycle(args: argparse.Namespace, server: Any) -> None:
    store = server.store
    operation_id = store.start_operation("automated-run")
    try:
        server.run_shadow_sync()
        analysis = store.latest_analysis()
        proposal = analysis.get("result", {}).get("proposal", {}) if analysis else {}
        if proposal.get("status") != "proposed":
            store.complete_operation(
                operation_id,
                analysis_id=analysis["id"] if analysis else None,
            )
            print("자동 운용 완료: 이번 주기에는 주문할 제안이 없습니다.")
            return
        store.update_operation(operation_id, "approving_orders")
        approval = server.approve_latest_analysis()
        store.update_operation(operation_id, "submitting_orders")
        settings = KisSettings.from_env(args.env_file)
        submission = submit_ready_orders(store, KisClient(settings), settings.environment)
        analysis = store.latest_analysis()
        store.complete_operation(
            operation_id,
            analysis_id=analysis["id"] if analysis else None,
        )
        print(
            f"자동 운용 완료: 승인 #{approval['proposal_approval']['id']} · "
            f"제출 {len(submission['submitted_orders'])}건"
        )
    except Exception as exc:
        store.fail_operation(operation_id, str(exc))
        raise


def _run_application(args: argparse.Namespace) -> None:
    if args.monitor_interval_seconds < 30:
        raise KisApiError("모니터 간격은 30초 이상이어야 합니다.")
    startup_settings = KisSettings.from_env(args.env_file)
    cleanup = cancel_orders_from_previous_run(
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
        args.schedule_config,
        args.risk_policy,
        args.env_file,
        shadow_runner=lambda user_request, cancel_event: _run_shadow(
            args, user_request, cancel_event
        ),
    )
    Thread(target=server.serve_forever, daemon=True).start()
    print(f"관리 페이지와 백엔드 시작: http://{args.host}:{args.port}")
    next_monitor_at = datetime.now(timezone.utc)
    schedule_error: str | None = None
    try:
        while True:
            now = datetime.now(timezone.utc)
            try:
                settings = AutomationSettings.from_toml(args.schedule_config)
            except Exception as exc:
                message = str(exc)
                if message != schedule_error:
                    print(f"Automatic scheduling is paused: {message}", file=sys.stderr)
                schedule_error = message
                settings = AutomationSettings()
            else:
                schedule_error = None
            last_auto = server.store.latest_operation_for_command("automated-run")
            last_auto_at = (
                datetime.fromisoformat(str(last_auto["started_at"])) if last_auto else None
            )
            next_auto = settings.next_run_at(last_auto_at, now)
            server.store.save_scheduler_status(
                "running", next_auto.isoformat() if next_auto else None
            )
            if settings.is_due(last_auto_at, now) and not server.is_shadow_active():
                try:
                    _run_automated_cycle(args, server)
                except Exception as exc:
                    print(f"자동 운용 오류: {exc}", file=sys.stderr)
                next_monitor_at = datetime.now(timezone.utc) + timedelta(
                    seconds=args.monitor_interval_seconds
                )
            if now >= next_monitor_at and not server.is_shadow_active():
                try:
                    result = run_monitor_cycle(
                        server.store,
                        KisClient(KisSettings.from_env(args.env_file)),
                        KisSettings.from_env(args.env_file).environment,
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
        server.store.save_scheduler_status("stopped", None)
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
        "command",
        choices=(
            "token",
            "balance",
            "overseas-balance",
            "snapshot",
            "analyze",
            "shadow-run",
            "schedule",
            "risk-check",
            "context-import",
            "official-collect",
            "universe-check",
            "paper-submit",
            "paper-reconcile",
            "monitor",
            "serve",
            "run",
        ),
        nargs="?",
        default="balance",
    )
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--db", type=Path, default=Path("data/make-me-rich.db"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--exchange", default="NASD", help="KIS 해외거래소 코드")
    parser.add_argument("--currency", default="USD", help="거래 통화 코드")
    parser.add_argument(
        "--max-snapshot-age-minutes",
        type=int,
        default=30,
        help="AI 분석에 허용할 계좌 스냅샷 최대 나이(분)",
    )
    parser.add_argument(
        "--max-context-age-minutes",
        type=int,
        default=120,
        help="AI 분석에 허용할 연구 컨텍스트 최대 나이(분)",
    )
    parser.add_argument("--force-refresh", action="store_true", help="캐시를 무시하고 토큰 재발급")
    parser.add_argument("--once", action="store_true", help="모니터를 한 번만 실행")
    parser.add_argument(
        "--monitor-interval-seconds",
        type=int,
        default=60,
        help="계좌·주문 모니터 반복 간격(최소 30초)",
    )
    parser.add_argument("--plan", type=Path, help="검사할 리스크 계획 JSON 파일")
    parser.add_argument("--context-file", type=Path, help="가져올 연구 컨텍스트 JSON 파일")
    parser.add_argument(
        "--schedule-config",
        type=Path,
        default=Path("config/schedule.toml"),
        help="섀도 실행 스케줄 TOML 파일",
    )
    parser.add_argument(
        "--official-research-config",
        type=Path,
        default=Path("config/official-research.toml"),
        help="ECOS·OpenDART·SEC 공식 데이터 수집 TOML 파일",
    )
    parser.add_argument(
        "--risk-policy",
        type=Path,
        default=Path("config/risk-policy.example.toml"),
        help="리스크 정책 TOML 파일",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "serve":
            serve_dashboard(
                args.db,
                args.host,
                args.port,
                args.schedule_config,
                args.risk_policy,
                args.env_file,
                shadow_runner=lambda user_request, cancel_event: _run_shadow(
                    args, user_request, cancel_event
                ),
            )
            return 0

        if args.command == "run":
            _run_application(args)
            return 0

        if args.command == "schedule":
            _run_scheduler(args)
            return 0

        if args.command == "risk-check":
            if not args.plan:
                raise RiskPolicyError("risk-check에는 --plan 파일이 필요합니다.")
            try:
                plan = json.loads(args.plan.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError) as exc:
                raise RiskPolicyError(f"리스크 계획 파일을 읽을 수 없습니다: {args.plan}") from exc
            policy = RiskPolicy.from_toml(args.risk_policy)
            violations = RiskEngine(policy).evaluate(plan)
            serialized_violations = [
                {"code": violation.code, "message": violation.message}
                for violation in violations
            ]
            policy_hash = hashlib.sha256(args.risk_policy.read_bytes()).hexdigest()
            evaluation_id = SnapshotStore(args.db).save_risk_evaluation(
                policy_hash, plan, serialized_violations
            )
            print(f"리스크 검사 저장 완료: #{evaluation_id}")
            if violations:
                for violation in violations:
                    print(f"[{violation.code}] {violation.message}", file=sys.stderr)
                return 2
            print("리스크 검사 통과")
            return 0

        if args.command == "context-import":
            if not args.context_file:
                raise ResearchContextError("context-import에는 --context-file이 필요합니다.")
            try:
                context = json.loads(args.context_file.read_text(encoding="utf-8"))
            except (FileNotFoundError, json.JSONDecodeError) as exc:
                raise ResearchContextError(
                    f"연구 컨텍스트 파일을 읽을 수 없습니다: {args.context_file}"
                ) from exc
            context_id = SnapshotStore(args.db).save_research_context(
                validate_research_context(context)
            )
            print(f"연구 컨텍스트 저장 완료: #{context_id}")
            return 0

        if args.command == "official-collect":
            context = collect_official_context(
                args.official_research_config, args.env_file
            )
            context_id = SnapshotStore(args.db).save_research_context(context)
            print(f"공식 연구 데이터 저장 완료: #{context_id} ({len(context['items'])}건)")
            return 0

        if args.command == "universe-check":
            _run_universe_check(args)
            return 0

        if args.command == "paper-submit":
            _run_paper_submit(args)
            return 0

        if args.command == "paper-reconcile":
            _run_paper_reconcile(args)
            return 0

        if args.command == "monitor":
            _run_monitor(args)
            return 0

        if args.command == "analyze":
            store = SnapshotStore(args.db)
            snapshot = store.latest()
            if not snapshot:
                raise OllamaApiError("분석할 계좌 스냅샷이 없습니다.")
            if (
                _needs_initial_portfolio_run(snapshot)
                and args.universe_config.exists()
            ):
                _run_shadow(args)
                return 0
            _ensure_snapshot_fresh(snapshot, args.max_snapshot_age_minutes)
            analysis_id, analysis = _save_analysis(
                store,
                snapshot,
                args.env_file,
                args.max_context_age_minutes,
                args.risk_policy,
            )
            print(f"섀도 분석 저장 완료: #{analysis_id}")
            print(analysis["result"]["summary"])
            return 0

        if args.command == "shadow-run":
            _run_shadow(args)
            return 0

        settings = KisSettings.from_env(args.env_file)
        client = KisClient(settings)
        if args.command == "token":
            client.get_access_token(force_refresh=args.force_refresh)
            print(f"KIS 토큰 확인 성공 ({settings.environment})")
            return 0

        if args.command == "overseas-balance":
            _print_overseas_balance(
                client.get_overseas_balance(args.exchange, args.currency)
            )
            return 0

        if args.command == "snapshot":
            balance = _collect_snapshot(client, settings.environment)
            store = SnapshotStore(args.db)
            snapshot_id = store.save_balance(balance, settings.environment)
            print(f"스냅샷 저장 완료: #{snapshot_id}")
            return 0

        balance = client.get_domestic_balance()
        _print_balance(balance)
        return 0
    except (
        ConfigError,
        KisApiError,
        OllamaApiError,
        OfficialDataError,
        RiskPolicyError,
        ResearchContextError,
        ScheduleError,
        UniverseError,
    ) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1
