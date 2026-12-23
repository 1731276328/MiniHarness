"""DeepSeek direct Search and Fetch APIs, not auxiliary model generation."""
from harness.network.gateway import NetworkError, NetworkGateway
from harness.network.models import FetchResult
from harness.network.providers.base import normalize_sources, response_json, text_field


class DeepSeekWebProvider:
    id = 'deepseek'

    def __init__(self, gateway: NetworkGateway, api_key: str):
        self.gateway, self.api_key = gateway, api_key

    async def search(self, query: str, max_results: int):
        result = await self.gateway.post_deepseek('search', {
            'query': query, 'count': max_results, 'need_content': False,
        }, self.api_key)
        return normalize_sources(response_json(result).get('results'), max_results)

    async def fetch(self, url: str, max_chars: int) -> FetchResult:
        result = await self.gateway.post_deepseek('fetch', {'url': url}, self.api_key)
        page = response_json(result)
        content = page.get('content')
        if not isinstance(content, str) or not content.strip():
            raise NetworkError('DeepSeek Fetch returned no readable page content.')
        return FetchResult(url=url, title=text_field(page.get('title'), 400),
                           text=content[:max_chars], truncated=len(content) > max_chars,
                           bytes=len(result.body))
