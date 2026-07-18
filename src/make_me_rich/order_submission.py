from __future__ import annotations

from typing import Any

from make_me_rich.execution import split_orders_by_submission_session
from make_me_rich.kis import KisApiError, KisClient
from make_me_rich.storage import SnapshotStore


def submit_ready_paper_orders(
    store: SnapshotStore,
    client: KisClient,
    environment: str,
    *,
    strict: bool = False,
) -> dict[str, Any]:
    if environment != "paper":
        if strict:
            raise KisApiError("paper 환경에서만 paper-submit을 실행할 수 있습니다.")
        return _skipped("paper 환경이 아니어서 모의주문 제출을 건너뜁니다.")

    return submit_ready_orders(store, client, environment, strict=strict)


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
    submitted_orders = []
    for order in ready_orders:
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
        "skipped_reason": None,
    }


def _skipped(reason: str) -> dict[str, Any]:
    return {
        "submitted_orders": [],
        "waiting_orders": [],
        "skipped_reason": reason,
    }
