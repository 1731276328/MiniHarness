"""Explicitly authorized MCP server configuration (environment references only)."""
from __future__ import annotations
import os
import re
from typing import Literal
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, model_validator

_REF = re.compile(r'\$\{([A-Za-z_][A-Za-z0-9_]*)\}')


class MCPServerConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,39}$')
    name: str = Field(min_length=1, max_length=100)
    transport: Literal['stdio', 'streamable_http'] = 'stdio'
    command: str = Field(default='', max_length=1000)
    args: list[str] = Field(default_factory=list, max_length=50)
    url: str = Field(default='', max_length=2048)
    env: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = False
    trusted_local: bool = False
    permission: Literal['ask', 'allow'] = 'ask'
    denied_tools: list[str] = Field(default_factory=list, max_length=200)

    @model_validator(mode='after')
    def validate_transport(self):
        if self.transport == 'stdio':
            if not self.command.strip() or '\x00' in self.command or self.url or self.headers:
                raise ValueError('stdio requires one executable and arguments, not a URL or headers.')
            if self.enabled and not self.trusted_local:
                raise ValueError('Explicit trust is required before enabling a local executable.')
        else:
            parsed = urlsplit(self.url)
            if (not parsed.hostname or parsed.username or parsed.password or parsed.fragment or parsed.query
                or (parsed.scheme != 'https' and not (parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1', '::1'}))):
                raise ValueError('Remote MCP requires HTTPS (HTTP only for explicit loopback endpoints); no URL credentials or query.')
            if self.command or self.args or self.env:
                raise ValueError('HTTP transport uses URL and header references only.')
        for key, value in self.env.items():
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key) or not _REF.fullmatch(value):
                raise ValueError('Environment mappings must reference ${ENV_VAR}; do not store raw secrets.')
        for key, value in self.headers.items():
            if not re.fullmatch(r'[A-Za-z0-9-]+', key) or key.lower() in {'host','cookie','content-length','transfer-encoding','connection'} or not re.fullmatch(r'(?:Bearer )?\$\{[A-Za-z_][A-Za-z0-9_]*\}', value):
                raise ValueError('Headers require environment references (optionally Bearer ${ENV_VAR}).')
        return self

    def resolve_references(self, mapping: dict[str, str]) -> dict[str, str]:
        def substitute(match):
            name = match.group(1)
            if name not in os.environ:
                raise ValueError(f'Missing backend environment variable: {name}')
            return os.environ[name]
        return {key: _REF.sub(substitute, value) for key, value in mapping.items()}

    def secret_values(self) -> list[str]:
        return [os.environ[name] for value in [*self.env.values(), *self.headers.values()]
                for name in _REF.findall(value) if os.getenv(name)]
