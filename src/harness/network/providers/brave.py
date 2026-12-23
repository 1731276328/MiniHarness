"""Brave Search API adapter."""
from urllib.parse import urlencode

from harness.network.gateway import NetworkError, NetworkGateway
from harness.network.providers.base import normalize_sources, response_json


class BraveSearchProvider:
    id = 'brave'

    def __init__(self, gateway: NetworkGateway, api_key: str):
        self.gateway, self.api_key = gateway, api_key

    async def search(self, query: str, max_results: int):
        url = 'https://api.search.brave.com/res/v1/web/search?' + urlencode({
            'q': query, 'count': max_results,
        })
        result = await self.gateway.get(
            url, headers={'Accept': 'application/json', 'X-Subscription-Token': self.api_key})
        data = response_json(result)
        web = data.get('web', {})
        if not isinstance(web, dict):
            raise NetworkError('Brave returned an invalid search response.')
        return normalize_sources(web.get('results', []), max_results)
