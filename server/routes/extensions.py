"""Authenticated extension management, explicit connection tests and two-step skill install."""
from __future__ import annotations
import hashlib
import re
import time
from uuid import uuid4
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError
from harness.mcp.client import MCPConnection, sdk_session
from harness.mcp.config import MCPServerConfig
from harness.mcp.adapter import namespaced_name
from harness.network.gateway import NetworkGateway, NetworkSettings, NetworkError
from harness.network.service import provider_status
from harness.skills.loader import _parse_frontmatter
from server.extensions import CATALOG, ExtensionConfig

router = APIRouter(prefix='/api/extensions', tags=['extensions'])


def mgr(request): return request.app.state.manager


@router.get('')
async def list_extensions(request: Request):
    m = mgr(request)
    store = m.extensions
    return {'network': store.config.network, 'network_status': provider_status(store.config.network, m.web_credentials()),
            'servers': [{'config': s, 'status': store.status.get(s.id)} for s in store.config.servers],
            'catalog': CATALOG, 'skills': [{'name': s.name, 'description': s.description, 'enabled': s.name not in m.settings.disabled_skills} for s in m.skill_registry.list_metadata()]}


@router.put('/network')
async def set_network(payload: NetworkSettings, request: Request):
    store = mgr(request).extensions
    store.save(store.config.model_copy(update={'network': payload}))
    return payload


@router.put('/mcp/{server_id}')
async def save_server(server_id: str, payload: MCPServerConfig, request: Request):
    store = mgr(request).extensions
    if server_id != payload.id: raise HTTPException(400, 'Server ID mismatch.')
    previous = store.server(server_id)
    servers = [s for s in store.config.servers if s.id != server_id] + [payload]
    try: store.save(ExtensionConfig(network=store.config.network, servers=servers))
    except (ValueError, ValidationError) as exc: raise HTTPException(400, 'Invalid server configuration.') from exc
    if previous is None or previous.model_dump(exclude={"enabled","permission","denied_tools"}) != payload.model_dump(exclude={"enabled","permission","denied_tools"}):
        store.status.pop(server_id, None)
    return payload


@router.post('/mcp/import')
async def import_servers(payload: dict, request: Request):
    store = mgr(request).extensions
    raw = payload.get('mcpServers', payload.get('servers', payload))
    if not isinstance(raw, dict) or not raw or len(raw) > 24: raise HTTPException(400, 'Expected a JSON object of MCP servers.')
    servers = []
    try:
        for server_id, value in raw.items():
            if store.server(server_id): raise ValueError(f'Server {server_id} already exists.')
            if not isinstance(value, dict): raise ValueError('Invalid server configuration.')
            transport = value.get('transport', value.get('type', 'streamable_http' if value.get('url') else 'stdio'))
            if transport in ('http', 'streamable-http'): transport = 'streamable_http'
            allowed = {'command','args','url','env','headers','name','transport','type','enabled','trusted_local','permission','denied_tools'}
            if set(value) - allowed: raise ValueError('Unsupported server config fields.')
            servers.append(MCPServerConfig(id=server_id, name=value.get('name', server_id), transport=transport,
                command=value.get('command',''), args=value.get('args',[]), url=value.get('url',''), env=value.get('env',{}), headers=value.get('headers',{}), enabled=False))
        store.save(ExtensionConfig(network=store.config.network, servers=[*store.config.servers,*servers]))
    except (ValueError, ValidationError) as exc: raise HTTPException(400, 'Invalid import: use supported transports and environment variable references; IDs must be unique.') from exc
    return {'imported': [s.id for s in servers]}


@router.delete('/mcp/{server_id}')
async def remove_server(server_id: str, request: Request):
    store = mgr(request).extensions
    if not store.server(server_id): raise HTTPException(404,'Server not found.')
    store.save(store.config.model_copy(update={'servers': [s for s in store.config.servers if s.id != server_id]}))
    store.status.pop(server_id, None)
    return {'deleted': True}


@router.post('/mcp/{server_id}/test')
async def test_server(server_id: str, request: Request):
    store = mgr(request).extensions
    config = store.server(server_id)
    if config is None: raise HTTPException(404,'Server not found.')
    if config.transport == 'stdio' and not config.trusted_local: raise HTTPException(403,'Review and explicitly trust the local executable first.')
    connection = MCPConnection(config, getattr(request.app.state, 'mcp_factory', sdk_session))
    try:
        tools = await connection.start()
        status = {'ok': True, 'tools': [{'name': t.name, 'alias': namespaced_name(config.id, t.name), 'description': (t.description or '')[:1000], 'input_schema': t.inputSchema} for t in tools], 'message': 'Connection test succeeded.'}
    except Exception as exc:
        status = {'ok': False, 'tools': [], 'message': str(exc) if str(exc).startswith('MCP SDK is unavailable') else 'Connection test failed. Verify executable, endpoint, credentials and SDK.'}
    finally: await connection.close()
    store.status[server_id] = status
    return status


class PreviewRequest(BaseModel):
    url: str = Field(max_length=2048)


class InstallRequest(BaseModel):
    preview_id: str
    sha256: str


@router.post('/skills/preview')
async def preview_skill(payload: PreviewRequest, request: Request):
    store = mgr(request).extensions
    if not payload.url.startswith('https://'): raise HTTPException(400,'Skill sources must be HTTPS.')
    gateway = getattr(request.app.state, 'skill_gateway', None) or NetworkGateway(NetworkSettings(mode='ask', max_requests=4, max_bytes=262144))
    try:
        result = await gateway.get(payload.url)
        raw = result.body.decode('utf-8-sig', errors='strict')
        if '\x00' in raw or len(result.body) > 262144: raise ValueError('Invalid Markdown document.')
        fields, body = _parse_frontmatter(raw)
        name = fields.get('name','')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', name) or not body or not fields.get('description'):
            raise ValueError('Expected SKILL.md with safe name, description, and nonempty instructions.')
    except (NetworkError, UnicodeError, ValueError) as exc: raise HTTPException(400, str(exc)) from exc
    store.prune_previews()
    token = uuid4().hex
    digest = hashlib.sha256(raw.encode('utf-8')).hexdigest()
    preview = {'preview_id': token, 'sha256': digest, 'name': name, 'url': payload.url, 'resolved_url': result.url, 'markdown': raw}
    store.previews[token] = {**preview, 'expires_at': time.monotonic() + 600}
    return preview


@router.post('/skills/install', status_code=201)
async def install_skill(payload: InstallRequest, request: Request):
    m = mgr(request)
    store = m.extensions
    preview = store.previews.get(payload.preview_id)
    if not preview or preview['expires_at'] <= time.monotonic() or preview['sha256'] != payload.sha256:
        raise HTTPException(400,'Preview expired or changed; review the document again.')
    name = preview['name']
    root = m.skills_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    path = root / name
    if path.exists() or path.is_symlink() or m.skill_registry.get_metadata(name): raise HTTPException(409,'Skill already exists; no overwrite.')
    m.settings.disabled_skills = sorted(set(m.settings.disabled_skills) | {name})
    m._save_settings(m.settings)
    path.mkdir()
    with (path / 'SKILL.md').open('x', encoding='utf-8') as fh: fh.write(preview['markdown'])
    store.previews.pop(payload.preview_id, None)
    m.refresh_skills()
    return {'name': name, 'enabled': False, 'sha256': preview['sha256']}
