from __future__ import annotations

import hashlib
from decimal import Decimal, InvalidOperation
from datetime import datetime, time, timedelta, timezone
from calendar import monthcalendar, SUNDAY
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class OrderPlanError(ValueError):
    pass


MARKET_SUBMISSION_SESSIONS = {
    "KRX": {
        "group": "domestic",
        "label": "국내 정규장",
        "timezone": "Asia/Seoul",
        "open": time(9, 0),
        "close": time(15, 30),
    },
    "NASD": {
        "group": "us",
        "label": "미국 정규장",
        "timezone": "America/New_York",
        "open": time(9, 30),
        "close": time(16, 0),
    },
    "NYSE": {
        "group": "us",
        "label": "미국 정규장",
        "timezone": "America/New_York",
        "open": time(9, 30),
        "close": time(16, 0),
    },
    "AMEX": {
        "group": "us",
        "label": "미국 정규장",
        "timezone": "America/New_York",
        "open": time(9, 30),
        "close": time(16, 0),
    },
    "SEHK": {
        "group": "hong_kong",
        "label": "홍콩 정규장",
        "timezone": "Asia/Hong_Kong",
        "open": time(9, 30),
        "close": time(16, 0),
    },
    "SHAA": {
        "group": "china",
        "label": "중국 정규장",
        "timezone": "Asia/Shanghai",
        "open": time(9, 30),
        "close": time(15, 0),
    },
    "SZAA": {
        "group": "china",
        "label": "중국 정규장",
        "timezone": "Asia/Shanghai",
        "open": time(9, 30),
        "close": time(15, 0),
    },
    "TKSE": {
        "group": "japan",
        "label": "일본 정규장",
        "timezone": "Asia/Tokyo",
        "open": time(9, 0),
        "close": time(15, 30),
    },
    "HASE": {
        "group": "vietnam",
        "label": "베트남 정규장",
        "timezone": "Asia/Ho_Chi_Minh",
        "open": time(9, 0),
        "close": time(14, 45),
    },
    "VNSE": {
        "group": "vietnam",
        "label": "베트남 정규장",
        "timezone": "Asia/Ho_Chi_Minh",
        "open": time(9, 0),
        "close": time(14, 45),
    },
}


def build_order_draft(
    snapshot: dict[str, Any],
    approval: dict[str, Any],
) -> dict[str, Any]:
    proposal = approval.get("proposal") or {}
    positions = {
        str(position.get("pdno") or ""): position
        for position in snapshot.get("positions") or []
        if str(position.get("pdno") or "")
    }
    targets = {
        str(allocation.get("symbol") or ""): allocation
        for allocation in proposal.get("allocations") or []
        if str(allocation.get("symbol") or "")
    }

    blockers: list[str] = []
    involved = {
        symbol
        for symbol in positions | targets
        if _quantity(positions.get(symbol, {}), "hldg_qty") > 0 or symbol in targets
    }
    unsupported_currencies = sorted(
        symbol
        for symbol in involved
        if str(positions.get(symbol, {}).get("currency") or "KRW") != "KRW"
        and not (positions.get(symbol, {}).get("market_data") or {}).get("base_price")
    )
    if unsupported_currencies:
        blockers.append(
            "해외 자산의 원화 환산 평가금액이 없어 주문 수량을 계산할 수 없습니다: "
            + ", ".join(unsupported_currencies)
        )

    total_value = _decimal(snapshot.get("total_evaluation_amount"), "총 평가금액")
    if total_value <= 0:
        blockers.append("총 평가금액이 0보다 커야 주문 수량을 계산할 수 있습니다.")
    blockers.extend(
        violation["message"]
        for violation in proposal_execution_violations(snapshot, proposal)
    )

    orders: list[dict[str, Any]] = []
    if not blockers:
        for symbol in sorted(involved):
            position = positions.get(symbol)
            if not position:
                raise OrderPlanError(f"계좌 스냅샷에서 제안 종목을 찾을 수 없습니다: {symbol}")
            price = _quote_price(position)
            base_price = _base_price(position, price)
            current_quantity = _quantity(position, "hldg_qty")
            target = targets.get(symbol)
            target_quantity = _target_quantity(target)
            delta = target_quantity - current_quantity
            if delta == 0:
                continue
            side = "BUY" if delta > 0 else "SELL"
            quantity = abs(delta)
            market_data = position.get("market_data") or {}
            price_deviation_rate = _price_deviation_rate(target)
            minimum_price = price * (Decimal("1") - price_deviation_rate)
            maximum_price = price * (Decimal("1") + price_deviation_rate)
            key_source = (
                f"{approval.get('analysis_id')}:{snapshot.get('id')}:{symbol}:"
                f"{side}:{quantity}:{price}:{minimum_price}:{maximum_price}"
            )
            orders.append(
                {
                    "idempotency_key": hashlib.sha256(
                        key_source.encode("utf-8")
                    ).hexdigest(),
                    "symbol": symbol,
                    "name": position.get("prdt_name") or symbol,
                    "market": position.get("market") or "KRX",
                    "currency": str(position.get("currency") or "KRW"),
                    "side": side,
                    "quantity": quantity,
                    "limit_price": str(price),
                    "reference_price": str(price),
                    "minimum_price": format(minimum_price, "f"),
                    "maximum_price": format(maximum_price, "f"),
                    "max_price_deviation_rate": float(price_deviation_rate),
                    "base_price": str(base_price),
                    "base_currency": "KRW",
                    "fx_rate": market_data.get("fx_rate"),
                    "fx_quote_unit": market_data.get("fx_quote_unit"),
                    "fx_captured_at": market_data.get("fx_captured_at"),
                    "current_quantity": current_quantity,
                    "target_quantity": target_quantity,
                    "order_type": "LIMIT",
                    "submission_session": order_submission_session(
                        position.get("market") or "KRX"
                    ),
                }
            )

    if not blockers and not orders:
        blockers.append("현재 수량이 목표 수량과 같아 실행할 주문이 없습니다.")

    return refresh_order_draft_funding({
        "status": "BLOCKED" if blockers else "DRAFT",
        "approval_id": approval.get("id"),
        "analysis_id": approval.get("analysis_id"),
        "snapshot_id": snapshot.get("id"),
        "base_currency": "KRW",
        "orders": orders,
        "blockers": blockers,
    }, snapshot)


