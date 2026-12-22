"""Progressive Skill catalog routes (Tier-1 discovery, lazy Tier-2 loading, and manual SKILL.md CRUD)."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request

from harness.skills.models import SkillRoutingStrategy
from server.schemas import (
    SkillCreateRequest,
    SkillDetailResponse,
    SkillListItem,
    SkillListResponse,
    SkillScriptContent,
    SkillToggleRequest,
    SkillUpdateRequest,
)
from server.session_manager import SessionManager

router = APIRouter(prefix="/api/skills", tags=["skills"])

_SAFE_SKILL_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")


def _mgr(request: Request) -> SessionManager:
    return request.app.state.manager


def _clean_frontmatter_scalar(value: str) -> str:
    return " ".join(value.replace("\r", " ").replace("\n", " ").split()).strip()


def _render_skill_markdown(
    *,
    name: str,
    description: str,
    domain: str,
    use_cases: list[str],
    required_tools: list[str],
    instructions: str,
) -> str:
    clean_cases = [_clean_frontmatter_scalar(c).replace(",", " ") for c in use_cases if c.strip()]
    clean_tools = [_clean_frontmatter_scalar(t).replace(",", " ") for t in required_tools if t.strip()]
    lines = [
        "---",
        f"name: {_clean_frontmatter_scalar(name)}",
        f"description: {_clean_frontmatter_scalar(description)}",
        f"domain: {_clean_frontmatter_scalar(domain) or 'general'}",
        f"use_cases: [{', '.join(clean_cases)}]",
        f"required_tools: [{', '.join(clean_tools)}]",
        "---",
        "",
        instructions.strip(),
        "",
    ]
    return "\n".join(lines)


def _resolve_skill_dir(skills_root: Path, name: str) -> Path:
    if not _SAFE_SKILL_NAME_RE.match(name):
        raise HTTPException(
            status_code=400,
            detail="Skill name must start with a letter/digit and contain only letters, digits, '.', '_', or '-'.",
        )
    root = skills_root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    candidate = (root / name).resolve()
    if not candidate.is_relative_to(root) or candidate == root:
        raise HTTPException(status_code=403, detail="Invalid skill path outside skills directory.")
    return candidate


def _build_detail_response(mgr: SessionManager, skill_name: str) -> SkillDetailResponse:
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


@router.post("", response_model=SkillDetailResponse, status_code=201)
async def create_skill(
    payload: SkillCreateRequest,
    request: Request,
) -> SkillDetailResponse:
    mgr = _mgr(request)
    name = payload.name.strip()
    skill_dir = _resolve_skill_dir(mgr.skills_dir, name)
    skill_md = skill_dir / "SKILL.md"
    if skill_md.exists() or mgr.skill_registry.get_metadata(name) is not None:
        raise HTTPException(status_code=409, detail=f"Skill '{name}' already exists.")

    skill_dir.mkdir(parents=True, exist_ok=True)
    rendered = _render_skill_markdown(
        name=name,
        description=payload.description,
        domain=payload.domain,
        use_cases=payload.use_cases,
        required_tools=payload.required_tools,
        instructions=payload.instructions,
    )
    skill_md.write_text(rendered, encoding="utf-8")
    mgr.refresh_skills()
    return _build_detail_response(mgr, name)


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
    return _build_detail_response(_mgr(request), skill_name)


@router.put("/{skill_name}", response_model=SkillDetailResponse)
async def update_skill(
    skill_name: str,
    payload: SkillUpdateRequest,
    request: Request,
) -> SkillDetailResponse:
    mgr = _mgr(request)
    try:
        existing_doc = mgr.skill_registry.load_skill_document(skill_name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if not existing_doc.metadata.skill_path:
        raise HTTPException(status_code=400, detail="In-memory skill cannot be edited on disk.")

    skill_md = Path(existing_doc.metadata.skill_path).resolve()
    if not skill_md.is_relative_to(mgr.skills_dir.resolve()):
        raise HTTPException(status_code=403, detail="Skill path lies outside skills directory.")

    meta = existing_doc.metadata
    rendered = _render_skill_markdown(
        name=meta.name,
        description=payload.description if payload.description is not None else meta.description,
        domain=payload.domain if payload.domain is not None else meta.domain,
        use_cases=payload.use_cases if payload.use_cases is not None else meta.use_cases,
        required_tools=(
            payload.required_tools if payload.required_tools is not None else meta.required_tools
        ),
        instructions=(
            payload.instructions if payload.instructions is not None else existing_doc.instructions
        ),
    )
    skill_md.write_text(rendered, encoding="utf-8")
    mgr.refresh_skills()
    return _build_detail_response(mgr, meta.name)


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


@router.delete("/{skill_name}")
async def delete_skill(skill_name: str, request: Request) -> dict[str, bool]:
    mgr = _mgr(request)
    meta = mgr.skill_registry.get_metadata(skill_name)
    if meta is None or not meta.skill_path:
        raise HTTPException(status_code=404, detail=f"Skill '{skill_name}' not found.")

    skill_dir = Path(meta.skill_path).resolve().parent
    root = mgr.skills_dir.resolve()
    if not skill_dir.is_relative_to(root) or skill_dir == root:
        raise HTTPException(status_code=403, detail="Skill path lies outside skills directory.")

    shutil.rmtree(skill_dir)
    if skill_name in mgr.settings.disabled_skills:
        mgr.set_skill_enabled(skill_name, True)
    mgr.refresh_skills()
    return {"deleted": True}
