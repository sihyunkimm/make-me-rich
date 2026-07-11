from __future__ import annotations

from typing import Any

from make_me_rich.account_sync import collect_account_snapshot
from make_me_rich.kis import KisClient
from make_me_rich.order_submission import submit_ready_orders
from make_me_rich.reconciliation import reconcile_paper_orders
from make_me_rich.storage import SnapshotStore


MONITORED_ORDER_STATES = (
    "RISK_APPROVED",
    "SUBMITTING",
    "SUBMITTED",
    "PARTIALLY_FILLED",
)


def run_monitor_cycle(
    store: SnapshotStore,
    client: KisClient,
    environment: str,
) -> dict[str, Any]:
    if not store.orders_in_states(MONITORED_ORDER_STATES):
        return {
            "operation_id": None,
            "snapshot_id": None,
            "reconciliation": None,
            "submission": None,
            "skipped_reason": "감시할 승인·제출 주문이 없습니다.",
        }
    operation_id = store.start_operation("monitor")
    try:
        snapshot_id = None
        reconciliation = None
        if environment == "paper":
            store.update_operation(
                operation_id, "reconciling_orders"
            )
            reconciliation = reconcile_paper_orders(store, client)
        store.update_operation(
            operation_id, "submitting_orders"
        )
        submission = submit_ready_orders(store, client, environment)
        terminal_updates = (reconciliation or {}).get("updates") or []
        if any(
            order.get("state") in {"FILLED", "CANCELED", "REJECTED"}
            for order in terminal_updates
        ):
            store.update_operation(operation_id, "collecting_snapshot")
            balance = collect_account_snapshot(client, environment)
            snapshot_id = store.save_balance(balance, environment)
        if snapshot_id is None:
            store.complete_operation(operation_id)
        else:
            store.complete_operation(operation_id, snapshot_id=snapshot_id)
    except Exception as exc:
        store.fail_operation(operation_id, str(exc))
        raise
    return {
        "operation_id": operation_id,
        "snapshot_id": snapshot_id,
        "reconciliation": reconciliation,
        "submission": submission,
    }
