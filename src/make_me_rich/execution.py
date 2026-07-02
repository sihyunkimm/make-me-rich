from __future__ import annotations

import hashlib
import math
from decimal import Decimal, InvalidOperation
from typing import Any


class OrderPlanError(ValueError):
    pass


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

    orders: list[dict[str, Any]] = []
    if not blockers:
        for symbol in sorted(involved):
            position = positions.get(symbol)
            if not position:
                raise OrderPlanError(f"계좌 스냅샷에서 제안 종목을 찾을 수 없습니다: {symbol}")
            price = _quote_price(position)
            base_price = _base_price(position, price)
            current_quantity = _quantity(position, "hldg_qty")
            target_weight = _target_weight(targets.get(symbol))
            target_quantity = math.floor(total_value * target_weight / base_price)
            delta = target_quantity - current_quantity
            if delta == 0:
                continue
            side = "BUY" if delta > 0 else "SELL"
            quantity = abs(delta)
            market_data = position.get("market_data") or {}
            key_source = (
                f"{approval.get('analysis_id')}:{snapshot.get('id')}:{symbol}:"
                f"{side}:{quantity}:{price}"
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
                    "base_price": str(base_price),
                    "base_currency": "KRW",
                    "fx_rate": market_data.get("fx_rate"),
                    "fx_quote_unit": market_data.get("fx_quote_unit"),
                    "fx_captured_at": market_data.get("fx_captured_at"),
                    "current_quantity": current_quantity,
                    "target_quantity": target_quantity,
                    "target_weight": float(target_weight),
                    "order_type": "LIMIT",
                }
            )

    return {
        "status": "BLOCKED" if blockers else "DRAFT",
        "approval_id": approval.get("id"),
        "analysis_id": approval.get("analysis_id"),
        "snapshot_id": snapshot.get("id"),
        "base_currency": "KRW",
        "orders": orders,
        "blockers": blockers,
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


def _target_weight(allocation: dict[str, Any] | None) -> Decimal:
    if not allocation:
        return Decimal("0")
    weight = _decimal(allocation.get("target_weight"), "목표 비중")
    if not Decimal("0") <= weight <= Decimal("1"):
        raise OrderPlanError("목표 비중은 0과 1 사이여야 합니다.")
    return weight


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
