"""Scalable SkillRegistry implementing ``SkillProvider`` with 5 routing strategies (Phase 4).

Designed to scale cleanly from 10 to 100,000+ skills in pure Python using:
- Compact inverted BM25 index for ``keyword`` retrieval.
- Normalized sparse concept + character n-gram inverted index for ``vector`` cosine similarity.
- RRF/weighted fusion for ``hybrid`` retrieval.
- Two-stage domain-bucketed inverted index for ``hierarchical`` routing.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from harness.messages import Message
from harness.skills.loader import SkillLoader
from harness.skills.models import (
    SkillDocument,
    SkillMatch,
    SkillMetadata,
    SkillRoutingStrategy,
)
from harness.tools.base import BaseTool, ToolIdempotency

_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

# Lightweight bilingual semantic concept map so vector search captures paraphrases offline
_CONCEPT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "concept_tabular": ("csv", "tsv", "table", "tabular", "spreadsheet", "column", "dataset", "aggregate", "表格", "数据表", "统计"),
    "concept_code": ("code", "bug", "review", "lint", "refactor", "audit", "static", "ast", "python", "java", "代码", "审查", "缺陷"),
    "concept_research": ("research", "paper", "literature", "summary", "synthesize", "citation", "report", "notes", "论文", "综述", "研究", "总结"),
    "concept_visual": ("plot", "chart", "graph", "figure", "visual", "visualization", "matplotlib", "bar", "scatter", "绘图", "图表", "可视化"),
    "concept_db": ("sql", "sqlite", "database", "query", "schema", "postgres", "mysql", "数据库", "查询"),
    "concept_devops": ("docker", "kubernetes", "deploy", "ci", "cd", "pipeline", "container", "ops", "部署", "容器"),
    "concept_security": ("security", "auth", "token", "encrypt", "vulnerability", "secret", "permission", "安全", "权限", "漏洞"),
    "concept_finance": ("finance", "budget", "invoice", "revenue", "tax", "cost", "pricing", "财务", "预算", "费用"),
    "concept_ml": ("model", "training", "evaluation", "benchmark", "embedding", "prompt", "llm", "模型", "评测"),
    "concept_os": ("shell", "linux", "filesystem", "log", "process", "cron", "bash", "日志", "系统"),
}

_TOKEN_TO_CONCEPT: dict[str, str] = {
    syn: concept for concept, syns in _CONCEPT_SYNONYMS.items() for syn in syns
}


def _extract_keyword_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for w in _WORD_RE.findall(text.lower()):
        if len(w) >= 2:
            tokens.append(w)
    for run in _CJK_RUN_RE.findall(text):
        for ch in run:
            tokens.append(ch)
        for i in range(len(run) - 1):
            tokens.append(run[i : i + 2])
    return tokens


def _extract_vector_features(text: str) -> Counter[str]:
    """Build sparse semantic concept + subword 3-gram feature weights."""
    feats: Counter[str] = Counter()
    words = _extract_keyword_tokens(text)
    for w in words:
        feats[f"w:{w}"] += 1.0
        concept = _TOKEN_TO_CONCEPT.get(w)
        if concept:
            feats[concept] += 2.5
        # Character 3-grams for English stem/morphological matching (e.g. visualize <-> visualization)
        if w.isascii() and len(w) >= 4:
            for i in range(len(w) - 2):
                feats[f"g:{w[i:i+3]}"] += 0.35
    return feats


class SkillRegistry:
    """Progressive Skill index and multi-strategy router implementing ``SkillProvider``."""

    def __init__(
        self,
        *,
        skills_root: Path | str | None = None,
        strategy: SkillRoutingStrategy | str = SkillRoutingStrategy.HYBRID,
        top_domains: int = 2,
    ) -> None:
        self._loader = SkillLoader(skills_root) if skills_root is not None else None
        self.strategy = (
            SkillRoutingStrategy(strategy) if isinstance(strategy, str) else strategy
        )
        self.top_domains = top_domains

        self._skills: list[SkillMetadata] = []
        self._by_name: dict[str, int] = {}
        self._doc_cache: dict[str, SkillDocument] = {}

        # Inverted indices (built lazily or via rebuild_index())
        self._index_dirty = False
        self._kw_postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        self._kw_doc_len: list[int] = []
        self._kw_avg_dl: float = 1.0

        self._vec_postings: dict[str, list[tuple[int, float]]] = defaultdict(list)

        self._domain_docs: dict[str, list[int]] = defaultdict(list)
        self._domain_kw_postings: dict[str, list[tuple[str, int]]] = defaultdict(list)
        self._domain_doc_counts: dict[str, int] = {}

        if self._loader is not None:
            self.register_many(self._loader.scan_metadata())

    def __len__(self) -> int:
        return len(self._skills)

    def register(self, metadata: SkillMetadata) -> None:
        if metadata.name in self._by_name:
            idx = self._by_name[metadata.name]
            self._skills[idx] = metadata
        else:
            self._by_name[metadata.name] = len(self._skills)
            self._skills.append(metadata)
        self._doc_cache.pop(metadata.name, None)
        self._index_dirty = True

    def register_many(self, items: list[SkillMetadata]) -> None:
        for item in items:
            if item.name in self._by_name:
                self._skills[self._by_name[item.name]] = item
            else:
                self._by_name[item.name] = len(self._skills)
                self._skills.append(item)
        self._index_dirty = True

    def get_metadata(self, name: str) -> SkillMetadata | None:
        idx = self._by_name.get(name)
        return self._skills[idx] if idx is not None else None

    def list_metadata(self) -> list[SkillMetadata]:
        return list(self._skills)

    def rebuild_index(self) -> None:
        """Build inverted keyword, sparse-vector, and hierarchical domain indices."""
        self._kw_postings = defaultdict(list)
        self._kw_doc_len = []
        self._vec_postings = defaultdict(list)
        self._domain_docs = defaultdict(list)
        domain_term_freq: dict[str, Counter[str]] = defaultdict(Counter)

        total_dl = 0
        for doc_id, skill in enumerate(self._skills):
            text = skill.index_text()

            # 1. Keyword BM25 postings
            kw_toks = _extract_keyword_tokens(text)
            dl = len(kw_toks)
            self._kw_doc_len.append(dl)
            total_dl += dl
            kw_tf = Counter(kw_toks)
            for tok, freq in kw_tf.items():
                self._kw_postings[tok].append((doc_id, freq))

            # 2. Sparse normalized concept + n-gram vector postings
            vec_feats = _extract_vector_features(text)
            norm = math.sqrt(sum(w * w for w in vec_feats.values())) or 1.0
            for feat, w in vec_feats.items():
                self._vec_postings[feat].append((doc_id, w / norm))

            # 3. Domain bucket & domain-level token profile for hierarchical routing
            dom = skill.domain.lower()
            self._domain_docs[dom].append(doc_id)
            for tok in kw_tf:
                domain_term_freq[dom][tok] += 1
            for feat in vec_feats:
                if feat.startswith("concept_"):
                    domain_term_freq[dom][feat] += 2

        n_docs = len(self._skills)
        self._kw_avg_dl = (total_dl / n_docs) if n_docs > 0 else 1.0

        self._domain_kw_postings = defaultdict(list)
        self._domain_doc_counts = {dom: len(ids) for dom, ids in self._domain_docs.items()}
        for dom, counter in domain_term_freq.items():
            for tok, cnt in counter.items():
                self._domain_kw_postings[tok].append((dom, cnt))

        self._index_dirty = False

    def _ensure_index(self) -> None:
        if self._index_dirty:
            self.rebuild_index()

    def _score_keyword(
        self,
        query: str,
        *,
        allowed_docs: set[int] | None = None,
    ) -> dict[int, float]:
        q_toks = list(dict.fromkeys(_extract_keyword_tokens(query)))
        if not q_toks or not self._skills:
            return {}

        n_docs = len(self._skills)
        k1 = 1.5
        b = 0.75
        avg_dl = self._kw_avg_dl or 1.0
        scores: dict[int, float] = defaultdict(float)

        for tok in q_toks:
            postings = self._kw_postings.get(tok)
            if not postings:
                continue
            df = len(postings)
            idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
            for doc_id, tf in postings:
                if allowed_docs is not None and doc_id not in allowed_docs:
                    continue
                dl = self._kw_doc_len[doc_id]
                denom = tf + k1 * (1.0 - b + b * (dl / avg_dl))
                scores[doc_id] += idf * ((tf * (k1 + 1.0)) / denom)
        return scores

    def _score_vector(
        self,
        query: str,
        *,
        allowed_docs: set[int] | None = None,
    ) -> dict[int, float]:
        q_feats = _extract_vector_features(query)
        if not q_feats or not self._skills:
            return {}

        q_norm = math.sqrt(sum(w * w for w in q_feats.values())) or 1.0
        scores: dict[int, float] = defaultdict(float)

        for feat, qw in q_feats.items():
            postings = self._vec_postings.get(feat)
            if not postings:
                continue
            qw_norm = qw / q_norm
            for doc_id, dw_norm in postings:
                if allowed_docs is not None and doc_id not in allowed_docs:
                    continue
                scores[doc_id] += qw_norm * dw_norm
        return scores

    def _route_domains(self, query: str) -> list[str]:
        """Stage 1 of hierarchical routing: pick top-M relevant domains."""
        q_toks = set(_extract_keyword_tokens(query))
        q_feats = _extract_vector_features(query)
        for feat in q_feats:
            if feat.startswith("concept_"):
                q_toks.add(feat)

        domain_scores: dict[str, float] = defaultdict(float)
        n_domains = max(1, len(self._domain_docs))

        for tok in q_toks:
            postings = self._domain_kw_postings.get(tok)
            if not postings:
                continue
            idf = math.log((n_domains + 1.0) / (len(postings) + 1.0)) + 1.0
            for dom, count in postings:
                doc_cnt = max(1, self._domain_doc_counts.get(dom, 1))
                # Normalize by domain size so large domains do not dominate small specialized ones
                tf_ratio = math.log1p(count) / math.log1p(doc_cnt + 1.0)
                domain_scores[dom] += idf * tf_ratio

        if not domain_scores:
            return list(self._domain_docs.keys())[: self.top_domains]
        ranked = sorted(domain_scores.items(), key=lambda kv: kv[1], reverse=True)
        return [dom for dom, _ in ranked[: self.top_domains]]

    def search(
        self,
        query: str,
        *,
        limit: int = 5,
        strategy: SkillRoutingStrategy | str | None = None,
    ) -> list[SkillMatch]:
        """Discover candidate skills using the configured or overridden routing strategy."""
        self._ensure_index()
        strat = (
            SkillRoutingStrategy(strategy)
            if isinstance(strategy, str)
            else (strategy or self.strategy)
        )

        if not self._skills:
            return []

        if strat == SkillRoutingStrategy.INJECT_ALL:
            return [
                SkillMatch(metadata=s, score=1.0, strategy=strat)
                for s in self._skills[:limit]
            ]

        if strat == SkillRoutingStrategy.KEYWORD:
            scores = self._score_keyword(query)
            ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:limit]
            return [
                SkillMatch(metadata=self._skills[doc_id], score=round(sc, 4), strategy=strat)
                for doc_id, sc in ranked
            ]

        if strat == SkillRoutingStrategy.VECTOR:
            scores = self._score_vector(query)
            ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:limit]
            return [
                SkillMatch(metadata=self._skills[doc_id], score=round(sc, 4), strategy=strat)
                for doc_id, sc in ranked
            ]

        if strat == SkillRoutingStrategy.HYBRID:
            kw_scores = self._score_keyword(query)
            vec_scores = self._score_vector(query)
            fused = _fuse_scores(kw_scores, vec_scores)
            ranked = sorted(fused.items(), key=lambda kv: kv[1], reverse=True)[:limit]
            return [
                SkillMatch(metadata=self._skills[doc_id], score=round(sc, 4), strategy=strat)
                for doc_id, sc in ranked
            ]

        # HIERARCHICAL: Stage 1 domain routing -> Stage 2 in-domain hybrid ranking
        chosen_domains = self._route_domains(query)
        allowed_docs: set[int] = set()
        for dom in chosen_domains:
            allowed_docs.update(self._domain_docs.get(dom, ()))

        kw_scores = self._score_keyword(query, allowed_docs=allowed_docs)
        vec_scores = self._score_vector(query, allowed_docs=allowed_docs)
        fused = _fuse_scores(kw_scores, vec_scores)
        ranked = sorted(fused.items(), key=lambda kv: kv[1], reverse=True)[:limit]
        return [
            SkillMatch(
                metadata=self._skills[doc_id],
                score=round(sc, 4),
                strategy=strat,
                matched_domain=self._skills[doc_id].domain,
            )
            for doc_id, sc in ranked
        ]

    def load_skill_document(self, skill_name: str) -> SkillDocument:
        """Tier-2 progressive load: read full instructions only when requested."""
        if skill_name in self._doc_cache:
            return self._doc_cache[skill_name]
        meta = self.get_metadata(skill_name)
        if meta is None:
            raise KeyError(f"Skill '{skill_name}' not found.")
        loader = self._loader or SkillLoader(Path("."))
        doc = loader.load_document(meta)
        self._doc_cache[skill_name] = doc
        return doc

    def format_discovery_context(self, matches: list[SkillMatch]) -> Message | None:
        """Render ONLY Tier-1 skill metadata for progressive loading (after static prefix)."""
        if not matches:
            return None
        lines = [
            "[Available Relevant Skills — Tier-1 Metadata Only]",
            "Call `load_skill(skill_name=...)` to load detailed instructions on demand when needed:",
        ]
        for m in matches:
            s = m.metadata
            tools_str = ", ".join(s.required_tools) if s.required_tools else "any"
            lines.append(
                f"- {s.name} (domain={s.domain}, tools=[{tools_str}]): {s.description}"
            )
        msg = Message.user("\n".join(lines))
        msg.metadata["context_zone"] = "skill"
        return msg

    # ------------------------------------------------------------------
    # harness.interfaces.SkillProvider Protocol methods
    # ------------------------------------------------------------------

    async def discover(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        matches = self.search(query, limit=limit)
        return [
            {
                **m.metadata.compact_summary(),
                "score": m.score,
                "strategy": m.strategy.value,
            }
            for m in matches
        ]

    async def load(self, skill_name: str) -> str:
        doc = self.load_skill_document(skill_name)
        header = [
            f"[Loaded Skill: {doc.metadata.name} | domain={doc.metadata.domain}]",
            f"Required tools: {', '.join(doc.metadata.required_tools) or 'none'}",
        ]
        if doc.script_paths:
            header.append(
                "Optional scripts: " + ", ".join(str(p) for p in doc.script_paths)
            )
        return "\n".join(header) + "\n\n" + doc.instructions


def _fuse_scores(kw_scores: dict[int, float], vec_scores: dict[int, float]) -> dict[int, float]:
    """Normalize and combine keyword BM25 and sparse vector cosine similarity."""
    max_kw = max(kw_scores.values(), default=0.0) or 1.0
    max_vec = max(vec_scores.values(), default=0.0) or 1.0
    all_ids = set(kw_scores.keys()) | set(vec_scores.keys())
    return {
        doc_id: 0.55 * (kw_scores.get(doc_id, 0.0) / max_kw)
        + 0.45 * (vec_scores.get(doc_id, 0.0) / max_vec)
        for doc_id in all_ids
    }


class DiscoverSkillsArgs(BaseModel):
    query: str = Field(..., min_length=1, description="Task description or topic to search relevant skills.")
    limit: int = Field(default=5, ge=1, le=20, description="Max skills to return.")


class DiscoverSkillsTool(BaseTool):
    name: ClassVar[str] = "discover_skills"
    description: ClassVar[str] = (
        "Search the Skill Registry and return Tier-1 metadata (name, description, domain) for matching skills."
    )
    args_schema: ClassVar[type[BaseModel]] = DiscoverSkillsArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.READ_ONLY

    def __init__(self, registry: SkillRegistry) -> None:
        self.registry = registry

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, DiscoverSkillsArgs)
        results = await self.registry.discover(args.query, limit=args.limit)
        if not results:
            return "No matching skills found."
        return json.dumps(results, ensure_ascii=False, indent=2)


class LoadSkillArgs(BaseModel):
    skill_name: str = Field(..., min_length=1, description="Exact name of the skill to load.")


class LoadSkillTool(BaseTool):
    name: ClassVar[str] = "load_skill"
    description: ClassVar[str] = (
        "Progressively load the full instructions and optional script paths for a discovered skill."
    )
    args_schema: ClassVar[type[BaseModel]] = LoadSkillArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.READ_ONLY

    def __init__(self, registry: SkillRegistry) -> None:
        self.registry = registry

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, LoadSkillArgs)
        try:
            return await self.registry.load(args.skill_name.strip())
        except KeyError as exc:
            return f"[Error] {exc}"
