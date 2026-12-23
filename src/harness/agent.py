"""General-purpose Agent Loop with optional Phases 2–5 harness extensions.

All runtime extensions (checkpoint store, action journal, recovery policy,
loop detector, context manager, trace sink) interact with ``Agent`` strictly
through structural ``Protocol`` contracts in ``harness.interfaces`` (H-09).
"""

from __future__ import annotations

import inspect
from typing import Any, Callable
from uuid import uuid4

from harness.config import AgentConfig
from harness.context.budget import TokenEstimator
from harness.exceptions import (
    BudgetExceededError,
    ContextBudgetExceededError,
    LoopAbortError,
    MaxStepsExceeded,
    RecoveryConflictError,
    ToolNotFoundError,
)
from harness.interfaces import (
    AbortableLoopDetector,
    ActionJournalStore,
    ContextManager,
    ContextTraceSink,
    ErrorRecoveryPolicy,
    LoopDetector,
    MemoryStore,
    ModelCallRecoveryPolicy,
    ObservableContextManager,
    RecoveryTraceSink,
    SkillProvider,
    StateCheckpointStore,
    StatefulComponent,
    TraceSink,
)
from harness.messages import FinishReason, Message, ModelResponse, Role, TokenUsage, ToolCall
from harness.models.base import BaseModelAdapter
from harness.runtime.checkpoint import (
    ActionJournalStatus,
    ExternalExecutionState,
    classify_tool_idempotency,
    normalize_reconciliation,
)
from harness.runtime.policy import RunBudgetGuard, ToolPermissionPolicy
from harness.state import AgentState, RunResult, RunStatus
from harness.tools.base import ToolResult
from harness.tools.registry import ToolRegistry


