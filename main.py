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
    MaxStepsExceeded,
    ModelConfig,
    ModelError,
    OpenAICompatibleAdapter,
    SandboxConfig,
    SandboxMode,
    create_builtin_registry,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="miniharness",
        description="MiniHarness Phase 1 — Minimal general-purpose Agent CLI",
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

    registry = create_builtin_registry(
        workspace=workspace,
        sandbox_config=sandbox_cfg,
        tool_timeout_seconds=agent_cfg.tool_timeout_seconds,
    )

    async with OpenAICompatibleAdapter(model_cfg) as adapter:
        agent = Agent(model=adapter, registry=registry, config=agent_cfg)

        if args.task:
            return await _execute_task(agent, args.task)

        print(f"MiniHarness Phase 1 | model={model_cfg.model} | workspace={workspace}")
        print(f"Registered tools: {', '.join(registry.list_names())}")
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
                print("(conversation history cleared)\n")
                continue
            await _execute_task(agent, task)


async def _execute_task(agent: Agent, task: str) -> int:
    try:
        result = await agent.run(task)
    except MaxStepsExceeded as exc:
        print(f"\n[MaxStepsExceeded] {exc}", file=sys.stderr)
        return 2
    except ModelError as exc:
        print(f"\n[ModelError] {exc}", file=sys.stderr)
        return 3

    print("\n=== Final Answer ===")
    print(result.output or "(empty response)")
    print(
        f"\n[run_id={result.run_id} | steps={result.steps} | "
        f"tool_calls={result.tool_calls_count} | "
        f"tokens={result.usage.total_tokens} "
        f"(in={result.usage.input_tokens}, out={result.usage.output_tokens})]\n"
    )
    return 0


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_cli(args)))


if __name__ == "__main__":
    main()
