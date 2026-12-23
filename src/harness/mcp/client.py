"""One task owns each SDK transport for its entire connection lifetime."""
from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
import os
from typing import Any
import httpx
from harness.mcp.config import MCPServerConfig


@asynccontextmanager
async def sdk_session(config: MCPServerConfig, *, http_transport=None):
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        from mcp.client import streamable_http
    except ImportError as exc:
        raise RuntimeError('MCP SDK is unavailable. Install MiniHarness with the [mcp] extra.') from exc
    if config.transport == 'stdio':
        if not config.trusted_local:
            raise ValueError('Local MCP executable must be explicitly trusted.')
        # SDK supplies a minimal platform environment; only declared variables are added.
        params = StdioServerParameters(command=config.command, args=config.args,
                                       env=config.resolve_references(config.env))
        with open(os.devnull, 'w') as errlog:
            async with stdio_client(params, errlog=errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session
    else:
        headers = config.resolve_references(config.headers)
        def client_factory(headers=None, timeout=None, auth=None):
            return httpx.AsyncClient(headers=headers, timeout=timeout, auth=auth,
                                     follow_redirects=False, trust_env=False, transport=http_transport)
        # SDK 1.x exposes two APIs; prefer the non-deprecated client when available.
        import inspect
        modern = getattr(streamable_http, 'streamable_http_client', None)
        if modern is not None and 'http_client' in inspect.signature(modern).parameters:
            async with client_factory(headers, httpx.Timeout(30, read=300)) as client:
                async with modern(config.url, http_client=client) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        yield session
        else:
            async with streamable_http.streamablehttp_client(config.url, headers=headers,
                                                             httpx_client_factory=client_factory) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    yield session


class MCPConnection:
    def __init__(self, config: MCPServerConfig, factory=sdk_session):
        self.config, self.factory = config, factory
        self.task: asyncio.Task | None = None
        self.ready: asyncio.Future | None = None
        self.queue: asyncio.Queue = asyncio.Queue()
        self.tools: list[Any] = []

    async def _worker(self):
        try:
            async with self.factory(self.config) as session:
                cursor = None
                tools = []
                seen = set()
                for _ in range(10):
                    page = await session.list_tools(cursor=cursor) if cursor else await session.list_tools()
                    tools.extend(page.tools)
                    if len(tools) > 200:
                        raise ValueError('MCP tool limit exceeded (200).')
                    cursor = getattr(page, 'nextCursor', None)
                    if not cursor: break
                    if cursor in seen: raise ValueError('Repeated MCP pagination cursor.')
                    seen.add(cursor)
                else: raise ValueError('MCP pagination limit exceeded.')
                self.tools = tools
                if not self.ready.done(): self.ready.set_result(tools)
                while True:
                    item = await self.queue.get()
                    if item is None:
                        break
                    name, arguments, future = item
                    if future.cancelled(): continue
                    try:
                        result = await session.call_tool(name, arguments)
                        if not future.done(): future.set_result(result)
                    except Exception as exc:
                        if not future.done(): future.set_exception(RuntimeError('MCP tool invocation failed.'))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not self.ready.done():
                # Do not leak SDK errors containing authorization headers or arguments.
                message = str(exc) if isinstance(exc, RuntimeError) and str(exc).startswith('MCP SDK is unavailable') else 'MCP connection or discovery failed.'
                self.ready.set_exception(RuntimeError(message))
        finally:
            if self.ready is not None and not self.ready.done(): self.ready.cancel()
            while not self.queue.empty():
                item = self.queue.get_nowait()
                if item is None:
                    continue
                _, _, future = item
                if not future.done(): future.set_exception(RuntimeError('MCP connection closed.'))

    async def start(self):
        self.ready = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self._worker(), name=f'mcp-{self.config.id}')
        try:
            return await asyncio.wait_for(self.ready, 15)
        except BaseException:
            await self.close(force=True)
            raise

    async def call(self, name, arguments):
        if not self.task or self.task.done(): raise RuntimeError('MCP server disconnected.')
        future = asyncio.get_running_loop().create_future()
        self.queue.put_nowait((name, arguments, future))
        try:
            return await asyncio.wait_for(future, 25)
        except (asyncio.CancelledError, TimeoutError):
            # A timed-out external action may have executed. Do not retry it automatically.
            await self.close(force=True)
            raise

    async def close(self, *, force: bool = False):
        task = self.task
        if task is None:
            return
        self.task = None
        if not task.done():
            if force:
                task.cancel()
            else:
                self.queue.put_nowait(None)
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=5)
        except (TimeoutError, asyncio.CancelledError):
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
