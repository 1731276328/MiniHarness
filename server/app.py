"""FastAPI application entry point for the MiniHarness Desktop local sidecar."""

from __future__ import annotations

import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware

from server.routes import checkpoints, extensions, memory, projects, runs, settings, skills, workspace
from server.session_manager import ModelFactory, SessionManager


def _verify_token_factory(expected_token: str | None):
    async def _verify_token(
        request: Request,
        token: str | None = Query(default=None),
    ) -> None:
        if not expected_token:
            return
        auth_header = request.headers.get("authorization", "")
        bearer = ""
        if auth_header.lower().startswith("bearer "):
            bearer = auth_header[7:].strip()
        candidate = bearer or (token or "")
        if not candidate or not secrets.compare_digest(candidate, expected_token):
            raise HTTPException(status_code=401, detail="Invalid or missing desktop auth token.")

    return _verify_token


def create_app(
    *,
    data_dir: Path | None = None,
    skills_dir: Path | None = None,
    default_workspace: Path | None = None,
    auth_token: str | None = None,
    model_factory: ModelFactory | None = None,
) -> FastAPI:
    """Create and configure the MiniHarness Desktop FastAPI application."""
    resolved_token = (
        auth_token
        if auth_token is not None
        else (os.getenv("MINIHARNESS_DESKTOP_TOKEN") or None)
    )

    manager = SessionManager(
        data_dir=data_dir,
        skills_dir=skills_dir,
        default_workspace=default_workspace,
        model_factory=model_factory,
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.manager = manager
        try:
            yield
        finally:
            await manager.aclose()

    application = FastAPI(
        title="MiniHarness Desktop Server",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.state.manager = manager

    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:1420",
            "http://127.0.0.1:1420",
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "tauri://localhost",
            "https://tauri.localhost",
        ],
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.get("/api/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "service": "miniharness-desktop",
            "auth_required": bool(resolved_token),
        }

    auth_dep = [Depends(_verify_token_factory(resolved_token))]
    application.include_router(extensions.router, dependencies=auth_dep)
    application.include_router(projects.router, dependencies=auth_dep)
    application.include_router(runs.router, dependencies=auth_dep)
    application.include_router(workspace.router, dependencies=auth_dep)
    application.include_router(memory.router, dependencies=auth_dep)
    application.include_router(skills.router, dependencies=auth_dep)
    application.include_router(checkpoints.router, dependencies=auth_dep)
    application.include_router(settings.router, dependencies=auth_dep)

    return application


app = create_app()
