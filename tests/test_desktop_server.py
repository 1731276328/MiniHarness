"""Comprehensive tests for the MiniHarness Desktop local FastAPI sidecar (Stage 1)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from harness.messages import FinishReason, Message, ModelResponse, TokenUsage, ToolCall
from harness.models.base import BaseModelAdapter
from harness.runtime.checkpoint import ActionJournalStatus, ToolIdempotency
from harness.state import AgentState, RunStatus
from server.app import create_app


class ScriptedModelAdapter(BaseModelAdapter):
    """Deterministic async mock model adapter for desktop server integration tests."""

    def __init__(self, responses: list[ModelResponse], delay: float = 0.0) -> None:
        self._responses = list(responses)
        self._delay = delay
        self.calls: int = 0

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
    ) -> ModelResponse:
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return self._responses[idx]


def _parse_sse_frames(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in raw_text.split("\n\n"):
        lines = [line for line in block.splitlines() if line and not line.startswith(":")]
        if not lines:
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in lines:
            if line.startswith("event:"):
                event_name = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data_lines.append(line.split(":", 1)[1].strip())
        if data_lines:
            frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


@pytest.fixture
def workspace_dir(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    (ws / "hello.txt").write_text("hello miniharness\n", encoding="utf-8")
    sub = ws / "notes"
    sub.mkdir()
    (sub / "readme.md").write_text("# Notes\nAll good.", encoding="utf-8")
    return ws


@pytest.fixture
def skills_root() -> Path:
    return Path(__file__).resolve().parent.parent / "skills"


async def test_auth_token_enforcement_and_health(
    tmp_path: Path,
    workspace_dir: Path,
    skills_root: Path,
) -> None:
    app = create_app(
        data_dir=tmp_path / "data",
        skills_dir=skills_root,
        default_workspace=workspace_dir,
        auth_token="secret-desktop-token",
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Health endpoint does not require auth
        health = await client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["auth_required"] is True

        # Protected endpoints reject missing/wrong token
        no_auth = await client.get("/api/settings")
        assert no_auth.status_code == 401

        bad_auth = await client.get(
            "/api/settings",
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert bad_auth.status_code == 401

        good_auth = await client.get(
            "/api/settings",
            headers={"Authorization": "Bearer secret-desktop-token"},
        )
        assert good_auth.status_code == 200
    app.state.manager.close()


async def test_workspace_guard_blocks_traversal_and_symlink_escape(
    tmp_path: Path,
    workspace_dir: Path,
    skills_root: Path,
) -> None:
    secret_outside = tmp_path / "outside_secret.txt"
    secret_outside.write_text("TOP_SECRET", encoding="utf-8")
    escape_link = workspace_dir / "escape_link.txt"
    escape_link.symlink_to(secret_outside)

    app = create_app(
        data_dir=tmp_path / "data",
        skills_dir=skills_root,
        default_workspace=workspace_dir,
        auth_token="tok",
    )
    headers = {"Authorization": "Bearer tok"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Valid listing
        listing = await client.get("/api/workspace/files", headers=headers)
        assert listing.status_code == 200
        paths = [f["path"] for f in listing.json()["files"]]
        assert "hello.txt" in paths
        assert "notes/readme.md" in paths
        assert "escape_link.txt" not in paths

        # Valid file read
        ok_read = await client.get(
            "/api/workspace/file",
            params={"path": "notes/readme.md"},
            headers=headers,
        )
        assert ok_read.status_code == 200
        assert ok_read.json()["language"] == "markdown"
        assert "All good." in ok_read.json()["content"]

        # Parent traversal blocked (403)
        traversal = await client.get(
            "/api/workspace/file",
            params={"path": "../outside_secret.txt"},
            headers=headers,
        )
        assert traversal.status_code == 403

        # Symlink escape blocked (403)
        sym = await client.get(
            "/api/workspace/file",
            params={"path": "escape_link.txt"},
            headers=headers,
        )
        assert sym.status_code == 403
    app.state.manager.close()


async def test_memory_fts5_bilingual_crud_and_conflict_chain(
    tmp_path: Path,
    workspace_dir: Path,
    skills_root: Path,
) -> None:
    app = create_app(
        data_dir=tmp_path / "data",
        skills_dir=skills_root,
        default_workspace=workspace_dir,
        auth_token="tok",
    )
    headers = {"Authorization": "Bearer tok"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Create initial memory with key
        r1 = await client.post(
            "/api/memory",
            headers=headers,
            json={
                "content": "用户偏好使用公制单位输出实验数据",
                "memory_type": "semantic",
                "key": "user.unit_system",
                "confidence": 0.8,
                "scope": "global",
            },
        )
        assert r1.status_code == 201
        mem1_id = r1.json()["memory_id"]

        # Supersede with newer entry on same key
        r2 = await client.post(
            "/api/memory",
            headers=headers,
            json={
                "content": "用户偏好使用 SI 国际单位制并保留三位有效数字",
                "memory_type": "semantic",
                "key": "user.unit_system",
                "confidence": 0.92,
                "scope": "global",
            },
        )
        assert r2.status_code == 201
        mem2_id = r2.json()["memory_id"]
        assert mem1_id in r2.json()["superseded_ids"]

        # Add unrelated memories (N >= 3) so SQLite FTS5 BM25 IDF is strictly positive
        for content in (
            "Project uses pytest-asyncio for unit test execution.",
            "Workspace sandbox defaults to macOS Seatbelt when Docker is absent.",
        ):
            r_other = await client.post(
                "/api/memory",
                headers=headers,
                json={
                    "content": content,
                    "memory_type": "procedural",
                    "confidence": 0.9,
                    "scope": "global",
                },
            )
            assert r_other.status_code == 201

        # FTS5 Chinese search returns BM25 relevance score
        search = await client.get(
            "/api/memory",
            headers=headers,
            params={"q": "国际单位制 有效数字"},
        )
        assert search.status_code == 200
        items = search.json()["items"]
        assert len(items) == 1
        assert items[0]["entry"]["id"] == mem2_id
        assert items[0]["relevance_score"] is not None
        assert items[0]["relevance_score"] > 0

        # Conflict chain includes both superseded and active entry
        chain = await client.get(f"/api/memory/{mem2_id}/chain", headers=headers)
        assert chain.status_code == 200
        chain_ids = [item["id"] for item in chain.json()["chain"]]
        assert mem1_id in chain_ids
        assert mem2_id in chain_ids

        # Update & Delete mutable entry
        upd = await client.patch(
            f"/api/memory/{mem2_id}",
            headers=headers,
            json={"confidence": 0.99},
        )
        assert upd.status_code == 200
        assert upd.json()["confidence"] == 0.99

        dele = await client.delete(f"/api/memory/{mem2_id}", headers=headers)
        assert dele.status_code == 200
        assert dele.json()["deleted"] is True

        # Immutable entry cannot be deleted
        imm = await client.post(
            "/api/memory",
            headers=headers,
            json={
                "content": "Never commit secrets or API tokens to git history.",
                "memory_type": "procedural",
                "mutable": False,
                "confidence": 0.95,
            },
        )
        assert imm.status_code == 201
        imm_id = imm.json()["memory_id"]
        imm_del = await client.delete(f"/api/memory/{imm_id}", headers=headers)
        assert imm_del.status_code == 403
    app.state.manager.close()


async def test_skills_tier1_discovery_lazy_tier2_load_and_toggle(
    tmp_path: Path,
    workspace_dir: Path,
    skills_root: Path,
) -> None:
    app = create_app(
        data_dir=tmp_path / "data",
        skills_dir=skills_root,
        default_workspace=workspace_dir,
        auth_token="tok",
    )
    headers = {"Authorization": "Bearer tok"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        listing = await client.get("/api/skills", headers=headers)
        assert listing.status_code == 200
        names = [s["metadata"]["name"] for s in listing.json()["skills"]]
        assert "csv-analysis" in names
        assert "code-review" in names

        # Lazy Tier-2 load includes instructions and script source
        detail = await client.get("/api/skills/csv-analysis", headers=headers)
        assert detail.status_code == 200
        body = detail.json()
        assert len(body["instructions"]) > 20
        assert len(body["scripts"]) >= 1
        assert "summarize_csv.py" in body["scripts"][0]["relative_path"]
        assert len(body["scripts"][0]["content"]) > 10

        # Toggle disabled -> persisted in settings
        tog = await client.patch(
            "/api/skills/csv-analysis",
            headers=headers,
            json={"enabled": False},
        )
        assert tog.status_code == 200
        assert tog.json()["enabled"] is False

        refreshed = await client.post("/api/skills/refresh", headers=headers)
        assert refreshed.status_code == 200
        csv_item = next(
            s for s in refreshed.json()["skills"] if s["metadata"]["name"] == "csv-analysis"
        )
        assert csv_item["enabled"] is False
    app.state.manager.close()


async def test_sse_run_stream_trace_and_context_snapshot(
    tmp_path: Path,
    workspace_dir: Path,
    skills_root: Path,
) -> None:
    def _factory(_cfg: Any) -> BaseModelAdapter:
        return ScriptedModelAdapter(
            [
                ModelResponse(
                    content="Let me write a summary file.",
                    tool_calls=[
                        ToolCall(
                            id="call_1",
                            name="write_file",
                            arguments={"path": "out.txt", "content": "result=42\n"},
                        )
                    ],
                    input_tokens=120,
                    output_tokens=30,
                    cached_tokens=60,
                    finish_reason=FinishReason.TOOL_CALLS,
                    model="mock-gpt",
                    latency_ms=12.5,
                ),
                ModelResponse(
                    content="Done! Wrote `out.txt` with result=42.",
                    tool_calls=[],
                    input_tokens=180,
                    output_tokens=25,
                    cached_tokens=120,
                    finish_reason=FinishReason.STOP,
                    model="mock-gpt",
                    latency_ms=10.0,
                ),
            ],
            delay=0.02,
        )

    app = create_app(
        data_dir=tmp_path / "data",
        skills_dir=skills_root,
        default_workspace=workspace_dir,
        auth_token="tok",
        model_factory=_factory,
    )
    headers = {"Authorization": "Bearer tok"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        create = await client.post(
            "/api/runs",
            headers=headers,
            json={
                "task": "Write result=42 to out.txt. Never delete hello.txt.",
                "pin_message": True,
                "pinned_constraints": ["Never delete hello.txt."],
            },
        )
        assert create.status_code == 201
        run_id = create.json()["run"]["run_id"]

        # Stream SSE to completion
        async with client.stream("GET", f"/api/runs/{run_id}/stream", headers=headers) as resp:
            assert resp.status_code == 200
            raw = await resp.aread()

        frames = _parse_sse_frames(raw.decode("utf-8"))
        event_names = [name for name, _ in frames]
        assert "snapshot" in event_names
        assert "trace" in event_names
        assert "context.snapshot" in event_names
        assert "stream.end" in event_names

        # Verify persisted run detail & JSONL replay match
        detail = await client.get(f"/api/runs/{run_id}", headers=headers)
        assert detail.status_code == 200
        data = detail.json()
        assert data["run"]["status"] == "completed"
        assert "out.txt" in data["touched_files"]
        assert (workspace_dir / "out.txt").read_text(encoding="utf-8") == "result=42\n"
        assert data["context"]["budget_report"] is not None
        assert "Never delete hello.txt." in data["context"]["pinned_constraints"]
        trace_types = [ev["event"] for ev in data["events"]]
        assert "run.start" in trace_types
        assert "tool.call" in trace_types
        assert "tool.execute" in trace_types
        assert "run.end" in trace_types
    app.state.manager.close()


async def test_interactive_tool_approval_future_wakeup(
    tmp_path: Path,
    workspace_dir: Path,
    skills_root: Path,
) -> None:
    def _factory(_cfg: Any) -> BaseModelAdapter:
        return ScriptedModelAdapter(
            [
                ModelResponse(
                    content="Writing report.",
                    tool_calls=[
                        ToolCall(
                            id="call_apr",
                            name="write_file",
                            arguments={"path": "approved.txt", "content": "approved!"},
                        )
                    ],
                    input_tokens=80,
                    output_tokens=20,
                    finish_reason=FinishReason.TOOL_CALLS,
                    model="mock-gpt",
                ),
                ModelResponse(
                    content="Report written after approval.",
                    tool_calls=[],
                    input_tokens=100,
                    output_tokens=15,
                    finish_reason=FinishReason.STOP,
                    model="mock-gpt",
                ),
            ]
        )

    app = create_app(
        data_dir=tmp_path / "data",
        skills_dir=skills_root,
        default_workspace=workspace_dir,
        auth_token="tok",
        model_factory=_factory,
    )
    headers = {"Authorization": "Bearer tok"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Require explicit approval for write_file
        patch_resp = await client.patch(
            "/api/settings",
            headers=headers,
            json={"approval_required_tools": ["write_file"]},
        )
        assert patch_resp.status_code == 200

        create = await client.post(
            "/api/runs",
            headers=headers,
            json={"task": "Create approved.txt"},
        )
        assert create.status_code == 201
        run_id = create.json()["run"]["run_id"]

        # Wait until InteractiveGate parks on the approval Future
        request_id: str | None = None
        for _ in range(50):
            detail = (await client.get(f"/api/runs/{run_id}", headers=headers)).json()
            pending = detail["pending_interactions"]
            if pending:
                assert pending[0]["kind"] == "approval"
                assert pending[0]["payload"]["tool_name"] == "write_file"
                request_id = pending[0]["request_id"]
                break
            await asyncio.sleep(0.02)

        assert request_id is not None

        # Submit Allow Once decision -> wakes Future and lets Agent complete
        dec = await client.post(
            f"/api/runs/{run_id}/decision",
            headers=headers,
            json={
                "request_id": request_id,
                "kind": "approval",
                "decision": "allow_once",
            },
        )
        assert dec.status_code == 200

        # Wait for completion
        final_status = None
        for _ in range(50):
            detail = (await client.get(f"/api/runs/{run_id}", headers=headers)).json()
            final_status = detail["run"]["status"]
            if final_status == "completed":
                break
            await asyncio.sleep(0.02)

        assert final_status == "completed"
        assert (workspace_dir / "approved.txt").read_text(encoding="utf-8") == "approved!"
    app.state.manager.close()


async def test_checkpoint_wal_query_and_resume_reconciliation(
    tmp_path: Path,
    workspace_dir: Path,
    skills_root: Path,
) -> None:
    def _factory(_cfg: Any) -> BaseModelAdapter:
        return ScriptedModelAdapter(
            [
                ModelResponse(
                    content="Recovered cleanly after skipping duplicate non-idempotent append.",
                    tool_calls=[],
                    input_tokens=90,
                    output_tokens=20,
                    finish_reason=FinishReason.STOP,
                    model="mock-gpt",
                ),
            ]
        )

    app = create_app(
        data_dir=tmp_path / "data",
        skills_dir=skills_root,
        default_workspace=workspace_dir,
        auth_token="tok",
        model_factory=_factory,
    )
    mgr = app.state.manager

    # Seed a crashed run with an IN_FLIGHT non-idempotent action (write_file append=True)
    run_id = "run_crash01"
    call = ToolCall(
        id="tc_append",
        name="write_file",
        arguments={"path": "log.txt", "content": "line1\n", "append": True},
    )
    action_key = mgr.checkpoint_store.make_action_key(run_id, 1, call)
    mgr.checkpoint_store.begin_action(action_key, run_id=run_id, step=1, call=call)
    crashed_state = AgentState(
        run_id=run_id,
        task="Append line1 to log.txt",
        step=1,
        messages=[
            Message.system("You are MiniHarness."),
            Message.user("Append line1 to log.txt"),
            Message.assistant(content="Appending...", tool_calls=[call]),
        ],
        pending_actions=[action_key],
        status=RunStatus.RUNNING.value,
        usage=TokenUsage(input_tokens=50, output_tokens=10),
        tool_calls_count=1,
    )
    mgr.checkpoint_store.save_state(crashed_state)

    headers = {"Authorization": "Bearer tok"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Query checkpoints and WAL action_journal
        cps = await client.get("/api/checkpoints", headers=headers)
        assert cps.status_code == 200
        cp_item = next(c for c in cps.json()["checkpoints"] if c["run_id"] == run_id)
        assert cp_item["resumable"] is True
        assert cp_item["in_flight_count"] == 1

        wal = await client.get(f"/api/checkpoints/{run_id}/actions", headers=headers)
        assert wal.status_code == 200
        actions = wal.json()["actions"]
        assert len(actions) == 1
        assert actions[0]["idempotency_class"] == ToolIdempotency.NON_IDEMPOTENT.value
        assert actions[0]["status"] == ActionJournalStatus.IN_FLIGHT.value

        # Trigger resume -> hits reconcile_handler -> blocks waiting for user decision
        res = await client.post(f"/api/runs/{run_id}/resume", headers=headers)
        assert res.status_code == 200

        request_id: str | None = None
        for _ in range(50):
            detail = (await client.get(f"/api/runs/{run_id}", headers=headers)).json()
            pending = detail["pending_interactions"]
            if pending:
                assert pending[0]["kind"] == "reconcile"
                assert pending[0]["payload"]["record"]["action_key"] == action_key
                request_id = pending[0]["request_id"]
                break
            await asyncio.sleep(0.02)

        assert request_id is not None

        # User confirms "Already Applied (Skip)"
        dec = await client.post(
            f"/api/runs/{run_id}/decision",
            headers=headers,
            json={
                "request_id": request_id,
                "kind": "reconcile",
                "decision": "skip_already_applied",
            },
        )
        assert dec.status_code == 200

        final_status = None
        for _ in range(50):
            detail = (await client.get(f"/api/runs/{run_id}", headers=headers)).json()
            final_status = detail["run"]["status"]
            if final_status == "completed":
                break
            await asyncio.sleep(0.02)

        assert final_status == "completed"
        # Verify WAL action transitioned to reconciled_skipped and file was NOT duplicated
        wal_after = (await client.get(f"/api/checkpoints/{run_id}/actions", headers=headers)).json()
        assert wal_after["actions"][0]["status"] == ActionJournalStatus.RECONCILED_SKIPPED.value
        assert not (workspace_dir / "log.txt").exists()
    app.state.manager.close()


async def test_settings_custom_api_and_auto_fetch_models(
    tmp_path: Path,
    workspace_dir: Path,
    skills_root: Path,
) -> None:
    app = create_app(
        data_dir=tmp_path / "data",
        skills_dir=skills_root,
        default_workspace=workspace_dir,
        auth_token="tok",
    )

    seen_auth: list[str] = []

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization", ""))
        if request.headers.get("authorization") != "Bearer sk-custom-123456":
            return httpx.Response(401, json={"error": "unauthorized"})
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {"id": "deepseek-reasoner"},
                    {"id": "deepseek-chat"},
                    {"id": "qwen-max"},
                ],
            },
        )

    app.state.http_transport = httpx.MockTransport(_mock_handler)
    headers = {"Authorization": "Bearer tok"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Save custom API URL and key
        upd = await client.patch(
            "/api/settings",
            headers=headers,
            json={
                "base_url": "https://api.example-llm.test/v1",
                "api_key": "sk-custom-123456",
            },
        )
        assert upd.status_code == 200
        assert upd.json()["has_api_key"] is True
        assert upd.json()["base_url"] == "https://api.example-llm.test/v1"

        # 2. Auto-fetch models using saved credentials
        fetched = await client.post(
            "/api/settings/models/fetch",
            headers=headers,
            json={"save": True},
        )
        assert fetched.status_code == 200
        body = fetched.json()
        assert body["ok"] is True
        assert body["models"] == ["deepseek-chat", "deepseek-reasoner", "qwen-max"]
        assert seen_auth[-1] == "Bearer sk-custom-123456"

        # 3. Persisted into settings.available_models
        after = (await client.get("/api/settings", headers=headers)).json()
        assert after["available_models"] == ["deepseek-chat", "deepseek-reasoner", "qwen-max"]

        # 4. Wrong key override reports clean 401 failure without crashing
        bad = await client.post(
            "/api/settings/models/fetch",
            headers=headers,
            json={"api_key": "sk-wrong", "save": False},
        )
        assert bad.status_code == 200
        assert bad.json()["ok"] is False
        assert "401" in bad.json()["message"]
    app.state.manager.close()


async def test_manual_skill_markdown_crud_and_path_guard(
    tmp_path: Path,
    workspace_dir: Path,
) -> None:
    custom_skills_dir = tmp_path / "skills"
    custom_skills_dir.mkdir()

    app = create_app(
        data_dir=tmp_path / "data",
        skills_dir=custom_skills_dir,
        default_workspace=workspace_dir,
        auth_token="tok",
    )
    headers = {"Authorization": "Bearer tok"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Create a new skill with SKILL.md Markdown
        created = await client.post(
            "/api/skills",
            headers=headers,
            json={
                "name": "sql-audit",
                "domain": "data",
                "description": "Audit SQL migrations and explain query plans.",
                "use_cases": ["review migrations", "check missing indexes"],
                "required_tools": ["read_file", "search_files"],
                "instructions": "# SQL Audit\n\n1. Inspect `.sql` files.\n2. Flag full table scans.",
            },
        )
        assert created.status_code == 201
        detail = created.json()
        assert detail["metadata"]["name"] == "sql-audit"
        assert detail["metadata"]["domain"] == "data"
        assert "Flag full table scans." in detail["instructions"]
        assert (custom_skills_dir / "sql-audit" / "SKILL.md").is_file()

        # 2. Discoverable in Tier-1 listing immediately
        listing = (await client.get("/api/skills", headers=headers)).json()
        assert [s["metadata"]["name"] for s in listing["skills"]] == ["sql-audit"]

        # 3. Update SKILL.md Markdown body & metadata
        updated = await client.put(
            "/api/skills/sql-audit",
            headers=headers,
            json={
                "description": "Audit PostgreSQL and SQLite queries.",
                "instructions": "# Updated SQL Audit\n\nCheck EXPLAIN QUERY PLAN.",
            },
        )
        assert updated.status_code == 200
        assert "EXPLAIN QUERY PLAN" in updated.json()["instructions"]
        assert updated.json()["metadata"]["description"] == "Audit PostgreSQL and SQLite queries."

        # 4. Reject unsafe / traversal skill names
        bad_name = await client.post(
            "/api/skills",
            headers=headers,
            json={
                "name": "../escape",
                "description": "Invalid path",
                "instructions": "# nope",
            },
        )
        assert bad_name.status_code == 400

        # 5. Delete skill cleanly
        deleted = await client.delete("/api/skills/sql-audit", headers=headers)
        assert deleted.status_code == 200
        assert deleted.json()["deleted"] is True
        assert not (custom_skills_dir / "sql-audit").exists()
        listing_after = (await client.get("/api/skills", headers=headers)).json()
        assert listing_after["skills"] == []
    app.state.manager.close()


async def test_projects_crud_run_binding_and_instructions_injection(
    tmp_path: Path,
    workspace_dir: Path,
    skills_root: Path,
) -> None:
    proj_ws = tmp_path / "alpha_project"
    proj_ws.mkdir()
    (proj_ws / "README.md").write_text("# Alpha Project\n", encoding="utf-8")

    captured_system_prompts: list[str] = []

    class CapturingModel(BaseModelAdapter):
        async def generate(
            self,
            messages: list[Message],
            tools: list[dict[str, Any]] | None = None,
        ) -> ModelResponse:
            if messages and messages[0].role.value == "system" and messages[0].content:
                captured_system_prompts.append(messages[0].content)
            return ModelResponse(
                content="Checked Alpha Project.",
                tool_calls=[],
                input_tokens=60,
                output_tokens=15,
                finish_reason=FinishReason.STOP,
                model="mock-alpha",
            )

    app = create_app(
        data_dir=tmp_path / "data",
        skills_dir=skills_root,
        default_workspace=workspace_dir,
        auth_token="tok",
        model_factory=lambda _cfg: CapturingModel(),
    )
    headers = {"Authorization": "Bearer tok"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Create Project
        p_resp = await client.post(
            "/api/projects",
            headers=headers,
            json={
                "name": "Alpha",
                "workspace": str(proj_ws),
                "description": "Core analytics repo",
                "instructions": "Always output metrics in SI units.",
                "color": "purple",
                "default_model": "mock-alpha",
            },
        )
        assert p_resp.status_code == 201
        project = p_resp.json()
        pid = project["project_id"]
        assert project["memory_scope"] == f"project:{pid}"
        assert project["run_count"] == 0

        # 2. Start a Run inside the Project (inherits workspace, model, and project instructions)
        r_resp = await client.post(
            "/api/runs",
            headers=headers,
            json={"task": "Inspect Alpha", "project_id": pid},
        )
        assert r_resp.status_code == 201
        run_id = r_resp.json()["run"]["run_id"]
        assert r_resp.json()["run"]["project_id"] == pid
        assert r_resp.json()["run"]["workspace"] == str(proj_ws.resolve())
        assert r_resp.json()["run"]["model"] == "mock-alpha"

        for _ in range(40):
            st = (await client.get(f"/api/runs/{run_id}", headers=headers)).json()["run"]["status"]
            if st == "completed":
                break
            await asyncio.sleep(0.02)

        assert captured_system_prompts
        assert "Always output metrics in SI units." in captured_system_prompts[0]

        # 3. Project run_count and filtered run listing reflect the bound run
        proj_after = (await client.get(f"/api/projects/{pid}", headers=headers)).json()
        assert proj_after["run_count"] == 1
        scoped_runs = (await client.get("/api/runs", headers=headers, params={"project_id": pid})).json()
        assert [r["run_id"] for r in scoped_runs] == [run_id]

        # 4. Update Project name & delete Project (run stays preserved with project_id=None)
        upd = await client.patch(
            f"/api/projects/{pid}",
            headers=headers,
            json={"name": "Alpha v2"},
        )
        assert upd.status_code == 200
        assert upd.json()["name"] == "Alpha v2"

        dele = await client.delete(f"/api/projects/{pid}", headers=headers)
        assert dele.status_code == 200
        run_after_del = (await client.get(f"/api/runs/{run_id}", headers=headers)).json()["run"]
        assert run_after_del["project_id"] is None
    app.state.manager.close()


async def test_live_model_snapshot_trace_final_and_followup(
    tmp_path: Path, workspace_dir: Path, skills_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live drafts are observable before completion, but not persisted as trace events."""
    # The test exercises no sandboxed tools; use a mock backend without
    # changing runtime fail-closed isolation policy on restricted CI hosts.
    from unittest.mock import Mock
    backend = Mock()
    backend.name = "test"
    monkeypatch.setattr("server.session_manager.create_sandbox", lambda _: backend)
    gate = asyncio.Event()
    first_delta = asyncio.Event()

    class StreamingModel(ScriptedModelAdapter):
        async def generate_stream(self, messages, tools=None, *, max_tokens=None, on_delta):
            on_delta("你好")
            first_delta.set()
            await gate.wait()
            on_delta("，世界")
            return ModelResponse(
                content="你好，世界", finish_reason=FinishReason.STOP, model="mock",
                input_tokens=15, output_tokens=7,
            )

    app = create_app(
        data_dir=tmp_path / "data", skills_dir=skills_root,
        default_workspace=workspace_dir, auth_token="tok",
        model_factory=lambda _: StreamingModel([]),
    )
    headers = {"Authorization": "Bearer tok"}
    mgr = app.state.manager
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            create = await client.post("/api/runs", headers=headers, json={"task": "问候"})
            assert create.status_code == 201
            run_id = create.json()["run"]["run_id"]
            await asyncio.wait_for(first_delta.wait(), 2)
            live = (await client.get(f"/api/runs/{run_id}", headers=headers)).json()
            assert live["run"]["status"] == "running"
            assert live["live_model"]["content"] == "你好"
            assert live["live_model"]["messages"][-1]["role"] == "user"
            assert live["live_model"]["messages"][-1]["content"] == "问候"
            assert not any(ev["event"] == "model.generate" for ev in live["events"])
            assert not any(x["event"] == "model.delta" for x in mgr.bus._history[run_id])

            # Reconnecting to the SSE route while the model is paused should
            # return the partial snapshot, followed by the canonical final event.
            response_task = asyncio.create_task(client.get(f"/api/runs/{run_id}/stream", headers=headers))
            for _ in range(100):
                if mgr.bus._subscribers.get(run_id):
                    break
                await asyncio.sleep(.01)
            assert mgr.bus._subscribers.get(run_id)
            gate.set()
            response = await asyncio.wait_for(response_task, 5)
            frames = _parse_sse_frames(response.text)
            assert frames[0][0] == "snapshot"
            assert frames[0][1]["live_model"]["content"] == "你好"
            final = (await client.get(f"/api/runs/{run_id}", headers=headers)).json()
            assert final["live_model"] is None
            assert final["output"] == "你好，世界"
            models = [e for e in final["events"] if e["event"] == "model.generate"]
            assert len(models) == 1 and models[0]["content"] == "你好，世界"
            assert any(name == "stream.end" for name, _ in frames)

            # Same run ID, new turn: draft and final output must not reuse the prior attempt.
            gate.clear()
            first_delta.clear()
            followup = await client.post("/api/runs", headers=headers, json={
                "task": "再问候", "continue_run_id": run_id,
            })
            assert followup.status_code == 201
            await asyncio.wait_for(first_delta.wait(), 2)
            next_live = (await client.get(f"/api/runs/{run_id}", headers=headers)).json()
            assert next_live["output"] is None
            assert next_live["live_model"]["attempt_id"] != live["live_model"]["attempt_id"]
            assert next_live["live_model"]["content"] == "你好"
            stop = await client.post(f"/api/runs/{run_id}/stop", headers=headers)
            assert stop.json()["stopped"]
            await asyncio.wait_for(mgr._active[run_id].task, 5)
            cancelled = (await client.get(f"/api/runs/{run_id}", headers=headers)).json()
            assert cancelled["run"]["status"] == "cancelled"
            assert cancelled["live_model"] is None
            assert len([e for e in cancelled["events"] if e["event"] == "model.generate"]) == 1
    finally:
        gate.set()
        mgr.close()
