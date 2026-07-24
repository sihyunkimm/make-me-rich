from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from make_me_rich.execution import is_order_submission_expired
from make_me_rich.kis import KisClient
from make_me_rich.storage import SnapshotStore


def normalized_order_number(value: object) -> str:
    normalized = str(value or "").strip().lstrip("0")
    return normalized or "0"


def execution_state(execution: dict[str, Any], ordered_quantity: int) -> str:
    filled_quantity = int(execution.get("filled_quantity") or 0)
    if execution.get("rejected") and filled_quantity == 0:
        return "REJECTED"
    if execution.get("canceled") and filled_quantity < ordered_quantity:
        return "CANCELED"
    if filled_quantity >= ordered_quantity:
        return "FILLED"
    if filled_quantity > 0:
        return "PARTIALLY_FILLED"
    return "SUBMITTED"


def reconcile_paper_orders(
    store: SnapshotStore,
    client: KisClient,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    quarantined = store.quarantine_stale_submitting_orders(now=now)
    orders = store.orders_in_states(
        ("SUBMITTED", "PARTIALLY_FILLED", "CANCEL_REQUESTED")
    )
    if not orders:
        return {
            "quarantined_orders": quarantined,
            "active_order_count": 0,
            "matched_order_count": 0,
            "expired_order_count": 0,
            "updates": [],
        }

    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    submitted_times = [
        datetime.fromisoformat(order["submitted_at"]).astimezone(timezone.utc)
        for order in orders
        if order.get("submitted_at")
    ]
    earliest = min(submitted_times, default=current_time) - timedelta(days=1)
    earliest = max(earliest, current_time - timedelta(days=89))
    kst = timezone(timedelta(hours=9))
    start_date = earliest.astimezone(kst).date()
    end_date = current_time.astimezone(kst).date()

    executions: list[dict[str, Any]] = []
    if any(order["market"] == "KRX" for order in orders):
        executions.extend(client.get_order_history("KRX", start_date, end_date))
    if any(order["market"] != "KRX" for order in orders):
        executions.extend(
            client.get_order_history("OVERSEAS", start_date, end_date)
        )

    updates = []
    matched_order_count = 0
    expired_order_count = 0
    for order in orders:
        candidates = [
            execution
            for execution in executions
            if normalized_order_number(order.get("broker_order_number"))
            in {
                normalized_order_number(execution.get("broker_order_number")),
                normalized_order_number(execution.get("original_order_number")),
            }
            and str(execution.get("symbol") or "").upper() == order["symbol"].upper()
        ]
        expired = is_order_submission_expired(order, current_time)
        if candidates:
            matched_order_count += 1
            fill_execution = max(
                candidates, key=lambda item: int(item.get("filled_quantity") or 0)
            )
            execution = {
                **fill_execution,
                "canceled": any(item.get("canceled") for item in candidates),
                "rejected": any(item.get("rejected") for item in candidates),
            }
            filled_quantity = int(fill_execution.get("filled_quantity") or 0)
            average_fill_price = str(
                fill_execution.get("average_fill_price") or "0"
            )
            new_state = execution_state(execution, order["quantity"])
        elif expired:
            filled_quantity = int(order.get("filled_quantity") or 0)
            average_fill_price = str(order.get("average_fill_price") or "0")
            new_state = order["state"]
        else:
            continue

        if expired and new_state in {
            "SUBMITTED",
            "PARTIALLY_FILLED",
            "CANCEL_REQUESTED",
        }:
            new_state = "CANCELED"
            expired_order_count += 1
        if order["state"] == "CANCEL_REQUESTED" and new_state in {
            "SUBMITTED",
            "PARTIALLY_FILLED",
        }:
            new_state = "CANCEL_REQUESTED"
        updates.append(
            store.reconcile_order(
                order["id"],
                order["state"],
                new_state,
                filled_quantity=filled_quantity,
                average_fill_price=average_fill_price,
            )
        )
    return {
        "quarantined_orders": quarantined,
        "active_order_count": len(orders),
        "matched_order_count": matched_order_count,
        "expired_order_count": expired_order_count,
        "updates": updates,
    }
