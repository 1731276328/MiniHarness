"""CLI entry point for MiniHarness (Phase 1)."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv

from harness import (
    Agent,
    AgentConfig,
    BudgetExceededError,
    CompactionStrategyType,
    ContextBudget,
    ContextBudgetExceededError,
    DefaultErrorRecoveryPolicy,
    DiscoverSkillsTool,
    ExecutionLoopDetector,
    HarnessContextManager,
    JSONLTraceRecorder,
    LoadSkillTool,
    LoopAbortError,
    MaxStepsExceeded,
    MemoryRetrievalStrategy,
    MemoryRetriever,
    ModelConfig,
    ModelError,
    OpenAICompatibleAdapter,
    RecoveryConflictError,
    RunBudgetGuard,
    SQLiteCheckpointStore,
    SQLiteMemoryStore,
    SandboxConfig,
    SandboxMode,
    SandboxUnavailableError,
    SaveMemoryTool,
    SearchMemoryTool,
    SkillRegistry,
    SkillRoutingStrategy,
    TraceRedactor,
    create_builtin_registry,
    load_trace,
    render_terminal,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="miniharness",
        description="MiniHarness — General-purpose Agent CLI (Phases 1–5)",
    )
    parser.add_argument(
        "task",
        nargs="?",
        help="Task prompt to execute. If omitted, runs in interactive prompt mode.",
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        default=Path("examples/sample_workspace"),
        help="Workspace directory the Agent is allowed to access (default: examples/sample_workspace).",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="Override max Agent Loop steps.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Override LLM model name (otherwise reads MINIHARNESS_MODEL / OPENAI_MODEL).",
    )
    parser.add_argument(
        "--sandbox",
        type=str,
        choices=[m.value for m in SandboxMode],
        default=None,
        help="Sandbox isolation mode for run_python/run_shell (default: auto).",
    )
    parser.add_argument(
        "--allow-unsafe-sandbox",
        action="store_true",
        help="Explicitly authorize unisolated local subprocess execution if no sandbox is available.",
    )
    parser.add_argument(
        "--trace-dir",
        type=Path,
        default=None,
        help="Directory to write structured JSONL execution traces (Phase 2).",
    )
    parser.add_argument(
        "--show-trace",
        action="store_true",
        help="Print the terminal Trace summary after task completion (requires --trace-dir).",
    )
    parser.add_argument(
        "--context-strategy",
        type=str,
        choices=[s.value for s in CompactionStrategyType],
        default=CompactionStrategyType.NONE.value,
        help="Phase 3 context compaction strategy (default: none).",
    )
    parser.add_argument(
        "--context-window",
        type=int,
        default=32_000,
        help="Total token context window budget for Phase 3 ContextManager (default: 32000).",
    )
    parser.add_argument(
        "--no-preserve-constraints",
        action="store_true",
        help="Disable non-compressible constraint pinning during compaction (for experiments).",
    )
    parser.add_argument(
        "--memory-db",
        type=Path,
        default=None,
        help="Path to SQLite+FTS5 long-term memory database (Phase 4).",
    )
    parser.add_argument(
        "--memory-strategy",
        type=str,
        choices=[s.value for s in MemoryRetrievalStrategy],
        default=MemoryRetrievalStrategy.RETRIEVE_AND_RERANK.value,
        help="Phase 4 memory retrieval strategy (default: retrieve_and_rerank).",
    )
    parser.add_argument(
        "--skills-dir",
        type=Path,
        default=None,
        help="Directory containing SKILL.md folders for progressive Skill discovery (Phase 4).",
    )
    parser.add_argument(
        "--skill-strategy",
        type=str,
        choices=[s.value for s in SkillRoutingStrategy],
        default=SkillRoutingStrategy.HYBRID.value,
        help="Phase 4 Skill routing strategy (default: hybrid).",
    )
    parser.add_argument(
        "--reliable",
        action="store_true",
        help="Enable Phase 5 error recovery (backoff/pacing) and progress-aware loop detection.",
    )
    parser.add_argument(
        "--checkpoint-db",
        type=Path,
        default=None,
        help="SQLite checkpoint & idempotency journal DB path for crash recovery (Phase 5).",
    )
    parser.add_argument(
        "--resume",
        type=str,
        default=None,
        help="Resume an interrupted run_id from --checkpoint-db (Phase 5).",
    )
    parser.add_argument(
        "--max-run-tokens",
        type=int,
        default=None,
        help="Single-run token budget cap (saves checkpoint & terminates when reached).",
    )
    return parser


async def run_cli(args: argparse.Namespace) -> int:
    load_dotenv()

    workspace = args.workspace.resolve()
    if not workspace.is_dir():
        print(f"Error: workspace directory not found: {workspace}", file=sys.stderr)
        return 1

    model_cfg = ModelConfig.from_env()
    if args.model:
        model_cfg.model = args.model

    agent_cfg = AgentConfig.from_env(workspace=workspace)
    if args.max_steps is not None:
        agent_cfg.max_steps = args.max_steps

    sandbox_cfg = SandboxConfig.from_env()
    if args.sandbox:
        sandbox_cfg.mode = SandboxMode(args.sandbox)
    if args.allow_unsafe_sandbox:
        sandbox_cfg.allow_unsafe_fallback = True

    try:
        registry = create_builtin_registry(
            workspace=workspace,
            sandbox_config=sandbox_cfg,
            tool_timeout_seconds=agent_cfg.tool_timeout_seconds,
        )
    except SandboxUnavailableError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    trace_recorder: JSONLTraceRecorder | None = None
    if args.trace_dir is not None:
        extra_secrets = [model_cfg.api_key] if model_cfg.api_key else []
        trace_recorder = JSONLTraceRecorder(
            output_dir=args.trace_dir,
            redactor=TraceRedactor(extra_secret_values=extra_secrets),
        )

    context_manager: HarnessContextManager | None = None
    if args.context_strategy != CompactionStrategyType.NONE.value:
        budget = ContextBudget.for_window(args.context_window)
        context_manager = HarnessContextManager(
            budget=budget,
            strategy=CompactionStrategyType(args.context_strategy),
            preserve_constraints=not args.no_preserve_constraints,
        )
        registry.register(context_manager.make_retrieve_tool())

    memory_store_obj: SQLiteMemoryStore | None = None
    memory_retriever: MemoryRetriever | None = None
    if args.memory_db is not None:
        memory_store_obj = SQLiteMemoryStore(args.memory_db)
        memory_retriever = MemoryRetriever(
            memory_store_obj,
            strategy=MemoryRetrievalStrategy(args.memory_strategy),
        )
        registry.register(SaveMemoryTool(memory_store_obj))
        registry.register(SearchMemoryTool(memory_retriever))

    skill_registry: SkillRegistry | None = None
    if args.skills_dir is not None:
        skill_registry = SkillRegistry(
            skills_root=args.skills_dir,
            strategy=SkillRoutingStrategy(args.skill_strategy),
        )
        registry.register(DiscoverSkillsTool(skill_registry))
        registry.register(LoadSkillTool(skill_registry))

    recovery_policy = DefaultErrorRecoveryPolicy() if args.reliable else None
    loop_detector = ExecutionLoopDetector() if args.reliable else None
    budget_guard = RunBudgetGuard(max_tokens=args.max_run_tokens) if args.max_run_tokens else None
    checkpoint_store: SQLiteCheckpointStore | None = None
    if args.checkpoint_db is not None:
        checkpoint_store = SQLiteCheckpointStore(args.checkpoint_db)

    try:
        async with OpenAICompatibleAdapter(model_cfg) as adapter:
            agent = Agent(
                model=adapter,
                registry=registry,
                config=agent_cfg,
                trace_sink=trace_recorder,
                context_manager=context_manager,
                memory_store=memory_retriever,
                skill_provider=skill_registry,
                recovery_policy=recovery_policy,
                loop_detector=loop_detector,
                checkpoint_store=checkpoint_store,
                budget_guard=budget_guard,
            )

            if args.resume:
                if checkpoint_store is None:
                    print("Error: --resume requires --checkpoint-db.", file=sys.stderr)
                    return 1
                return await _resume_task(
                    agent,
                    args.resume,
                    trace_recorder=trace_recorder,
                    show_trace=args.show_trace,
                )

            if args.task:
                return await _execute_task(
                    agent,
                    args.task,
                    trace_recorder=trace_recorder,
                    show_trace=args.show_trace,
                )

            print(f"MiniHarness | model={model_cfg.model} | workspace={workspace}")
            print(f"Registered tools: {', '.join(registry.list_names())}")
            if args.trace_dir is not None:
                print(f"Tracing enabled -> {args.trace_dir.resolve()}")
            if context_manager is not None:
                print(
                    f"Context engineering enabled -> strategy={context_manager.strategy.value}, "
                    f"window={context_manager.budget.total_window}, "
                    f"preserve_constraints={context_manager.preserve_constraints}"
                )
            if memory_retriever is not None:
                print(f"Long-term memory enabled -> db={args.memory_db}, strategy={memory_retriever.strategy.value}")
            if skill_registry is not None:
                print(f"Skill system enabled -> count={len(skill_registry)}, strategy={skill_registry.strategy.value}")
            print("Type a task and press Enter (type 'exit' or 'quit' to stop, '/reset' to clear history).\n")

            while True:
                try:
                    task = input("task> ").strip()
                except (EOFError, KeyboardInterrupt):
                    print()
                    return 0
                if not task:
                    continue
                if task.lower() in {"exit", "quit"}:
                    return 0
                if task == "/reset":
                    agent.reset()
                    if context_manager is not None:
                        context_manager.reset()
                    print("(conversation history cleared)\n")
                    continue
                await _execute_task(
                    agent,
                    task,
                    trace_recorder=trace_recorder,
                    show_trace=args.show_trace,
                )
    finally:
        if memory_store_obj is not None:
            memory_store_obj.close()
        if checkpoint_store is not None:
            checkpoint_store.close()


async def _resume_task(
    agent: Agent,
    run_id: str,
    *,
    trace_recorder: JSONLTraceRecorder | None = None,
    show_trace: bool = False,
) -> int:
    try:
        result = await agent.resume(run_id)
    except (
        KeyError,
        MaxStepsExceeded,
        ModelError,
        BudgetExceededError,
        ContextBudgetExceededError,
        LoopAbortError,
        RecoveryConflictError,
    ) as exc:
        print(f"\n[ResumeError: {type(exc).__name__}] {exc}", file=sys.stderr)
        return 4
    return _print_result(result, trace_recorder=trace_recorder, show_trace=show_trace)


async def _execute_task(
    agent: Agent,
    task: str,
    *,
    trace_recorder: JSONLTraceRecorder | None = None,
    show_trace: bool = False,
) -> int:
    try:
        result = await agent.run(task)
    except MaxStepsExceeded as exc:
        print(f"\n[MaxStepsExceeded] {exc}", file=sys.stderr)
        return 2
    except ModelError as exc:
        print(f"\n[ModelError] {exc}", file=sys.stderr)
        return 3
    except (BudgetExceededError, ContextBudgetExceededError, LoopAbortError, RecoveryConflictError) as exc:
        print(f"\n[{type(exc).__name__}] {exc}", file=sys.stderr)
        return 4
    return _print_result(result, trace_recorder=trace_recorder, show_trace=show_trace)


def _print_result(
    result: object,
    *,
    trace_recorder: JSONLTraceRecorder | None = None,
    show_trace: bool = False,
) -> int:
    from harness.state import RunResult

    assert isinstance(result, RunResult)
    print("\n=== Final Answer ===")
    print(result.output or "(empty response)")
    print(
        f"\n[run_id={result.run_id} | status={result.status.value} | steps={result.steps} | "
        f"tool_calls={result.tool_calls_count} | "
        f"tokens={result.usage.total_tokens} "
        f"(in={result.usage.input_tokens}, out={result.usage.output_tokens})]\n"
    )
    if trace_recorder is not None:
        trace_path = trace_recorder.trace_path_for(result.run_id)
        print(f"[trace saved to {trace_path}]")
        if show_trace:
            print()
            print(render_terminal(load_trace(trace_path)))
            print()
    return 0


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_cli(args)))


if __name__ == "__main__":
    main()
