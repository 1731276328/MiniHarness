"""Event bus, CompositeTraceSink, SSEQueueTraceSink, InteractiveGate, and observable adapters.

All adapters integrate with ``src/harness/`` purely through its public Protocols
and callback hooks without modifying core runtime semantics.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from harness.interfaces import MemoryStore, SkillProvider
from harness.messages import Message, ModelResponse, ToolCall
from harness.runtime.checkpoint import ActionJournalRecord, ReconcileDecision
from harness.runtime.policy import ToolPermissionPolicy
from harness.runtime.recovery import ExecutionLoopDetector
from harness.state import RunResult
from harness.tools.base import ToolResult
from harness.tracing.events import EventType, TraceEvent
from harness.tracing.redactor import TraceRedactor
from server.schemas import PendingInteraction


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class SSEEventBus:
    """In-memory per-run pub/sub broker pushing structured SSE messages."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[dict[str, Any] | None]]] = {}
        self._history: dict[str, list[dict[str, Any]]] = {}
        self._live_models: dict[str, dict[str, Any]] = {}

    def publish(self, run_id: str, event_name: str, data: dict[str, Any], *, remember: bool = True) -> None:
        envelope = {
            "event": event_name,
            "data": data,
            "timestamp": _utc_now_iso(),
        }
        if remember:
            self._history.setdefault(run_id, []).append(envelope)
        for queue in list(self._subscribers.get(run_id, ())):
            try:
                queue.put_nowait(envelope)
            except asyncio.QueueFull:
                pass

    def live_model(self, run_id: str) -> dict[str, Any] | None:
        snapshot = self._live_models.get(run_id)
        return dict(snapshot) if snapshot is not None else None

    def clear_live_model(self, run_id: str) -> None:
        self._live_models.pop(run_id, None)

    def publish_model(self, run_id: str, event: str, snapshot: dict[str, Any]) -> None:
        if event == "model.reset":
            current = self._live_models.get(run_id)
            if current and current["attempt_id"] == snapshot["attempt_id"]:
                self.clear_live_model(run_id)
        elif event == "model.start":
            self._live_models[run_id] = dict(snapshot)
        else:
            current = self._live_models.get(run_id)
            if current is not None and current["attempt_id"] == snapshot["attempt_id"]:
                self._live_models[run_id] = {**current, **snapshot}
            else:
                self._live_models[run_id] = dict(snapshot)
        # Transient snapshots are not appended to persistent traces or history.
        self.publish(run_id, event, snapshot, remember=False)

    def close_run(self, run_id: str) -> None:
        """Signal active SSE streams for ``run_id`` to end cleanly."""
        self.clear_live_model(run_id)
        for queue in list(self._subscribers.get(run_id, ())):
            try:
                queue.put_nowait(None)
            except asyncio.QueueFull:
                pass

    def subscribe(self, run_id: str) -> asyncio.Queue[dict[str, Any] | None]:
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=2048)
        self._subscribers.setdefault(run_id, set()).add(queue)
        return queue

    def unsubscribe(self, run_id: str, queue: asyncio.Queue[dict[str, Any] | None]) -> None:
        subs = self._subscribers.get(run_id)
        if subs is not None:
            subs.discard(queue)
            if not subs:
                self._subscribers.pop(run_id, None)

    def clear_history(self, run_id: str) -> None:
        self._history.pop(run_id, None)
        self.clear_live_model(run_id)


def format_sse(event_name: str, payload: dict[str, Any]) -> str:
    """Format a single Server-Sent Events frame."""
    encoded = json.dumps(payload, ensure_ascii=False)
    return f"event: {event_name}\ndata: {encoded}\n\n"


