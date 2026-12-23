"""Persist user-controlled extension settings; catalog entries are inert templates."""
from __future__ import annotations
import os
import tempfile
import time
from pathlib import Path
from pydantic import BaseModel, Field
from harness.mcp.config import MCPServerConfig
from harness.network.gateway import NetworkSettings


class ExtensionConfig(BaseModel):
    network: NetworkSettings = Field(default_factory=NetworkSettings)
    servers: list[MCPServerConfig] = Field(default_factory=list, max_length=24)


CATALOG = [
    {'id': 'public-web', 'kind': 'network', 'name': 'Public Web', 'publisher': 'MiniHarness', 'description': 'Controlled search, webpage reading and workspace downloads.'},
    {'id': 'officecli', 'kind': 'skill', 'name': 'OfficeCLI', 'publisher': 'officecli.ai', 'description': 'Import the provider’s Skill instructions after manual review.', 'url': 'https://officecli.ai/SKILL.md'},
    {'id': 'github', 'kind': 'mcp', 'name': 'GitHub', 'publisher': 'GitHub', 'description': 'Connect to your GitHub repositories using a configured access token.', 'config': {'id':'github','name':'GitHub','transport':'streamable_http','url':'https://api.githubcopilot.com/mcp/','headers':{'Authorization':'Bearer ' + chr(36) + '{GITHUB_TOKEN}'}}},
    {'id': 'playwright', 'kind': 'mcp', 'name': 'Playwright', 'publisher': 'Microsoft', 'description': 'Browser automation via a local executable; review and trust the command before enabling.', 'config': {'id':'playwright','name':'Playwright','transport':'stdio','command':'npx','args':['@playwright/mcp@latest']}},
]


class ExtensionStore:
    def __init__(self, path: Path):
        self.path = path
        self.config = ExtensionConfig.model_validate_json(path.read_text()) if path.is_file() else ExtensionConfig()
        self.previews: dict[str, dict] = {}
        self.status: dict[str, dict] = {}

    def save(self, config: ExtensionConfig):
        ids = [s.id for s in config.servers]
        if len(ids) != len(set(ids)): raise ValueError('Server IDs must be unique.')
        if sum(s.enabled for s in config.servers) > 8: raise ValueError('At most eight MCP servers may be enabled at once.')
        config = ExtensionConfig.model_validate(config.model_dump())
        fd, name = tempfile.mkstemp(dir=self.path.parent, prefix='.extensions-', suffix='.json')
        try:
            with os.fdopen(fd, 'w') as fh: fh.write(config.model_dump_json(indent=2))
            os.replace(name, self.path)
        finally:
            if os.path.exists(name): os.unlink(name)
        self.config = config

    def server(self, server_id: str):
        return next((s for s in self.config.servers if s.id == server_id), None)

    def prune_previews(self):
        now = time.monotonic()
        self.previews = {k:v for k,v in self.previews.items() if v['expires_at'] > now}
        if len(self.previews) >= 20:
            self.previews.pop(next(iter(self.previews)))
