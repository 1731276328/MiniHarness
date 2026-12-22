"""Memory retrieval strategies (5 strategies) and Agent-facing memory tools (Phase 4)."""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from harness.memory.store import (
    MemoryEntry,
    MemoryType,
    SQLiteMemoryStore,
    build_bilingual_search_tokens,
)
from harness.messages import Message
from harness.tools.base import BaseTool, ToolIdempotency


class MemoryRetrievalStrategy(StrEnum):
    """Five memory retrieval strategies compared in ``project.md`` Section 7.1."""

    NONE = "none"
    INJECT_ALL = "inject_all"
    TOP_K_KEYWORD = "top_k_keyword"
    THRESHOLD_FILTER = "threshold_filter"
    RETRIEVE_AND_RERANK = "retrieve_and_rerank"


class RetrievedMemory(BaseModel):
    """Retrieved memory paired with relevance score and explainable reason."""

    entry: MemoryEntry
    keyword_score: float = 0.0
    final_score: float = 0.0
    reason: str = ""


def _recency_score(iso_timestamp: str, *, half_life_days: float = 14.0) -> float:
    try:
        dt = datetime.fromisoformat(iso_timestamp)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age_days = max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0)
        return round(math.exp(-math.log(2.0) * age_days / half_life_days), 4)
    except ValueError:
        return 0.5


def _token_overlap_ratio(query: str, text: str) -> float:
    q_toks = set(build_bilingual_search_tokens(query).split())
    t_toks = set(build_bilingual_search_tokens(text).split())
    if not q_toks or not t_toks:
        return 0.0
    return len(q_toks & t_toks) / len(q_toks)