class Agent:
    """Framework-free Agent Loop supporting incremental Harness extensions.

    All extension hooks default to ``None`` so V0 (Phase 1 minimal loop) can be
    run identically alongside Phases 2–5 modules for controlled comparisons.
    """

    def __init__(
        self,
        model: BaseModelAdapter,
        registry: ToolRegistry,
        config: AgentConfig | None = None,
        *,
        trace_sink: TraceSink | None = None,
        context_manager: ContextManager | None = None,
        memory_store: MemoryStore | None = None,
        skill_provider: SkillProvider | None = None,
        memory_top_k: int = 5,
        skill_top_k: int = 3,
        recovery_policy: ErrorRecoveryPolicy | None = None,
        loop_detector: LoopDetector | None = None,
        checkpoint_store: StateCheckpointStore | None = None,
        permission_policy: ToolPermissionPolicy | None = None,
        budget_guard: RunBudgetGuard | None = None,
        model_stream_observer: Callable[[str, int, str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.model = model
        self.registry = registry
        self.config = config or AgentConfig()
        self._trace_sink = trace_sink
        self._context_manager = context_manager
        self._memory_store = memory_store
        self._skill_provider = skill_provider
        self._memory_top_k = memory_top_k
        self._skill_top_k = skill_top_k
        self._recovery_policy = recovery_policy
        self._loop_detector = loop_detector
        self._checkpoint_store = checkpoint_store
        self._permission_policy = permission_policy
        self._budget_guard = budget_guard
        self._model_stream_observer = model_stream_observer
        self._token_estimator = TokenEstimator()
        self.messages: list[Message] = []
        self.reset()

    def _emit_recovery(self, run_id: str, step: int, info: dict[str, Any]) -> None:
        """Emit a structured recovery event if the trace sink supports ``RecoveryTraceSink`` (H-10)."""
        if isinstance(self._trace_sink, RecoveryTraceSink):
            self._trace_sink.on_recovery(run_id, step, info)

    def _model_accepts_max_tokens(self) -> bool:
        try:
            sig = inspect.signature(self.model.generate)
            for param in sig.parameters.values():
                if param.name == "max_tokens" or param.kind == inspect.Parameter.VAR_KEYWORD:
                    return True
            return False
        except (TypeError, ValueError):
            return False

    async def _invoke_model(
        self,
        request_messages: list[Message],
        tools: list[dict],
        *,
        max_tokens: int | None,
        run_id: str,
        step: int,
    ) -> ModelResponse:
        # Only consumers opting into live events (desktop) use streaming.
        # Scripted adapters and existing benchmarks retain generate().
        stream = getattr(self.model, "generate_stream", None)
        observer = self._model_stream_observer
        if observer is not None and callable(stream):
            attempt_id = uuid4().hex
            observer(run_id, step, "model.start", {
                "attempt_id": attempt_id,
                "messages": [message.model_dump(mode="json", exclude_none=True) for message in request_messages],
            })

            def on_delta(text: str) -> None:
                observer(run_id, step, "model.delta", {"attempt_id": attempt_id, "delta": text})

            try:
                return await stream(request_messages, tools, max_tokens=max_tokens, on_delta=on_delta)
            except BaseException:
                # CancelledError also clears live drafts. A retry creates a fresh
                # attempt ID, and partial responses never enter self.messages/WAL.
                observer(run_id, step, "model.reset", {"attempt_id": attempt_id})
                raise
        if max_tokens is not None and self._model_accepts_max_tokens():
            return await self.model.generate(
                messages=request_messages,
                tools=tools,
                max_tokens=max_tokens,
            )
        return await self.model.generate(messages=request_messages, tools=tools)

    def reset(self) -> None:
        """Clear conversation history and re-seed the system prompt."""
        self.messages = []
        if self.config.system_prompt:
            self.messages.append(Message.system(self.config.system_prompt))
        if isinstance(self._loop_detector, AbortableLoopDetector):
            self._loop_detector.reset()

    async def _inject_memory_and_skills(self, task: str) -> None:
        """Optionally inject retrieved long-term memories and Tier-1 skill metadata (Phase 4)."""
        if self._memory_store is not None:
            memories = await self._memory_store.retrieve(task, limit=self._memory_top_k)
            if memories:
                lines = ["[Relevant Long-Term Memories]"]
                for item in memories:
                    m_type = item.get("memory_type", "memory")
                    conf = item.get("confidence", "")
                    content = item.get("content", "")
                    reason = item.get("reason")
                    suffix = f" ({reason})" if reason else ""
                    lines.append(f"- [{m_type} conf={conf}] {content}{suffix}")
                mem_msg = Message.user("\n".join(lines))
                mem_msg.metadata["context_zone"] = "memory"
                self.messages.append(mem_msg)

        if self._skill_provider is not None:
            skills = await self._skill_provider.discover(task, limit=self._skill_top_k)
            if skills:
                lines = [
                    "[Discovered Relevant Skills — Tier-1 Metadata Only]",
                    "Use `load_skill(skill_name=...)` to progressively load full instructions if needed:",
                ]
                for sk in skills:
                    name = sk.get("name", "")
                    domain = sk.get("domain", "general")
                    desc = sk.get("description", "")
                    lines.append(f"- {name} (domain={domain}): {desc}")
                sk_msg = Message.user("\n".join(lines))
                sk_msg.metadata["context_zone"] = "skill"
                self.messages.append(sk_msg)

    async def _persist_checkpoint(
        self,
        *,
        run_id: str,
        task: str,
        step: int,
        status: RunStatus,
        usage: TokenUsage,
        tool_calls_count: int,
        completed_actions: list[str],
        pending_actions: list[str],
        raw_tool_results: dict[str, dict[str, Any]],
        output: str | None = None,
        finish_reason: FinishReason | None = None,
    ) -> None:
        """Persist complete runtime state (H-05) via ``StateCheckpointStore`` & ``StatefulComponent``."""
        if self._checkpoint_store is None:
            return

        context_state = (
            self._context_manager.export_state()
            if isinstance(self._context_manager, StatefulComponent)
            else None
        )
        loop_detector_state = (
            self._loop_detector.export_state()
            if isinstance(self._loop_detector, StatefulComponent)
            else None
        )
        recovery_state = (
            self._recovery_policy.export_state()
            if isinstance(self._recovery_policy, StatefulComponent)
            else None
        )

        state = AgentState(
            run_id=run_id,
            task=task,
            step=step,
            messages=list(self.messages),
            completed_actions=list(completed_actions),
            pending_actions=list(pending_actions),
            raw_tool_results=dict(raw_tool_results),
            context_state=context_state,
            loop_detector_state=loop_detector_state,
            recovery_state=recovery_state,
            total_tokens=usage.total_tokens,
            status=status.value,
            usage=usage.model_copy(),
            tool_calls_count=tool_calls_count,
            output=output,
            finish_reason=finish_reason,
        )
        await self._checkpoint_store.save(run_id, state.model_dump(mode="json"))

    async def _execute_tool_with_reliability(
        self,
        *,
        run_id: str,
        step: int,
        call: ToolCall,
        completed_actions: list[str],
    ) -> ToolResult:
        """Execute one tool call with permission check + WAL 3-state idempotency recovery (H-08 & H-09)."""
        if self._permission_policy is not None:
            allowed, perm_reason = await self._permission_policy.authorize(call)
            if not allowed:
                return ToolResult(ok=False, error=perm_reason)

        if isinstance(self._checkpoint_store, ActionJournalStore):
            action_key = self._checkpoint_store.make_action_key(run_id, step, call)
            existing = self._checkpoint_store.get_action(action_key)

            tool_obj: Any | None = None
            try:
                tool_obj = self.registry.get(call.name)
            except ToolNotFoundError:
                tool_obj = None

            if existing is not None:
                if existing.status in (
                    ActionJournalStatus.COMMITTED,
                    ActionJournalStatus.RECONCILED_SKIPPED,
                ) and existing.result is not None:
                    self._emit_recovery(
                        run_id,
                        step,
                        {
                            "category": "idempotent_dedup",
                            "tool": call.name,
                            "action_key": action_key,
                            "action": "reuse_committed_result",
                            "outcome": "reused",
                        },
                    )
                    if action_key not in completed_actions:
                        completed_actions.append(action_key)
                    return existing.result

                if existing.status == ActionJournalStatus.IN_FLIGHT:
                    raw_outcome = await self._checkpoint_store.resolve_inflight(
                        existing,
                        tool=tool_obj,
                    )
                    outcome = normalize_reconciliation(raw_outcome)

                    if outcome.state == ExternalExecutionState.ALREADY_APPLIED:
                        reconciled_result = outcome.recovered_result or ToolResult(
                            ok=True,
                            output=(
                                f"[Reconciled] Action '{action_key}' ({call.name}) was verified "
                                "as already applied before crash; skipped duplicate execution."
                            ),
                        )
                        self._checkpoint_store.mark_reconciled(
                            action_key,
                            reconciled_result,
                            note=outcome.note or "Verified already applied during crash recovery.",
                        )
                        self._emit_recovery(
                            run_id,
                            step,
                            {
                                "category": "inflight_reconciliation",
                                "tool": call.name,
                                "action_key": action_key,
                                "external_state": outcome.state.value,
                                "action": "skip_and_recover_result",
                                "outcome": "reconciled",
                                "note": outcome.note,
                            },
                        )
                        if action_key not in completed_actions:
                            completed_actions.append(action_key)
                        return reconciled_result

                    if outcome.state == ExternalExecutionState.UNKNOWN:
                        self._emit_recovery(
                            run_id,
                            step,
                            {
                                "category": "inflight_reconciliation",
                                "tool": call.name,
                                "action_key": action_key,
                                "external_state": outcome.state.value,
                                "action": "pause_reconciliation",
                                "outcome": "conflict",
                                "note": outcome.note,
                            },
                        )
                        raise RecoveryConflictError(
                            f"Ambiguous in-flight non-idempotent action '{action_key}' ({call.name}) "
                            "detected during crash recovery; external state verification or confirmation is required."
                            + (f" Detail: {outcome.note}" if outcome.note else "")
                        )

                    # ExternalExecutionState.ALLOW_REPLAY -> emit recovery event & fall through to execute
                    self._emit_recovery(
                        run_id,
                        step,
                        {
                            "category": "inflight_reconciliation",
                            "tool": call.name,
                            "action_key": action_key,
                            "external_state": outcome.state.value,
                            "action": "allow_replay",
                            "outcome": "replaying",
                            "note": outcome.note,
                        },
                    )

            # Classify idempotency from explicit tool declaration (H-08) & WAL intent BEFORE execution
            overrides = getattr(self._checkpoint_store, "idempotency_overrides", None)
            idem_class = classify_tool_idempotency(call, overrides=overrides, tool=tool_obj)
            self._checkpoint_store.begin_action(
                action_key,
                run_id=run_id,
                step=step,
                call=call,
                idempotency_class=idem_class,
            )
            tool_result = await self.registry.execute(call)
            self._checkpoint_store.commit_action(action_key, tool_result)
            if action_key not in completed_actions:
                completed_actions.append(action_key)
            return tool_result

        return await self.registry.execute(call)

    async def _process_tool_calls(
        self,
        *,
        run_id: str,
        task: str,
        step: int,
        tool_calls: list[ToolCall],
        usage: TokenUsage,
        tool_calls_count: int,
        completed_actions: list[str],
        raw_tool_results: dict[str, dict[str, Any]],
    ) -> int:
        """Execute a batch of tool calls while strictly preserving message protocol integrity (H-07).

        All ``tool`` responses corresponding to ``tool_calls`` are appended contiguously
        immediately following the assistant ``tool_calls`` message before any replanning
        directive or abort termination is applied.
        """
        already_answered_ids = {
            m.tool_call_id for m in self.messages if m.role == Role.TOOL and m.tool_call_id
        }

        pending_directives: list[str] = []
        abort_directive: str | None = None

        for call in tool_calls:
            if call.id in already_answered_ids:
                continue

            if abort_directive is not None:
                # H-07: Complete remaining tool_call_ids with synthetic skipped responses
                # so the persisted message history stays protocol-valid.
                self.messages.append(
                    Message.tool(
                        call.id,
                        "[Skipped] Execution aborted due to detected non-progressive loop.",
                        name=call.name,
                    )
                )
                continue

            tool_calls_count += 1
            if self._trace_sink is not None:
                self._trace_sink.on_tool_call(run_id, step, call)

            try:
                tool_result = await self._execute_tool_with_reliability(
                    run_id=run_id,
                    step=step,
                    call=call,
                    completed_actions=completed_actions,
                )
            except RecoveryConflictError as exc:
                await self._persist_checkpoint(
                    run_id=run_id,
                    task=task,
                    step=step,
                    status=RunStatus.PAUSED_RECONCILIATION,
                    usage=usage,
                    tool_calls_count=tool_calls_count,
                    completed_actions=completed_actions,
                    pending_actions=[f"{run_id}:s{step}:{call.id}"],
                    raw_tool_results=raw_tool_results,
                )
                if self._trace_sink is not None:
                    self._trace_sink.on_error(run_id, step, exc)
                raise

            # H-05: Preserve raw structured ToolResult before truncation/formatting
            raw_tool_results[call.id] = tool_result.model_dump(mode="json")

            if not tool_result.ok and isinstance(self._recovery_policy, ModelCallRecoveryPolicy):
                tool_output = self._recovery_policy.format_tool_error_feedback(
                    call,
                    tool_result,
                    self.registry.list_names(),
                )
                self._emit_recovery(
                    run_id,
                    step,
                    {
                        "category": "tool_error",
                        "tool": call.name,
                        "call_id": call.id,
                        "action": "feedback_to_model",
                        "outcome": "feedback_sent",
                        "error": (tool_result.error or "")[:200],
                    },
                )
            else:
                tool_output = tool_result.to_message_content()

            if self._context_manager is not None:
                tool_output = self._context_manager.truncate_tool_result(call.name, tool_output)

            if self._trace_sink is not None:
                self._trace_sink.on_tool_result(run_id, step, call, tool_result)

            self.messages.append(Message.tool(call.id, tool_output, name=call.name))

            if self._loop_detector is not None:
                directive = self._loop_detector.observe(step, call, tool_result)
                if directive is not None:
                    if (
                        isinstance(self._loop_detector, AbortableLoopDetector)
                        and self._loop_detector.should_abort
                    ):
                        abort_directive = directive
                    else:
                        pending_directives.append(directive)

        # H-07: Only AFTER all tool responses in this batch are appended, handle abort or replan
        if abort_directive is not None:
            abort_err = LoopAbortError(
                f"Aborted after exceeding loop interventions at step {step}: {abort_directive}"
            )
            self._emit_recovery(
                run_id,
                step,
                {
                    "category": "loop_abort",
                    "action": "abort_loop",
                    "outcome": "aborted",
                    "detail": abort_directive[:300],
                },
            )
            await self._persist_checkpoint(
                run_id=run_id,
                task=task,
                step=step,
                status=RunStatus.ABORTED_LOOP,
                usage=usage,
                tool_calls_count=tool_calls_count,
                completed_actions=completed_actions,
                pending_actions=[],
                raw_tool_results=raw_tool_results,
            )
            if self._trace_sink is not None:
                self._trace_sink.on_error(run_id, step, abort_err)
                self._trace_sink.on_run_end(
                    run_id,
                    RunResult(
                        run_id=run_id,
                        task=task,
                        status=RunStatus.ABORTED_LOOP,
                        output=None,
                        steps=step,
                        tool_calls_count=tool_calls_count,
                        usage=usage,
                        messages=list(self.messages),
                    ),
                )
            raise abort_err

        if pending_directives:
            unique_directives = list(dict.fromkeys(pending_directives))
            self._emit_recovery(
                run_id,
                step,
                {
                    "category": "repeated_tool_loop",
                    "action": "inject_replan_directive",
                    "outcome": "intervened",
                    "directives_count": len(unique_directives),
                },
            )
            replan_msg = Message.user("\n\n".join(unique_directives))
            replan_msg.metadata["context_zone"] = "runtime_directive"
            self.messages.append(replan_msg)

        return tool_calls_count

    async def _run_loop(
        self,
        *,
        run_id: str,
        task: str,
        start_step: int,
        usage: TokenUsage,
        tool_calls_count: int,
        completed_actions: list[str],
        raw_tool_results: dict[str, dict[str, Any]],
        resume_pending_calls: list[ToolCall] | None = None,
    ) -> RunResult:
        # Finish any interrupted tool calls from a crashed step before invoking the model again
        if resume_pending_calls:
            interrupted_step = max(1, start_step - 1)
            tool_calls_count = await self._process_tool_calls(
                run_id=run_id,
                task=task,
                step=interrupted_step,
                tool_calls=resume_pending_calls,
                usage=usage,
                tool_calls_count=tool_calls_count,
                completed_actions=completed_actions,
                raw_tool_results=raw_tool_results,
            )
            await self._persist_checkpoint(
                run_id=run_id,
                task=task,
                step=interrupted_step,
                status=RunStatus.RUNNING,
                usage=usage,
                tool_calls_count=tool_calls_count,
                completed_actions=completed_actions,
                pending_actions=[],
                raw_tool_results=raw_tool_results,
            )

        for step in range(start_step, self.config.max_steps + 1):
            if self._trace_sink is not None:
                self._trace_sink.on_step_start(run_id, step)

            tools = self.registry.schemas()
            if self._context_manager is not None:
                try:
                    request_messages = await self._context_manager.prepare_messages(self.messages, tools)
                except ContextBudgetExceededError as exc:
                    await self._persist_checkpoint(
                        run_id=run_id,
                        task=task,
                        step=step - 1,
                        status=RunStatus.CONTEXT_OVERFLOW,
                        usage=usage,
                        tool_calls_count=tool_calls_count,
                        completed_actions=completed_actions,
                        pending_actions=[],
                        raw_tool_results=raw_tool_results,
                    )
                    if self._trace_sink is not None:
                        self._trace_sink.on_error(run_id, step, exc)
                        self._trace_sink.on_run_end(
                            run_id,
                            RunResult(
                                run_id=run_id,
                                task=task,
                                status=RunStatus.CONTEXT_OVERFLOW,
                                output=None,
                                steps=step - 1,
                                tool_calls_count=tool_calls_count,
                                usage=usage,
                                messages=list(self.messages),
                            ),
                        )
                    raise

                compaction_meta = (
                    self._context_manager.last_compaction_metadata()
                    if isinstance(self._context_manager, ObservableContextManager)
                    else None
                )
                if compaction_meta is not None and isinstance(self._trace_sink, ContextTraceSink):
                    self._trace_sink.on_context_modify(run_id, step, compaction_meta)
            else:
                request_messages = list(self.messages)

            # H-02: Pre-request token/cost estimation & dynamic max_tokens cap
            capped_max_tokens: int | None = None
            if self._budget_guard is not None:
                est_input_tokens = (
                    self._token_estimator.count_messages(request_messages)
                    + self._token_estimator.count_tools(tools)
                )
                try:
                    capped_max_tokens = self._budget_guard.plan_request(
                        usage,
                        estimated_input_tokens=est_input_tokens,
                    )
                except BudgetExceededError as exc:
                    await self._persist_checkpoint(
                        run_id=run_id,
                        task=task,
                        step=step - 1,
                        status=RunStatus.BUDGET_EXCEEDED,
                        usage=usage,
                        tool_calls_count=tool_calls_count,
                        completed_actions=completed_actions,
                        pending_actions=[],
                        raw_tool_results=raw_tool_results,
                    )
                    if self._trace_sink is not None:
                        self._trace_sink.on_error(run_id, step, exc)
                        self._trace_sink.on_run_end(
                            run_id,
                            RunResult(
                                run_id=run_id,
                                task=task,
                                status=RunStatus.BUDGET_EXCEEDED,
                                output=None,
                                steps=step - 1,
                                tool_calls_count=tool_calls_count,
                                usage=usage,
                                messages=list(self.messages),
                            ),
                        )
                    raise

            try:
                if isinstance(self._recovery_policy, ModelCallRecoveryPolicy):
                    response = await self._recovery_policy.execute_model_call(
                        step,
                        lambda: self._invoke_model(
                            request_messages,
                            tools,
                            max_tokens=capped_max_tokens,
                            run_id=run_id, step=step,
                        ),
                        on_recovery_event=lambda info: self._emit_recovery(run_id, step, info),
                    )
                else:
                    response = await self._invoke_model(
                        request_messages,
                        tools,
                        max_tokens=capped_max_tokens,
                        run_id=run_id, step=step,
                    )
            except Exception as exc:
                await self._persist_checkpoint(
                    run_id=run_id,
                    task=task,
                    step=step - 1,
                    status=RunStatus.FAILED,
                    usage=usage,
                    tool_calls_count=tool_calls_count,
                    completed_actions=completed_actions,
                    pending_actions=[],
                    raw_tool_results=raw_tool_results,
                )
                if self._trace_sink is not None:
                    self._trace_sink.on_error(run_id, step, exc)
                    self._trace_sink.on_run_end(
                        run_id,
                        RunResult(
                            run_id=run_id,
                            task=task,
                            status=RunStatus.FAILED,
                            output=None,
                            steps=step,
                            tool_calls_count=tool_calls_count,
                            usage=usage,
                            messages=list(self.messages),
                        ),
                    )
                raise

            usage.add(response.usage)
            if isinstance(self._context_manager, ObservableContextManager):
                self._context_manager.observe_model_usage(
                    input_tokens=response.input_tokens,
                    cached_tokens=response.cached_tokens,
                )
            self.messages.append(response.to_message())

            if self._trace_sink is not None:
                self._trace_sink.on_model_response(run_id, step, request_messages, tools, response)

            # H-02: Post-response cumulative budget check (never mark over-budget run COMPLETED)
            if self._budget_guard is not None:
                try:
                    self._budget_guard.check_post_response(usage)
                except BudgetExceededError as exc:
                    await self._persist_checkpoint(
                        run_id=run_id,
                        task=task,
                        step=step,
                        status=RunStatus.BUDGET_EXCEEDED,
                        usage=usage,
                        tool_calls_count=tool_calls_count,
                        completed_actions=completed_actions,
                        pending_actions=[],
                        raw_tool_results=raw_tool_results,
                        output=response.content,
                        finish_reason=response.finish_reason,
                    )
                    if self._trace_sink is not None:
                        self._trace_sink.on_error(run_id, step, exc)
                        self._trace_sink.on_run_end(
                            run_id,
                            RunResult(
                                run_id=run_id,
                                task=task,
                                status=RunStatus.BUDGET_EXCEEDED,
                                output=response.content,
                                finish_reason=response.finish_reason,
                                steps=step,
                                tool_calls_count=tool_calls_count,
                                usage=usage,
                                messages=list(self.messages),
                            ),
                        )
                    raise

            # H-03: Explicit finish_reason handling (never mark truncated/filtered/unknown as COMPLETED)
            if response.finish_reason in (
                FinishReason.LENGTH,
                FinishReason.CONTENT_FILTER,
                FinishReason.UNKNOWN,
            ):
                status_map = {
                    FinishReason.LENGTH: RunStatus.INCOMPLETE_LENGTH,
                    FinishReason.CONTENT_FILTER: RunStatus.CONTENT_FILTERED,
                    FinishReason.UNKNOWN: RunStatus.ABNORMAL_FINISH,
                }
                term_status = status_map[response.finish_reason]
                result = RunResult(
                    run_id=run_id,
                    task=task,
                    status=term_status,
                    output=response.content,
                    finish_reason=response.finish_reason,
                    steps=step,
                    tool_calls_count=tool_calls_count,
                    usage=usage,
                    messages=list(self.messages),
                )
                await self._persist_checkpoint(
                    run_id=run_id,
                    task=task,
                    step=step,
                    status=term_status,
                    usage=usage,
                    tool_calls_count=tool_calls_count,
                    completed_actions=completed_actions,
                    pending_actions=[],
                    raw_tool_results=raw_tool_results,
                    output=response.content,
                    finish_reason=response.finish_reason,
                )
                if self._trace_sink is not None:
                    self._trace_sink.on_run_end(run_id, result)
                return result

            if response.finish_reason == FinishReason.TOOL_CALLS and not response.tool_calls:
                result = RunResult(
                    run_id=run_id,
                    task=task,
                    status=RunStatus.ABNORMAL_FINISH,
                    output=response.content,
                    finish_reason=FinishReason.TOOL_CALLS,
                    steps=step,
                    tool_calls_count=tool_calls_count,
                    usage=usage,
                    messages=list(self.messages),
                )
                await self._persist_checkpoint(
                    run_id=run_id,
                    task=task,
                    step=step,
                    status=RunStatus.ABNORMAL_FINISH,
                    usage=usage,
                    tool_calls_count=tool_calls_count,
                    completed_actions=completed_actions,
                    pending_actions=[],
                    raw_tool_results=raw_tool_results,
                    output=response.content,
                    finish_reason=FinishReason.TOOL_CALLS,
                )
                if self._trace_sink is not None:
                    self._trace_sink.on_run_end(run_id, result)
                return result

            if response.finish_reason == FinishReason.STOP and not response.tool_calls:
                result = RunResult(
                    run_id=run_id,
                    task=task,
                    status=RunStatus.COMPLETED,
                    output=response.content,
                    finish_reason=FinishReason.STOP,
                    steps=step,
                    tool_calls_count=tool_calls_count,
                    usage=usage,
                    messages=list(self.messages),
                )
                await self._persist_checkpoint(
                    run_id=run_id,
                    task=task,
                    step=step,
                    status=RunStatus.COMPLETED,
                    usage=usage,
                    tool_calls_count=tool_calls_count,
                    completed_actions=completed_actions,
                    pending_actions=[],
                    raw_tool_results=raw_tool_results,
                    output=response.content,
                    finish_reason=FinishReason.STOP,
                )
                if self._trace_sink is not None:
                    self._trace_sink.on_run_end(run_id, result)
                return result

            # Checkpoint pending actions BEFORE executing tools so crashes mid-step are recoverable
            pending_keys = [f"{run_id}:s{step}:{c.id}" for c in response.tool_calls]
            await self._persist_checkpoint(
                run_id=run_id,
                task=task,
                step=step,
                status=RunStatus.RUNNING,
                usage=usage,
                tool_calls_count=tool_calls_count,
                completed_actions=completed_actions,
                pending_actions=pending_keys,
                raw_tool_results=raw_tool_results,
            )

            tool_calls_count = await self._process_tool_calls(
                run_id=run_id,
                task=task,
                step=step,
                tool_calls=response.tool_calls,
                usage=usage,
                tool_calls_count=tool_calls_count,
                completed_actions=completed_actions,
                raw_tool_results=raw_tool_results,
            )

            # Checkpoint completed step state
            await self._persist_checkpoint(
                run_id=run_id,
                task=task,
                step=step,
                status=RunStatus.RUNNING,
                usage=usage,
                tool_calls_count=tool_calls_count,
                completed_actions=completed_actions,
                pending_actions=[],
                raw_tool_results=raw_tool_results,
            )

        err = MaxStepsExceeded(self.config.max_steps)
        await self._persist_checkpoint(
            run_id=run_id,
            task=task,
            step=self.config.max_steps,
            status=RunStatus.MAX_STEPS_EXCEEDED,
            usage=usage,
            tool_calls_count=tool_calls_count,
            completed_actions=completed_actions,
            pending_actions=[],
            raw_tool_results=raw_tool_results,
        )
        if self._trace_sink is not None:
            self._trace_sink.on_error(run_id, self.config.max_steps, err)
            self._trace_sink.on_run_end(
                run_id,
                RunResult(
                    run_id=run_id,
                    task=task,
                    status=RunStatus.MAX_STEPS_EXCEEDED,
                    output=None,
                    steps=self.config.max_steps,
                    tool_calls_count=tool_calls_count,
                    usage=usage,
                    messages=list(self.messages),
                ),
            )
        raise err

    async def run(self, task: str, *, run_id: str | None = None) -> RunResult:
        """Execute a user task via the iterative Model <-> Tool Agent Loop."""
        run_id = run_id or f"run_{uuid4().hex[:8]}"
        await self._inject_memory_and_skills(task)
        self.messages.append(Message.user(task))

        usage = TokenUsage()
        completed_actions: list[str] = []
        raw_tool_results: dict[str, dict[str, Any]] = {}

        if self._trace_sink is not None:
            self._trace_sink.on_run_start(
                run_id,
                task,
                {"max_steps": self.config.max_steps, "workspace": str(self.config.workspace)},
            )

        await self._persist_checkpoint(
            run_id=run_id,
            task=task,
            step=0,
            status=RunStatus.RUNNING,
            usage=usage,
            tool_calls_count=0,
            completed_actions=completed_actions,
            pending_actions=[],
            raw_tool_results=raw_tool_results,
        )

        return await self._run_loop(
            run_id=run_id,
            task=task,
            start_step=1,
            usage=usage,
            tool_calls_count=0,
            completed_actions=completed_actions,
            raw_tool_results=raw_tool_results,
        )

    async def resume(self, run_id: str) -> RunResult:
        """Resume an interrupted run from its latest reliable checkpoint (H-05 & H-08)."""
        if self._checkpoint_store is None:
            raise ValueError("Cannot resume without a configured 'checkpoint_store'.")

        raw_state = await self._checkpoint_store.load(run_id)
        if raw_state is None:
            raise KeyError(f"No saved checkpoint found for run_id='{run_id}'.")

        state = AgentState.model_validate(raw_state)
        self.messages = list(state.messages)

        # H-05: Restore full runtime component states before continuing execution
        if state.context_state is not None and isinstance(self._context_manager, StatefulComponent):
            self._context_manager.restore_state(state.context_state)

        if state.loop_detector_state is not None and isinstance(self._loop_detector, StatefulComponent):
            self._loop_detector.restore_state(state.loop_detector_state)
        elif isinstance(self._loop_detector, AbortableLoopDetector):
            self._loop_detector.reset()

        if state.recovery_state is not None and isinstance(self._recovery_policy, StatefulComponent):
            self._recovery_policy.restore_state(state.recovery_state)

        if state.status == RunStatus.COMPLETED.value:
            return RunResult(
                run_id=state.run_id,
                task=state.task,
                status=RunStatus.COMPLETED,
                output=state.output,
                finish_reason=state.finish_reason,
                steps=state.step,
                tool_calls_count=state.tool_calls_count,
                usage=state.usage,
                messages=list(self.messages),
            )

        # Detect if the crash occurred mid-step after an assistant tool_calls message
        pending_calls: list[ToolCall] = []
        answered_ids = {
            m.tool_call_id for m in self.messages if m.role == Role.TOOL and m.tool_call_id
        }
        for msg in reversed(self.messages):
            if msg.role == Role.ASSISTANT and msg.tool_calls:
                unanswered = [tc for tc in msg.tool_calls if tc.id not in answered_ids]
                if unanswered:
                    pending_calls = unanswered
                break
            if msg.role == Role.USER:
                break

        if self._trace_sink is not None:
            self._trace_sink.on_run_start(
                run_id,
                state.task,
                {"resumed_from_step": state.step, "pending_calls": len(pending_calls)},
            )

        return await self._run_loop(
            run_id=state.run_id,
            task=state.task,
            start_step=state.step + 1,
            usage=state.usage.model_copy(),
            tool_calls_count=state.tool_calls_count,
            completed_actions=list(state.completed_actions),
            raw_tool_results=dict(state.raw_tool_results),
            resume_pending_calls=pending_calls or None,
        )
