"""MiniHarness Desktop local FastAPI sidecar server."""

from __future__ import annotations

__all__ = ["create_app"]

from server.app import create_app
