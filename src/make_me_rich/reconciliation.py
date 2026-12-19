from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from make_me_rich.execution import is_order_submission_expired
from make_me_rich.kis import KisClient
from make_me_rich.storage import SnapshotStore


# A submission that raised before an order number came back may or may not have
# reached the broker. Its own history takes a moment to appear, so leave it alone
# until the broker has had time to record it rather than reading an empty result
# as proof it never landed.
UNKNOWN_SETTLE_AFTER = timedelta(minutes=5)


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
        ("SUBMITTED", "PARTIALLY_FILLED", "CANCEL_REQUESTED", "UNKNOWN")
    )
    if not orders:
        return {
            "quarantined_orders": quarantined,
            "active_order_count": 0,
            "matched_order_count": 0,
            "expired_order_count": 0,
            "settled_unknown_count": 0,
            "closed_unknown_count": 0,
            "adopted_unknown_count": 0,
            "updates": [],
        }

    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    submitted_times = [
        datetime.fromisoformat(timestamp).astimezone(timezone.utc)
        for order in orders
        # An UNKNOWN order has no submitted_at; when it started is the only time
        # it has, and the history window has to reach back that far.
        for timestamp in [order.get("submitted_at") or order.get("submission_started_at")]
        if timestamp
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

    # Order numbers this app already knows belong to one of its own orders; an
    # execution carrying one of them cannot be the missing submission. Only the
    # UNKNOWN path needs them, so the history is not read unless one turns up.
    claimed_order_numbers: set[str] | None = None

    updates = []
    matched_order_count = 0
    expired_order_count = 0
    closed_unknown_count = 0
    adopted_unknown_count = 0
    for order in orders:
        if order["state"] == "UNKNOWN":
            if claimed_order_numbers is None:
                claimed_order_numbers = {
                    normalized_order_number(known["broker_order_number"])
                    for known in store.order_history(500)
                    if known.get("broker_order_number")
                }
            settled = _settle_unknown_order(
                store, order, executions, claimed_order_numbers, current_time
            )
            if settled is not None:
                # Which way it went is the whole answer the user is waiting for:
                # closed means the broker never saw it and the plan is free to
                # move again; adopted means it was live all along.
                if settled["state"] == "CANCELED" and not settled["filled_quantity"]:
                    closed_unknown_count += 1
                else:
                    adopted_unknown_count += 1
                updates.append(settled)
            continue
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
        "settled_unknown_count": closed_unknown_count + adopted_unknown_count,
        "closed_unknown_count": closed_unknown_count,
        "adopted_unknown_count": adopted_unknown_count,
        "updates": updates,
    }


def _settle_unknown_order(
    store: SnapshotStore,
    order: dict[str, Any],
    executions: list[dict[str, Any]],
    claimed_order_numbers: set[str],
    current_time: datetime,
) -> dict[str, Any] | None:
    """Ask the broker whether an interrupted submission actually landed.

    Returns the updated order, or None to leave it alone for now.

    The unsafe answer here is a false "it never landed", because that frees the
    user to place the same order twice. So any execution this app cannot
    already account for counts as evidence that it did land; it settles as
    never sent only when no such execution exists at all - a history that came
    back empty, or one whose every matching row already belongs to a known
    order.
    """
    started_at = order.get("submission_started_at")
    if not started_at:
        return None
    if (
        current_time - datetime.fromisoformat(started_at).astimezone(timezone.utc)
        < UNKNOWN_SETTLE_AFTER
    ):
        return None

    unaccounted = [
        execution
        for execution in executions
        if str(execution.get("symbol") or "").upper() == order["symbol"].upper()
        and int(execution.get("ordered_quantity") or 0) == int(order["quantity"])
        and normalized_order_number(execution.get("broker_order_number"))
        not in claimed_order_numbers
    ]
    if unaccounted:
        # It reached the broker after all. Adopt the real state and the order
        # number, so from here it reconciles like any other submitted order.
        execution = max(
            unaccounted, key=lambda item: int(item.get("filled_quantity") or 0)
        )
        found_number = str(execution.get("broker_order_number") or "") or None
        if found_number:
            claimed_order_numbers.add(normalized_order_number(found_number))
        return store.reconcile_order(
            order["id"],
            "UNKNOWN",
            execution_state(execution, order["quantity"]),
            filled_quantity=int(execution.get("filled_quantity") or 0),
            average_fill_price=str(execution.get("average_fill_price") or "0"),
            broker_order_number=found_number,
        )

    return store.reconcile_order(
        order["id"],
        "UNKNOWN",
        "CANCELED",
        filled_quantity=0,
        average_fill_price=None,
    )
