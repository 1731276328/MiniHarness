"""JSONL Trace Recorder implementing ``TraceSink`` (Phase 2)."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from harness.messages import Message, ModelResponse, ToolCall
from harness.state import RunResult
from harness.tools.base import ToolResult
from harness.tracing.events import EventType, TraceEvent, TraceSummary
from harness.tracing.redactor import TraceRedactor


class JSONLTraceRecorder:
    """Records structured Agent execution traces to JSONL files with redaction.

    Satisfies the ``harness.interfaces.TraceSink`` Protocol defined in Phase 1.
    """

    def __init__(
        self,
        output_dir: Path | str | None = None,
        *,
        file_path: Path | str | None = None,
        redactor: TraceRedactor | None = None,
        include_tool_schemas: bool = True,
        include_messages: bool = True,
    ) -> None:
        if output_dir is None and file_path is None:
            raise ValueError("Provide either 'output_dir' or 'file_path'.")
        self._output_dir = Path(output_dir) if output_dir is not None else None
        self._fixed_file_path = Path(file_path) if file_path is not None else None
        self._redactor = redactor or TraceRedactor()
        self._include_tool_schemas = include_tool_schemas
        self._include_messages = include_messages

        self._run_files: dict[str, Path] = {}
        self._run_start_perf: dict[str, float] = {}
        self._events: list[TraceEvent] = []

    @property
    def events(self) -> list[TraceEvent]:
        """In-memory view of events recorded by this recorder instance."""
        return list(self._events)

    def trace_path_for(self, run_id: str) -> Path:
        """Resolve and return the JSONL file path for ``run_id``."""
        if run_id in self._run_files:
            return self._run_files[run_id]
        if self._fixed_file_path is not None:
            path = self._fixed_file_path
        else:
            assert self._output_dir is not None
            safe_id = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in run_id)
            path = self._output_dir / f"{safe_id}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        self._run_files[run_id] = path
        return path

    def _emit(self, event: TraceEvent) -> None:
        self._events.append(event)
        path = self.trace_path_for(event.run_id)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(event.to_jsonl() + "\n")
            fh.flush()

    def _serialize_messages(self, messages: list[Message]) -> list[dict[str, Any]]:
        serialized = [m.model_dump(mode="json", exclude_none=True) for m in messages]
        return self._redactor.redact_value(serialized)

    # ------------------------------------------------------------------
    # TraceSink Protocol methods
    # ------------------------------------------------------------------

    def on_run_start(
        self,
        run_id: str,
        task: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self._run_start_perf[run_id] = time.perf_counter()
        self._emit(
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
        self._emit(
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
        raw_tool_calls = [
            tc.model_dump(mode="json") for tc in response.tool_calls
        ]
        self._emit(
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
                messages=self._serialize_messages(messages) if self._include_messages else None,
                tools=self._redactor.redact_value(tools) if self._include_tool_schemas else None,
                content=self._redactor.redact_text(response.content) if response.content is not None else None,
                tool_calls=self._redactor.redact_value(raw_tool_calls) if raw_tool_calls else None,
            )
        )

    def on_tool_call(self, run_id: str, step: int, call: ToolCall) -> None:
        self._emit(
            TraceEvent(
                run_id=run_id,
                step=step,
                event=EventType.TOOL_CALL,
                status="invoked",
                call_id=call.id,
                tool=call.name,
                arguments=self._redactor.redact_value(call.arguments),
                error=self._redactor.redact_text(call.parse_error) if call.parse_error else None,
            )
        )

    def on_tool_result(
        self,
        run_id: str,
        step: int,
        call: ToolCall,
        result: ToolResult,
    ) -> None:
        self._emit(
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

    def on_context_modify(
        self,
        run_id: str,
        step: int,
        info: dict[str, Any],
    ) -> None:
        """Record a Phase 3 context compaction / budget modification event."""
        self._emit(
            TraceEvent(
                run_id=run_id,
                step=step,
                event=EventType.CONTEXT_MODIFY,
                status=str(info.get("strategy") or "compacted"),
                input_tokens=info.get("tokens_after"),
                metadata=self._redactor.redact_value(info),
            )
        )

    def on_recovery(
        self,
        run_id: str,
        step: int,
        info: dict[str, Any],
    ) -> None:
        """Record a structured exception recovery / retry / loop-intervention event (H-10)."""
        delay_s = info.get("delay_seconds")
        duration_ms = round(float(delay_s) * 1000.0, 2) if isinstance(delay_s, (int, float)) and delay_s > 0 else None
        self._emit(
            TraceEvent(
                run_id=run_id,
                step=step,
                event=EventType.RECOVERY,
                status=str(info.get("outcome") or info.get("action") or "recovery"),
                duration_ms=duration_ms,
                error_type=str(info.get("error_type")) if info.get("error_type") else None,
                error=self._redactor.redact_text(str(info["error"])) if info.get("error") else None,
                metadata=self._redactor.redact_value(info),
            )
        )

    def on_error(self, run_id: str, step: int, error: Exception) -> None:
        self._emit(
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
        wall_ms = round((time.perf_counter() - start_perf) * 1000.0, 2) if start_perf is not None else None
        self._emit(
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
                output=self._redactor.redact_text(result.output) if result.output is not None else None,
            )
        )


def load_trace(path: Path | str) -> list[TraceEvent]:
    """Load structured ``TraceEvent`` records from a JSONL file."""
    file_path = Path(path)
    events: list[TraceEvent] = []
    with file_path.open("r", encoding="utf-8") as fh:
        for line_no, raw in enumerate(fh, start=1):
            stripped = raw.strip()
            if not stripped:
                continue
            try:
                data = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Malformed JSON on line {line_no} of {file_path}: {exc}") from exc
            events.append(TraceEvent.model_validate(data))
    return events


def _is_invalid_tool_error(error: str | None) -> bool:
    if not error:
        return False
    lower = error.lower()
    return any(
        marker in lower
        for marker in ("invalid arguments", "invalid json", "not found", "must be a json object")
    )


def summarize_trace(events: list[TraceEvent]) -> TraceSummary:
    """Compute summary metrics from a list of ``TraceEvent`` records."""
    if not events:
        return TraceSummary(run_id="unknown")

    run_id = events[0].run_id
    summary = TraceSummary(
        run_id=run_id,
        started_at=events[0].timestamp,
        ended_at=events[-1].timestamp,
    )

    max_step = 0
    for ev in events:
        max_step = max(max_step, ev.step)
        if ev.event == EventType.RUN_START:
            summary.task = ev.task or ""
            summary.status = ev.status or "running"
        elif ev.event == EventType.MODEL_GENERATE:
            summary.model_calls += 1
            summary.input_tokens += ev.input_tokens or 0
            summary.output_tokens += ev.output_tokens or 0
            summary.cached_tokens += ev.cached_tokens or 0
        elif ev.event == EventType.TOOL_EXECUTE:
            summary.tool_calls += 1
            if ev.status != "success":
                summary.failed_tool_calls += 1
                if _is_invalid_tool_error(ev.error):
                    summary.invalid_tool_calls += 1
        elif ev.event == EventType.RECOVERY:
            if ev.status == "recovered":
                summary.recoveries_succeeded += 1
            else:
                summary.recovery_attempts += 1
        elif ev.event == EventType.ERROR:
            summary.errors += 1
        elif ev.event == EventType.RUN_END:
            summary.status = ev.status or summary.status
            summary.final_output = ev.output
            if ev.total_steps is not None:
                max_step = max(max_step, ev.total_steps)
            if ev.duration_ms is not None:
                summary.wall_time_ms = ev.duration_ms
            if ev.input_tokens is not None:
                summary.input_tokens = ev.input_tokens
            if ev.output_tokens is not None:
                summary.output_tokens = ev.output_tokens
            if ev.cached_tokens is not None:
                summary.cached_tokens = ev.cached_tokens

    summary.steps = max_step
    summary.total_tokens = summary.input_tokens + summary.output_tokens

    # Fallback wall-time computation from timestamps if run.end lacked duration_ms
    if summary.wall_time_ms == 0.0 and len(events) >= 2:
        try:
            t0 = datetime.fromisoformat(events[0].timestamp)
            t1 = datetime.fromisoformat(events[-1].timestamp)
            summary.wall_time_ms = round(max((t1 - t0).total_seconds() * 1000.0, 0.0), 2)
        except ValueError:
            pass

    return summary
