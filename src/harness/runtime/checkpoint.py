"""Step-level state persistence, WAL action journal, and idempotent crash recovery (H-05 & H-08).

Supports:
1. Tool-declared idempotency classes (``READ_ONLY``, ``IDEMPOTENT_WRITE``, ``NON_IDEMPOTENT``).
2. Write-Ahead Log (``IN_FLIGHT -> COMMITTED | RECONCILED_SKIPPED``) in SQLite ``action_journal``.
3. Three-state external business state reconciliation (``ExternalExecutionState``):
   - ``ALLOW_REPLAY``: verified NOT applied externally -> safe to replay.
   - ``ALREADY_APPLIED``: verified ALREADY applied externally -> recover business result & skip duplicate execution.
   - ``UNKNOWN``: external state cannot be verified -> pause with ``RecoveryConflictError`` instead of blind replay.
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
from harness.tools.base import ToolIdempotency, ToolResult


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class ActionJournalStatus(StrEnum):
    """Write-Ahead Log lifecycle for a single tool action."""

    IN_FLIGHT = "in_flight"
    COMMITTED = "committed"
    RECONCILED_SKIPPED = "reconciled_skipped"


class ExternalExecutionState(StrEnum):
    """Three-state external business-state reconciliation outcome (H-08)."""

    ALLOW_REPLAY = "allow_replay"
    ALREADY_APPLIED = "already_applied"
    UNKNOWN = "unknown"


class ReconcileDecision(StrEnum):
    """Backward-compatible legacy decision enum mapped to ``ExternalExecutionState``."""

    SKIP_ALREADY_APPLIED = "skip_already_applied"
    REPLAY = "replay"
    ABORT = "abort"


class ReconciliationOutcome(BaseModel):
    """Structured external state verification result with optional recovered ToolResult (H-08)."""

    state: ExternalExecutionState
    recovered_result: ToolResult | None = None
    note: str = ""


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
    *,
    tool: Any | None = None,
) -> ToolIdempotency:
    """Classify a tool call's replay safety using overrides -> tool declaration -> fallback table."""
    if overrides and call.name in overrides:
        return overrides[call.name]
    if tool is not None and hasattr(tool, "get_idempotency"):
        return tool.get_idempotency(call.arguments)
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
    external_state: ExternalExecutionState | None = None
    replay_count: int = 0
    note: str | None = None
    updated_at: str = Field(default_factory=_utc_now_iso)


ReconcileHandler = Callable[
    [ActionJournalRecord],
    Awaitable[ReconciliationOutcome | ReconcileDecision | ExternalExecutionState | str]
    | ReconciliationOutcome
    | ReconcileDecision
    | ExternalExecutionState
    | str,
]


def normalize_reconciliation(raw: Any) -> ReconciliationOutcome:
    if isinstance(raw, ReconciliationOutcome):
        return raw
    if isinstance(raw, ExternalExecutionState):
        return ReconciliationOutcome(state=raw)
    if isinstance(raw, ReconcileDecision):
        mapping = {
            ReconcileDecision.REPLAY: ExternalExecutionState.ALLOW_REPLAY,
            ReconcileDecision.SKIP_ALREADY_APPLIED: ExternalExecutionState.ALREADY_APPLIED,
            ReconcileDecision.ABORT: ExternalExecutionState.UNKNOWN,
        }
        return ReconciliationOutcome(state=mapping[raw])
    if isinstance(raw, dict):
        state_val = str(raw.get("state") or "unknown").lower()
        state = ExternalExecutionState(state_val)
        rec_res: ToolResult | None = None
        if raw.get("recovered_result") is not None:
            rr = raw["recovered_result"]
            rec_res = rr if isinstance(rr, ToolResult) else ToolResult.model_validate(rr)
        elif state == ExternalExecutionState.ALREADY_APPLIED and raw.get("output") is not None:
            rec_res = ToolResult(ok=True, output=str(raw["output"]))
        return ReconciliationOutcome(
            state=state,
            recovered_result=rec_res,
            note=str(raw.get("note") or ""),
        )
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in {e.value for e in ExternalExecutionState}:
            return ReconciliationOutcome(state=ExternalExecutionState(low))
        if low in {d.value for d in ReconcileDecision}:
            return normalize_reconciliation(ReconcileDecision(low))
    return ReconciliationOutcome(
        state=ExternalExecutionState.UNKNOWN,
        note=f"Unrecognized reconciliation return value: {raw!r}",
    )


