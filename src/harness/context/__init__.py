"""Context Engineering module (Phase 3): budgets, compaction, history archive, Prompt Cache."""

from harness.context.budget import BudgetReport, ContextBudget, TokenEstimator, measure_budget
from harness.context.cache import (
    PromptCacheAnalyzer,
    PromptCacheOptimizer,
    PromptCacheReport,
    TurnCacheSnapshot,
    analyze_dynamic_tool_tradeoff,
    canonicalize_tools,
    detect_volatile_prefix_patterns,
)
from harness.context.compaction import (
    ArchivedRecord,
    BaseCompactionStrategy,
    CompactionOutcome,
    CompactionStrategyType,
    HistoryArchive,
    SelectiveRetrievalCompactor,
    SlidingWindowCompactor,
    StructuredCompactor,
    StructuredTaskState,
    SummarizationCompactor,
    create_compactor,
    extract_constraints,
    group_into_atomic_blocks,
    mark_non_compressible,
)
from harness.context.manager import HarnessContextManager, RetrieveHistoryTool

__all__ = [
    "ArchivedRecord",
    "BaseCompactionStrategy",
    "BudgetReport",
    "CompactionOutcome",
    "CompactionStrategyType",
    "ContextBudget",
    "HarnessContextManager",
    "HistoryArchive",
    "PromptCacheAnalyzer",
    "PromptCacheOptimizer",
    "PromptCacheReport",
    "RetrieveHistoryTool",
    "SelectiveRetrievalCompactor",
    "SlidingWindowCompactor",
    "StructuredCompactor",
    "StructuredTaskState",
    "SummarizationCompactor",
    "TokenEstimator",
    "TurnCacheSnapshot",
    "analyze_dynamic_tool_tradeoff",
    "canonicalize_tools",
    "create_compactor",
    "detect_volatile_prefix_patterns",
    "extract_constraints",
    "group_into_atomic_blocks",
    "mark_non_compressible",
    "measure_budget",
]
