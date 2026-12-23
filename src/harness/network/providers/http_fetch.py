"""Anonymous local HTTP(S) fetch adapter; no browser or script execution."""
from harness.network.extractor import extract_text
from harness.network.gateway import NetworkGateway
from harness.network.models import FetchResult


class HttpFetchProvider:
    id = 'http'

    def __init__(self, gateway: NetworkGateway):
        self.gateway = gateway

    async def fetch(self, url: str, max_chars: int) -> FetchResult:
        result = await self.gateway.get(url)
        text, truncated = extract_text(result.body, result.content_type, max_chars)
        return FetchResult(url=result.url, text=text, truncated=truncated, bytes=len(result.body))