class SQLiteCheckpointStore:
    """Transactional SQLite store for ``AgentState`` checkpoints and WAL ``action_journal``.

    Implements ``StateCheckpointStore`` and ``ActionJournalStore`` Protocols (H-09).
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
                external_state TEXT,
                replay_count INTEGER NOT NULL DEFAULT 0,
                note TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_action_journal_run
                ON action_journal(run_id, step);
            """
        )
        # Forward-compatible migration for existing DBs created before H-08 columns
        cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(action_journal)").fetchall()
        }
        if "external_state" not in cols:
            self._conn.execute("ALTER TABLE action_journal ADD COLUMN external_state TEXT")
        if "replay_count" not in cols:
            self._conn.execute("ALTER TABLE action_journal ADD COLUMN replay_count INTEGER NOT NULL DEFAULT 0")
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
    # WAL Action Journal for crash-safe idempotency (H-08)
    # ------------------------------------------------------------------

    def _row_to_action(self, row: sqlite3.Row) -> ActionJournalRecord:
        result_raw = row["result_json"]
        result = ToolResult.model_validate_json(result_raw) if result_raw else None
        ext_raw = row["external_state"]
        ext_state = ExternalExecutionState(ext_raw) if ext_raw else None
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
            external_state=ext_state,
            replay_count=int(row["replay_count"] or 0),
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
        idempotency_class: ToolIdempotency | None = None,
    ) -> ActionJournalRecord:
        """Persist an ``in_flight`` WAL record BEFORE executing a tool."""
        idem = idempotency_class or classify_tool_idempotency(call, self.idempotency_overrides)
        now = _utc_now_iso()
        args_json = json.dumps(call.arguments, ensure_ascii=False, sort_keys=True)
        existing = self.get_action(action_key)
        replay_count = (existing.replay_count + 1) if existing is not None else 0

        with self._conn:
            self._conn.execute(
                """
                INSERT INTO action_journal(
                    action_key, run_id, step, call_id, tool_name, arguments_json,
                    idempotency_class, status, result_json, external_state, replay_count, note, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, NULL, ?)
                ON CONFLICT(action_key) DO UPDATE SET
                    idempotency_class = excluded.idempotency_class,
                    status = excluded.status,
                    replay_count = excluded.replay_count,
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
                    replay_count,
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
            replay_count=replay_count,
            updated_at=now,
        )

    def commit_action(self, action_key: str, result: ToolResult) -> None:
        """Durably commit the tool's ``ToolResult`` right after execution."""
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE action_journal
                SET status = ?, result_json = ?, external_state = ?, updated_at = ?
                WHERE action_key = ?
                """,
                (
                    ActionJournalStatus.COMMITTED.value,
                    result.model_dump_json(),
                    ExternalExecutionState.ALREADY_APPLIED.value,
                    now,
                    action_key,
                ),
            )

    def mark_reconciled(self, action_key: str, result: ToolResult, *, note: str) -> None:
        """Mark an ambiguous in-flight action as reconciled with recovered ``ToolResult``."""
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE action_journal
                SET status = ?, result_json = ?, external_state = ?, note = ?, updated_at = ?
                WHERE action_key = ?
                """,
                (
                    ActionJournalStatus.RECONCILED_SKIPPED.value,
                    result.model_dump_json(),
                    ExternalExecutionState.ALREADY_APPLIED.value,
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

    async def resolve_inflight(
        self,
        record: ActionJournalRecord,
        *,
        tool: Any | None = None,
    ) -> ReconciliationOutcome:
        """Resolve an ``in_flight`` action into ALLOW_REPLAY, ALREADY_APPLIED, or UNKNOWN (H-08)."""
        if record.idempotency_class == ToolIdempotency.READ_ONLY:
            return ReconciliationOutcome(
                state=ExternalExecutionState.ALLOW_REPLAY,
                note="Read-only tool is safely replayable.",
            )

        # 1. Prefer explicit external business-state reconcile_handler if configured
        if self.reconcile_handler is not None:
            raw = self.reconcile_handler(record)
            if hasattr(raw, "__await__"):
                raw = await raw  # type: ignore[misc]
            return normalize_reconciliation(raw)

        # 2. Otherwise consult tool's built-in external state verifier (e.g., WriteFileTool)
        if tool is not None and hasattr(tool, "reconcile_inflight"):
            raw = tool.reconcile_inflight(record.arguments)
            if hasattr(raw, "__await__"):
                raw = await raw
            return normalize_reconciliation(raw)

        # 3. Idempotent writes are safe to replay when no external verifier overrides
        if record.idempotency_class == ToolIdempotency.IDEMPOTENT_WRITE:
            return ReconciliationOutcome(
                state=ExternalExecutionState.ALLOW_REPLAY,
                note=f"Idempotent write tool '{record.tool_name}' is safe to replay.",
            )

        # 4. Fail closed for unverified non-idempotent operations
        return ReconciliationOutcome(
            state=ExternalExecutionState.UNKNOWN,
            note=f"External state for {record.idempotency_class.value} tool '{record.tool_name}' is unknown.",
        )
