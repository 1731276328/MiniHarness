"""Offline tests for provider selection, HTTP contracts, batching and security."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from harness.messages import ToolCall
from harness.network import gateway
from harness.network.gateway import NetworkError, NetworkGateway, NetworkSettings, WebResponse
from harness.network.service import WebCredentials, available_network_tools, provider_status
from harness.tools.builtin.network import register_network_tools
from harness.tools.registry import ToolRegistry
from server.app import create_app
from server.extensions import ExtensionConfig, ExtensionStore

DEEPSEEK_KEY = 'fixture-deepseek-secret'
BRAVE_KEY = 'fixture-brave-secret'


@pytest.fixture(autouse=True)
def no_ambient_keys(monkeypatch):
    monkeypatch.delenv('DEEPSEEK_API_KEY', raising=False)
    monkeypatch.delenv('BRAVE_SEARCH_API_KEY', raising=False)


def json_response(url, data):
    return WebResponse(url, 'application/json', json.dumps(data, ensure_ascii=False).encode(), 200)


def registry_for(tmp_path, credentials=WebCredentials(), **settings):
    registry = ToolRegistry()
    names = register_network_tools(registry, NetworkSettings(mode='public', **settings), tmp_path,
                                   credentials=credentials)
    return registry, names


async def call(registry, tool, **args):
    return await registry.execute(ToolCall(id='fixture', name=tool, arguments=args))


def test_credential_resolution_only_reuses_official_model_key(monkeypatch):
    for endpoint in ('https://api.deepseek.com/v1', 'https://api.deepseek.com'):
        assert WebCredentials.resolve(model_base_url=endpoint, model_api_key=DEEPSEEK_KEY).deepseek == DEEPSEEK_KEY
    for endpoint in ('https://api.deepseek.com.example.org/v1', 'https://example.org/deepseek',
                     'http://api.deepseek.com', 'https://api.deepseek.com:8080',
                     'https://user:pass@api.deepseek.com/'):
        assert not WebCredentials.resolve(model_base_url=endpoint, model_api_key=DEEPSEEK_KEY).deepseek
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'explicit-web-key')
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY', BRAVE_KEY)
    creds = WebCredentials.resolve(model_base_url='https://api.deepseek.com', model_api_key=DEEPSEEK_KEY)
    assert creds.deepseek == 'explicit-web-key' and creds.brave == BRAVE_KEY
    assert 'explicit-web-key' not in repr(creds) and BRAVE_KEY not in repr(creds)


@pytest.mark.parametrize('mode,search,fetch,credentials,expected', [
    ('off','auto','http',WebCredentials(deepseek=DEEPSEEK_KEY),set()),
    ('public','auto','http',WebCredentials(),{'web_fetch','download_file'}),
    ('public','auto','http',WebCredentials(brave=BRAVE_KEY),{'web_search','web_fetch','download_file'}),
    ('public','deepseek','deepseek',WebCredentials(brave=BRAVE_KEY),{'download_file'}),
    ('ask','mcp','http',WebCredentials(deepseek=DEEPSEEK_KEY),{'web_fetch','download_file'}),
    ('ask','auto','deepseek',WebCredentials(deepseek=DEEPSEEK_KEY),{'web_search','web_fetch','download_file'}),
])
def test_registry_matches_readiness(tmp_path, mode, search, fetch, credentials, expected):
    settings = NetworkSettings(mode=mode, search_provider=search, fetch_provider=fetch)
    registry = ToolRegistry()
    assert register_network_tools(registry, settings, tmp_path, credentials=credentials) == expected
    assert set(registry.list_names()) == available_network_tools(settings, credentials) == expected


def test_auto_prefers_deepseek_and_explicit_choice_never_falls_back():
    creds = WebCredentials(deepseek=DEEPSEEK_KEY, brave=BRAVE_KEY)
    assert provider_status(NetworkSettings(mode='public'), creds)['active_search'] == 'deepseek'
    assert provider_status(NetworkSettings(mode='public', search_provider='brave'), creds)['active_search'] == 'brave'
    assert provider_status(NetworkSettings(mode='public', search_provider='brave'), WebCredentials(deepseek=DEEPSEEK_KEY))['active_search'] is None


async def test_deepseek_search_and_fetch_share_budget_and_use_documented_post(monkeypatch, tmp_path):
    calls = []
    def fake_request(url, timeout, max_bytes, headers, method, body):
        assert method == 'POST' and url.startswith('https://api.deepseek.com/v1/tools/')
        assert headers['Authorization'] == 'Bearer ' + DEEPSEEK_KEY
        payload = json.loads(body)
        calls.append((url.rsplit('/',1)[-1], payload))
        if url.endswith('/search'):
            return json_response(url, {'results': [
                {'title':'Title', 'url':'https://example.org/a', 'summary':'Evidence ' + DEEPSEEK_KEY, 'date':'2026-12-01'},
            ]})
        return json_response(url, {'title':'Page', 'content':'a'*200 + DEEPSEEK_KEY})
    monkeypatch.setattr(gateway, '_request', fake_request)
    monkeypatch.setattr(gateway, 'public_addresses', lambda *_: [])
    registry, _ = registry_for(tmp_path, WebCredentials(deepseek=DEEPSEEK_KEY), fetch_provider='deepseek', max_requests=2)
    search = await call(registry, 'web_search', query='测试网页搜索', max_results=3)
    assert search.ok and search.metadata['provider']=='deepseek' and search.metadata['count']==1
    assert 'https://example.org/a' in search.output and DEEPSEEK_KEY not in search.output
    assert calls[0] == ('search', {'query':'测试网页搜索','count':3,'need_content':False})
    fetch = await call(registry, 'web_fetch', url='https://example.org/a', max_chars=100)
    assert fetch.ok and fetch.metadata['provider']=='deepseek' and fetch.metadata['truncated']
    assert calls[1] == ('fetch', {'url':'https://example.org/a'})
    exhausted = await call(registry,'web_search',query='more')
    assert not exhausted.ok and 'budget' in exhausted.error and len(calls)==2


async def test_brave_still_uses_get_and_normalizes_sources(monkeypatch, tmp_path):
    def fake_request(url, timeout, max_bytes, headers, method, body):
        assert method=='GET' and body is None and headers['X-Subscription-Token']==BRAVE_KEY
        assert urlsplit(url).hostname=='api.search.brave.com'
        assert parse_qs(urlsplit(url).query)=={'q':['测试'],'count':['5']}
        return json_response(url,{'web':{'results':[{'url':'https://example.org/', 'title':'Brave', 'description':'Source'}]}})
    monkeypatch.setattr(gateway,'_request',fake_request)
    registry,_ = registry_for(tmp_path,WebCredentials(brave=BRAVE_KEY))
    result = await call(registry,'web_search',query='测试')
    assert result.ok and result.metadata['provider']=='brave' and 'Source' in result.output


async def test_parallel_search_deduplicates_queries_and_sources(monkeypatch, tmp_path):
    requested = []
    active = peak = 0
    async def post(self, operation, payload, api_key):
        nonlocal active, peak
        query = payload['query']
        requested.append(query)
        active += 1
        peak = max(peak,active)
        try:
            await asyncio.sleep(0.01)
            return json_response('https://api.deepseek.com/v1/tools/search', {'results':[
                {'url':'https://example.org/shared','title':'Shared'},
                {'url':f'https://example.org/{query}','title':query},
                {'url':'https://example.org/extra','title':'Extra'},
            ]})
        finally:
            active -= 1
    monkeypatch.setattr(NetworkGateway,'post_deepseek',post)
    registry,_ = registry_for(tmp_path,WebCredentials(deepseek=DEEPSEEK_KEY))
    result = await call(registry, 'web_search', queries=['one','two','one','three'], max_results=3)
    assert result.ok and result.metadata['query_count']==3 and peak>1
    assert requested==['one','two','three']
    items = json.loads(result.output.split('\n',1)[1])
    assert [i['url'] for i in items]==['https://example.org/shared','https://example.org/one','https://example.org/two']


async def test_batch_validation_and_budget_prevent_extra_paid_calls(monkeypatch, tmp_path):
    calls = []
    def fake(url,*args):
        calls.append(url)
        return json_response(url,{'results':[]})
    monkeypatch.setattr(gateway,'_request',fake)
    registry,_ = registry_for(tmp_path,WebCredentials(deepseek=DEEPSEEK_KEY),max_requests=1)
    for args in ({'queries':['allowed',DEEPSEEK_KEY]}, {'query':'x','queries':['y']},
                 {'queries':['x']*6}, {'query':'   '}, {}):
        assert not (await call(registry,'web_search',**args)).ok
    assert calls==[]
    result = await call(registry,'web_search',queries=['one','two','three'])
    assert result.ok and result.metadata['failed_queries']==2 and len(calls)==1
    assert 'budget' in result.output


async def test_post_blocks_secrets_private_urls_unknown_operations_and_redirects(monkeypatch):
    calls = []
    def fake(url,*args):
        calls.append(url)
        return WebResponse(url,'',b'',302,'https://other.example.org/')
    monkeypatch.setattr(gateway,'_request',fake)
    gw = NetworkGateway(NetworkSettings(mode='public'),[DEEPSEEK_KEY])
    for op,payload in (
        ('write', {'query':'x'}),
        ('search', {'query': DEEPSEEK_KEY}),
        ('search', {'query':'x','ori_question':'private prompt'}),
        ('fetch', {'url':'http://localhost/private'}),
        ('fetch', {'url':'https://example.org/?token=123'}),
    ):
        with pytest.raises(NetworkError):
            await gw.post_deepseek(op,payload,DEEPSEEK_KEY)
    assert calls==[]
    with pytest.raises(NetworkError,match='Redirect'):
        await gw.post_deepseek('search',{'query':'x'},DEEPSEEK_KEY)
    assert calls==['https://api.deepseek.com/v1/tools/search']
    off=NetworkGateway(NetworkSettings())
    with pytest.raises(NetworkError,match='disabled'):
        await off.post_deepseek('search',{'query':'x'},DEEPSEEK_KEY)


async def test_remote_fetch_rejects_non_public_dns_before_post(monkeypatch):
    def private(*_):
        raise NetworkError('Non-public network address blocked.')
    monkeypatch.setattr(gateway,'public_addresses',private)
    monkeypatch.setattr(gateway,'_request',lambda *_: pytest.fail('Must not contact provider'))
    gw = NetworkGateway(NetworkSettings(mode='public'))
    with pytest.raises(NetworkError, match='Non-public'):
        await gw.post_deepseek('fetch',{'url':'http://internal.example.org/'},DEEPSEEK_KEY)


async def test_malformed_provider_response_does_not_fall_back(monkeypatch,tmp_path):
    calls=[]
    def fake(url,*args):
        calls.append(url)
        return json_response(url, {'wrong':'schema'})
    monkeypatch.setattr(gateway,'_request',fake)
    registry,_ = registry_for(tmp_path,WebCredentials(deepseek=DEEPSEEK_KEY,brave=BRAVE_KEY))
    result = await call(registry,'web_search',query='query')
    assert not result.ok and 'invalid results' in result.error
    assert calls==['https://api.deepseek.com/v1/tools/search']


def test_old_network_config_is_compatible(tmp_path):
    path = tmp_path/'extensions.json'
    path.write_text('{"network":{"mode":"ask","search_provider":"brave"},"servers":[]}')
    store = ExtensionStore(path)
    assert store.config.network.search_provider=='brave' and store.config.network.fetch_provider=='http'
    store.save(ExtensionConfig(network=NetworkSettings(mode='public',search_provider='deepseek',fetch_provider='deepseek')))
    assert ExtensionStore(path).config.network.fetch_provider=='deepseek'


async def test_network_settings_inventory_status_without_secret_disclosure(monkeypatch,tmp_path):
    app=create_app(data_dir=tmp_path/'data',skills_dir=tmp_path/'skills',default_workspace=tmp_path,auth_token='fixture-auth')
    manager=app.state.manager
    # create_app loads the local dotenv; use a controlled configuration only.
    monkeypatch.delenv('DEEPSEEK_API_KEY',raising=False)
    monkeypatch.delenv('BRAVE_SEARCH_API_KEY',raising=False)
    manager.settings.base_url='https://api.deepseek.com/v1'
    manager.settings.api_key=DEEPSEEK_KEY
    from server import session_manager
    monkeypatch.setattr(session_manager,'create_sandbox',lambda _: SimpleNamespace(name='test-only'))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'Authorization':'Bearer fixture-auth'}) as client:
        response = await client.put('/api/extensions/network',json={'mode':'ask','search_provider':'deepseek','fetch_provider':'deepseek'})
        assert response.status_code==200
        response=await client.get('/api/extensions')
        assert DEEPSEEK_KEY not in response.text
        status=response.json()['network_status']
        assert status['search_ready']=={'deepseek':True,'brave':False}
        assert status['active_search']==status['active_fetch']=='deepseek'
        assert {'web_search','web_fetch'} <= set(manager.get_settings_response().available_tools)
        manager.settings.base_url='https://third-party.example.org'
        response=await client.get('/api/extensions')
        assert response.json()['network_status']['active_search'] is None
        assert 'web_search' not in manager.get_settings_response().available_tools
    await manager.aclose()


async def test_sidecar_agent_search_approval_result_and_trace(monkeypatch, tmp_path):
    """Actual Agent loop, registry, approval gate and trace; transport is mocked."""
    from harness.messages import FinishReason, ModelResponse
    from harness.models.base import BaseModelAdapter
    from server import session_manager

    calls = []
    def fake_request(url, timeout, max_bytes, headers, method, body):
        calls.append((url, method))
        assert headers['Authorization'] == 'Bearer ' + DEEPSEEK_KEY
        return json_response(url, {'results': [{'title': 'Fixture article',
            'url':'https://example.org/source','summary':'Verified fixture evidence'}]})

    class Model(BaseModelAdapter):
        steps = 0
        async def generate(self, messages, tools=None, **kwargs):
            self.steps += 1
            assert {'web_search','web_fetch'} <= {t['function']['name'] for t in tools}
            if self.steps == 1:
                return ModelResponse(tool_calls=[ToolCall(id='web1',name='web_search',arguments={'query':'fixture'})],
                    finish_reason=FinishReason.TOOL_CALLS,input_tokens=10,output_tokens=5)
            assert any('Verified fixture evidence' in (m.content or '') for m in messages)
            return ModelResponse(content='Fixture complete.',finish_reason=FinishReason.STOP,input_tokens=15,output_tokens=5)

    # Only stub the actual OS sandbox probe; no shell or Python tools are run.
    monkeypatch.setattr(session_manager,'create_sandbox',lambda _: SimpleNamespace(name='test-only',capabilities_summary=lambda:'test stub'))
    monkeypatch.setattr(gateway,'_request',fake_request)
    app = create_app(data_dir=tmp_path/'data',skills_dir=tmp_path/'skills',default_workspace=tmp_path,
                     auth_token='fixture-auth',model_factory=lambda _:Model())
    monkeypatch.setenv('DEEPSEEK_API_KEY',DEEPSEEK_KEY)
    manager = app.state.manager
    manager.extensions.save(ExtensionConfig(network=NetworkSettings(mode='ask',search_provider='deepseek')))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test',headers={'Authorization':'Bearer fixture-auth'}) as client:
            response = await client.post('/api/runs',json={'task':'Search for a fixture article'})
            assert response.status_code in (200,201),response.text
            run_id = response.json()['run']['run_id']
            for _ in range(200):
                detail=(await client.get(f'/api/runs/{run_id}')).json()
                if detail['pending_interactions']: break
                await asyncio.sleep(.025)
            else: pytest.fail('Expected web search approval')
            pending=detail['pending_interactions'][0]
            assert pending['payload']['tool_name']=='web_search' and calls==[]
            response=await client.post(f'/api/runs/{run_id}/decision',json={
                'request_id':pending['request_id'],'kind':'approval','decision':'allow_once'})
            assert response.status_code==200,response.text
            for _ in range(200):
                detail=(await client.get(f'/api/runs/{run_id}')).json()
                if detail['run']['status']!='running': break
                await asyncio.sleep(.025)
            assert detail['run']['status']=='completed',detail
            assert calls==[('https://api.deepseek.com/v1/tools/search','POST')]
            assert any(e.get('tool')=='web_search' and (e.get('metadata') or {}).get('provider')=='deepseek'
                       for e in detail['events'])
            assert DEEPSEEK_KEY not in json.dumps(detail)
            await manager._active[run_id].task
    finally:
        await manager.aclose()
