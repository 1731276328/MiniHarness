"""Provider-neutral, bounded data exchanged with the web tools."""
from dataclasses import dataclass


@dataclass(frozen=True)
class SearchSource:
    title: str
    url: str
    description: str
    date: str = ''


@dataclass(frozen=True)
class SearchResult:
    sources: list[SearchSource]
    query_count: int
    errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class FetchResult:
    url: str
    text: str
    truncated: bool
    bytes: int
    title: str = ''
