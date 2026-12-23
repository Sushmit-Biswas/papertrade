"""Lightweight SQLite persistence for PaperTrade Arena replay sessions."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class SessionStore:
    """Persists Arena session metadata, graduation decisions, equity curves, orders, and fills."""

    def __init__(self, db_path: str | Path = "papertrade_sessions.db") -> None:
        self.db_path = str(db_path)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS arena_sessions (
                    session_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    graduation_json TEXT,
                    metrics_json TEXT NOT NULL,
                    equity_curve_json TEXT NOT NULL,
                    orders_json TEXT NOT NULL,
                    fills_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def save_session(
        self,
        *,
        session_id: str,
        config: dict[str, Any],
        graduation: dict[str, Any] | None,
        metrics: dict[str, Any],
        equity_curve: list[dict[str, Any]],
        orders: list[dict[str, Any]],
        fills: list[dict[str, Any]],
    ) -> None:
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO arena_sessions (
                    session_id, created_at, config_json, graduation_json,
                    metrics_json, equity_curve_json, orders_json, fills_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    now,
                    json.dumps(config, allow_nan=False),
                    json.dumps(graduation, allow_nan=False) if graduation is not None else None,
                    json.dumps(metrics, allow_nan=False),
                    json.dumps(equity_curve, allow_nan=False),
                    json.dumps(orders, allow_nan=False),
                    json.dumps(fills, allow_nan=False),
                ),
            )
            conn.commit()

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM arena_sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        if row is None:
            return None
        return {
            "session_id": row["session_id"],
            "created_at": row["created_at"],
            "config": json.loads(row["config_json"]),
            "graduation": json.loads(row["graduation_json"]) if row["graduation_json"] else None,
            "metrics": json.loads(row["metrics_json"]),
            "equity_curve": json.loads(row["equity_curve_json"]),
            "orders": json.loads(row["orders_json"]),
            "fills": json.loads(row["fills_json"]),
        }

    def list_sessions(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT session_id, created_at, config_json, metrics_json FROM arena_sessions ORDER BY created_at DESC"
            ).fetchall()
        return [
            {
                "session_id": row["session_id"],
                "created_at": row["created_at"],
                "symbol": json.loads(row["config_json"]).get("symbol"),
                "metrics": json.loads(row["metrics_json"]),
            }
            for row in rows
        ]
