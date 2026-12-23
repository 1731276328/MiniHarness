"""Run-scoped discovery and lifetime management for external tool servers."""
from __future__ import annotations
import asyncio
import json
from harness.mcp.adapter import MCPToolAdapter
from harness.mcp.client import MCPConnection, sdk_session

MAX_RUN_TOOLS = 64
MAX_SCHEMA_BYTES = 128_000


class MCPManager:
    def __init__(self, configs, factory=sdk_session, *, secret_values=None):
        self.configs = sorted((i.model_copy(deep=True) for i in configs if i.enabled), key=lambda i: i.id)
        self.factory = factory
        self.secret_values = list(secret_values or [])
        self.connections = []
        self.errors: dict[str, str] = {}

    async def setup(self, registry, policy):
        semaphore = asyncio.Semaphore(4)

        async def connect(config):
            async with semaphore:
                connection = MCPConnection(config, self.factory)
                self.connections.append(connection)
                try:
                    return config, connection, await connection.start()
                except Exception as exc:
                    self.errors[config.id] = str(exc) if str(exc).startswith('MCP SDK is unavailable') else 'Connection or discovery failed.'
                    return config, connection, []

        results = await asyncio.gather(*(connect(config) for config in self.configs))
        count = 0
        used = 0
        for config, connection, tools in results:
            for remote in sorted(tools, key=lambda tool: tool.name):
                if remote.name in config.denied_tools:
                    continue
                try:
                    adapter = MCPToolAdapter(config, connection, remote, self.secret_values)
                    size = len(json.dumps(adapter.to_schema()).encode())
                    if count >= MAX_RUN_TOOLS or used + size > MAX_SCHEMA_BYTES:
                        self.errors[config.id] = 'Some tools omitted by the run schema budget.'
                        continue
                    registry.register(adapter)
                    count += 1
                    used += size
                    if config.permission == 'ask' and policy is not None:
                        policy.approval_required_tools.add(adapter.name)
                except (ValueError, TypeError):
                    self.errors[config.id] = 'Some tools omitted due to invalid or conflicting schemas.'

    async def close(self):
        await asyncio.gather(*(c.close() for c in self.connections), return_exceptions=True)
        self.connections.clear()
