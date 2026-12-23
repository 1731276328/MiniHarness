"""Versioned Harness Profiles (V0–V4 + 4 Ablations) and Agent assembly (Phase 6)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from pydantic import BaseModel, Field

from experiments.benchmarks.adapters.base import TaskEnvironment
from experiments.benchmarks.models import BenchmarkTask
from harness.agent import Agent
from harness.config import AgentConfig, LEGACY_SYSTEM_PROMPT
from harness.context import CompactionStrategyType, ContextBudget, HarnessContextManager
from harness.interfaces import TraceSink
from harness.memory import (
    MemoryEntry,
    MemoryRetrievalStrategy,
    MemoryRetriever,
    MemoryType,
    SQLiteMemoryStore,
    SaveMemoryTool,
    SearchMemoryTool,
)
from harness.models.base import BaseModelAdapter
from harness.runtime import (
    DefaultErrorRecoveryPolicy,
    ExecutionLoopDetector,
    RunBudgetGuard,
    SQLiteCheckpointStore,
)
from harness.skills import (
    DiscoverSkillsTool,
    LoadSkillTool,
    SkillRegistry,
    SkillRoutingStrategy,
)

DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent.parent.parent / "skills"


class HarnessProfile(BaseModel):
    """Declarative Harness configuration toggling Phase 1–5 modules for controlled experiments."""

    name: str
    description: str = ""

    # Phase 5: Reliability (V1+)
    enable_recovery: bool = False
    enable_loop_detector: bool = False
    enable_checkpoint: bool = False
    max_timeout_retries: int = Field(default=2, ge=0, le=10)
    max_rate_limit_retries: int = Field(default=3, ge=0, le=10)
    stagnant_repeat_threshold: int = Field(default=3, ge=2, le=10)

    # Phase 3: Context Engineering (V2+)
    context_strategy: CompactionStrategyType = CompactionStrategyType.NONE
    context_window: int = Field(default=16_000, ge=512)
    preserve_constraints: bool = True

    # Phase 4: Long-Term Memory (V3+)
    memory_strategy: MemoryRetrievalStrategy = MemoryRetrievalStrategy.NONE
    seed_procedural_memories: bool = True

    # Phase 4: Dynamic Skill Loading (V4)
    enable_skills: bool = False
    skill_strategy: SkillRoutingStrategy = SkillRoutingStrategy.HYBRID
    skills_dir: str = str(DEFAULT_SKILLS_DIR)

    # Controlled sampling & single-run budget cap
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_run_tokens: int | None = Field(default=None, gt=0)
    max_run_cost: float | None = Field(default=None, gt=0.0)


BUILTIN_PROFILES: dict[str, HarnessProfile] = {
    "V0": HarnessProfile(
        name="V0",
        description="Baseline: Minimal Phase 1 Agent Loop + JSONL Trace only.",
    ),
    "V1": HarnessProfile(
        name="V1",
        description="V0 + Tool validation hints, error recovery backoff, loop detector, and checkpointing.",
        enable_recovery=True,
        enable_loop_detector=True,
        enable_checkpoint=True,
    ),
    "V2": HarnessProfile(
        name="V2",
        description="V1 + Structured context compaction with non-compressible constraint pinning.",
        enable_recovery=True,
        enable_loop_detector=True,
        enable_checkpoint=True,
        context_strategy=CompactionStrategyType.STRUCTURED,
        context_window=16_000,
        preserve_constraints=True,
    ),
    "V3": HarnessProfile(
        name="V3",
        description="V2 + SQLite/FTS5 long-term memory with retrieve-and-rerank.",
        enable_recovery=True,
        enable_loop_detector=True,
        enable_checkpoint=True,
        context_strategy=CompactionStrategyType.STRUCTURED,
        context_window=16_000,
        preserve_constraints=True,
        memory_strategy=MemoryRetrievalStrategy.RETRIEVE_AND_RERANK,
    ),
    "V4": HarnessProfile(
        name="V4",
        description="Full Harness: V3 + Progressive Skill discovery and on-demand loading.",
        enable_recovery=True,
        enable_loop_detector=True,
        enable_checkpoint=True,
        context_strategy=CompactionStrategyType.STRUCTURED,
        context_window=16_000,
        preserve_constraints=True,
        memory_strategy=MemoryRetrievalStrategy.RETRIEVE_AND_RERANK,
        enable_skills=True,
        skill_strategy=SkillRoutingStrategy.HYBRID,
    ),
    # Ablations of V4 (exact match to project.md Section 9.1)
    "V4_no_compaction": HarnessProfile(
        name="V4_no_compaction",
        description="Ablation: V4 without context compaction.",
        enable_recovery=True,
        enable_loop_detector=True,
        enable_checkpoint=True,
        context_strategy=CompactionStrategyType.NONE,
        memory_strategy=MemoryRetrievalStrategy.RETRIEVE_AND_RERANK,
        enable_skills=True,
        skill_strategy=SkillRoutingStrategy.HYBRID,
    ),
    "V4_no_memory": HarnessProfile(
        name="V4_no_memory",
        description="Ablation: V4 without long-term memory.",
        enable_recovery=True,
        enable_loop_detector=True,
        enable_checkpoint=True,
        context_strategy=CompactionStrategyType.STRUCTURED,
        context_window=16_000,
        preserve_constraints=True,
        memory_strategy=MemoryRetrievalStrategy.NONE,
        enable_skills=True,
        skill_strategy=SkillRoutingStrategy.HYBRID,
    ),
    "V4_no_loop_detector": HarnessProfile(
        name="V4_no_loop_detector",
        description="Ablation: V4 without loop detector.",
        enable_recovery=True,
        enable_loop_detector=False,
        enable_checkpoint=True,
        context_strategy=CompactionStrategyType.STRUCTURED,
        context_window=16_000,
        preserve_constraints=True,
        memory_strategy=MemoryRetrievalStrategy.RETRIEVE_AND_RERANK,
        enable_skills=True,
        skill_strategy=SkillRoutingStrategy.HYBRID,
    ),
    "V4_no_skills": HarnessProfile(
        name="V4_no_skills",
        description="Ablation: V4 without dynamic Skill loading.",
        enable_recovery=True,
        enable_loop_detector=True,
        enable_checkpoint=True,
        context_strategy=CompactionStrategyType.STRUCTURED,
        context_window=16_000,
        preserve_constraints=True,
        memory_strategy=MemoryRetrievalStrategy.RETRIEVE_AND_RERANK,
        enable_skills=False,
    ),
}

_DEFAULT_PROCEDURAL_MEMORIES: list[dict[str, str]] = [
    {
        "key": "proc.csv_hygiene",
        "content": "Before writing CSV analysis scripts, read the header to check delimiters (comma or semicolon) and never overwrite raw input CSV files.",
    },
    {
        "key": "proc.code_debug",
        "content": "When debugging Python modules, run the script first to observe exact assertion failures, inspect loop bounds, fix, and re-run to verify.",
    },
    {
        "key": "proc.config_authority",
        "content": "When workspace notes conflict with versioned config files (e.g., v2 JSON config), prioritize the authoritative versioned configuration.",
    },
]


def get_profile(name: str) -> HarnessProfile:
    if name not in BUILTIN_PROFILES:
        available = ", ".join(BUILTIN_PROFILES.keys())
        raise KeyError(f"Unknown Harness profile '{name}'. Available: {available}")
    return BUILTIN_PROFILES[name].model_copy(deep=True)


def build_agent_for_profile(
    profile: HarnessProfile,
    *,
    task: BenchmarkTask,
    model: BaseModelAdapter,
    env: TaskEnvironment,
    workspace: Path,
    trace_sink: TraceSink | None = None,
    input_price_per_million: float = 0.0,
    output_price_per_million: float = 0.0,
) -> tuple[Agent, HarnessContextManager | None, Callable[[], None]]:
    """Construct a configured ``Agent`` matching ``profile`` and return ``(agent, ctx_mgr, cleanup)``."""
    closables: list[Callable[[], None]] = []
    adapter_kind = str(task.setup.get("adapter") or "")
    # Avoid injecting extra workspace/memory/skill tools into strict BFCL mock-tool tasks
    allow_extra_tools = adapter_kind in {"agentbench_os", "stress"}

    # Phase 3: ContextManager
    context_manager: HarnessContextManager | None = None
    if profile.context_strategy != CompactionStrategyType.NONE:
        context_manager = HarnessContextManager(
            budget=ContextBudget.for_window(profile.context_window),
            strategy=profile.context_strategy,
            preserve_constraints=profile.preserve_constraints,
        )
        if allow_extra_tools and "retrieve_history" not in env.registry.list_names():
            env.registry.register(context_manager.make_retrieve_tool())

    # Phase 4: Long-Term Memory
    memory_retriever: MemoryRetriever | None = None
    if profile.memory_strategy != MemoryRetrievalStrategy.NONE:
        mem_store = SQLiteMemoryStore(":memory:")
        closables.append(mem_store.close)
        if profile.seed_procedural_memories:
            for seed in _DEFAULT_PROCEDURAL_MEMORIES:
                mem_store.add_entry(
                    MemoryEntry(
                        content=seed["content"],
                        memory_type=MemoryType.PROCEDURAL,
                        key=seed["key"],
                        source="harness_seed",
                        confidence=0.9,
                        scope="global",
                    )
                )
        memory_retriever = MemoryRetriever(mem_store, strategy=profile.memory_strategy)
        if allow_extra_tools:
            if "save_memory" not in env.registry.list_names():
                env.registry.register(SaveMemoryTool(mem_store))
            if "search_memory" not in env.registry.list_names():
                env.registry.register(SearchMemoryTool(memory_retriever))

    # Phase 4: Progressive Skills
    skill_registry: SkillRegistry | None = None
    if profile.enable_skills and allow_extra_tools:
        skills_path = Path(profile.skills_dir)
        if skills_path.is_dir():
            skill_registry = SkillRegistry(
                skills_root=skills_path,
                strategy=profile.skill_strategy,
            )
            if "discover_skills" not in env.registry.list_names():
                env.registry.register(DiscoverSkillsTool(skill_registry))
            if "load_skill" not in env.registry.list_names():
                env.registry.register(LoadSkillTool(skill_registry))

    # Phase 5: Reliability
    recovery_policy = (
        DefaultErrorRecoveryPolicy(
            max_timeout_retries=profile.max_timeout_retries,
            max_rate_limit_retries=profile.max_rate_limit_retries,
        )
        if profile.enable_recovery
        else None
    )
    loop_detector = (
        ExecutionLoopDetector(stagnant_repeat_threshold=profile.stagnant_repeat_threshold)
        if profile.enable_loop_detector
        else None
    )
    checkpoint_store: SQLiteCheckpointStore | None = None
    if profile.enable_checkpoint:
        checkpoint_store = SQLiteCheckpointStore(":memory:")
        closables.append(checkpoint_store.close)

    budget_guard: RunBudgetGuard | None = None
    if profile.max_run_tokens is not None or profile.max_run_cost is not None:
        budget_guard = RunBudgetGuard(
            max_tokens=profile.max_run_tokens,
            max_cost=profile.max_run_cost,
            input_price_per_million=input_price_per_million,
            output_price_per_million=output_price_per_million,
        )

    agent_cfg = AgentConfig(
        max_steps=task.max_steps,
        workspace=workspace,
        system_prompt=task.system_prompt if task.system_prompt is not None else LEGACY_SYSTEM_PROMPT,
    )
    agent = Agent(
        model=model,
        registry=env.registry,
        config=agent_cfg,
        trace_sink=trace_sink,
        context_manager=context_manager,
        memory_store=memory_retriever if allow_extra_tools else None,
        skill_provider=skill_registry,
        recovery_policy=recovery_policy,
        loop_detector=loop_detector,
        checkpoint_store=checkpoint_store,
        budget_guard=budget_guard,
    )

    def _cleanup() -> None:
        for fn in closables:
            fn()

    return agent, context_manager, _cleanup
