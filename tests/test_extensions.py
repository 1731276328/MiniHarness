"""Offline coverage of extension management, permissions and actual SDK transports."""
from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
import socket
import sys
from types import SimpleNamespace
import httpx
import pytest

from harness.messages import ToolCall
from harness.mcp.adapter import MCPToolAdapter, namespaced_name
from harness.mcp.client import MCPConnection, sdk_session
from harness.mcp.config import MCPServerConfig
from harness.mcp.manager import MCPManager
from harness.network.gateway import NetworkGateway, NetworkSettings, NetworkError, WebResponse, public_addresses, validate_url
from harness.network.service import WebCredentials
from harness.tools.builtin.network import register_network_tools
from harness.runtime.policy import ToolPermissionPolicy, PermissionDecision
from harness.tools.registry import ToolRegistry
from harness.tools.base import ToolIdempotency
from server.app import create_app
from server.extensions import ExtensionConfig, ExtensionStore


def test_url_policy_and_dns_pin_validation(monkeypatch):
    for url in ('file:///etc/passwd','http://localhost/','https://u:p@example.com/','http://example.com:8080/','http://example.com\\foo'):
        with pytest.raises(NetworkError): validate_url(url)
    assert validate_url('https://example.org/a?q=1') == ('https','example.org',443,'/a?q=1')
    monkeypatch.setattr(socket,'getaddrinfo',lambda *_,**__: [(socket.AF_INET,socket.SOCK_STREAM,0,'',('93.184.216.34',443)),(socket.AF_INET,socket.SOCK_STREAM,0,'',('192.168.1.2',443))])
    with pytest.raises(NetworkError): public_addresses('example.org',443)


async def test_network_budget_registry_and_untrusted_content(monkeypatch,tmp_path):
    from harness.network import gateway
    monkeypatch.setattr(gateway, '_request', lambda url,*_: WebResponse(url,'text/html',b'<p>Hello</p><script>secret</script>',200))
    registry = ToolRegistry()
    assert not register_network_tools(registry,NetworkSettings(),tmp_path)
    names = register_network_tools(registry,NetworkSettings(mode='ask',max_requests=1),tmp_path,
                                   credentials=WebCredentials(brave='fixture-brave'))
    assert names == {'web_search','web_fetch','download_file'}
    result = await registry.execute(ToolCall(id='1',name='web_fetch',arguments={'url':'https://example.org'}))
    assert result.ok and 'Hello' in result.output and 'secret' not in result.output and result.metadata['source']=='network'
    result = await registry.execute(ToolCall(id='2',name='web_fetch',arguments={'url':'https://example.org'}))
    assert not result.ok and 'budget' in result.error


async def test_download_never_overwrites(monkeypatch,tmp_path):
    from harness.network import gateway
    monkeypatch.setattr(gateway, '_request', lambda url,*_: WebResponse(url,'application/octet-stream',b'file',200))
    registry = ToolRegistry()
    register_network_tools(registry,NetworkSettings(mode='public'),tmp_path)
    async def download(path):
        return await registry.execute(ToolCall(id='1',name='download_file',arguments={'url':'https://example.org/file','path':path}))
    assert (await download('file.bin')).ok
    assert (tmp_path/'file.bin').read_bytes() == b'file'
    assert not (await download('file.bin')).ok
    assert not (await download('../escape.bin')).ok


def test_config_policy_and_persistence(tmp_path):
    with pytest.raises(ValueError): MCPServerConfig(id='local',name='Local',command='node',enabled=True)
    with pytest.raises(ValueError): MCPServerConfig(id='remote',name='Remote',transport='streamable_http',url='http://example.org/mcp')
    with pytest.raises(ValueError): MCPServerConfig(id='local',name='Local',command='node',env={'KEY':'literal'})
    config = MCPServerConfig(id='local',name='Local',command='node')
    store=ExtensionStore(tmp_path/'extensions.json')
    store.save(ExtensionConfig(servers=[config]))
    assert ExtensionStore(store.path).config.servers == [config]
    assert store.path.stat().st_mode & 0o077 == 0
    assert len(namespaced_name('s','long!'*30)) <= 64
    assert namespaced_name('s','a!') != namespaced_name('s','a?')


