"""Step-level state persistence, WAL action journal, and idempotent crash recovery (Phase 5).

Addresses the core distributed-systems reliability problem from ``project.md`` Section 8.3:
    "If a tool actually succeeded, but saving AgentState failed, how do we avoid
    duplicate execution after restart?"

Solution:
1. Classify every tool call into ``read_only``, ``idempotent_write``, or ``non_idempotent``.
2. Write an ``in_flight`` intent row to SQLite ``action_journal`` BEFORE executing a tool.
3. Commit ``committed`` + serialized ``ToolResult`` right after tool execution.
4. On ``Agent.resume(run_id)``:
   - ``committed`` actions are deduplicated by returning the persisted ``ToolResult``.
   - ``in_flight`` read-only actions are safely replayed.
   - ``in_flight`` non-idempotent actions are NEVER blindly replayed; they route to a
     reconciliation / confirmation handler (or pause with ``RecoveryConflictError``).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Awaitable, Callable

from pydantic import BaseModel, Field

from harness.messages import ToolCall
from harness.state import AgentState
from harness.tools.base import ToolResult


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class ToolIdempotency(StrEnum):
    """Side-effect classification controlling crash-recovery replay safety."""

    READ_ONLY = "read_only"
    IDEMPOTENT_WRITE = "idempotent_write"
    NON_IDEMPOTENT = "non_idempotent"


class ActionJournalStatus(StrEnum):
    """Write-Ahead Log lifecycle for a single tool action."""

    IN_FLIGHT = "in_flight"
    COMMITTED = "committed"
    RECONCILED_SKIPPED = "reconciled_skipped"


class ReconcileDecision(StrEnum):
    """Outcome of reconciling an ambiguous in-flight non-idempotent action."""

    SKIP_ALREADY_APPLIED = "skip_already_applied"
    REPLAY = "replay"
    ABORT = "abort"


_READ_ONLY_TOOLS = frozenset(
    {
        "list_files",
        "read_file",
        "search_files",
        "calculate",
        "discover_skills",
        "load_skill",
        "search_memory",
        "retrieve_history",
        "list_tables",
    }
)


def classify_tool_idempotency(
    call: ToolCall,
    overrides: dict[str, ToolIdempotency] | None = None,
) -> ToolIdempotency:
    """Classify a tool call's replay safety for crash recovery."""
    if overrides and call.name in overrides:
        return overrides[call.name]
    if call.name in _READ_ONLY_TOOLS:
        return ToolIdempotency.READ_ONLY
    if call.name == "write_file":
        return (
            ToolIdempotency.NON_IDEMPOTENT
            if bool(call.arguments.get("append", False))
            else ToolIdempotency.IDEMPOTENT_WRITE
        )
    return ToolIdempotency.NON_IDEMPOTENT


class ActionJournalRecord(BaseModel):
    """Durable WAL entry tracking an individual tool action across crashes."""

    action_key: str
    run_id: str
    step: int
    call_id: str
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    idempotency_class: ToolIdempotency
    status: ActionJournalStatus
    result: ToolResult | None = None
    note: str | None = None
    updated_at: str = Field(default_factory=_utc_now_iso)


ReconcileHandler = Callable[
    [ActionJournalRecord],
    Awaitable[ReconcileDecision | str] | ReconcileDecision | str,
]