def proposal_execution_violations(
    snapshot: dict[str, Any],
    proposal: dict[str, Any],
) -> list[dict[str, str]]:
    positions = {
        str(position.get("pdno") or ""): position
        for position in snapshot.get("positions") or []
        if str(position.get("pdno") or "")
    }
    violations: list[dict[str, str]] = []
    targets: set[str] = set()
    for allocation in proposal.get("allocations") or []:
        symbol = str(allocation.get("symbol") or "")
        position = positions.get(symbol)
        if not symbol:
            continue
        targets.add(symbol)
        if "target_quantity" not in allocation:
            violations.append(
                {
                    "code": "quantity_proposal_required",
                    "message": (
                        f"{symbol} 제안이 이전 비중 형식입니다. 목표 보유 수량과 "
                        "허용 가격 변동폭을 포함한 새 계획을 생성하세요."
                    ),
                }
            )
            continue
        try:
            _target_quantity(allocation)
            _price_deviation_rate(allocation)
        except OrderPlanError:
            violations.append(
                {
                    "code": "invalid_quantity_proposal",
                    "message": f"{symbol}의 목표 수량 또는 허용 가격 변동폭이 올바르지 않습니다.",
                }
            )
            continue
        if not position:
            violations.append(
                {
                    "code": "proposal_symbol_missing",
                    "message": f"계좌 스냅샷에서 제안 종목을 찾을 수 없습니다: {symbol}",
                }
            )

    missing_holdings = sorted(
        symbol
        for symbol, position in positions.items()
        if _quantity(position, "hldg_qty") > 0 and symbol not in targets
    )
    if missing_holdings:
        violations.append(
            {
                "code": "explicit_holding_target_required",
                "message": (
                    "보유 종목은 매도 여부와 관계없이 목표 수량을 명시해야 합니다: "
                    + ", ".join(missing_holdings)
                ),
            }
        )
    return violations


