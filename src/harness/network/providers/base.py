"""Provider contracts and shared response validation."""
from __future__ import annotations

import json
from typing import Protocol

from harness.network.gateway import NetworkError, WebResponse, validate_url
from harness.network.models import FetchResult, SearchSource


class SearchProvider(Protocol):
    id: str

    async def search(self, query: str, max_results: int) -> list[SearchSource]: ...


class FetchProvider(Protocol):
    id: str

    async def fetch(self, url: str, max_chars: int) -> FetchResult: ...


def response_json(response: WebResponse) -> dict:
    try:
        data = json.loads(response.body)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise NetworkError('Web provider returned invalid JSON.') from exc
    if not isinstance(data, dict):
        raise NetworkError('Web provider returned an unexpected response.')
    return data


def text_field(value: object, limit: int) -> str:
    return value[:limit] if isinstance(value, str) else ''


def normalize_sources(items: object, limit: int) -> list[SearchSource]:
    if not isinstance(items, list):
        raise NetworkError('Web provider returned an invalid results list.')
    sources = []
    for item in items[:limit]:
        if not isinstance(item, dict):
            continue
        url = item.get('url')
        if not isinstance(url, str) or len(url) > 2000:
            continue
        try:
            validate_url(url)
        except NetworkError:
            continue
        description = item.get('summary') or item.get('description') or item.get('snippet')
        sources.append(SearchSource(
            title=text_field(item.get('title'), 400), url=url,
            description=text_field(description, 1000),
            date=text_field(item.get('date'), 100),
        ))
    return sources