class SQLiteCheckpointStore:
    """Transactional SQLite store for ``AgentState`` checkpoints and WAL ``action_journal``.

    Implements ``harness.interfaces.StateCheckpointStore`` (``save`` and ``load``).
    """

    def __init__(
        self,
        db_path: Path | str = ":memory:",
        *,
        idempotency_overrides: dict[str, ToolIdempotency] | None = None,
        reconcile_handler: ReconcileHandler | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self.idempotency_overrides = dict(idempotency_overrides or {})
        self.reconcile_handler = reconcile_handler

        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS checkpoints (
                run_id TEXT PRIMARY KEY,
                task TEXT NOT NULL,
                step INTEGER NOT NULL,
                status TEXT NOT NULL,
                total_tokens INTEGER NOT NULL,
                state_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS action_journal (
                action_key TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                step INTEGER NOT NULL,
                call_id TEXT NOT NULL,
                tool_name TEXT NOT NULL,
                arguments_json TEXT NOT NULL,
                idempotency_class TEXT NOT NULL,
                status TEXT NOT NULL,
                result_json TEXT,
                note TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_action_journal_run
                ON action_journal(run_id, step);
            """
        )
        self._conn.commit()

    @staticmethod
    def make_action_key(run_id: str, step: int, call: ToolCall) -> str:
        """Deterministic idempotency key for one tool call within a run step."""
        return f"{run_id}:s{step}:{call.id}"

    # ------------------------------------------------------------------
    # StateCheckpointStore Protocol methods
    # ------------------------------------------------------------------

    async def save(self, run_id: str, state: dict[str, Any]) -> None:
        model = AgentState.model_validate(state)
        self.save_state(model)

    async def load(self, run_id: str) -> dict[str, Any] | None:
        model = self.load_state(run_id)
        return model.model_dump(mode="json") if model is not None else None

    # ------------------------------------------------------------------
    # Typed checkpoint persistence
    # ------------------------------------------------------------------

    def save_state(self, state: AgentState) -> None:
        state.updated_at = _utc_now_iso()
        state.total_tokens = state.usage.total_tokens
        payload = state.model_dump_json()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO checkpoints(run_id, task, step, status, total_tokens, state_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    task = excluded.task,
                    step = excluded.step,
                    status = excluded.status,
                    total_tokens = excluded.total_tokens,
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (
                    state.run_id,
                    state.task,
                    state.step,
                    state.status,
                    state.total_tokens,
                    payload,
                    state.updated_at,
                ),
            )

    def load_state(self, run_id: str) -> AgentState | None:
        row = self._conn.execute(
            "SELECT state_json FROM checkpoints WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            return None
        return AgentState.model_validate_json(row["state_json"])

    def list_runs(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT run_id, task, step, status, total_tokens, updated_at FROM checkpoints ORDER BY updated_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # WAL Action Journal for crash-safe idempotency
    # ------------------------------------------------------------------

    def _row_to_action(self, row: sqlite3.Row) -> ActionJournalRecord:
        result_raw = row["result_json"]
        result = ToolResult.model_validate_json(result_raw) if result_raw else None
        return ActionJournalRecord(
            action_key=row["action_key"],
            run_id=row["run_id"],
            step=int(row["step"]),
            call_id=row["call_id"],
            tool_name=row["tool_name"],
            arguments=json.loads(row["arguments_json"] or "{}"),
            idempotency_class=ToolIdempotency(row["idempotency_class"]),
            status=ActionJournalStatus(row["status"]),
            result=result,
            note=row["note"],
            updated_at=row["updated_at"],
        )

    def get_action(self, action_key: str) -> ActionJournalRecord | None:
        row = self._conn.execute(
            "SELECT * FROM action_journal WHERE action_key = ?",
            (action_key,),
        ).fetchone()
        return self._row_to_action(row) if row else None

    def begin_action(
        self,
        action_key: str,
        *,
        run_id: str,
        step: int,
        call: ToolCall,
    ) -> ActionJournalRecord:
        """Persist an ``in_flight`` WAL record BEFORE executing a tool."""
        idem = classify_tool_idempotency(call, self.idempotency_overrides)
        now = _utc_now_iso()
        args_json = json.dumps(call.arguments, ensure_ascii=False, sort_keys=True)
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO action_journal(
                    action_key, run_id, step, call_id, tool_name, arguments_json,
                    idempotency_class, status, result_json, note, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)
                ON CONFLICT(action_key) DO UPDATE SET
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                (
                    action_key,
                    run_id,
                    step,
                    call.id,
                    call.name,
                    args_json,
                    idem.value,
                    ActionJournalStatus.IN_FLIGHT.value,
                    now,
                ),
            )
        return ActionJournalRecord(
            action_key=action_key,
            run_id=run_id,
            step=step,
            call_id=call.id,
            tool_name=call.name,
            arguments=dict(call.arguments),
            idempotency_class=idem,
            status=ActionJournalStatus.IN_FLIGHT,
            updated_at=now,
        )

    def commit_action(self, action_key: str, result: ToolResult) -> None:
        """Durably commit the tool's ``ToolResult`` right after execution."""
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE action_journal
                SET status = ?, result_json = ?, updated_at = ?
                WHERE action_key = ?
                """,
                (
                    ActionJournalStatus.COMMITTED.value,
                    result.model_dump_json(),
                    now,
                    action_key,
                ),
            )

    def mark_reconciled(self, action_key: str, result: ToolResult, *, note: str) -> None:
        """Mark an ambiguous in-flight action as reconciled (already applied externally)."""
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE action_journal
                SET status = ?, result_json = ?, note = ?, updated_at = ?
                WHERE action_key = ?
                """,
                (
                    ActionJournalStatus.RECONCILED_SKIPPED.value,
                    result.model_dump_json(),
                    note,
                    now,
                    action_key,
                ),
            )

    def list_actions(self, run_id: str) -> list[ActionJournalRecord]:
        rows = self._conn.execute(
            "SELECT * FROM action_journal WHERE run_id = ? ORDER BY step ASC, updated_at ASC",
            (run_id,),
        ).fetchall()
        return [self._row_to_action(r) for r in rows]

    async def resolve_inflight(self, record: ActionJournalRecord) -> ReconcileDecision:
        """Decide how to recover an ``in_flight`` action left behind by a prior crash."""
        if record.idempotency_class == ToolIdempotency.READ_ONLY:
            return ReconcileDecision.REPLAY
        if self.reconcile_handler is None:
            return ReconcileDecision.ABORT
        decision = self.reconcile_handler(record)
        if hasattr(decision, "__await__"):
            decision = await decision  # type: ignore[misc]
        return ReconcileDecision(decision) if isinstance(decision, str) else decision
