"""Phase 1 minimal general-purpose Agent Loop."""

from __future__ import annotations

from uuid import uuid4

from harness.config import AgentConfig
from harness.exceptions import MaxStepsExceeded
from harness.interfaces import ContextManager, MemoryStore, SkillProvider, TraceSink
from harness.messages import Message, TokenUsage
from harness.models.base import BaseModelAdapter
from harness.state import RunResult, RunStatus
from harness.tools.registry import ToolRegistry


class Agent:
    """Minimal framework-free Agent Loop (Phase 1).

    Extension hooks (``trace_sink``, ``context_manager``) accept optional
    Protocol implementations reserved for Phases 2 and 3; when omitted (Phase 1
    default), the agent runs the pure minimal loop.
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
        self.messages: list[Message] = []
        self.reset()

    def reset(self) -> None:
        """Clear conversation history and re-seed the system prompt."""
        self.messages = []
        if self.config.system_prompt:
            self.messages.append(Message.system(self.config.system_prompt))

    async def _inject_memory_and_skills(self, task: str) -> None:
        """Optionally inject retrieved long-term memories and Tier-1 skill metadata (Phase 4).

        Injected strictly AFTER the static system prompt so Phase 3 Prompt Cache
        prefix stability is preserved.
        """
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

    async def run(self, task: str, *, run_id: str | None = None) -> RunResult:
        """Execute a user task via the iterative Model <-> Tool Agent Loop.

        Raises:
            MaxStepsExceeded: If the model does not produce a final answer
                within ``config.max_steps`` iterations.
        """
        run_id = run_id or f"run_{uuid4().hex[:8]}"
        await self._inject_memory_and_skills(task)
        self.messages.append(Message.user(task))

        usage = TokenUsage()
        tool_calls_count = 0

        if self._trace_sink is not None:
            self._trace_sink.on_run_start(
                run_id,
                task,
                {"max_steps": self.config.max_steps, "workspace": str(self.config.workspace)},
            )

        for step in range(1, self.config.max_steps + 1):
            if self._trace_sink is not None:
                self._trace_sink.on_step_start(run_id, step)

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
                response = await self.model.generate(messages=request_messages, tools=tools)
            except Exception as exc:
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
                if self._trace_sink is not None:
                    self._trace_sink.on_run_end(run_id, result)
                return result

            for call in response.tool_calls:
                tool_calls_count += 1
                if self._trace_sink is not None:
                    self._trace_sink.on_tool_call(run_id, step, call)

                tool_result = await self.registry.execute(call)
                tool_output = tool_result.to_message_content()
                if self._context_manager is not None:
                    tool_output = self._context_manager.truncate_tool_result(call.name, tool_output)

                if self._trace_sink is not None:
                    self._trace_sink.on_tool_result(run_id, step, call, tool_result)

                self.messages.append(Message.tool(call.id, tool_output, name=call.name))

        err = MaxStepsExceeded(self.config.max_steps)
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
