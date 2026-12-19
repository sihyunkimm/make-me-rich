from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from make_me_rich.execution import split_orders_by_submission_session
from make_me_rich.kis import KisApiError, KisClient
from make_me_rich.storage import SnapshotStore


def submit_ready_orders(
    store: SnapshotStore,
    client: KisClient,
    environment: str,
    *,
    strict: bool = False,
) -> dict[str, Any]:
    if environment != "paper":
        message = "실계좌 주문은 지원하지 않아 제출을 건너뜁니다."
        if strict:
            raise KisApiError(message)
        return _skipped(message)

    control = store.order_submission_control()
    if not control["orders_enabled"]:
        if strict:
            raise KisApiError("신규 주문이 중지되어 paper-submit을 실행할 수 없습니다.")
        return _skipped("신규 주문이 중지되어 승인 주문 제출을 건너뜁니다.")

    if store.unresolved_order_count() > 0:
        if strict:
            raise KisApiError("미확정 주문을 먼저 확인해야 paper-submit을 실행할 수 있습니다.")
        return _skipped("미확정 주문이 있어 승인 주문 제출을 건너뜁니다.")

    orders = store.orders_in_state("RISK_APPROVED")
    ready_orders, waiting_orders = split_orders_by_submission_session(orders)
    # A rebalance pays for its buys with its sells, and a draft is built one
    # symbol at a time in code order - so a buy whose code sorts early went out
    # while the deposit still held nothing and the broker refused it. Selling
    # first does not make the proceeds settle; it stops the order of submission
    # from being the reason the buy fails. Stable, so the rest keeps its order.
    ready_orders.sort(key=lambda order: str(order.get("side") or "") != "SELL")
    submitted_orders = []
    price_blocked_orders = []
    for order in ready_orders:
        price_check = _check_order_price_range(client, order)
        store.record_order_price_check(
            order["id"],
            allowed=bool(price_check["allowed"]),
            current_price=price_check.get("current_price"),
            reason=price_check.get("reason"),
        )
        if not price_check["allowed"]:
            price_blocked_orders.append({"order": order, **price_check})
            continue
        store.transition_order(order["id"], "RISK_APPROVED", "SUBMITTING")
        try:
            result = client.submit_order(order)
            submitted = store.transition_order(
                order["id"],
                "SUBMITTING",
                "SUBMITTED",
                broker_order_number=result["broker_order_number"],
                broker_order_org_number=result.get("branch_number") or None,
            )
        except Exception:
            store.transition_order(order["id"], "SUBMITTING", "UNKNOWN")
            raise
        submitted_orders.append(
            {
                "order": submitted,
                "broker_order_number": result["broker_order_number"],
            }
        )
    return {
        "submitted_orders": submitted_orders,
        "waiting_orders": waiting_orders,
        "price_blocked_orders": price_blocked_orders,
        "skipped_reason": None,
    }


def _check_order_price_range(
    client: KisClient,
    order: dict[str, Any],
) -> dict[str, Any]:
    try:
        minimum = _positive_decimal(order.get("minimum_price"), "최저 허용 가격")
        maximum = _positive_decimal(order.get("maximum_price"), "최고 허용 가격")
        if minimum > maximum:
            raise ValueError("최저 허용 가격이 최고 허용 가격보다 큽니다.")
        if str(order.get("market") or "").upper() == "KRX":
            quote = client.get_domestic_quote(str(order.get("symbol") or ""))
            current = _positive_decimal(quote.get("stck_prpr"), "현재가")
        else:
            quote = client.get_overseas_quote(
                str(order.get("market") or ""),
                str(order.get("symbol") or ""),
            )
            current = _positive_decimal(quote.get("last"), "현재가")
    except Exception as exc:
        return {
            "allowed": False,
            "current_price": None,
            "reason": f"최신 시세와 AI 허용 가격 범위를 확인할 수 없습니다: {exc}",
        }
    if not minimum <= current <= maximum:
        return {
            "allowed": False,
            "current_price": format(current, "f"),
            "minimum_price": format(minimum, "f"),
            "maximum_price": format(maximum, "f"),
            "reason": (
                f"현재가 {format(current, 'f')}가 AI 허용 범위 "
                f"{format(minimum, 'f')}~{format(maximum, 'f')} 밖입니다."
            ),
        }
    return {
        "allowed": True,
        "current_price": format(current, "f"),
        "minimum_price": format(minimum, "f"),
        "maximum_price": format(maximum, "f"),
        "reason": None,
    }


def _positive_decimal(value: Any, label: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{label}이 숫자가 아닙니다.")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{label}이 숫자가 아닙니다.") from exc
    if not number.is_finite() or number <= 0:
        raise ValueError(f"{label}은 0보다 커야 합니다.")
    return number


def _skipped(reason: str) -> dict[str, Any]:
    return {
        "submitted_orders": [],
        "waiting_orders": [],
        "price_blocked_orders": [],
        "skipped_reason": reason,
    }