class SSEQueueTraceSink:
    """Implements ``harness.interfaces.TraceSink`` and publishes ``TraceEvent`` records to SSE."""

    def __init__(
        self,
        bus: SSEEventBus,
        *,
        redactor: TraceRedactor | None = None,
        on_event: Callable[[TraceEvent], None] | None = None,
        on_after_model_response: Callable[[str, int, list[Message], list[dict[str, Any]], ModelResponse], None]
        | None = None,
        on_after_tool_result: Callable[[str, int, ToolCall, ToolResult], None] | None = None,
    ) -> None:
        self._bus = bus
        self._redactor = redactor or TraceRedactor()
        self._on_event = on_event
        self._on_after_model_response = on_after_model_response
        self._on_after_tool_result = on_after_tool_result
        self._run_start_perf: dict[str, float] = {}

    def _serialize_messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        serialized: list[dict[str, Any]] = []
        for msg in messages:
            dumped = msg.model_dump(mode="json", exclude_none=True)
            if msg.metadata:
                dumped["metadata"] = dict(msg.metadata)
            serialized.append(dumped)
        return self._redactor.redact_value(serialized)

    def _publish(self, event: TraceEvent) -> None:
        if event.event in (EventType.MODEL_GENERATE, EventType.RUN_END, EventType.RUN_START):
            self._bus.clear_live_model(event.run_id)
        if self._on_event is not None:
            self._on_event(event)
        payload = event.model_dump(mode="json", exclude_none=True)
        self._bus.publish(event.run_id, "trace", payload)

    def on_run_start(
        self,
        run_id: str,
        task: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self._run_start_perf[run_id] = time.perf_counter()
        self._publish(
            TraceEvent(
                run_id=run_id,
                step=0,
                event=EventType.RUN_START,
                status="running",
                task=self._redactor.redact_text(task),
                metadata=self._redactor.redact_value(metadata) if metadata else None,
            )
        )

    def on_step_start(self, run_id: str, step: int) -> None:
        self._publish(
            TraceEvent(
                run_id=run_id,
                step=step,
                event=EventType.STEP_START,
                status="started",
            )
        )

    def on_model_response(
        self,
        run_id: str,
        step: int,
        messages: list[Message],
        tools: list[dict[str, Any]],
        response: ModelResponse,
    ) -> None:
        raw_tool_calls = [tc.model_dump(mode="json") for tc in response.tool_calls]
        self._publish(
            TraceEvent(
                run_id=run_id,
                step=step,
                event=EventType.MODEL_GENERATE,
                status="success",
                duration_ms=response.latency_ms,
                model=response.model,
                finish_reason=response.finish_reason.value,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                cached_tokens=response.cached_tokens,
                total_tokens=response.usage.total_tokens,
                metadata={"usage_estimated": True} if response.usage_estimated else None,
                messages=self._serialize_messages(messages),
                tools=self._redactor.redact_value(tools),
                content=self._redactor.redact_text(response.content)
                if response.content is not None
                else None,
                tool_calls=self._redactor.redact_value(raw_tool_calls)
                if raw_tool_calls
                else None,
            )
        )
        if self._on_after_model_response is not None:
            self._on_after_model_response(run_id, step, messages, tools, response)

    def on_tool_call(self, run_id: str, step: int, call: ToolCall) -> None:
        self._publish(
            TraceEvent(
                run_id=run_id,
                step=step,
                event=EventType.TOOL_CALL,
                status="invoked",
                call_id=call.id,
                tool=call.name,
                arguments=self._redactor.redact_value(call.arguments),
                error=self._redactor.redact_text(call.parse_error)
                if call.parse_error
                else None,
            )
        )

    def on_tool_result(
        self,
        run_id: str,
        step: int,
        call: ToolCall,
        result: ToolResult,
    ) -> None:
        self._publish(
            TraceEvent(
                run_id=run_id,
                step=step,
                event=EventType.TOOL_EXECUTE,
                status="success" if result.ok else "error",
                call_id=call.id,
                tool=call.name,
                arguments=self._redactor.redact_value(call.arguments),
                result=self._redactor.redact_text(result.output) if result.output else None,
                error=self._redactor.redact_text(result.error) if result.error else None,
                duration_ms=result.duration_ms,
                metadata=self._redactor.redact_value(result.metadata) if result.metadata else None,
            )
        )
        if self._on_after_tool_result is not None:
            self._on_after_tool_result(run_id, step, call, result)

    def on_context_modify(self, run_id: str, step: int, info: dict[str, Any]) -> None:
        self._publish(
            TraceEvent(
                run_id=run_id,
                step=step,
                event=EventType.CONTEXT_MODIFY,
                status=str(info.get("strategy") or "compacted"),
                input_tokens=info.get("tokens_after"),
                metadata=self._redactor.redact_value(info),
            )
        )

    def on_error(self, run_id: str, step: int, error: Exception) -> None:
        self._publish(
            TraceEvent(
                run_id=run_id,
                step=step,
                event=EventType.ERROR,
                status="error",
                error_type=type(error).__name__,
                error=self._redactor.redact_text(str(error)),
            )
        )

    def on_run_end(self, run_id: str, result: RunResult) -> None:
        start_perf = self._run_start_perf.pop(run_id, None)
        wall_ms = (
            round((time.perf_counter() - start_perf) * 1000.0, 2)
            if start_perf is not None
            else None
        )
        self._publish(
            TraceEvent(
                run_id=run_id,
                step=result.steps,
                event=EventType.RUN_END,
                status=result.status.value,
                duration_ms=wall_ms,
                input_tokens=result.usage.input_tokens,
                output_tokens=result.usage.output_tokens,
                cached_tokens=result.usage.cached_tokens,
                total_tokens=result.usage.total_tokens,
                total_steps=result.steps,
                tool_calls_count=result.tool_calls_count,
                output=self._redactor.redact_text(result.output)
                if result.output is not None
                else None,
            )
        )


class CompositeTraceSink:
    """Fan-out ``TraceSink`` dispatching identically to JSONL recorder and SSE stream."""

    def __init__(self, sinks: list[Any]) -> None:
        self._sinks = list(sinks)

    def on_run_start(
        self,
        run_id: str,
        task: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        for sink in self._sinks:
            sink.on_run_start(run_id, task, metadata)

    def on_step_start(self, run_id: str, step: int) -> None:
        for sink in self._sinks:
            sink.on_step_start(run_id, step)

    def on_model_response(
        self,
        run_id: str,
        step: int,
        messages: list[Message],
        tools: list[dict[str, Any]],
        response: ModelResponse,
    ) -> None:
        for sink in self._sinks:
            sink.on_model_response(run_id, step, messages, tools, response)

    def on_tool_call(self, run_id: str, step: int, call: ToolCall) -> None:
        for sink in self._sinks:
            sink.on_tool_call(run_id, step, call)

    def on_tool_result(
        self,
        run_id: str,
        step: int,
        call: ToolCall,
        result: ToolResult,
    ) -> None:
        for sink in self._sinks:
            sink.on_tool_result(run_id, step, call, result)

    def on_context_modify(self, run_id: str, step: int, info: dict[str, Any]) -> None:
        for sink in self._sinks:
            if hasattr(sink, "on_context_modify"):
                sink.on_context_modify(run_id, step, info)

    def on_error(self, run_id: str, step: int, error: Exception) -> None:
        for sink in self._sinks:
            sink.on_error(run_id, step, error)

    def on_run_end(self, run_id: str, result: RunResult) -> None:
        for sink in self._sinks:
            sink.on_run_end(run_id, result)


class InteractiveGate:
    """Async Future registry closing the human-in-the-loop approval and WAL reconciliation loops.

    Injects directly into ``ToolPermissionPolicy(approval_handler=...)`` and
    ``SQLiteCheckpointStore(reconcile_handler=...)``.
    """

    def __init__(self, bus: SSEEventBus) -> None:
        self._bus = bus
        self._futures: dict[str, asyncio.Future[Any]] = {}
        self._pending: dict[str, PendingInteraction] = {}
        self._workspace_allowed: dict[str, set[str]] = {}

    def pending_for_run(self, run_id: str) -> list[PendingInteraction]:
        return [item for item in self._pending.values() if item.run_id == run_id]

    def has_pending(self, run_id: str) -> bool:
        return any(item.run_id == run_id for item in self._pending.values())

    def make_approval_handler(
        self,
        run_id: str,
        *,
        workspace: str,
        sandbox_backend: str,
        policy: ToolPermissionPolicy,
    ) -> Callable[[ToolCall], Any]:
        """Build an async ``approval_handler`` compatible with ``ToolPermissionPolicy``."""

        async def _approval_handler(call: ToolCall) -> bool:
            external = call.name.startswith("mcp__") or call.name in {"web_search", "web_fetch", "download_file"}
            allowed_set = self._workspace_allowed.get(workspace, set())
            if not external and call.name in allowed_set:
                return True

            loop = asyncio.get_running_loop()
            request_id = f"apr_{uuid4().hex[:10]}"
            future: asyncio.Future[str] = loop.create_future()
            interaction = PendingInteraction(
                request_id=request_id,
                run_id=run_id,
                kind="approval",
                created_at=_utc_now_iso(),
                payload={
                    "tool_name": call.name,
                    "call_id": call.id,
                    "arguments": dict(call.arguments),
                    "workspace": workspace,
                    "sandbox_backend": "mcp" if call.name.startswith("mcp__") else "network" if external else sandbox_backend,
                },
            )
            self._futures[request_id] = future
            self._pending[request_id] = interaction
            self._bus.publish(run_id, "approval.request", interaction.model_dump(mode="json"))

            try:
                decision = await future
            finally:
                self._futures.pop(request_id, None)
                self._pending.pop(request_id, None)

            if decision == "allow_workspace":
                if not external:
                    self._workspace_allowed.setdefault(workspace, set()).add(call.name)
                    policy.approval_required_tools.discard(call.name)
                approved = True
            elif decision == "allow_once":
                approved = True
            else:
                approved = False

            self._bus.publish(
                run_id,
                "approval.resolved",
                {
                    "request_id": request_id,
                    "run_id": run_id,
                    "tool_name": call.name,
                    "decision": decision,
                    "approved": approved,
                },
            )
            return approved

        return _approval_handler

    def make_reconcile_handler(self, run_id: str) -> Callable[[ActionJournalRecord], Any]:
        """Build an async ``reconcile_handler`` compatible with ``SQLiteCheckpointStore``."""

        async def _reconcile_handler(record: ActionJournalRecord) -> ReconcileDecision:
            loop = asyncio.get_running_loop()
            request_id = f"rec_{uuid4().hex[:10]}"
            future: asyncio.Future[str] = loop.create_future()
            interaction = PendingInteraction(
                request_id=request_id,
                run_id=run_id,
                kind="reconcile",
                created_at=_utc_now_iso(),
                payload={
                    "record": record.model_dump(mode="json"),
                },
            )
            self._futures[request_id] = future
            self._pending[request_id] = interaction
            self._bus.publish(run_id, "reconcile.request", interaction.model_dump(mode="json"))

            try:
                raw_decision = await future
            finally:
                self._futures.pop(request_id, None)
                self._pending.pop(request_id, None)

            decision = ReconcileDecision(raw_decision)
            self._bus.publish(
                run_id,
                "reconcile.resolved",
                {
                    "request_id": request_id,
                    "run_id": run_id,
                    "action_key": record.action_key,
                    "decision": decision.value,
                },
            )
            return decision

        return _reconcile_handler

    def resolve(self, run_id: str, request_id: str, *, kind: str, decision: str) -> PendingInteraction:
        """Resolve an awaiting Future from ``POST /api/runs/{run_id}/decision``."""
        interaction = self._pending.get(request_id)
        if interaction is None or interaction.run_id != run_id:
            raise KeyError(f"No pending interaction '{request_id}' for run '{run_id}'.")
        if interaction.kind != kind:
            raise ValueError(
                f"Interaction '{request_id}' expects kind='{interaction.kind}', got '{kind}'."
            )

        if kind == "approval":
            if decision not in ("deny", "allow_once", "allow_workspace"):
                raise ValueError(f"Invalid approval decision: {decision!r}")
        elif kind == "reconcile":
            # Validate enum value eagerly
            ReconcileDecision(decision)
        else:
            raise ValueError(f"Unsupported interaction kind: {kind!r}")

        future = self._futures.get(request_id)
        if future is not None and not future.done():
            future.set_result(decision)
        return interaction

    def cancel_run(self, run_id: str) -> None:
        """Unblock any pending Futures when a run is manually stopped."""
        for req_id, interaction in list(self._pending.items()):
            if interaction.run_id != run_id:
                continue
            future = self._futures.pop(req_id, None)
            self._pending.pop(req_id, None)
            if future is not None and not future.done():
                if interaction.kind == "approval":
                    future.set_result("deny")
                else:
                    future.set_result(ReconcileDecision.ABORT.value)


class ObservableMemoryStore:
    """Zero-intrusion ``MemoryStore`` wrapper emitting ``memory.injected`` events."""

    def __init__(
        self,
        inner: MemoryStore,
        *,
        run_id: str,
        on_retrieved: Callable[[str, list[dict[str, Any]]], None],
    ) -> None:
        self._inner = inner
        self._run_id = run_id
        self._on_retrieved = on_retrieved

    async def retrieve(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        items = await self._inner.retrieve(query, limit=limit)
        if items:
            self._on_retrieved(self._run_id, items)
        return items

    async def write(self, entry: dict[str, Any]) -> str:
        return await self._inner.write(entry)


class ObservableSkillProvider:
    """Zero-intrusion ``SkillProvider`` wrapper filtering disabled skills & emitting discovery events."""

    def __init__(
        self,
        inner: SkillProvider,
        *,
        run_id: str,
        disabled_skills: set[str],
        on_discovered: Callable[[str, list[dict[str, Any]]], None],
    ) -> None:
        self._inner = inner
        self._run_id = run_id
        self._disabled_skills = set(disabled_skills)
        self._on_discovered = on_discovered

    async def discover(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        raw = await self._inner.discover(query, limit=max(limit * 2, limit + len(self._disabled_skills)))
        filtered = [s for s in raw if s.get("name") not in self._disabled_skills][:limit]
        if filtered:
            self._on_discovered(self._run_id, filtered)
        return filtered

    async def load(self, skill_name: str) -> str:
        if skill_name in self._disabled_skills:
            raise KeyError(f"Skill '{skill_name}' is currently disabled.")
        return await self._inner.load(skill_name)


class ObservableLoopDetector(ExecutionLoopDetector):
    """Subclass of ``ExecutionLoopDetector`` emitting SSE loop-intervention alerts."""

    def __init__(
        self,
        *,
        run_id: str,
        on_directive: Callable[[str, int, str, int, bool], None],
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._run_id = run_id
        self._on_directive = on_directive

    def observe(self, step: int, call: ToolCall, result: ToolResult) -> str | None:
        directive = super().observe(step, call, result)
        if directive is not None:
            self._on_directive(
                self._run_id,
                step,
                directive,
                self.intervention_count,
                self.should_abort,
            )
        return directive