class MemoryRetriever:
    """Configurable retriever implementing all 5 Phase 4 memory strategies."""

    def __init__(
        self,
        store: SQLiteMemoryStore,
        *,
        strategy: MemoryRetrievalStrategy | str = MemoryRetrievalStrategy.RETRIEVE_AND_RERANK,
        top_k: int = 5,
        relevance_threshold: float = 0.25,
        scope: str = "global",
    ) -> None:
        self.store = store
        self.strategy = (
            MemoryRetrievalStrategy(strategy) if isinstance(strategy, str) else strategy
        )
        self.top_k = top_k
        self.relevance_threshold = relevance_threshold
        self.scope = scope

    def search(
        self,
        query: str,
        *,
        limit: int | None = None,
        scope: str | None = None,
        memory_types: list[MemoryType] | None = None,
    ) -> list[RetrievedMemory]:
        k = limit if limit is not None else self.top_k
        eff_scope = scope or self.scope

        if self.strategy == MemoryRetrievalStrategy.NONE:
            return []

        if self.strategy == MemoryRetrievalStrategy.INJECT_ALL:
            entries = self.store.list_entries(active_only=True, scope=eff_scope)
            if memory_types:
                allowed = set(memory_types)
                entries = [e for e in entries if e.memory_type in allowed]
            self.store.touch_entries([e.id for e in entries])
            return [
                RetrievedMemory(
                    entry=e,
                    keyword_score=1.0,
                    final_score=e.confidence,
                    reason="inject_all strategy",
                )
                for e in entries
            ]

        if self.strategy == MemoryRetrievalStrategy.TOP_K_KEYWORD:
            hits = self.store.search_fts5(query, limit=k, scope=eff_scope, memory_types=memory_types)
            self.store.touch_entries([e.id for e, _ in hits])
            return [
                RetrievedMemory(
                    entry=e,
                    keyword_score=score,
                    final_score=score,
                    reason=f"FTS5 keyword match (score={score:.3f})",
                )
                for e, score in hits
            ]

        if self.strategy == MemoryRetrievalStrategy.THRESHOLD_FILTER:
            hits = self.store.search_fts5(
                query, limit=max(k * 3, 15), scope=eff_scope, memory_types=memory_types
            )
            filtered: list[RetrievedMemory] = []
            for entry, bm25_score in hits:
                overlap = _token_overlap_ratio(query, f"{entry.content} {entry.key or ''}")
                combined = round(0.6 * bm25_score + 0.4 * overlap, 4)
                if combined >= self.relevance_threshold:
                    filtered.append(
                        RetrievedMemory(
                            entry=entry,
                            keyword_score=bm25_score,
                            final_score=combined,
                            reason=f"Passed threshold {self.relevance_threshold:.2f} (score={combined:.3f})",
                        )
                    )
            selected = filtered[:k]
            self.store.touch_entries([r.entry.id for r in selected])
            return selected

        # RETRIEVE_AND_RERANK: wide FTS5 recall -> multi-factor rerank (relevance + overlap + confidence + recency + scope)
        candidates = self.store.search_fts5(
            query, limit=max(k * 4, 20), scope=eff_scope, memory_types=memory_types
        )
        reranked: list[RetrievedMemory] = []
        for entry, bm25_score in candidates:
            overlap = _token_overlap_ratio(query, f"{entry.content} {entry.key or ''}")
            recency = _recency_score(entry.last_accessed_at)
            scope_bonus = 0.08 if (eff_scope != "global" and entry.scope == eff_scope) else 0.0
            final = round(
                0.45 * bm25_score + 0.25 * overlap + 0.20 * entry.confidence + 0.10 * recency + scope_bonus,
                4,
            )
            if final < self.relevance_threshold:
                continue
            reason = (
                f"reranked={final:.3f} (fts={bm25_score:.2f}, overlap={overlap:.2f}, "
                f"conf={entry.confidence:.2f}, recency={recency:.2f})"
            )
            reranked.append(
                RetrievedMemory(
                    entry=entry,
                    keyword_score=bm25_score,
                    final_score=final,
                    reason=reason,
                )
            )
        reranked.sort(key=lambda r: r.final_score, reverse=True)
        selected = reranked[:k]
        self.store.touch_entries([r.entry.id for r in selected])
        return selected

    def format_context_message(self, retrieved: list[RetrievedMemory]) -> Message | None:
        """Format retrieved memories as a Prompt-Cache-friendly dynamic context message."""
        if not retrieved:
            return None
        lines = ["[Relevant Long-Term Memories]"]
        for item in retrieved:
            e = item.entry
            key_str = f" key={e.key}" if e.key else ""
            lines.append(
                f"- ({e.memory_type.value}, conf={e.confidence:.2f}, scope={e.scope}{key_str}): "
                f"{e.content} [{item.reason}]"
            )
        msg = Message.user("\n".join(lines))
        msg.metadata["context_zone"] = "memory"
        return msg

    # Satisfies harness.interfaces.MemoryStore Protocol so MemoryRetriever can be passed directly to Agent
    async def retrieve(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        items = self.search(query, limit=limit)
        return [
            {
                **item.entry.model_dump(mode="json"),
                "score": item.final_score,
                "reason": item.reason,
            }
            for item in items
        ]

    async def write(self, entry: dict[str, Any]) -> str:
        return await self.store.write(entry)


class SaveMemoryArgs(BaseModel):
    content: str = Field(..., min_length=6, description="Concise fact, preference, lesson, or verified procedure to remember.")
    memory_type: MemoryType = Field(default=MemoryType.SEMANTIC, description="semantic, episodic, or procedural.")
    key: str | None = Field(default=None, description="Optional canonical key for conflict detection (e.g. 'user.output_format').")
    confidence: float = Field(default=0.85, ge=0.0, le=1.0, description="Confidence score in [0, 1].")
    scope: str = Field(default="global", description="Memory scope (e.g. 'global' or 'project:MiniHarness').")


class SaveMemoryTool(BaseTool):
    name: ClassVar[str] = "save_memory"
    description: ClassVar[str] = (
        "Persist an important fact, user preference, verified procedure, or task lesson into long-term memory."
    )
    args_schema: ClassVar[type[BaseModel]] = SaveMemoryArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.NON_IDEMPOTENT

    def __init__(self, store: SQLiteMemoryStore, source: str = "agent_tool") -> None:
        self.store = store
        self.source = source

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, SaveMemoryArgs)
        entry = MemoryEntry(
            content=args.content,
            memory_type=args.memory_type,
            key=args.key,
            confidence=args.confidence,
            scope=args.scope,
            source=self.source,
        )
        decision = self.store.add_entry(entry)
        return json.dumps(decision.model_dump(mode="json"), ensure_ascii=False)


class SearchMemoryArgs(BaseModel):
    query: str = Field(..., min_length=1, description="Search query for long-term memory.")
    limit: int = Field(default=5, ge=1, le=20, description="Maximum memories to return.")


class SearchMemoryTool(BaseTool):
    name: ClassVar[str] = "search_memory"
    description: ClassVar[str] = "Search persistent long-term memory for relevant facts, preferences, or past procedures."
    args_schema: ClassVar[type[BaseModel]] = SearchMemoryArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.READ_ONLY

    def __init__(self, retriever: MemoryRetriever) -> None:
        self.retriever = retriever

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, SearchMemoryArgs)
        hits = self.retriever.search(args.query, limit=args.limit)
        if not hits:
            return "No relevant long-term memories found."
        payload = [
            {
                "id": h.entry.id,
                "type": h.entry.memory_type.value,
                "content": h.entry.content,
                "confidence": h.entry.confidence,
                "score": h.final_score,
                "reason": h.reason,
            }
            for h in hits
        ]
        return json.dumps(payload, ensure_ascii=False, indent=2)