def refresh_order_draft_funding(
    draft: dict[str, Any],
    snapshot: dict[str, Any],
    broker_buying_power: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if broker_buying_power is not None:
        return apply_broker_buying_power(
            draft,
            snapshot,
            broker_buying_power,
        )

    refreshed = dict(draft)
    foreign_funding = _foreign_buy_funding(snapshot, list(draft.get("orders") or []))
    if str(snapshot.get("environment") or "").lower() == "paper":
        paper_funding = [
            {
                **funding,
                "available_amount": None,
                "shortfall_amount": "0",
                "funding_mode": "paper_broker_managed",
            }
            for funding in foreign_funding
        ]
        refreshed.update(
            {
                "status": "BLOCKED" if draft.get("blockers") else "DRAFT",
                "foreign_funding": paper_funding,
                "funding_mode": "paper_broker_managed",
                "requires_foreign_exchange": False,
                "foreign_exchange_actions": [],
            }
        )
        return refreshed

    actions = []
    for funding in foreign_funding:
        shortfall = _decimal(funding["shortfall_amount"], "환전 필요 금액")
        if shortfall <= 0:
            continue
        actions.append(
            {
                "from_currency": "KRW",
                "to_currency": funding["currency"],
                "amount": format(shortfall, "f"),
                "reason": "foreign_buy_shortfall",
            }
        )
    blockers = list(draft.get("blockers") or [])
    refreshed.update(
        {
            "status": (
                "BLOCKED"
                if blockers
                else "AWAITING_FX"
                if actions
                else "DRAFT"
            ),
            "foreign_funding": foreign_funding,
            "requires_foreign_exchange": bool(actions),
            "foreign_exchange_actions": actions,
        }
    )
    return refreshed


def apply_broker_buying_power(
    draft: dict[str, Any],
    snapshot: dict[str, Any],
    buying_power: list[dict[str, Any]],
) -> dict[str, Any]:
    environment = str(snapshot.get("environment") or "").lower()
    required_by_currency: dict[str, Decimal] = {}
    for order in draft.get("orders") or []:
        currency = str(order.get("currency") or "KRW").upper()
        if order.get("side") != "BUY" or currency == "KRW":
            continue
        required_by_currency[currency] = required_by_currency.get(
            currency, Decimal("0")
        ) + _decimal(order.get("limit_price"), "해외 주문 가격") * _decimal(
            order.get("quantity"), "해외 주문 수량"
        )

    checks_by_currency: dict[str, list[dict[str, Any]]] = {}
    for check in buying_power:
        currency = str(check.get("tr_crcy_cd") or check.get("currency") or "").upper()
        if currency:
            checks_by_currency.setdefault(currency, []).append(check)

    funding: list[dict[str, Any]] = []
    blockers = list(draft.get("blockers") or [])
    exchange_actions: list[dict[str, str]] = []
    for currency, required in sorted(required_by_currency.items()):
        checks = checks_by_currency.get(currency) or []
        if not checks:
            blockers.append(
                f"{currency} 해외주식 주문가능금액을 KIS에서 확인하지 못했습니다."
            )
            continue
        cash_available = min(
            _decimal(check.get("ovrs_ord_psbl_amt") or 0, f"{currency} 외화 주문가능금액")
            for check in checks
        )
        integrated_available = min(
            _decimal(
                check.get("frcr_ord_psbl_amt1")
                or check.get("ovrs_ord_psbl_amt")
                or 0,
                f"{currency} 통합 주문가능금액",
            )
            for check in checks
        )
        after_exchange_available = min(
            _decimal(
                check.get("echm_af_ord_psbl_amt")
                or check.get("ovrs_ord_psbl_amt")
                or 0,
                f"{currency} 환전 후 주문가능금액",
            )
            for check in checks
        )
        effective_available = max(cash_available, integrated_available)
        shortfall = max(Decimal("0"), required - effective_available)
        mode = (
            "paper_virtual_cash"
            if environment == "paper" and required <= cash_available
            else "paper_virtual_integrated"
            if environment == "paper" and required <= integrated_available
            else "foreign_cash"
            if required <= cash_available
            else "integrated_margin"
            if required <= integrated_available
            else "paper_insufficient"
            if environment == "paper"
            else "manual_exchange_required"
        )
        funding.append(
            {
                "currency": currency,
                "required_amount": format(required, "f"),
                "available_amount": format(effective_available, "f"),
                "cash_available_amount": format(cash_available, "f"),
                "integrated_available_amount": format(integrated_available, "f"),
                "after_exchange_available_amount": format(
                    after_exchange_available, "f"
                ),
                "shortfall_amount": format(shortfall, "f"),
                "funding_mode": mode,
                "exchange_rate": str(checks[0].get("exrt") or ""),
            }
        )
        if required <= effective_available:
            continue
        if environment == "paper":
            blockers.append(
                f"{currency} 모의 통합 주문가능금액이 부족합니다. "
                f"필요 {format(required, 'f')}, 가능 {format(effective_available, 'f')}"
            )
            continue
        if required <= after_exchange_available:
            exchange_actions.append(
                {
                    "from_currency": "KRW",
                    "to_currency": currency,
                    "amount": format(shortfall, "f"),
                    "reason": "foreign_buy_shortfall",
                }
            )
            continue
        blockers.append(
            f"{currency} 주문가능금액이 환전 후에도 부족합니다. "
            f"필요 {format(required, 'f')}, 환전 후 가능 "
            f"{format(after_exchange_available, 'f')}"
        )

    refreshed = dict(draft)
    refreshed.update(
        {
            "status": (
                "BLOCKED"
                if blockers
                else "AWAITING_FX"
                if exchange_actions
                else "DRAFT"
            ),
            "blockers": blockers,
            "foreign_funding": funding,
            "funding_mode": (
                "paper_broker_managed"
                if environment == "paper"
                else "live_broker_buying_power"
            ),
            "requires_foreign_exchange": bool(exchange_actions),
            "foreign_exchange_actions": exchange_actions,
        }
    )
    return refreshed


def order_submission_session(market: str) -> dict[str, str]:
    session = MARKET_SUBMISSION_SESSIONS.get(str(market or "").upper())
    if not session:
        return {
            "group": "unknown",
            "label": "지원 시장 확인 필요",
            "timezone": "UTC",
            "regular_hours": "시간 확인 필요",
            "calendar_note": "거래소 정규장과 휴장일을 확인한 뒤 제출합니다.",
        }
    return {
        "group": str(session["group"]),
        "label": str(session["label"]),
        "timezone": str(session["timezone"]),
        "regular_hours": (
            f"{session['open'].strftime('%H:%M')}~"
            f"{session['close'].strftime('%H:%M')}"
        ),
        "calendar_note": "정규장 평일 기준이며 공휴일·조기폐장은 KIS 제출 응답으로 한 번 더 확인합니다.",
    }


def is_order_submission_open(
    order: dict[str, Any],
    now: datetime | None = None,
) -> bool:
    market = str(order.get("market") or "").upper()
    session = MARKET_SUBMISSION_SESSIONS.get(market)
    if not session:
        return False
    current_time = _market_local_time(str(session["timezone"]), now)
    if current_time.weekday() >= 5:
        return False
    return session["open"] <= current_time.time() < session["close"]


def is_order_submission_expired(
    order: dict[str, Any],
    now: datetime | None = None,
) -> bool:
    session = MARKET_SUBMISSION_SESSIONS.get(
        str(order.get("market") or "").upper()
    )
    submitted_at = order.get("submitted_at")
    if not session or not submitted_at:
        return False

    try:
        submitted_time = datetime.fromisoformat(str(submitted_at))
    except ValueError:
        return False
    if submitted_time.tzinfo is None:
        submitted_time = submitted_time.replace(tzinfo=timezone.utc)

    timezone_name = str(session["timezone"])
    submitted_date = _market_local_time(timezone_name, submitted_time).date()
    current_time = _market_local_time(timezone_name, now)
    return submitted_date < current_time.date() or (
        submitted_date == current_time.date()
        and current_time.time() >= session["close"]
    )


def split_orders_by_submission_session(
    orders: list[dict[str, Any]],
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ready = []
    waiting = []
    for order in orders:
        if is_order_submission_open(order, now):
            ready.append(order)
        else:
            waiting.append(order)
    return ready, waiting


def _market_local_time(timezone_name: str, now: datetime | None = None) -> datetime:
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    try:
        return current_time.astimezone(ZoneInfo(timezone_name))
    except ZoneInfoNotFoundError:
        utc_time = current_time.astimezone(timezone.utc)
        return utc_time.astimezone(_fallback_timezone(timezone_name, utc_time))


def _fallback_timezone(timezone_name: str, utc_time: datetime) -> timezone:
    offsets = {
        "Asia/Seoul": 9,
        "Asia/Hong_Kong": 8,
        "Asia/Shanghai": 8,
        "Asia/Tokyo": 9,
        "Asia/Ho_Chi_Minh": 7,
        "UTC": 0,
    }
    if timezone_name == "America/New_York":
        return timezone(timedelta(hours=-4 if _is_us_dst(utc_time) else -5))
    return timezone(timedelta(hours=offsets.get(timezone_name, 0)))


def _is_us_dst(utc_time: datetime) -> bool:
    year = utc_time.year
    march = monthcalendar(year, 3)
    november = monthcalendar(year, 11)
    second_sunday_march = [week[SUNDAY] for week in march if week[SUNDAY]][1]
    first_sunday_november = [week[SUNDAY] for week in november if week[SUNDAY]][0]
    dst_start = datetime(year, 3, second_sunday_march, 7, tzinfo=timezone.utc)
    dst_end = datetime(year, 11, first_sunday_november, 6, tzinfo=timezone.utc)
    return dst_start <= utc_time < dst_end


def build_order_risk_plan(
    proposal_plan: dict[str, Any],
    order_plan: dict[str, Any],
    total_value: Any,
    metrics: dict[str, float],
) -> dict[str, Any]:
    total = _decimal(total_value, "총 평가금액")
    if total <= 0:
        raise OrderPlanError("총 평가금액이 0보다 커야 회전율을 계산할 수 있습니다.")
    orders = order_plan.get("plan", {}).get("orders") or []
    notional = sum(
        _decimal(order.get("base_price"), "원화 환산 주문가격")
        * _decimal(order.get("quantity"), "주문수량")
        for order in orders
    )
    return {
        **proposal_plan,
        "evaluation_scope": "order_plan",
        "order_plan_id": order_plan.get("id"),
        "approval_id": order_plan.get("approval_id"),
        "order_count": len(orders) + int(metrics.get("submitted_order_count", 0)),
        "turnover": float(
            (notional + _decimal(metrics.get("submitted_turnover_notional", 0), "기제출 주문금액"))
            / total
        ),
        "contains_market_order": any(
            order.get("order_type") == "MARKET" for order in orders
        ),
        "ai_policy_changed": False,
    }


def _quote_price(position: dict[str, Any]) -> Decimal:
    market_data = position.get("market_data") or {}
    price = _decimal(market_data.get("price"), "현재가")
    if price <= 0:
        raise OrderPlanError(
            f"현재가가 0보다 커야 합니다: {position.get('pdno') or '-'}"
        )
    return price


def _base_price(position: dict[str, Any], local_price: Decimal) -> Decimal:
    if str(position.get("currency") or "KRW") == "KRW":
        return local_price
    market_data = position.get("market_data") or {}
    price = _decimal(market_data.get("base_price"), "원화 환산 현재가")
    if price <= 0:
        raise OrderPlanError(
            f"원화 환산 현재가가 0보다 커야 합니다: {position.get('pdno') or '-'}"
        )
    return price


def _foreign_buy_funding(
    snapshot: dict[str, Any],
    orders: list[dict[str, Any]],
) -> list[dict[str, str]]:
    available_by_currency: dict[str, Decimal] = {}
    for item in snapshot.get("overseas_currencies") or []:
        currency = str(item.get("currency") or "").upper()
        if not currency:
            continue
        amount = _decimal(item.get("amount") or 0, f"{currency} 외화 예수금")
        available_by_currency[currency] = available_by_currency.get(
            currency, Decimal("0")
        ) + amount

    required_by_currency: dict[str, Decimal] = {}
    for order in orders:
        currency = str(order.get("currency") or "KRW").upper()
        if order.get("side") != "BUY" or currency == "KRW":
            continue
        required_by_currency[currency] = required_by_currency.get(
            currency, Decimal("0")
        ) + _decimal(order.get("limit_price"), "해외 주문 가격") * _decimal(
            order.get("quantity"), "해외 주문 수량"
        )

    return [
        {
            "currency": currency,
            "required_amount": format(required, "f"),
            "available_amount": format(
                available_by_currency.get(currency, Decimal("0")), "f"
            ),
            "shortfall_amount": format(
                max(
                    Decimal("0"),
                    required - available_by_currency.get(currency, Decimal("0")),
                ),
                "f",
            ),
        }
        for currency, required in sorted(required_by_currency.items())
    ]


def _target_quantity(allocation: dict[str, Any] | None) -> int:
    if not allocation:
        return 0
    return _quantity(allocation, "target_quantity")


def _price_deviation_rate(allocation: dict[str, Any] | None) -> Decimal:
    if not allocation:
        raise OrderPlanError("허용 가격 변동폭이 없습니다.")
    rate = _decimal(
        allocation.get("max_price_deviation_rate"),
        "허용 가격 변동률",
    )
    if not Decimal("0") <= rate <= Decimal("1"):
        raise OrderPlanError("허용 가격 변동률은 0과 1 사이여야 합니다.")
    return rate


def _quantity(values: dict[str, Any], key: str) -> int:
    value = _decimal(values.get(key) or 0, key)
    if value < 0 or value != value.to_integral_value():
        raise OrderPlanError(f"{key}는 0 이상의 정수여야 합니다.")
    return int(value)


def _decimal(value: Any, label: str) -> Decimal:
    if isinstance(value, bool):
        raise OrderPlanError(f"{label} 값이 숫자가 아닙니다.")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise OrderPlanError(f"{label} 값이 숫자가 아닙니다.") from exc
    if not number.is_finite():
        raise OrderPlanError(f"{label} 값이 유한한 숫자가 아닙니다.")
    return number
