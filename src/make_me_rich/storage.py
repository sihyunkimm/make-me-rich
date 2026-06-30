from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class SnapshotStore:
    def __init__(self, path: Path = Path("data/make-me-rich.db")) -> None:
        self.path = path

    def initialize(self) -> None:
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

    def save_balance(
        self,
        balance: dict[str, Any],
        environment: str,
        captured_at: datetime | None = None,
    ) -> int:
        self.initialize()
        summary = balance.get("summary") or [{}]
        totals = summary[0]
        timestamp = captured_at or datetime.now(timezone.utc)
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO account_snapshots (
                    captured_at,
                    environment,
                    total_evaluation_amount,
                    evaluation_profit_loss,
                    positions_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    timestamp.astimezone(timezone.utc).isoformat(),
                    environment,
                    str(totals.get("tot_evlu_amt") or "0"),
                    str(totals.get("evlu_pfls_smtl_amt") or "0"),
                    json.dumps(balance.get("positions") or [], ensure_ascii=False),
                ),
            )
            return int(cursor.lastrowid)

    def latest(self) -> dict[str, Any] | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM account_snapshots ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return self._row_to_snapshot(row) if row else None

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
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO ai_analyses (
                    snapshot_id, created_at, model, response_id, result_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    snapshot_id,
                    datetime.now(timezone.utc).isoformat(),
                    model,
                    response_id,
                    json.dumps(result, ensure_ascii=False),
                ),
            )
            return int(cursor.lastrowid)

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

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path)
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
        snapshot = {
            "id": row["id"],
            "captured_at": row["captured_at"],
            "environment": row["environment"],
            "total_evaluation_amount": row["total_evaluation_amount"],
            "evaluation_profit_loss": row["evaluation_profit_loss"],
        }
        positions = json.loads(row["positions_json"])
        snapshot["position_count"] = sum(
            1 for item in positions if float(item.get("hldg_qty") or 0) != 0
        )
        if include_positions:
            snapshot["positions"] = positions
        return snapshot
