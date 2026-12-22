"""Workspace file browser & preview routes secured by ``WorkspaceGuard``."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request

from harness.exceptions import WorkspaceSecurityError
from harness.tools.base import WorkspaceGuard
from server.schemas import (
    WorkspaceFileContentResponse,
    WorkspaceFileEntry,
    WorkspaceFilesResponse,
)
from server.session_manager import SessionManager

router = APIRouter(prefix="/api/workspace", tags=["workspace"])

_SKIP_DIRS = frozenset({".git", "__pycache__", "node_modules", ".venv", "venv", ".pytest_cache", ".mypy_cache"})
_MAX_PREVIEW_BYTES = 256 * 1024

_EXT_LANG_MAP = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".vue": "vue",
    ".rs": "rust",
    ".json": "json",
    ".jsonl": "json",
    ".md": "markdown",
    ".csv": "csv",
    ".tsv": "tsv",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".sql": "sql",
    ".sh": "bash",
    ".css": "css",
    ".html": "html",
    ".xml": "xml",
    ".txt": "text",
    ".log": "text",
}


def _mgr(request: Request) -> SessionManager:
    return request.app.state.manager


def _resolve_workspace(request: Request, workspace: str | None) -> WorkspaceGuard:
    ws_str = workspace or _mgr(request).settings.default_workspace
    try:
        return WorkspaceGuard(ws_str)
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/files", response_model=WorkspaceFilesResponse)
async def list_workspace_files(
    request: Request,
    workspace: str | None = Query(default=None),
    run_id: str | None = Query(default=None),
    max_entries: int = Query(default=400, ge=1, le=2000),
) -> WorkspaceFilesResponse:
    guard = _resolve_workspace(request, workspace)
    touched_set: set[str] = set()
    if run_id:
        try:
            detail = _mgr(request).get_run_detail(run_id)
            touched_set = set(detail.touched_files)
        except KeyError:
            pass

    entries: list[WorkspaceFileEntry] = []

    def _walk(directory: Path, depth: int) -> None:
        if len(entries) >= max_entries or depth > 6:
            return
        try:
            children = sorted(
                directory.iterdir(),
                key=lambda p: (not p.is_dir(), p.name.lower()),
            )
        except OSError:
            return

        for child in children:
            if len(entries) >= max_entries:
                return
            if child.name.startswith(".") and child.name not in {".env.example"}:
                continue
            if child.is_dir() and child.name in _SKIP_DIRS:
                continue
            try:
                resolved = guard.resolve_path(str(child), allow_root=False)
            except WorkspaceSecurityError:
                continue
            rel = guard.relative_posix(resolved)
            try:
                stat = child.stat()
                size = 0 if child.is_dir() else stat.st_size
                mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(
                    timespec="seconds"
                )
            except OSError:
                size = 0
                mtime = None

            entries.append(
                WorkspaceFileEntry(
                    path=rel,
                    name=child.name,
                    is_dir=child.is_dir(),
                    size=size,
                    modified_at=mtime,
                    touched=rel in touched_set,
                    depth=depth,
                )
            )
            if child.is_dir():
                _walk(child, depth + 1)

    _walk(guard.root, 0)
    return WorkspaceFilesResponse(workspace=str(guard.root), files=entries)


@router.get("/file", response_model=WorkspaceFileContentResponse)
async def read_workspace_file(
    request: Request,
    path: str = Query(..., min_length=1),
    workspace: str | None = Query(default=None),
) -> WorkspaceFileContentResponse:
    guard = _resolve_workspace(request, workspace)
    try:
        resolved = guard.resolve_path(path, allow_root=False)
    except WorkspaceSecurityError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    if not resolved.exists():
        raise HTTPException(status_code=404, detail=f"File not found: {path}")
    if resolved.is_dir():
        raise HTTPException(status_code=400, detail=f"Path is a directory: {path}")

    raw_bytes = resolved.read_bytes()
    size = len(raw_bytes)
    truncated = size > _MAX_PREVIEW_BYTES
    sample = raw_bytes[:_MAX_PREVIEW_BYTES]

    if b"\x00" in sample[:4096]:
        return WorkspaceFileContentResponse(
            workspace=str(guard.root),
            path=guard.relative_posix(resolved),
            absolute_path=str(resolved),
            size=size,
            language="binary",
            truncated=truncated,
            binary=True,
            content="",
        )

    text = sample.decode("utf-8", errors="replace")
    language = _EXT_LANG_MAP.get(resolved.suffix.lower(), "text")
    return WorkspaceFileContentResponse(
        workspace=str(guard.root),
        path=guard.relative_posix(resolved),
        absolute_path=str(resolved),
        size=size,
        language=language,
        truncated=truncated,
        binary=False,
        content=text,
    )
