from __future__ import annotations

from typing import Any

from make_me_rich.kis import KisApiError, KisClient
from make_me_rich.reconciliation import reconcile_paper_orders
from make_me_rich.storage import SnapshotStore


#: Orders in these states are still live and can be acted on by the user.
CANCELLABLE_STATES = ("RISK_APPROVED", "SUBMITTED", "PARTIALLY_FILLED")


def cancel_active_orders(
    store: SnapshotStore,
    client: KisClient,
    environment: str,
    order_ids: list[int] | None = None,
    states: tuple[str, ...] = CANCELLABLE_STATES,
) -> dict[str, Any]:
    """Cancel orders that are still in flight, on user request.

    `RISK_APPROVED` orders have not reached the broker yet, so they are simply
    discarded. `SUBMITTED`/`PARTIALLY_FILLED` orders are cancelled at KIS and
    parked in `CANCEL_REQUESTED` until reconciliation confirms the outcome.
    Live orders are never cancelled here because this build does not submit
    them in the first place.

    Pass `order_ids` to cancel a specific subset; omit it to cancel everything
    still in flight. Pass `states` to restrict which stages are touched — start-up
    recovery uses it to clear broker-side orders while leaving orders that are
    still waiting for their market to open.
    """
    wanted = set(order_ids) if order_ids is not None else None

    def selected(orders: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if wanted is None:
            return orders
        return [order for order in orders if int(order["id"]) in wanted]

    discarded = (
        [
            store.transition_order(order["id"], "RISK_APPROVED", "CANCELED")
            for order in selected(store.orders_in_state("RISK_APPROVED"))
        ]
        if "RISK_APPROVED" in states
        else []
    )

    broker_states = tuple(
        state for state in ("SUBMITTED", "PARTIALLY_FILLED") if state in states
    )
    active_orders = (
        selected(store.orders_in_states(broker_states)) if broker_states else []
    )
    skipped_live_orders = active_orders if environment != "paper" else []
    cancel_requested = []
    failures: list[dict[str, Any]] = []
    for order in [] if skipped_live_orders else active_orders:
        try:
            client.cancel_order(order)
        except KisApiError as exc:
            # One rejected cancel must not strand the rest of the batch.
            failures.append({"order_id": order["id"], "reason": str(exc)})
            continue
        cancel_requested.append(
            store.transition_order(order["id"], order["state"], "CANCEL_REQUESTED")
        )

    requested_ids = sorted(wanted) if wanted is not None else None
    missing = (
        [
            order_id
            for order_id in requested_ids
            if order_id
            not in {int(o["id"]) for o in (*discarded, *cancel_requested)}
            and order_id not in {int(f["order_id"]) for f in failures}
            and order_id not in {int(o["id"]) for o in skipped_live_orders}
        ]
        if requested_ids is not None
        else []
    )
    return {
        "discarded_order_count": len(discarded),
        "cancel_requested_order_count": len(cancel_requested),
        "skipped_live_order_count": len(skipped_live_orders),
        "discarded_orders": discarded,
        "cancel_requested_orders": cancel_requested,
        "skipped_live_orders": skipped_live_orders,
        "failed_orders": failures,
        "not_cancellable_order_ids": missing,
    }


def reconcile_and_clear_in_flight_orders(
    store: SnapshotStore,
    client: KisClient,
    environment: str,
) -> dict[str, Any]:
    """Startup recovery: match fills, then clear orders left at the broker.

    Orders still waiting to be sent (`RISK_APPROVED`) are deliberately kept.
    They are waiting for their market to open, and with the app started once a
    day that wait normally spans a restart — discarding them here silently threw
    away every order whose exchange was closed at approval time. Nothing is left
    unguarded by keeping them: approving a new plan cancels the previous plan's
    pending orders, and each order is re-checked against the AI's price band
    immediately before it is submitted.
    """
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

    cancellation = cancel_active_orders(
        store, client, environment, states=("SUBMITTED", "PARTIALLY_FILLED")
    )
    return {"reconciliation": reconciliation, **cancellation}
