from __future__ import annotations

from typing import Any

from make_me_rich.kis import KisClient
from make_me_rich.reconciliation import reconcile_paper_orders
from make_me_rich.storage import SnapshotStore


def cancel_orders_from_previous_run(
    store: SnapshotStore,
    client: KisClient,
    environment: str,
) -> dict[str, Any]:
    reconciliation = (
        reconcile_paper_orders(store, client)
        if environment == "paper"
        else {
            "quarantined_orders": [],
            "active_order_count": 0,
            "matched_order_count": 0,
            "expired_order_count": 0,
            "updates": [],
            "skipped_reason": "실계좌에서는 모의주문 체결 대조를 실행하지 않습니다.",
        }
    )

    discarded = []
    for order in store.orders_in_state("RISK_APPROVED"):
        discarded.append(
            store.transition_order(order["id"], "RISK_APPROVED", "CANCELED")
        )

    cancel_requested = []
    active_orders = store.orders_in_states(("SUBMITTED", "PARTIALLY_FILLED"))
    skipped_live_orders = active_orders if environment != "paper" else []
    orders_to_cancel = [] if skipped_live_orders else active_orders
    for order in orders_to_cancel:
        client.cancel_order(order)
        cancel_requested.append(
            store.transition_order(
                order["id"], order["state"], "CANCEL_REQUESTED"
            )
        )

    return {
        "reconciliation": reconciliation,
        "discarded_order_count": len(discarded),
        "cancel_requested_order_count": len(cancel_requested),
        "skipped_live_order_count": len(skipped_live_orders),
        "discarded_orders": discarded,
        "cancel_requested_orders": cancel_requested,
        "skipped_live_orders": skipped_live_orders,
    }
