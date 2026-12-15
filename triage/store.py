"""SQLite persistence: run state, audit trail, long-term case memory, executed-action ledger."""

from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any

from .data import SEED_PAST_CASES
from .models import RunState, Status, now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, status TEXT NOT NULL, state_json TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_runs_status ON runs(status);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, ts TEXT NOT NULL,
    actor TEXT NOT NULL, event TEXT NOT NULL, detail_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS past_cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT UNIQUE, reason_code TEXT NOT NULL,
    merchant TEXT, amount_minor INTEGER NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL,
    reviewer TEXT, note TEXT, summary TEXT, illustrative_seed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS executed_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL UNIQUE, action TEXT NOT NULL,
    transaction_id TEXT NOT NULL, amount_minor INTEGER NOT NULL, currency TEXT,
    executed_by TEXT NOT NULL, executed_at TEXT NOT NULL);
"""


class ConcurrentModification(Exception):
    pass


class Store:
    def __init__(self, path: str = "triage.db", *, seed_memory: bool = True):
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.executescript(SCHEMA)
        if seed_memory:
            self._seed()

    def close(self) -> None:
        self._conn.close()

    def _seed(self) -> None:
        with self._lock, self._conn:
            if self._conn.execute("SELECT COUNT(*) FROM past_cases").fetchone()[0]:
                return
            for c in SEED_PAST_CASES:
                self._conn.execute(
                    "INSERT INTO past_cases (run_id, reason_code, merchant, amount_minor, action,"
                    " outcome, reviewer, note, summary, illustrative_seed, created_at)"
                    " VALUES (NULL,?,?,?,?,?,?,?,?,1,?)",
                    (
                        c["reason_code"],
                        c["merchant"],
                        c["amount_minor"],
                        c["action"],
                        c["outcome"],
                        c["reviewer"],
                        c["note"],
                        c["summary"],
                        now_iso(),
                    ),
                )

    # ---- runs (short-term state, persisted so a paused run survives restarts) ----
    def create_run(self, run: RunState) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO runs (id, status, state_json, created_at, updated_at)"
                " VALUES (?,?,?,?,?)",
                (run.id, run.status.value, run.model_dump_json(), run.created_at, run.updated_at),
            )

    def save_run(self, run: RunState, expected_status: Status | None = None) -> None:
        """Persist the run. With expected_status, acts as compare-and-swap on the status."""
        run.updated_at = now_iso()
        with self._lock, self._conn:
            sql = "UPDATE runs SET status=?, state_json=?, updated_at=? WHERE id=?"
            params: list[Any] = [run.status.value, run.model_dump_json(), run.updated_at, run.id]
            if expected_status is not None:
                sql += " AND status=?"
                params.append(expected_status.value)
            cur = self._conn.execute(sql, params)
            if cur.rowcount != 1:
                raise ConcurrentModification(f"run {run.id} changed concurrently")

    def get_run(self, run_id: str) -> RunState | None:
        with self._lock:
            row = self._conn.execute("SELECT state_json FROM runs WHERE id=?", (run_id,)).fetchone()
        return RunState.model_validate_json(row["state_json"]) if row else None

    def list_runs(
        self, status: str | None = None, limit: int = 20, offset: int = 0
    ) -> list[RunState]:
        sql, params = "SELECT state_json FROM runs", []
        if status:
            sql += " WHERE status=?"
            params.append(status)
        sql += " ORDER BY created_at DESC, id LIMIT ? OFFSET ?"
        params += [limit, offset]
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [RunState.model_validate_json(r["state_json"]) for r in rows]

    # ---- audit trail ----
    def audit(self, run_id: str | None, actor: str, event: str, detail: dict | None = None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO audit (run_id, ts, actor, event, detail_json) VALUES (?,?,?,?,?)",
                (run_id, now_iso(), actor, event, json.dumps(detail or {}, default=str)),
            )

    def get_audit(self, run_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, actor, event, detail_json FROM audit WHERE run_id=? ORDER BY id",
                (run_id,),
            ).fetchall()
        return [
            {
                "ts": r["ts"],
                "actor": r["actor"],
                "event": r["event"],
                "detail": json.loads(r["detail_json"]),
            }
            for r in rows
        ]

    # ---- long-term memory of past cases and reviewer decisions ----
    def remember_case(
        self,
        *,
        run_id: str,
        reason_code: str,
        merchant: str | None,
        amount_minor: int,
        action: str,
        outcome: str,
        reviewer: str | None,
        note: str | None,
        summary: str | None,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO past_cases (run_id, reason_code, merchant, amount_minor,"
                " action, outcome, reviewer, note, summary, illustrative_seed, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,0,?)",
                (
                    run_id,
                    reason_code,
                    merchant,
                    amount_minor,
                    action,
                    outcome,
                    reviewer,
                    note,
                    summary,
                    now_iso(),
                ),
            )

    def similar_cases(
        self,
        reason_code: str,
        merchant: str | None = None,
        amount_minor: int | None = None,
        k: int = 3,
    ) -> list[dict]:
        """Same reason code, ranked by merchant match and amount closeness."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM past_cases WHERE reason_code=?", (reason_code,)
            ).fetchall()
        scored = []
        for r in rows:
            s = 0.6
            if merchant and r["merchant"] == merchant:
                s += 0.2
            if amount_minor and r["amount_minor"]:
                s += (
                    0.2
                    * min(amount_minor, r["amount_minor"])
                    / max(amount_minor, r["amount_minor"])
                )
            item = {
                k_: r[k_]
                for k_ in (
                    "run_id",
                    "reason_code",
                    "merchant",
                    "amount_minor",
                    "action",
                    "outcome",
                    "reviewer",
                    "note",
                    "summary",
                )
            }
            item["illustrative_seed"] = bool(r["illustrative_seed"])
            item["similarity"] = round(s, 4)
            scored.append(item)
        scored.sort(key=lambda c: (-c["similarity"], c["run_id"] or ""))
        return scored[:k]

    # ---- ledger of executed (simulated) actions; UNIQUE(run_id) prevents double execution ----
    def record_execution(
        self,
        *,
        run_id: str,
        action: str,
        transaction_id: str,
        amount_minor: int,
        currency: str | None,
        executed_by: str,
    ) -> dict:
        row = {
            "run_id": run_id,
            "action": action,
            "transaction_id": transaction_id,
            "amount_minor": amount_minor,
            "currency": currency,
            "executed_by": executed_by,
            "executed_at": now_iso(),
        }
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO executed_actions (run_id, action, transaction_id, amount_minor,"
                " currency, executed_by, executed_at) VALUES (?,?,?,?,?,?,?)",
                tuple(row.values()),
            )
        return row

    def executions(self, run_id: str | None = None) -> list[dict]:
        sql, params = "SELECT * FROM executed_actions", ()
        if run_id:
            sql, params = sql + " WHERE run_id=?", (run_id,)
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql + " ORDER BY id", params).fetchall()]