async def test_manager_discovery_execution_denial_and_cleanup():
    pytest.importorskip('jsonschema')
    opened=[]; closed=[]; calls=[]
    tool = SimpleNamespace(name='echo',description='one',inputSchema={'type':'object','properties':{'message':{'type':'string'}},'required':['message'],'additionalProperties':False})
    class Session:
        async def list_tools(self): return SimpleNamespace(tools=[tool],nextCursor=None)
        async def call_tool(self,name,args):
            calls.append((name,args))
            return SimpleNamespace(model_dump=lambda **_: {'content':[{'type':'text','text':args['message']}]})
    @asynccontextmanager
    async def factory(config):
        opened.append(config.id)
        try: yield Session()
        finally: closed.append(config.id)
    config=MCPServerConfig(id='fixture',name='Fixture',command='unused',enabled=True,trusted_local=True)
    manager=MCPManager([config],factory)
    policy=ToolPermissionPolicy()
    registry=ToolRegistry()
    try:
        await manager.setup(registry,policy)
        name='mcp__fixture__echo'
        assert opened==['fixture'] and registry.list_names()==[name]
        assert registry.get(name).get_idempotency({})==ToolIdempotency.NON_IDEMPOTENT
        call=ToolCall(id='c',name=name,arguments={'message':'hello'})
        assert policy.check(call)==PermissionDecision.REQUIRE_APPROVAL
        assert not (await policy.authorize(call))[0]
        invalid=await registry.execute(ToolCall(id='x',name=name,arguments={'message':3}))
        assert not invalid.ok and not calls
        result=await registry.execute(call)
        assert result.ok and 'hello' in result.output and result.metadata['server_id']=='fixture'
    finally: await manager.close()
    assert closed==['fixture']


async def test_extension_api_install_preview_import_and_disabled_skill(tmp_path):
    app=create_app(data_dir=tmp_path/'data',skills_dir=tmp_path/'skills',default_workspace=tmp_path,auth_token='secret')
    class FixtureGateway:
        async def get(self,url): return WebResponse(url,'text/markdown',b'---\nname: office-demo\ndescription: Demo\n---\nRead first.\n',200)
    app.state.skill_gateway=FixtureGateway()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'Authorization':'Bearer secret'}) as client:
        assert (await client.get('/api/extensions',headers={'Authorization':'Bearer invalid'})).status_code==401
        assert (await client.get('/api/extensions')).json()['network']['mode']=='off'
        response=await client.post('/api/extensions/mcp/import',json={'mcpServers':{'local':{'command':'never-run','args':[],'enabled':True}}})
        assert response.status_code==200
        config=(await client.get('/api/extensions')).json()['servers'][0]['config']
        assert config['enabled'] is False and config['trusted_local'] is False
        assert (await client.post('/api/extensions/mcp/local/test')).status_code==403
        preview=(await client.post('/api/extensions/skills/preview',json={'url':'https://example.org/SKILL.md'})).json()
        assert not (tmp_path/'skills'/'office-demo').exists()
        wrong=await client.post('/api/extensions/skills/install',json={'preview_id':preview['preview_id'],'sha256':'bad'})
        assert wrong.status_code==400
        right=await client.post('/api/extensions/skills/install',json={k:preview[k] for k in ('preview_id','sha256')})
        assert right.status_code==201 and right.json()['enabled'] is False
        assert (tmp_path/'skills'/'office-demo'/'SKILL.md').read_text()==preview['markdown']
        assert (await client.get('/api/extensions')).json()['skills']==[{'name':'office-demo','description':'Demo','enabled':False}]
        from server.bus import ObservableSkillProvider
        provider=ObservableSkillProvider(app.state.manager.skill_registry,run_id='r',disabled_skills=set(app.state.manager.settings.disabled_skills),on_discovered=lambda *_:None)
        with pytest.raises(KeyError): await provider.load('office-demo')
    app.state.manager.close()


async def test_sdk_real_stdio(tmp_path):
    pytest.importorskip('mcp')
    fixture=tmp_path/'server.py'
    fixture.write_text('from mcp.server.fastmcp import FastMCP\nmcp=FastMCP("test")\n@mcp.tool()\ndef add(a:int,b:int)->int: return a+b\nif __name__=="__main__": mcp.run(transport="stdio")\n')
    # Explicit environment path is used only for the temporary test dependency install.
    import os
    env={'PYTHONPATH':chr(36)+'{PYTHONPATH}'} if os.environ.get('PYTHONPATH') else {}
    config=MCPServerConfig(id='sdk',name='SDK',command=sys.executable,args=[str(fixture)],trusted_local=True,enabled=True,env=env)
    connection=MCPConnection(config)
    try:
        tools=await connection.start()
        assert any(t.name=='add' for t in tools)
        result=await connection.call('add',{'a':2,'b':3})
        assert not result.isError and '5' in str(result)
    finally: await connection.close()


