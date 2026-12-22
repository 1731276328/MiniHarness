"""Progressive Skill catalog routes (Tier-1 discovery + lazy Tier-2 loading)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from harness.skills.models import SkillRoutingStrategy
from server.schemas import (
    SkillDetailResponse,
    SkillListItem,
    SkillListResponse,
    SkillScriptContent,
    SkillToggleRequest,
)
from server.session_manager import SessionManager

router = APIRouter(prefix="/api/skills", tags=["skills"])


def _mgr(request: Request) -> SessionManager:
    return request.app.state.manager


@router.get("", response_model=SkillListResponse)
async def list_skills(
    request: Request,
    q: str | None = Query(default=None),
    strategy: SkillRoutingStrategy | None = Query(default=None),
) -> SkillListResponse:
    mgr = _mgr(request)
    disabled = set(mgr.settings.disabled_skills)

    if q and q.strip():
        matches = mgr.skill_registry.search(
            q.strip(),
            limit=max(20, len(mgr.skill_registry)),
            strategy=strategy,
        )
        items = [
            SkillListItem(
                metadata=m.metadata,
                enabled=m.metadata.name not in disabled,
                score=m.score,
            )
            for m in matches
        ]
    else:
        items = [
            SkillListItem(
                metadata=meta,
                enabled=meta.name not in disabled,
                score=None,
            )
            for meta in mgr.skill_registry.list_metadata()
        ]
    return SkillListResponse(skills_dir=str(mgr.skills_dir), skills=items)


@router.post("/refresh", response_model=SkillListResponse)
async def refresh_skills(request: Request) -> SkillListResponse:
    mgr = _mgr(request)
    mgr.refresh_skills()
    disabled = set(mgr.settings.disabled_skills)
    items = [
        SkillListItem(
            metadata=meta,
            enabled=meta.name not in disabled,
        )
        for meta in mgr.skill_registry.list_metadata()
    ]
    return SkillListResponse(skills_dir=str(mgr.skills_dir), skills=items)


@router.get("/{skill_name}", response_model=SkillDetailResponse)
async def get_skill_detail(skill_name: str, request: Request) -> SkillDetailResponse:
    mgr = _mgr(request)
    try:
        doc = mgr.skill_registry.load_skill_document(skill_name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    scripts: list[SkillScriptContent] = []
    for rel, script_path in zip(doc.metadata.scripts, doc.script_paths):
        content = ""
        if script_path.is_file():
            content = script_path.read_text(encoding="utf-8", errors="replace")
        scripts.append(
            SkillScriptContent(
                relative_path=rel,
                absolute_path=str(script_path.resolve()),
                content=content,
            )
        )

    return SkillDetailResponse(
        metadata=doc.metadata,
        enabled=doc.metadata.name not in set(mgr.settings.disabled_skills),
        instructions=doc.instructions,
        scripts=scripts,
    )


@router.patch("/{skill_name}")
async def toggle_skill(
    skill_name: str,
    payload: SkillToggleRequest,
    request: Request,
) -> dict[str, object]:
    mgr = _mgr(request)
    if mgr.skill_registry.get_metadata(skill_name) is None:
        raise HTTPException(status_code=404, detail=f"Skill '{skill_name}' not found.")
    enabled = mgr.set_skill_enabled(skill_name, payload.enabled)
    return {"name": skill_name, "enabled": enabled}
