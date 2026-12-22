"""Data models for the Phase 4 Skill system."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field


class SkillRoutingStrategy(StrEnum):
    """Five Skill retrieval/routing strategies compared in ``project.md`` Section 7.2."""

    INJECT_ALL = "inject_all"
    KEYWORD = "keyword"
    VECTOR = "vector"
    HYBRID = "hybrid"
    HIERARCHICAL = "hierarchical"


class SkillMetadata(BaseModel):
    """Tier-1 compact skill metadata indexed for progressive discovery."""

    name: str
    description: str
    domain: str = "general"
    use_cases: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    skill_path: str | None = None
    scripts: list[str] = Field(default_factory=list)

    def compact_summary(self) -> dict[str, object]:
        return {
            "name": self.name,
            "domain": self.domain,
            "description": self.description,
            "use_cases": self.use_cases,
            "required_tools": self.required_tools,
            "has_scripts": bool(self.scripts),
        }

    def index_text(self) -> str:
        return " ".join(
            [
                self.name,
                self.domain,
                self.description,
                " ".join(self.use_cases),
                " ".join(self.required_tools),
            ]
        )


class SkillDocument(BaseModel):
    """Tier-2 full skill payload loaded lazily on demand."""

    metadata: SkillMetadata
    instructions: str
    script_paths: list[Path] = Field(default_factory=list)


class SkillMatch(BaseModel):
    """Ranked skill discovery result."""

    metadata: SkillMetadata
    score: float
    strategy: SkillRoutingStrategy
    matched_domain: str | None = None
