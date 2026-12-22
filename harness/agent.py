"""General-purpose Agent Loop with optional Phases 2–5 harness extensions."""

from __future__ import annotations

from uuid import uuid4

from harness.config import AgentConfig
from harness.exceptions import (
    BudgetExceededError,
    LoopAbortError,
    MaxStepsExceeded,
    RecoveryConflictError,
)
from harness.interfaces import (
    ContextManager,
    ErrorRecoveryPolicy,
    LoopDetector,
    MemoryStore,
    SkillProvider,
    StateCheckpointStore,
    TraceSink,
)
from harness.messages import Message, Role, TokenUsage, ToolCall
from harness.models.base import BaseModelAdapter
from harness.runtime.checkpoint import (
    ActionJournalStatus,
    ReconcileDecision,
    SQLiteCheckpointStore,
)
from harness.runtime.policy import RunBudgetGuard, ToolPermissionPolicy
from harness.runtime.recovery import DefaultErrorRecoveryPolicy, ExecutionLoopDetector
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
        self.messages: list[Message] = []
        self.reset()

    def reset(self) -> None:
        """Clear conversation history and re-seed the system prompt."""
        self.messages = []
        if self.config.system_prompt:
            self.messages.append(Message.system(self.config.system_prompt))
        if isinstance(self._loop_detector, ExecutionLoopDetector):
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
        output: str | None = None,
    ) -> None:
        if self._checkpoint_store is None:
            return
        state = AgentState(
            run_id=run_id,
            task=task,
            step=step,
            messages=list(self.messages),
            completed_actions=list(completed_actions),
            pending_actions=list(pending_actions),
            total_tokens=usage.total_tokens,
            status=status.value,
            usage=usage.model_copy(),
            tool_calls_count=tool_calls_count,
            output=output,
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
        """Execute one tool call with permission check + WAL idempotency deduplication."""
        if self._permission_policy is not None:
            allowed, perm_reason = await self._permission_policy.authorize(call)
            if not allowed:
                return ToolResult(ok=False, error=perm_reason)

        if isinstance(self._checkpoint_store, SQLiteCheckpointStore):
            action_key = self._checkpoint_store.make_action_key(run_id, step, call)
            existing = self._checkpoint_store.get_action(action_key)

            if existing is not None:
                if existing.status in (
                    ActionJournalStatus.COMMITTED,
                    ActionJournalStatus.RECONCILED_SKIPPED,
                ) and existing.result is not None:
                    if action_key not in completed_actions:
                        completed_actions.append(action_key)
                    return existing.result

                if existing.status == ActionJournalStatus.IN_FLIGHT:
                    decision = await self._checkpoint_store.resolve_inflight(existing)
                    if decision == ReconcileDecision.SKIP_ALREADY_APPLIED:
                        reconciled_result = ToolResult(
                            ok=True,
                            output=(
                                f"[Reconciled] Action '{action_key}' ({call.name}) was verified "
                                "as already applied before crash; skipped duplicate execution."
                            ),
                        )
                        self._checkpoint_store.mark_reconciled(
                            action_key,
                            reconciled_result,
                            note="Verified already applied during crash recovery.",
                        )
                        if action_key not in completed_actions:
                            completed_actions.append(action_key)
                        return reconciled_result
                    if decision == ReconcileDecision.ABORT:
                        raise RecoveryConflictError(
                            f"Ambiguous in-flight non-idempotent action '{action_key}' ({call.name}) "
                            "detected during crash recovery; state verification or confirmation is required."
                        )
                    # ReconcileDecision.REPLAY falls through to execute below

            # Write-Ahead Log intent BEFORE external execution
            self._checkpoint_store.begin_action(action_key, run_id=run_id, step=step, call=call)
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
    ) -> int:
        """Execute a batch of tool calls for ``step`` with tracing, context truncation, and loop detection."""
        already_answered_ids = {
            m.tool_call_id for m in self.messages if m.role == Role.TOOL and m.tool_call_id
        }

        for call in tool_calls:
            if call.id in already_answered_ids:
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
                )
                if self._trace_sink is not None:
                    self._trace_sink.on_error(run_id, step, exc)
                raise

            if not tool_result.ok and isinstance(self._recovery_policy, DefaultErrorRecoveryPolicy):
                tool_output = self._recovery_policy.format_tool_error_feedback(
                    call,
                    tool_result,
                    self.registry.list_names(),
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
                        isinstance(self._loop_detector, ExecutionLoopDetector)
                        and self._loop_detector.should_abort
                    ):
                        abort_err = LoopAbortError(
                            f"Aborted after exceeding loop interventions at step {step}: {directive}"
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

                    replan_msg = Message.user(directive)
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
            )

        for step in range(start_step, self.config.max_steps + 1):
            if self._trace_sink is not None:
                self._trace_sink.on_step_start(run_id, step)

            if self._budget_guard is not None:
                try:
                    self._budget_guard.check(usage)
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

            tools = self.registry.schemas()
            if self._context_manager is not None:
                request_messages = await self._context_manager.prepare_messages(self.messages, tools)
                compaction_meta = (
                    self._context_manager.last_compaction_metadata()
                    if hasattr(self._context_manager, "last_compaction_metadata")
                    else None
                )
                if (
                    compaction_meta is not None
                    and self._trace_sink is not None
                    and hasattr(self._trace_sink, "on_context_modify")
                ):
                    self._trace_sink.on_context_modify(run_id, step, compaction_meta)
            else:
                request_messages = list(self.messages)

            try:
                if isinstance(self._recovery_policy, DefaultErrorRecoveryPolicy):
                    response = await self._recovery_policy.execute_model_call(
                        step,
                        lambda: self.model.generate(messages=request_messages, tools=tools),
                    )
                else:
                    response = await self.model.generate(messages=request_messages, tools=tools)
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
            if self._context_manager is not None and hasattr(self._context_manager, "observe_model_usage"):
                self._context_manager.observe_model_usage(
                    input_tokens=response.input_tokens,
                    cached_tokens=response.cached_tokens,
                )
            self.messages.append(response.to_message())

            if self._trace_sink is not None:
                self._trace_sink.on_model_response(run_id, step, request_messages, tools, response)

            if not response.tool_calls:
                result = RunResult(
                    run_id=run_id,
                    task=task,
                    status=RunStatus.COMPLETED,
                    output=response.content,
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
                    output=response.content,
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
            )

            tool_calls_count = await self._process_tool_calls(
                run_id=run_id,
                task=task,
                step=step,
                tool_calls=response.tool_calls,
                usage=usage,
                tool_calls_count=tool_calls_count,
                completed_actions=completed_actions,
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
        )

        return await self._run_loop(
            run_id=run_id,
            task=task,
            start_step=1,
            usage=usage,
            tool_calls_count=0,
            completed_actions=completed_actions,
        )

    async def resume(self, run_id: str) -> RunResult:
        """Resume an interrupted run from its latest reliable checkpoint (Phase 5)."""
        if self._checkpoint_store is None:
            raise ValueError("Cannot resume without a configured 'checkpoint_store'.")

        raw_state = await self._checkpoint_store.load(run_id)
        if raw_state is None:
            raise KeyError(f"No saved checkpoint found for run_id='{run_id}'.")

        state = AgentState.model_validate(raw_state)
        self.messages = list(state.messages)
        if isinstance(self._loop_detector, ExecutionLoopDetector):
            self._loop_detector.reset()

        if state.status == RunStatus.COMPLETED.value:
            return RunResult(
                run_id=state.run_id,
                task=state.task,
                status=RunStatus.COMPLETED,
                output=state.output,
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
            resume_pending_calls=pending_calls or None,
        )
