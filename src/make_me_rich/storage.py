from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Lock
from typing import Any, Iterator


class SnapshotStore:
    def __init__(self, path: Path = Path("data/make-me-rich.db")) -> None:
        self.path = path
        self._initialize_lock = Lock()
        self._initialized = False

    def initialize(self) -> None:
        if self._initialized:
            return
        with self._initialize_lock:
            if self._initialized:
                return
            self._initialize_database()
            self._initialized = True

    def _initialize_database(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS account_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    captured_at TEXT NOT NULL,
                    environment TEXT NOT NULL,
                    total_evaluation_amount TEXT NOT NULL,
                    evaluation_profit_loss TEXT NOT NULL,
                    positions_json TEXT NOT NULL
                )
                """
            )
            added_snapshot_columns = self._add_missing_columns(
                connection,
                "account_snapshots",
                (
                    ("overseas_evaluation_amount", "TEXT NOT NULL DEFAULT '0'"),
                    ("overseas_profit_loss", "TEXT NOT NULL DEFAULT '0'"),
                    ("overseas_details_json", "TEXT"),
                    ("overseas_reported_total_amount", "TEXT NOT NULL DEFAULT '0'"),
                    ("cash_evaluation_amount", "TEXT"),
                ),
            )
            if "overseas_details_json" in added_snapshot_columns:
                connection.execute(
                    "UPDATE account_snapshots SET overseas_reported_total_amount = "
                    "overseas_evaluation_amount WHERE overseas_details_json IS NULL"
                )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS ai_analyses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    snapshot_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    model TEXT NOT NULL,
                    response_id TEXT,
                    result_json TEXT NOT NULL,
                    FOREIGN KEY (snapshot_id) REFERENCES account_snapshots(id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    entity_id INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS risk_evaluations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    policy_hash TEXT NOT NULL,
                    passed INTEGER NOT NULL,
                    plan_json TEXT NOT NULL,
                    violations_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS research_contexts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    captured_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    content_json TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS operation_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    command TEXT NOT NULL,
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    snapshot_id INTEGER,
                    analysis_id INTEGER,
                    error TEXT,
                    FOREIGN KEY (snapshot_id) REFERENCES account_snapshots(id),
                    FOREIGN KEY (analysis_id) REFERENCES ai_analyses(id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS order_submission_control (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    orders_enabled INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO order_submission_control (
                    id, orders_enabled, updated_at
                ) VALUES (1, 1, ?)
                """,
                (datetime.now(timezone.utc).isoformat(),),
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS proposal_approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    analysis_id INTEGER NOT NULL UNIQUE,
                    risk_evaluation_id INTEGER NOT NULL,
                    snapshot_id INTEGER NOT NULL,
                    approved_at TEXT NOT NULL,
                    proposal_json TEXT NOT NULL,
                    FOREIGN KEY (analysis_id) REFERENCES ai_analyses(id),
                    FOREIGN KEY (risk_evaluation_id) REFERENCES risk_evaluations(id),
                    FOREIGN KEY (snapshot_id) REFERENCES account_snapshots(id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS order_plans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    approval_id INTEGER NOT NULL UNIQUE,
                    snapshot_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    FOREIGN KEY (approval_id) REFERENCES proposal_approvals(id),
                    FOREIGN KEY (snapshot_id) REFERENCES account_snapshots(id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS execution_approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_plan_id INTEGER NOT NULL UNIQUE,
                    risk_evaluation_id INTEGER NOT NULL,
                    approved_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    FOREIGN KEY (order_plan_id) REFERENCES order_plans(id),
                    FOREIGN KEY (risk_evaluation_id) REFERENCES risk_evaluations(id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS broker_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_plan_id INTEGER NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    state TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    market TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    limit_price TEXT NOT NULL,
                    reference_price TEXT,
                    base_price TEXT,
                    minimum_price TEXT,
                    maximum_price TEXT,
                    max_price_deviation_rate REAL,
                    last_checked_price TEXT,
                    price_check_status TEXT,
                    price_checked_at TEXT,
                    price_check_reason TEXT,
                    broker_order_number TEXT,
                    submitted_at TEXT,
                    FOREIGN KEY (order_plan_id) REFERENCES order_plans(id)
                )
                """
            )
            self._add_missing_columns(
                connection,
                "broker_orders",
                (
                    ("filled_quantity", "INTEGER NOT NULL DEFAULT 0"),
                    ("average_fill_price", "TEXT"),
                    ("reconciled_at", "TEXT"),
                    ("submission_started_at", "TEXT"),
                    ("broker_order_org_number", "TEXT"),
                    ("cancellation_requested_at", "TEXT"),
                    ("reference_price", "TEXT"),
                    ("base_price", "TEXT"),
                    ("minimum_price", "TEXT"),
                    ("maximum_price", "TEXT"),
                    ("max_price_deviation_rate", "REAL"),
                    ("last_checked_price", "TEXT"),
                    ("price_check_status", "TEXT"),
                    ("price_checked_at", "TEXT"),
                    ("price_check_reason", "TEXT"),
                ),
            )

    @staticmethod
    def _add_missing_columns(
        connection: sqlite3.Connection,
        table: str,
        columns: tuple[tuple[str, str], ...],
    ) -> set[str]:
        """Add each column absent from `table`, returning the names added.

        Table and column names are literals defined in this module, never
        caller-supplied, so interpolating them into the DDL is safe.
        """
        existing = {
            row["name"]
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
        added: set[str] = set()
        for name, definition in columns:
            if name in existing:
                continue
            connection.execute(
                f"ALTER TABLE {table} ADD COLUMN {name} {definition}"
            )
            added.add(name)
        return added

    def save_balance(
        self,
        balance: dict[str, Any],
        environment: str,
        captured_at: datetime | None = None,
    ) -> int:
        self.initialize()
        summary = balance.get("summary") or [{}]
        totals = summary[0]
        overseas_summary = balance.get("overseas_summary") or [{}]
        overseas_totals = overseas_summary[0]
        overseas_cash = balance.get("overseas_cash") or []
        positions = balance.get("positions") or []
        overseas_evaluation = self._verified_overseas_amount(
            {"cash": overseas_cash}, positions
        )
        total_evaluation = self._add_amounts(
            str(totals.get("tot_evlu_amt") or "0"), overseas_evaluation
        )
        cash_evaluation = self._verified_cash_amount(
            totals, overseas_cash, positions, total_evaluation
        )
        timestamp = captured_at or datetime.now(timezone.utc)
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO account_snapshots (
                    captured_at,
                    environment,
                    total_evaluation_amount,
                    evaluation_profit_loss,
                    overseas_evaluation_amount,
                    overseas_profit_loss,
                    overseas_details_json,
                    overseas_reported_total_amount,
                    positions_json,
                    cash_evaluation_amount
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    timestamp.astimezone(timezone.utc).isoformat(),
                    environment,
                    str(totals.get("tot_evlu_amt") or "0"),
                    str(totals.get("evlu_pfls_smtl_amt") or "0"),
                    overseas_evaluation,
                    (
                        str(overseas_totals.get("tot_evlu_pfls_amt") or "0")
                        if Decimal(overseas_evaluation) != 0
                        else "0"
                    ),
                    json.dumps({"cash": overseas_cash}, ensure_ascii=False),
                    str(overseas_totals.get("tot_asst_amt") or "0"),
                    json.dumps(positions, ensure_ascii=False),
                    cash_evaluation,
                ),
            )
            snapshot_id = int(cursor.lastrowid)
            self._insert_audit_event(
                connection,
                "account_snapshot.saved",
                "account_snapshot",
                snapshot_id,
                {
                    "environment": environment,
                    "position_count": sum(
                        1
                        for item in balance.get("positions") or []
                        if float(item.get("hldg_qty") or 0) != 0
                    ),
                },
                timestamp,
            )
            return snapshot_id

    def latest(self) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM account_snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return self._row_to_snapshot(row) if row else None

    def get_snapshot(self, snapshot_id: int) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM account_snapshots WHERE id = ?", (snapshot_id,)
            ).fetchone()
        return self._row_to_snapshot(row) if row else None

    def update_snapshot_positions(
        self,
        snapshot_id: int,
        positions: list[dict[str, Any]],
        *,
        reason: str,
    ) -> None:
        self.initialize()
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE account_snapshots
                SET positions_json = ?
                WHERE id = ?
                """,
                (json.dumps(positions, ensure_ascii=False), snapshot_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(f"계좌 스냅샷을 찾을 수 없습니다: {snapshot_id}")
            self._insert_audit_event(
                connection,
                "account_snapshot.positions_updated",
                "account_snapshot",
                snapshot_id,
                {"reason": reason, "position_count": len(positions)},
                timestamp,
            )

    def history(self, limit: int = 20) -> list[dict[str, Any]]:
        self.initialize()
        safe_limit = max(1, min(limit, 100))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM account_snapshots ORDER BY id DESC LIMIT ?", (safe_limit,)
            ).fetchall()
        return [self._row_to_snapshot(row, include_positions=False) for row in rows]

    def save_analysis(
        self,
        snapshot_id: int,
        model: str,
        response_id: str | None,
        result: dict[str, Any],
    ) -> int:
        self.initialize()
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO ai_analyses (
                    snapshot_id, created_at, model, response_id, result_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    snapshot_id,
                    timestamp.isoformat(),
                    model,
                    response_id,
                    json.dumps(result, ensure_ascii=False),
                ),
            )
            analysis_id = int(cursor.lastrowid)
            self._insert_audit_event(
                connection,
                "ai_analysis.saved",
                "ai_analysis",
                analysis_id,
                {
                    "snapshot_id": snapshot_id,
                    "model": model,
                    "decision": result.get("decision"),
                    "confidence": result.get("confidence"),
                },
                timestamp,
            )
            return analysis_id

    def update_analysis_result(self, analysis_id: int, result: dict[str, Any]) -> None:
        """Replace a stored analysis after the application recalculated it.

        Target quantities are sized against the quotes available when the model
        answered. Refreshing those quotes for the selected symbols can move the
        plan, and the order draft is built from the stored row, so the row has
        to carry the numbers the risk engine actually checked.
        """
        self.initialize()
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE ai_analyses SET result_json = ? WHERE id = ?",
                (json.dumps(result, ensure_ascii=False), analysis_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(f"AI 분석을 찾을 수 없습니다: {analysis_id}")
            self._insert_audit_event(
                connection,
                "ai_analysis.recalculated",
                "ai_analysis",
                analysis_id,
                {"decision": result.get("decision")},
                timestamp,
            )

    def latest_analysis(self) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM ai_analyses ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return self._row_to_analysis(row) if row else None

    def analysis_history(self, limit: int = 20) -> list[dict[str, Any]]:
        self.initialize()
        safe_limit = max(1, min(limit, 100))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM ai_analyses ORDER BY id DESC LIMIT ?", (safe_limit,)
            ).fetchall()
        return [self._row_to_analysis(row) for row in rows]

    def audit_history(self, limit: int = 50) -> list[dict[str, Any]]:
        self.initialize()
        safe_limit = max(1, min(limit, 200))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?", (safe_limit,)
            ).fetchall()
        return [
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "event_type": row["event_type"],
                "entity_type": row["entity_type"],
                "entity_id": row["entity_id"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    def save_risk_evaluation(
        self,
        policy_hash: str,
        plan: dict[str, Any],
        violations: list[dict[str, str]],
    ) -> int:
        self.initialize()
        timestamp = datetime.now(timezone.utc)
        passed = not violations
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO risk_evaluations (
                    created_at, policy_hash, passed, plan_json, violations_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    timestamp.isoformat(),
                    policy_hash,
                    int(passed),
                    json.dumps(plan, ensure_ascii=False),
                    json.dumps(violations, ensure_ascii=False),
                ),
            )
            evaluation_id = int(cursor.lastrowid)
            self._insert_audit_event(
                connection,
                "risk_evaluation.completed",
                "risk_evaluation",
                evaluation_id,
                {
                    "passed": passed,
                    "violation_codes": [item["code"] for item in violations],
                },
                timestamp,
            )
            return evaluation_id

    def latest_risk_evaluation(self) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM risk_evaluations ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "policy_hash": row["policy_hash"],
            "passed": bool(row["passed"]),
            "plan": json.loads(row["plan_json"]),
            "violations": json.loads(row["violations_json"]),
        }

    def get_risk_evaluation(self, evaluation_id: int) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM risk_evaluations WHERE id = ?",
                (evaluation_id,),
            ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "created_at": row["created_at"],
            "policy_hash": row["policy_hash"],
            "passed": bool(row["passed"]),
            "plan": json.loads(row["plan_json"]),
            "violations": json.loads(row["violations_json"]),
        }

    def approve_proposal(
        self,
        analysis_id: int,
        risk_evaluation_id: int,
        snapshot_id: int,
        proposal: dict[str, Any],
    ) -> dict[str, Any]:
        self.initialize()
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO proposal_approvals (
                        analysis_id, risk_evaluation_id, snapshot_id,
                        approved_at, proposal_json
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        analysis_id,
                        risk_evaluation_id,
                        snapshot_id,
                        timestamp.isoformat(),
                        json.dumps(proposal, ensure_ascii=False),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("이미 승인된 AI 제안입니다.") from exc
            approval_id = int(cursor.lastrowid)
            self._insert_audit_event(
                connection,
                "proposal.approved",
                "proposal_approval",
                approval_id,
                {
                    "analysis_id": analysis_id,
                    "risk_evaluation_id": risk_evaluation_id,
                    "snapshot_id": snapshot_id,
                },
                timestamp,
            )
        approval = self.approval_for_analysis(analysis_id)
        if not approval:
            raise RuntimeError("저장한 승인 기록을 읽을 수 없습니다.")
        return approval

    def approval_for_analysis(self, analysis_id: int) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM proposal_approvals WHERE analysis_id = ?",
                (analysis_id,),
            ).fetchone()
        return self._row_to_approval(row) if row else None

    def get_approval(self, approval_id: int) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM proposal_approvals WHERE id = ?",
                (approval_id,),
            ).fetchone()
        return self._row_to_approval(row) if row else None

    def latest_approval(self) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM proposal_approvals ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return self._row_to_approval(row) if row else None

    def save_order_plan(
        self,
        approval_id: int,
        snapshot_id: int,
        plan: dict[str, Any],
    ) -> dict[str, Any]:
        self.initialize()
        timestamp = datetime.now(timezone.utc)
        status = str(plan.get("status") or "")
        if status not in {"DRAFT", "BLOCKED"}:
            raise ValueError("주문 계획 상태가 올바르지 않습니다.")
        with self._connect() as connection:
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO order_plans (
                        approval_id, snapshot_id, created_at, status, plan_json
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        approval_id,
                        snapshot_id,
                        timestamp.isoformat(),
                        status,
                        json.dumps(plan, ensure_ascii=False),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("이미 주문 계획이 생성된 승인입니다.") from exc
            plan_id = int(cursor.lastrowid)
            self._insert_audit_event(
                connection,
                "order_plan.created",
                "order_plan",
                plan_id,
                {
                    "approval_id": approval_id,
                    "snapshot_id": snapshot_id,
                    "status": status,
                    "order_count": len(plan.get("orders") or []),
                },
                timestamp,
            )
        saved = self.order_plan_for_approval(approval_id)
        if not saved:
            raise RuntimeError("저장한 주문 계획을 읽을 수 없습니다.")
        return saved

    def order_plan_for_approval(self, approval_id: int) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM order_plans WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
        return self._row_to_order_plan(row) if row else None

    def latest_order_plan(self) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM order_plans ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return self._row_to_order_plan(row) if row else None

    def approve_execution(
        self,
        order_plan_id: int,
        risk_evaluation_id: int,
        orders: list[dict[str, Any]],
    ) -> dict[str, Any]:
        self.initialize()
        if not orders:
            raise ValueError("실행 승인할 주문이 없습니다.")
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            pending_rows = connection.execute(
                """
                SELECT id, order_plan_id
                FROM broker_orders
                WHERE state = 'RISK_APPROVED' AND order_plan_id != ?
                ORDER BY id ASC
                """,
                (order_plan_id,),
            ).fetchall()
            if pending_rows:
                connection.execute(
                    """
                    UPDATE broker_orders
                    SET state = 'CANCELED'
                    WHERE state = 'RISK_APPROVED' AND order_plan_id != ?
                    """,
                    (order_plan_id,),
                )
            blocking_row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM broker_orders
                WHERE order_plan_id != ?
                  AND state IN (
                      'SUBMITTING', 'SUBMITTED', 'PARTIALLY_FILLED',
                      'CANCEL_REQUESTED', 'UNKNOWN'
                  )
                """,
                (order_plan_id,),
            ).fetchone()
            if int(blocking_row["count"]) > 0:
                raise ValueError(
                    "이미 KIS에 전송된 주문 또는 미확정 주문을 먼저 "
                    "취소·확인해야 실행 승인할 수 있습니다."
                )
            for row in pending_rows:
                self._insert_audit_event(
                    connection,
                    "order.state_changed",
                    "broker_order",
                    row["id"],
                    {
                        "from": "RISK_APPROVED",
                        "to": "CANCELED",
                        "reason": "superseded_by_order_plan",
                        "replacement_order_plan_id": order_plan_id,
                    },
                    timestamp,
                )
            try:
                cursor = connection.execute(
                    """
                    INSERT INTO execution_approvals (
                        order_plan_id, risk_evaluation_id, approved_at, status
                    ) VALUES (?, ?, ?, 'APPROVED')
                    """,
                    (order_plan_id, risk_evaluation_id, timestamp.isoformat()),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("이미 실행 승인된 주문 계획입니다.") from exc
            approval_id = int(cursor.lastrowid)
            for order in orders:
                try:
                    order_cursor = connection.execute(
                        """
                        INSERT INTO broker_orders (
                            order_plan_id, idempotency_key, created_at, state,
                            symbol, market, currency, side, quantity, limit_price,
                            reference_price, base_price, minimum_price, maximum_price,
                            max_price_deviation_rate
                        ) VALUES (?, ?, ?, 'RISK_APPROVED', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            order_plan_id,
                            str(order["idempotency_key"]),
                            timestamp.isoformat(),
                            str(order["symbol"]),
                            str(order["market"]),
                            str(order["currency"]),
                            str(order["side"]),
                            int(order["quantity"]),
                            str(order["limit_price"]),
                            str(order["reference_price"]),
                            str(order["base_price"]),
                            str(order["minimum_price"]),
                            str(order["maximum_price"]),
                            float(order["max_price_deviation_rate"]),
                        ),
                    )
                except (KeyError, TypeError, ValueError, sqlite3.IntegrityError) as exc:
                    raise ValueError("주문 초안이 올바르지 않거나 이미 생성됐습니다.") from exc
                self._insert_audit_event(
                    connection,
                    "order.created",
                    "broker_order",
                    int(order_cursor.lastrowid),
                    {
                        "order_plan_id": order_plan_id,
                        "symbol": str(order["symbol"]),
                        "side": str(order["side"]),
                        "state": "RISK_APPROVED",
                    },
                    timestamp,
                )
            self._insert_audit_event(
                connection,
                "order_execution.approved",
                "execution_approval",
                approval_id,
                {
                    "order_plan_id": order_plan_id,
                    "risk_evaluation_id": risk_evaluation_id,
                },
                timestamp,
            )
        approval = self.execution_approval_for_plan(order_plan_id)
        if not approval:
            raise RuntimeError("저장한 실행 승인을 읽을 수 없습니다.")
        return approval

    def order_history(self, limit: int = 50) -> list[dict[str, Any]]:
        self.initialize()
        safe_limit = max(1, min(limit, 200))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM broker_orders ORDER BY id DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
            orders = [self._row_to_broker_order(row) for row in rows]
            names = self._order_plan_names(
                connection, {order["order_plan_id"] for order in orders}
            )
        for order in orders:
            # An order row has only ever carried the code, so the page could
            # only show the code. That read well enough for a handful of
            # American tickers; it does not for 069500, and the plan the code
            # came from knew the name all along.
            name = names.get((order["order_plan_id"], order["symbol"]))
            if name:
                order["name"] = name
        return orders

    @staticmethod
    def _order_plan_names(
        connection: sqlite3.Connection, plan_ids: set[int]
    ) -> dict[tuple[int, str], str]:
        if not plan_ids:
            return {}
        placeholders = ",".join("?" * len(plan_ids))
        rows = connection.execute(
            f"SELECT id, plan_json FROM order_plans WHERE id IN ({placeholders})",
            tuple(plan_ids),
        ).fetchall()
        names: dict[tuple[int, str], str] = {}
        for row in rows:
            plan = json.loads(row["plan_json"]) or {}
            for order in plan.get("orders") or []:
                name = str(order.get("name") or "").strip()
                if name:
                    names[(int(row["id"]), str(order.get("symbol") or ""))] = name
        return names

    def order_submission_control(self) -> dict[str, Any]:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT orders_enabled, updated_at FROM order_submission_control WHERE id = 1"
            ).fetchone()
        return {
            "orders_enabled": bool(row["orders_enabled"]),
            "updated_at": row["updated_at"],
            "unresolved_order_count": self.unresolved_order_count(),
            "open_order_count": self.open_order_count(),
            "replaceable_pending_order_count": self.replaceable_pending_order_count(),
            "non_replaceable_open_order_count": self.non_replaceable_open_order_count(),
        }

    def unresolved_order_count(self) -> int:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM broker_orders
                WHERE state IN ('SUBMITTING', 'UNKNOWN')
                """
            ).fetchone()
        return int(row["count"])

    def open_order_count(self) -> int:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM broker_orders
                WHERE state IN (
                    'RISK_APPROVED', 'SUBMITTING', 'SUBMITTED',
                    'PARTIALLY_FILLED', 'CANCEL_REQUESTED', 'UNKNOWN'
                )
                """
            ).fetchone()
        return int(row["count"])

    def active_order_plan_ids(self) -> set[int]:
        self.initialize()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT order_plan_id
                FROM broker_orders
                WHERE state IN (
                    'RISK_APPROVED', 'SUBMITTING', 'SUBMITTED',
                    'PARTIALLY_FILLED', 'CANCEL_REQUESTED', 'UNKNOWN'
                )
                """
            ).fetchall()
        return {int(row["order_plan_id"]) for row in rows}

    def replaceable_pending_order_count(self) -> int:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM broker_orders
                WHERE state = 'RISK_APPROVED'
                """
            ).fetchone()
        return int(row["count"])

    def non_replaceable_open_order_count(self) -> int:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM broker_orders
                WHERE state IN (
                    'SUBMITTING', 'SUBMITTED', 'PARTIALLY_FILLED',
                    'CANCEL_REQUESTED', 'UNKNOWN'
                )
                """
            ).fetchone()
        return int(row["count"])

    def quarantine_stale_submitting_orders(
        self,
        *,
        stale_after: timedelta = timedelta(minutes=5),
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        self.initialize()
        current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        cutoff = current_time - stale_after
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id
                FROM broker_orders
                WHERE state = 'SUBMITTING'
                  AND COALESCE(submission_started_at, created_at) < ?
                ORDER BY id ASC
                """,
                (cutoff.isoformat(),),
            ).fetchall()
        recovered = []
        for row in rows:
            recovered.append(
                self.transition_order(row["id"], "SUBMITTING", "UNKNOWN")
            )
        return recovered

    def set_order_submission_enabled(self, enabled: bool) -> dict[str, Any]:
        self.initialize()
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE order_submission_control
                SET orders_enabled = ?, updated_at = ?
                WHERE id = 1
                """,
                (int(enabled), timestamp.isoformat()),
            )
            self._insert_audit_event(
                connection,
                "order_submission.enabled" if enabled else "order_submission.disabled",
                "order_submission_control",
                1,
                {"orders_enabled": enabled},
                timestamp,
            )
        return self.order_submission_control()

    def orders_in_state(self, state: str) -> list[dict[str, Any]]:
        self.initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM broker_orders WHERE state = ? ORDER BY id ASC",
                (state,),
            ).fetchall()
        return [self._row_to_broker_order(row) for row in rows]

    def orders_in_states(self, states: tuple[str, ...]) -> list[dict[str, Any]]:
        self.initialize()
        if not states:
            return []
        placeholders = ", ".join("?" for _ in states)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM broker_orders WHERE state IN ({placeholders}) ORDER BY id ASC",
                states,
            ).fetchall()
        return [self._row_to_broker_order(row) for row in rows]

    def record_order_price_check(
        self,
        order_id: int,
        *,
        allowed: bool,
        current_price: str | None,
        reason: str | None,
    ) -> dict[str, Any]:
        self.initialize()
        timestamp = datetime.now(timezone.utc)
        status = "ALLOWED" if allowed else "BLOCKED"
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE broker_orders
                SET last_checked_price = ?, price_check_status = ?,
                    price_checked_at = ?, price_check_reason = ?
                WHERE id = ? AND state = 'RISK_APPROVED'
                """,
                (
                    current_price,
                    status,
                    timestamp.isoformat(),
                    reason,
                    order_id,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("가격 확인을 기록할 승인 대기 주문이 없습니다.")
            self._insert_audit_event(
                connection,
                "order.price_checked",
                "broker_order",
                order_id,
                {
                    "status": status,
                    "current_price": current_price,
                    "reason": reason,
                },
                timestamp,
            )
            row = connection.execute(
                "SELECT * FROM broker_orders WHERE id = ?",
                (order_id,),
            ).fetchone()
        if not row:
            raise RuntimeError("가격 확인을 기록한 주문을 읽을 수 없습니다.")
        return self._row_to_broker_order(row)

    def transition_order(
        self,
        order_id: int,
        expected_state: str,
        new_state: str,
        *,
        broker_order_number: str | None = None,
        broker_order_org_number: str | None = None,
    ) -> dict[str, Any]:
        allowed = {
            ("RISK_APPROVED", "SUBMITTING"),
            ("RISK_APPROVED", "CANCELED"),
            ("SUBMITTING", "SUBMITTED"),
            ("SUBMITTING", "UNKNOWN"),
            ("SUBMITTED", "CANCEL_REQUESTED"),
            ("PARTIALLY_FILLED", "CANCEL_REQUESTED"),
        }
        if (expected_state, new_state) not in allowed:
            raise ValueError("허용되지 않는 주문 상태 전이입니다.")
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE broker_orders
                SET state = ?, broker_order_number = COALESCE(?, broker_order_number),
                    broker_order_org_number = COALESCE(?, broker_order_org_number),
                    submitted_at = CASE WHEN ? = 'SUBMITTED' THEN ? ELSE submitted_at END,
                    submission_started_at = CASE
                        WHEN ? = 'SUBMITTING' THEN ? ELSE submission_started_at END,
                    cancellation_requested_at = CASE
                        WHEN ? = 'CANCEL_REQUESTED' THEN ?
                        ELSE cancellation_requested_at END
                WHERE id = ? AND state = ?
                """,
                (
                    new_state,
                    broker_order_number,
                    broker_order_org_number,
                    new_state,
                    timestamp.isoformat(),
                    new_state,
                    timestamp.isoformat(),
                    new_state,
                    timestamp.isoformat(),
                    order_id,
                    expected_state,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("주문 상태가 예상과 달라 전이할 수 없습니다.")
            self._insert_audit_event(
                connection,
                "order.state_changed",
                "broker_order",
                order_id,
                {"from": expected_state, "to": new_state},
                timestamp,
            )
        return next(order for order in self.order_history(200) if order["id"] == order_id)

    def reconcile_order(
        self,
        order_id: int,
        expected_state: str,
        new_state: str,
        *,
        filled_quantity: int,
        average_fill_price: str | None,
        broker_order_number: str | None = None,
    ) -> dict[str, Any]:
        allowed_states = {
            "SUBMITTED",
            "PARTIALLY_FILLED",
            "FILLED",
            "CANCELED",
            "REJECTED",
            "CANCEL_REQUESTED",
        }
        # `UNKNOWN` is included deliberately. It is the state an order lands in
        # when submission raised before an order number came back, and asking
        # the broker what actually happened is the only way out of it. Without
        # this the order stays open forever and blocks every later approval.
        if (
            expected_state
            not in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_REQUESTED", "UNKNOWN"}
            or new_state not in allowed_states
        ):
            raise ValueError("허용되지 않는 체결 대조 상태 전이입니다.")
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE broker_orders
                SET state = ?, filled_quantity = ?, average_fill_price = ?, reconciled_at = ?,
                    broker_order_number = COALESCE(?, broker_order_number)
                WHERE id = ? AND state = ?
                """,
                (
                    new_state,
                    filled_quantity,
                    average_fill_price,
                    timestamp.isoformat(),
                    broker_order_number,
                    order_id,
                    expected_state,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("주문 상태가 예상과 달라 체결 대조를 저장할 수 없습니다.")
            self._insert_audit_event(
                connection,
                "order.reconciled",
                "broker_order",
                order_id,
                {
                    "from": expected_state,
                    "to": new_state,
                    "filled_quantity": filled_quantity,
                    "average_fill_price": average_fill_price,
                    "broker_order_number": broker_order_number,
                },
                timestamp,
            )
        return next(order for order in self.order_history(200) if order["id"] == order_id)

    def execution_approval_for_plan(self, order_plan_id: int) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM execution_approvals WHERE order_plan_id = ?",
                (order_plan_id,),
            ).fetchone()
        return self._row_to_execution_approval(row) if row else None

    def latest_execution_approval(self) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM execution_approvals ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return self._row_to_execution_approval(row) if row else None

    def trading_activity_metrics(
        self,
        now: datetime | None = None,
    ) -> dict[str, float]:
        self.initialize()
        with self._connect() as connection:
            submitted_rows = connection.execute(
                """
                SELECT submitted_at, quantity, base_price, reference_price
                FROM broker_orders
                WHERE submitted_at IS NOT NULL
                """
            ).fetchall()
        korea_time = timezone(timedelta(hours=9))
        current_time = (now or datetime.now(timezone.utc)).astimezone(korea_time)
        trading_date = current_time.date()
        today_rows = [
            row
            for row in submitted_rows
            if datetime.fromisoformat(row["submitted_at"]).astimezone(korea_time).date()
            == trading_date
        ]
        return {
            "submitted_order_count": len(today_rows),
            "submitted_turnover_notional": float(
                sum(
                    Decimal(str(row["base_price"] or row["reference_price"] or 0))
                    * Decimal(str(row["quantity"] or 0))
                    for row in today_rows
                )
            ),
        }

    def save_research_context(self, context: dict[str, Any]) -> int:
        self.initialize()
        timestamp = datetime.now(timezone.utc)
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO research_contexts (captured_at, created_at, content_json)
                VALUES (?, ?, ?)
                """,
                (
                    context["captured_at"],
                    timestamp.isoformat(),
                    json.dumps(context, ensure_ascii=False),
                ),
            )
            context_id = int(cursor.lastrowid)
            categories = sorted({item["category"] for item in context["items"]})
            self._insert_audit_event(
                connection,
                "research_context.saved",
                "research_context",
                context_id,
                {"item_count": len(context["items"]), "categories": categories},
                timestamp,
            )
            return context_id

    def latest_research_context(self) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM research_contexts ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "captured_at": row["captured_at"],
            "created_at": row["created_at"],
            "content": json.loads(row["content_json"]),
        }

    def start_operation(self, command: str) -> int:
        self.initialize()
        timestamp = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO operation_runs (
                    command, status, stage, started_at
                ) VALUES (?, 'running', 'starting', ?)
                """,
                (command, timestamp),
            )
            return int(cursor.lastrowid)

    def update_operation(
        self,
        operation_id: int,
        stage: str,
        *,
        snapshot_id: int | None = None,
        analysis_id: int | None = None,
    ) -> None:
        self.initialize()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE operation_runs
                SET stage = ?,
                    snapshot_id = COALESCE(?, snapshot_id),
                    analysis_id = COALESCE(?, analysis_id)
                WHERE id = ? AND status = 'running'
                """,
                (stage, snapshot_id, analysis_id, operation_id),
            )

    def record_analysis_retry(
        self, operation_id: int, attempt: int, reason: str, kind: str
    ) -> None:
        """Keep why one attempt was sent back, so a failed run can be read.

        The retry callbacks were handed the error and dropped it. A run that
        spends every attempt then ends with one final message and no trace of
        the seven before it - which is exactly the run that needs reading,
        because the reasons are what say whether the model is stuck on one
        thing or working through different ones.
        """
        self.initialize()
        with self._connect() as connection:
            self._insert_audit_event(
                connection,
                "analysis.retry",
                "operation_run",
                operation_id,
                {"attempt": attempt, "kind": kind, "reason": reason[:500]},
                datetime.now(timezone.utc),
            )

    def complete_operation(
        self,
        operation_id: int,
        *,
        snapshot_id: int | None = None,
        analysis_id: int | None = None,
    ) -> None:
        self.initialize()
        timestamp = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE operation_runs
                SET status = 'completed', stage = 'completed', completed_at = ?,
                    snapshot_id = COALESCE(?, snapshot_id),
                    analysis_id = COALESCE(?, analysis_id), error = NULL
                WHERE id = ? AND status = 'running'
                """,
                (timestamp, snapshot_id, analysis_id, operation_id),
            )

    def fail_operation(self, operation_id: int, error: str) -> None:
        self.initialize()
        timestamp = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE operation_runs
                SET status = 'failed', completed_at = ?, error = ?
                WHERE id = ? AND status = 'running'
                """,
                (timestamp, error[:500], operation_id),
            )

    def cancel_operation(self, operation_id: int) -> None:
        self.initialize()
        timestamp = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE operation_runs
                SET status = 'canceled', stage = 'canceled', completed_at = ?,
                    error = NULL
                WHERE id = ? AND status = 'running'
                """,
                (timestamp, operation_id),
            )

    def latest_operation(self) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM operation_runs
                ORDER BY
                    CASE
                        WHEN status = 'running' AND command = 'shadow-run' THEN 0
                        WHEN command = 'shadow-run' THEN 1
                        WHEN status = 'running' THEN 2
                        ELSE 3
                    END,
                    id DESC
                LIMIT 1
                """
            ).fetchone()
        return self._row_to_operation(row) if row else None

    def operation_history(self, limit: int = 20) -> list[dict[str, Any]]:
        self.initialize()
        safe_limit = max(1, min(limit, 100))
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM operation_runs ORDER BY id DESC LIMIT ?", (safe_limit,)
            ).fetchall()
        return [self._row_to_operation(row) for row in rows]

    def completed_plan_analysis_ids(self) -> set[int]:
        self.initialize()
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT analysis_id
                FROM operation_runs
                WHERE status = 'completed'
                  AND command = 'shadow-run'
                  AND analysis_id IS NOT NULL
                """
            ).fetchall()
        return {int(row["analysis_id"]) for row in rows}

    def health(
        self,
        max_snapshot_age_minutes: int = 30,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        snapshot = self.latest()
        if not snapshot:
            return {"status": "no_data", "snapshot_age_seconds": None}

        current_time = now or datetime.now(timezone.utc)
        captured_at = datetime.fromisoformat(snapshot["captured_at"]).astimezone(timezone.utc)
        age = max(0, int((current_time.astimezone(timezone.utc) - captured_at).total_seconds()))
        if current_time - captured_at > timedelta(minutes=max_snapshot_age_minutes):
            status = "stale"
        else:
            analysis = self.latest_analysis()
            status = (
                "ready"
                if analysis and analysis["snapshot_id"] == snapshot["id"]
                else "awaiting_analysis"
            )
        return {
            "status": status,
            "snapshot_id": snapshot["id"],
            "snapshot_age_seconds": age,
        }

    @staticmethod
    def _row_to_analysis(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "snapshot_id": row["snapshot_id"],
            "created_at": row["created_at"],
            "model": row["model"],
            "response_id": row["response_id"],
            "result": json.loads(row["result_json"]),
        }

    @staticmethod
    def _row_to_operation(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "command": row["command"],
            "status": row["status"],
            "stage": row["stage"],
            "started_at": row["started_at"],
            "completed_at": row["completed_at"],
            "snapshot_id": row["snapshot_id"],
            "analysis_id": row["analysis_id"],
            "error": row["error"],
        }

    @staticmethod
    def _row_to_approval(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "analysis_id": row["analysis_id"],
            "risk_evaluation_id": row["risk_evaluation_id"],
            "snapshot_id": row["snapshot_id"],
            "approved_at": row["approved_at"],
            "proposal": json.loads(row["proposal_json"]),
        }

    @staticmethod
    def _row_to_order_plan(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "approval_id": row["approval_id"],
            "snapshot_id": row["snapshot_id"],
            "created_at": row["created_at"],
            "status": row["status"],
            "plan": json.loads(row["plan_json"]),
        }

    @staticmethod
    def _row_to_execution_approval(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "order_plan_id": row["order_plan_id"],
            "risk_evaluation_id": row["risk_evaluation_id"],
            "approved_at": row["approved_at"],
            "status": row["status"],
        }

    @staticmethod
    def _row_to_broker_order(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "order_plan_id": row["order_plan_id"],
            "idempotency_key": row["idempotency_key"],
            "created_at": row["created_at"],
            "state": row["state"],
            "symbol": row["symbol"],
            "market": row["market"],
            "currency": row["currency"],
            "side": row["side"],
            "quantity": row["quantity"],
            "limit_price": row["limit_price"],
            "reference_price": row["reference_price"],
            "base_price": row["base_price"],
            "minimum_price": row["minimum_price"],
            "maximum_price": row["maximum_price"],
            "max_price_deviation_rate": row["max_price_deviation_rate"],
            "last_checked_price": row["last_checked_price"],
            "price_check_status": row["price_check_status"],
            "price_checked_at": row["price_checked_at"],
            "price_check_reason": row["price_check_reason"],
            "broker_order_number": row["broker_order_number"],
            "broker_order_org_number": row["broker_order_org_number"],
            "submitted_at": row["submitted_at"],
            "filled_quantity": row["filled_quantity"],
            "average_fill_price": row["average_fill_price"],
            "reconciled_at": row["reconciled_at"],
            "submission_started_at": row["submission_started_at"],
            "cancellation_requested_at": row["cancellation_requested_at"],
        }

    @staticmethod
    def _insert_audit_event(
        connection: sqlite3.Connection,
        event_type: str,
        entity_type: str,
        entity_id: int,
        payload: dict[str, Any],
        created_at: datetime,
    ) -> None:
        connection.execute(
            """
            INSERT INTO audit_events (
                created_at, event_type, entity_type, entity_id, payload_json
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                created_at.astimezone(timezone.utc).isoformat(),
                event_type,
                entity_type,
                entity_id,
                json.dumps(payload, ensure_ascii=False),
            ),
        )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    @staticmethod
    def _row_to_snapshot(
        row: sqlite3.Row, *, include_positions: bool = True
    ) -> dict[str, Any]:
        domestic_evaluation = str(row["total_evaluation_amount"])
        details_json = row["overseas_details_json"]
        legacy_unverified = details_json is None
        details = json.loads(details_json) if details_json else {"cash": []}
        positions = json.loads(row["positions_json"])
        overseas_evaluation = SnapshotStore._verified_overseas_amount(
            details, positions
        )
        domestic_profit_loss = str(row["evaluation_profit_loss"])
        overseas_profit_loss = (
            "0" if legacy_unverified else str(row["overseas_profit_loss"])
        )
        reported_overseas_total = str(row["overseas_reported_total_amount"])
        reported_total_status = (
            "paper_virtual_buying_power_summary"
            if not legacy_unverified
            and str(row["environment"]) == "paper"
            and not SnapshotStore._is_nonzero(overseas_evaluation)
            and SnapshotStore._is_nonzero(reported_overseas_total)
            else "legacy_unverified"
            if legacy_unverified
            else "verified_details"
        )
        snapshot = {
            "id": row["id"],
            "captured_at": row["captured_at"],
            "environment": row["environment"],
            "total_evaluation_amount": SnapshotStore._add_amounts(
                domestic_evaluation, overseas_evaluation
            ),
            "domestic_evaluation_amount": domestic_evaluation,
            "overseas_evaluation_amount": overseas_evaluation,
            "evaluation_profit_loss": SnapshotStore._add_amounts(
                domestic_profit_loss, overseas_profit_loss
            ),
            "domestic_profit_loss": domestic_profit_loss,
            "overseas_profit_loss": overseas_profit_loss,
            "overseas_currencies": [
                item
                for item in details.get("cash") or []
                if SnapshotStore._is_nonzero(item.get("amount"))
                or SnapshotStore._is_nonzero(item.get("krw_amount"))
            ],
            "overseas_reported_total_amount": reported_overseas_total,
            "overseas_data_status": reported_total_status,
            "overseas_reported_total_included": False,
        }
        snapshot["position_count"] = sum(
            1 for item in positions if float(item.get("hldg_qty") or 0) != 0
        )
        stored_cash = SnapshotStore._cash_after_positions(
            positions, snapshot["total_evaluation_amount"]
        ) or row["cash_evaluation_amount"]
        if stored_cash is None and snapshot["position_count"] == 0:
            stored_cash = snapshot["total_evaluation_amount"]
        snapshot["cash_evaluation_amount"] = (
            str(stored_cash) if stored_cash is not None else None
        )
        try:
            total = Decimal(snapshot["total_evaluation_amount"])
            snapshot["cash_weight"] = (
                float(Decimal(str(stored_cash)) / total)
                if stored_cash is not None and total > 0
                else None
            )
        except (InvalidOperation, ValueError):
            snapshot["cash_weight"] = None
        cost_basis = SnapshotStore._position_cost_basis(positions)
        snapshot["position_cost_amount"] = cost_basis
        snapshot["position_return_rate"] = None
        if cost_basis is not None:
            try:
                cost = Decimal(cost_basis)
                held_value = SnapshotStore._add_amounts(
                    SnapshotStore._held_domestic_amount(positions),
                    overseas_evaluation,
                )
                if cost > 0:
                    snapshot["position_return_rate"] = float(
                        (Decimal(held_value) - cost) / cost
                    )
            except (InvalidOperation, ValueError):
                snapshot["position_return_rate"] = None
        if include_positions:
            snapshot["positions"] = positions
        return snapshot

    @staticmethod
    def _held_domestic_amount(positions: list[dict[str, Any]]) -> str:
        """KRW valuation of the domestic positions actually held, cash excluded."""
        total = Decimal("0")
        for item in positions:
            if item.get("scope") == "overseas":
                continue
            try:
                if Decimal(str(item.get("hldg_qty") or "0")) == 0:
                    continue
                total += Decimal(str(item.get("evlu_amt") or "0"))
            except (InvalidOperation, ValueError):
                continue
        return format(total, "f")

    @staticmethod
    def _add_amounts(left: str, right: str) -> str:
        try:
            return format(Decimal(left) + Decimal(right), "f")
        except (InvalidOperation, ValueError):
            return left

    @staticmethod
    def _verified_overseas_amount(
        details: dict[str, Any], positions: list[dict[str, Any]]
    ) -> str:
        try:
            total = sum(
                (
                    Decimal(str(item.get("krw_amount") or "0"))
                    for item in details.get("cash") or []
                ),
                Decimal("0"),
            )
            for item in positions:
                if item.get("scope") != "overseas":
                    continue
                if Decimal(str(item.get("hldg_qty") or "0")) == 0:
                    continue
                total += Decimal(str(item.get("krw_evaluation_amount") or "0"))
            return format(total, "f")
        except (InvalidOperation, ValueError):
            return "0"

    @staticmethod
    def _position_cost_basis(positions: list[dict[str, Any]]) -> str | None:
        """Total KRW actually paid for the positions currently held.

        This is the honest denominator for performance. The account's own seed
        is not usable for that: a KIS paper account funds overseas orders from a
        separate virtual pool, so holdings can exceed the domestic seed without
        any gain. Cost basis avoids that entirely and is equally correct on a
        live account.

        Returns `None` when any held position's cost cannot be established, so
        callers can hide the figure instead of showing a wrong one.
        """
        total = Decimal("0")
        for item in positions:
            try:
                quantity = Decimal(str(item.get("hldg_qty") or "0"))
            except (InvalidOperation, ValueError):
                return None
            if quantity == 0:
                continue
            try:
                if item.get("scope") == "overseas":
                    average_price = Decimal(str(item.get("pchs_avg_pric") or "0"))
                    if average_price <= 0:
                        return None
                    market_data = item.get("market_data")
                    rate = Decimal("0")
                    if isinstance(market_data, dict):
                        rate = Decimal(str(market_data.get("fx_rate") or "0"))
                        unit = Decimal(str(market_data.get("fx_quote_unit") or "1"))
                    else:
                        unit = Decimal("1")
                    if rate <= 0 or unit <= 0:
                        return None
                    total += average_price * quantity * rate / unit
                    continue
                purchase_amount = item.get("pchs_amt")
                if purchase_amount not in (None, ""):
                    total += Decimal(str(purchase_amount))
                    continue
                average_price = Decimal(str(item.get("pchs_avg_pric") or "0"))
                if average_price <= 0:
                    return None
                total += average_price * quantity
            except (InvalidOperation, ValueError):
                return None
        return format(total, "f")

    @staticmethod
    def _verified_cash_amount(
        domestic_summary: dict[str, Any],
        overseas_cash: list[dict[str, Any]],
        positions: list[dict[str, Any]],
        total_evaluation: str,
    ) -> str | None:
        calculated_cash = SnapshotStore._cash_after_positions(
            positions, total_evaluation
        )
        if calculated_cash is not None:
            return calculated_cash
        domestic_cash = domestic_summary.get("dnca_tot_amt")
        if domestic_cash not in (None, ""):
            try:
                overseas_cash_krw = sum(
                    (
                        Decimal(str(item.get("krw_amount") or "0"))
                        for item in overseas_cash
                    ),
                    Decimal("0"),
                )
                return format(Decimal(str(domestic_cash)) + overseas_cash_krw, "f")
            except (InvalidOperation, ValueError):
                return None
        has_position = any(
            SnapshotStore._is_nonzero(item.get("hldg_qty")) for item in positions
        )
        return None if has_position else total_evaluation

    @staticmethod
    def _cash_after_positions(
        positions: list[dict[str, Any]], total_evaluation: str
    ) -> str | None:
        held_positions = [
            item for item in positions if SnapshotStore._is_nonzero(item.get("hldg_qty"))
        ]
        if not held_positions:
            return total_evaluation
        try:
            position_total = Decimal("0")
            for item in held_positions:
                value_key = (
                    "krw_evaluation_amount"
                    if item.get("scope") == "overseas"
                    else "evlu_amt"
                )
                value = item.get(value_key)
                if value in (None, ""):
                    return None
                position_total += Decimal(str(value))
            cash = Decimal(str(total_evaluation)) - position_total
            return format(cash, "f") if cash >= 0 else None
        except (InvalidOperation, ValueError):
            return None

    @staticmethod
    def _is_nonzero(value: object) -> bool:
        try:
            return Decimal(str(value or "0")) != 0
        except (InvalidOperation, ValueError):
            return False
