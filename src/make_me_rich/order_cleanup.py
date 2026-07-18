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
    reconciliation = reconcile_paper_orders(store, client)

    discarded = []
    for order in store.orders_in_state("RISK_APPROVED"):
        discarded.append(
            store.transition_order(order["id"], "RISK_APPROVED", "CANCELED")
        )

    cancel_requested = []
    for order in store.orders_in_states(("SUBMITTED", "PARTIALLY_FILLED")):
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
        "discarded_orders": discarded,
        "cancel_requested_orders": cancel_requested,
    }