async def test_sdk_real_streamable_http_asgi():
    pytest.importorskip('mcp')
    from mcp.server.fastmcp import FastMCP
    from mcp.server.transport_security import TransportSecuritySettings
    engine=FastMCP('fixture',stateless_http=True,json_response=True,transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    @engine.tool()
    def echo(message:str)->str: return message
    app=engine.streamable_http_app()
    config=MCPServerConfig(id='remote',name='Remote',transport='streamable_http',url='https://example.org/mcp',enabled=True)
    @asynccontextmanager
    async def factory(cfg):
        async with sdk_session(cfg,http_transport=httpx.ASGITransport(app=app)) as session: yield session
    async with engine.session_manager.run():
        connection=MCPConnection(config,factory)
        try:
            assert any(t.name=='echo' for t in await connection.start())
            result=await connection.call('echo',{'message':'hello'})
            assert not result.isError and 'hello' in str(result)
        finally: await connection.close()


async def test_sidecar_agent_mcp_approval_trace(tmp_path, monkeypatch):
    """The real SDK tool travels through the actual Agent/approval/WAL/Trace pipeline."""
    pytest.importorskip('mcp')
    import os
    from harness.messages import FinishReason, ModelResponse
    from harness.models.base import BaseModelAdapter
    from server import session_manager
    # No local Python/Shell tools are invoked. Stub unavailable nested OS sandbox probe.
    monkeypatch.setattr(session_manager,'create_sandbox',lambda cfg: SimpleNamespace(name='test-only',capabilities_summary=lambda:'test stub'))
    fixture=tmp_path/'echo_server.py'
    fixture.write_text('from mcp.server.fastmcp import FastMCP\nmcp=FastMCP("test")\n@mcp.tool()\ndef greet(name:str)->str: return "Hello "+name\nif __name__=="__main__": mcp.run(transport="stdio")\n')
    class Model(BaseModelAdapter):
        calls=0
        async def generate(self,messages,tools=None,**kwargs):
            self.calls+=1
            assert any(t['function']['name']=='mcp__fixture__greet' for t in tools)
            if self.calls==1:
                return ModelResponse(tool_calls=[ToolCall(id='c',name='mcp__fixture__greet',arguments={'name':'MiniHarness'})],finish_reason=FinishReason.TOOL_CALLS,input_tokens=10,output_tokens=5)
            assert any('Hello MiniHarness' in (m.content or '') for m in messages)
            return ModelResponse(content='Done',finish_reason=FinishReason.STOP,input_tokens=15,output_tokens=5)
    app=create_app(data_dir=tmp_path/'data',skills_dir=tmp_path/'skills',default_workspace=tmp_path,auth_token='secret',model_factory=lambda _:Model())
    config=MCPServerConfig(id='fixture',name='Fixture',command=sys.executable,args=[str(fixture)],trusted_local=True,enabled=True,env={'PYTHONPATH':chr(36)+'{PYTHONPATH}'} if os.environ.get('PYTHONPATH') else {})
    app.state.manager.extensions.save(ExtensionConfig(servers=[config]))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'Authorization':'Bearer secret'}) as client:
        resp=await client.post('/api/runs',json={'task':'Call the greeting tool'})
        assert resp.status_code in (200,201),resp.text
        run_id=resp.json()['run']['run_id']
        for _ in range(200):
            detail=(await client.get(f'/api/runs/{run_id}')).json()
            if detail['pending_interactions']: break
            await asyncio.sleep(.025)
        else: pytest.fail('Expected MCP authorization request')
        pending=detail['pending_interactions'][0]
        assert pending['payload']['tool_name']=='mcp__fixture__greet' and pending['payload']['sandbox_backend']=='mcp'
        response=await client.post(f'/api/runs/{run_id}/decision',json={'request_id':pending['request_id'],'kind':'approval','decision':'allow_once'})
        assert response.status_code==200,response.text
        for _ in range(200):
            detail=(await client.get(f'/api/runs/{run_id}')).json()
            if detail['run']['status']!='running':break
            await asyncio.sleep(.025)
        assert detail['run']['status']=='completed', detail
        events=detail['events']
        assert any(e.get('tool')=='mcp__fixture__greet' and (e.get('metadata') or {}).get('source')=='mcp' for e in events)
        await app.state.manager._active[run_id].task
    await app.state.manager.aclose()


async def test_gateway_blocks_known_credentials_before_request(monkeypatch):
    from harness.network import gateway
    def attempted(*_):
        pytest.fail('Network must not be contacted')
    monkeypatch.setattr(gateway,'_request',attempted)
    gw=NetworkGateway(NetworkSettings(mode='public'), ['fixture-secret-value'])
    with pytest.raises(NetworkError,match='credential'): await gw.get('https://example.org/?q=fixture-secret-value')
    with pytest.raises(NetworkError,match='Credential-bearing'): await gw.get('https://example.org/?api_key=123')
    assert gw.requests == 0


async def test_redirects_revalidated_and_credential_headers_not_forwarded(monkeypatch):
    from harness.network import gateway
    calls=[]
    def mock(url,*_):
        calls.append(url)
        return WebResponse(url,'',b'',302,'http://localhost/private')
    monkeypatch.setattr(gateway,'_request',mock)
    gw=NetworkGateway(NetworkSettings(mode='public'))
    with pytest.raises(NetworkError): await gw.get('https://example.org')
    assert calls == ['https://example.org']
    with pytest.raises(NetworkError): await gw.get('https://example.org',headers={'X-Subscription-Token':'fixture'})
    assert calls == ['https://example.org','https://example.org']
