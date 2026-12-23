"""Select available web providers without changing the model-facing tool names."""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from itertools import zip_longest
from urllib.parse import urlsplit

from harness.network.gateway import NetworkError, NetworkGateway, NetworkSettings, validate_url
from harness.network.models import FetchResult, SearchResult, SearchSource
from harness.network.providers.base import FetchProvider, SearchProvider
from harness.network.providers.brave import BraveSearchProvider
from harness.network.providers.deepseek import DeepSeekWebProvider
from harness.network.providers.http_fetch import HttpFetchProvider


@dataclass(frozen=True)
class WebCredentials:
    deepseek: str = field(default='', repr=False)
    brave: str = field(default='', repr=False)

    @classmethod
    def resolve(cls, *, model_base_url: str = '', model_api_key: str = '') -> WebCredentials:
        # Never forward a key for an OpenAI-compatible third-party endpoint
        # to DeepSeek. Reuse a model key only for the exact official HTTPS origin.
        official = False
        try:
            url = urlsplit(model_base_url)
            official = (url.scheme == 'https' and url.hostname == 'api.deepseek.com'
                        and url.port in (None, 443) and not url.username and not url.password)
        except ValueError:
            pass
        return cls(
            deepseek=os.getenv('DEEPSEEK_API_KEY', '').strip() or
                (model_api_key.strip() if official else ''),
            brave=os.getenv('BRAVE_SEARCH_API_KEY', '').strip(),
        )

    def secret_values(self) -> list[str]:
        return [value for value in (self.deepseek, self.brave) if value]


def provider_status(settings: NetworkSettings, credentials: WebCredentials) -> dict:
    """Credential presence only: no requests, paid tests, or secret disclosure."""
    search_ready = {'deepseek': bool(credentials.deepseek), 'brave': bool(credentials.brave)}
    fetch_ready = {'http': True, 'deepseek': bool(credentials.deepseek)}
    selected_search = settings.search_provider
    if selected_search == 'auto':
        selected_search = next((name for name, ready in search_ready.items() if ready), None)
    if not search_ready.get(selected_search, False):
        selected_search = None
    selected_fetch = settings.fetch_provider if fetch_ready[settings.fetch_provider] else None
    return {
        'search_ready': search_ready, 'fetch_ready': fetch_ready,
        'active_search': selected_search if settings.mode != 'off' else None,
        'active_fetch': selected_fetch if settings.mode != 'off' else None,
    }


def available_network_tools(settings: NetworkSettings, credentials: WebCredentials) -> set[str]:
    if settings.mode == 'off':
        return set()
    status = provider_status(settings, credentials)
    names = {'download_file'}
    if status['active_search']:
        names.add('web_search')
    if status['active_fetch']:
        names.add('web_fetch')
    return names


class WebService:
    """Own provider routing, safe normalized results, and bounded query fan-out."""

    def __init__(self, gateway: NetworkGateway, credentials: WebCredentials):
        self.gateway = gateway
        status = provider_status(gateway.settings, credentials)
        deepseek = DeepSeekWebProvider(gateway, credentials.deepseek)
        searches: dict[str, SearchProvider] = {
            'deepseek': deepseek, 'brave': BraveSearchProvider(gateway, credentials.brave),
        }
        fetches: dict[str, FetchProvider] = {
            'deepseek': deepseek, 'http': HttpFetchProvider(gateway),
        }
        self.search_provider = searches.get(status['active_search'])
        self.fetch_provider = fetches.get(status['active_fetch'])

    async def search(self, queries: list[str], max_results: int) -> SearchResult:
        if self.search_provider is None:
            raise NetworkError('No configured search provider is available.')
        unique_queries = list(dict.fromkeys(queries))
        # Validate the entire batch before any outbound traffic occurs.
        for query in unique_queries:
            self.gateway.check_outgoing_text(query)

        # Cap concurrent operations to avoid saturating the backend; all
        # requests still reserve from one gateway budget. No implicit fallback
        # to another paid provider after a failed request.
        semaphore = asyncio.Semaphore(3)
        async def run(query: str):
            async with semaphore:
                return await self.search_provider.search(query, max_results)

        results = await asyncio.gather(*(run(query) for query in unique_queries), return_exceptions=True)
        batches = []
        errors = []
        for result in results:
            if isinstance(result, BaseException):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if isinstance(result, NetworkError):
                    message = self.gateway.redactor.redact_text(str(result))
                else:
                    message = 'Web search provider failed.'
                errors.append(message)
            else:
                batches.append(result)
        if not batches and errors:
            raise NetworkError(errors[0])

        # Fairly combine different queries, deduplicate URLs, and cap the
        # entire tool result (not max_results per query).
        sources: list[SearchSource] = []
        seen: set[str] = set()
        for row in zip_longest(*batches):
            for source in row:
                if source is None or source.url in seen:
                    continue
                seen.add(source.url)
                redact = self.gateway.redactor.redact_text
                # Do not return a redacted URL as a fabricated citation.
                if redact(source.url) != source.url:
                    continue
                sources.append(SearchSource(redact(source.title), source.url,
                                            redact(source.description), redact(source.date)))
                if len(sources) >= max_results:
                    return SearchResult(sources, len(unique_queries), tuple(errors))
        return SearchResult(sources, len(unique_queries), tuple(errors))

    async def fetch(self, url: str, max_chars: int) -> FetchResult:
        if self.fetch_provider is None:
            raise NetworkError('No configured fetch provider is available.')
        validate_url(url)
        self.gateway.check_outgoing_text(url)
        result = await self.fetch_provider.fetch(url, max_chars)
        redact = self.gateway.redactor.redact_text
        return FetchResult(url=redact(result.url), text=redact(result.text),
                           title=redact(result.title), truncated=result.truncated, bytes=result.bytes)
