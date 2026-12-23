"""Bounded, DNS-pinned public HTTP(S) requests, without ambient proxy/cookies."""
from __future__ import annotations

import asyncio
import http.client
import ipaddress
import json
import socket
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit, urljoin, parse_qsl, unquote
from harness.tracing.redactor import TraceRedactor

from pydantic import BaseModel, Field
from typing import Literal


class NetworkError(ValueError):
    pass


class NetworkSettings(BaseModel):
    mode: Literal['off', 'ask', 'public'] = 'off'
    max_requests: int = Field(default=12, ge=1, le=100)
    timeout: float = Field(default=12, ge=1, le=25)
    max_bytes: int = Field(default=2_000_000, ge=1024, le=10_000_000)
    search_provider: Literal['auto', 'deepseek', 'brave', 'mcp'] = 'auto'
    fetch_provider: Literal['http', 'deepseek'] = 'http'


DEEPSEEK_TOOLS_URL = 'https://api.deepseek.com/v1/tools'


@dataclass(frozen=True)
class WebResponse:
    url: str
    content_type: str
    body: bytes
    status: int
    redirect_target: str | None = None


def public_addresses(host: str, port: int) -> list[tuple]:
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise NetworkError('Could not resolve destination.') from exc
    if not records:
        raise NetworkError('Destination has no addresses.')
    for entry in records:
        ip = ipaddress.ip_address(entry[4][0])
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or getattr(ip, 'ipv4_mapped', None)
            or getattr(ip, 'sixtofour', None) or getattr(ip, 'teredo', None)
            or (ip.version == 6 and ip in ipaddress.ip_network('64:ff9b::/96'))):
            raise NetworkError('Non-public network address blocked.')
    return records


def validate_url(url: str) -> tuple[str, str, int, str]:
    if len(url) > 4096 or any(ord(c) <= 32 or ord(c) == 127 for c in url) or '\\' in url:
        raise NetworkError('Invalid URL.')
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
    except ValueError as exc:
        raise NetworkError('Invalid URL.') from exc
    if parsed.scheme not in ('https', 'http') or not host or parsed.username or parsed.password:
        raise NetworkError('Only public HTTP(S) URLs without credentials are allowed.')
    if any(k.lower().replace("-", "_") in {"api_key", "apikey", "token", "access_token", "password", "secret", "authorization", "signature", "x_amz_signature", "credential"} for k, _ in parse_qsl(parsed.query, keep_blank_values=True)):
        raise NetworkError("Credential-bearing URLs are not allowed.")
    if port != (443 if parsed.scheme == 'https' else 80):
        raise NetworkError('Only standard HTTP(S) ports are allowed.')
    if '%' in host or host.lower().rstrip('.') in {'localhost', 'localhost.localdomain'}:
        raise NetworkError('Invalid or local hostname.')
    host = host.encode('idna').decode('ascii')
    target = (parsed.path or '/') + ('?' + parsed.query if parsed.query else '')
    return parsed.scheme, host, port, target


def _request(url: str, timeout: float, max_bytes: int, headers: dict[str, str],
             method: str = 'GET', body: bytes | None = None) -> WebResponse:
    scheme, host, port, target = validate_url(url)
    records = public_addresses(host, port)
    # Use exactly the previously validated sockaddr; TLS still verifies original host.
    def connect_pinned(*_args, **_kwargs):
        last = None
        for family, kind, proto, _, address in records:
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(timeout)
                sock.connect(address)
                return sock
            except OSError as exc:
                last = exc
                sock.close()
        raise OSError('Could not connect to public destination.') from last

    conn = (http.client.HTTPSConnection(host, port, timeout=timeout, context=ssl.create_default_context())
            if scheme == 'https' else http.client.HTTPConnection(host, port, timeout=timeout))
    conn._create_connection = connect_pinned
    try:
        conn.request(method, target, body=body, headers={'User-Agent': 'MiniHarness/0.6', 'Accept-Encoding': 'identity', **headers})
        response = conn.getresponse()
        if response.status in (301, 302, 303, 307, 308):
            target = response.getheader('Location')
            if not target or headers or method != 'GET':
                raise NetworkError('Redirect blocked for authenticated or malformed request.')
            return WebResponse(url, '', b'', response.status, target)
        if not 200 <= response.status < 300:
            raise NetworkError(f'HTTP {response.status}.')
        if response.getheader('Content-Encoding', 'identity').lower() != 'identity':
            raise NetworkError('Compressed responses are not supported.')
        length = response.getheader('Content-Length')
        if length and int(length) > max_bytes:
            raise NetworkError('Response exceeds size limit.')
        body = response.read(max_bytes + 1)
        if len(body) > max_bytes:
            raise NetworkError('Response exceeds size limit.')
        return WebResponse(url, response.getheader('Content-Type', 'application/octet-stream'), body, response.status)
    finally:
        conn.close()


class NetworkGateway:
    def __init__(self, settings: NetworkSettings, secret_values: list[str] | None = None):
        self.settings = settings.model_copy(deep=True)
        self.redactor = TraceRedactor(redact_pii=False, extra_secret_values=secret_values)
        self.requests = 0

    def check_outgoing_text(self, value: str) -> None:
        decoded = unquote(value)
        if self.redactor.redact_text(decoded) != decoded:
            raise NetworkError("Potential credential in outgoing request blocked.")

    def _reserve_request(self) -> None:
        if self.settings.mode == 'off':
            raise NetworkError('Public web access is disabled.')
        if self.requests >= self.settings.max_requests:
            raise NetworkError('Network request budget exhausted.')
        # No await between checking and reserving: concurrent searches share
        # the same per-run budget, including failed attempts and redirects.
        self.requests += 1

    async def _send(self, url: str, headers: dict[str, str], method: str = 'GET',
                    body: bytes | None = None) -> WebResponse:
        self._reserve_request()
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(_request, url, self.settings.timeout,
                                  self.settings.max_bytes, headers, method, body),
                timeout=self.settings.timeout + 1)
        except NetworkError:
            raise
        except (OSError, TimeoutError, http.client.HTTPException, ValueError) as exc:
            raise NetworkError('Network request failed or timed out.') from exc

    async def post_deepseek(self, operation: Literal['search', 'fetch'],
                            payload: dict, api_key: str) -> WebResponse:
        """Only these two read-only RPCs may use POST; no arbitrary URL or headers."""
        if self.settings.mode == 'off':
            raise NetworkError('Public web access is disabled.')
        if operation not in ('search', 'fetch'):
            raise NetworkError('Unsupported DeepSeek web operation.')
        if not api_key:
            raise NetworkError('DeepSeek web API credential is missing.')
        # Inspect the raw string values before serialization (which may escape
        # credentials). The provider key itself is sent only in the header.
        allowed = {'query', 'count', 'need_content'} if operation == 'search' else {'url'}
        if set(payload) - allowed:
            raise NetworkError('Unsupported DeepSeek web request field.')
        for value in payload.values():
            if isinstance(value, str):
                self.check_outgoing_text(value)
            elif type(value) not in (int, bool):
                raise NetworkError('Invalid DeepSeek web request value.')
        if operation == 'fetch':
            # Validate the URL we send to the remote fetch provider as well.
            # The provider itself controls the subsequent remote DNS/connection.
            url = payload.get('url')
            if not isinstance(url, str):
                raise NetworkError('A public fetch URL is required.')
            _, host, port, _ = validate_url(url)
            if self.requests >= self.settings.max_requests:
                raise NetworkError('Network request budget exhausted.')
            try:
                await asyncio.wait_for(asyncio.to_thread(public_addresses, host, port), self.settings.timeout)
            except TimeoutError as exc:
                raise NetworkError('Could not resolve fetch destination.') from exc
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        if len(body) > 16_384:
            raise NetworkError('DeepSeek web request exceeds size limit.')
        try:
            result = await self._send(
                f'{DEEPSEEK_TOOLS_URL}/{operation}',
                {'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json', 'Accept': 'application/json'},
                'POST', body)
        except NetworkError as exc:
            # Provider failures never echo headers, payload or server error bodies.
            guidance = {
                'HTTP 401.': 'DeepSeek web API authentication failed (401); verify the official API key.',
                'HTTP 402.': 'DeepSeek web API balance is insufficient (402).',
                'HTTP 403.': 'DeepSeek web API rejected the request (403).',
                'HTTP 429.': 'DeepSeek web API rate limit reached (429); wait before trying again.',
            }
            if str(exc) in guidance:
                raise NetworkError(guidance[str(exc)]) from exc
            raise
        if result.redirect_target is not None:
            raise NetworkError('Redirect blocked for DeepSeek API request.')
        return result

    async def get(self, url: str, *, headers: dict[str, str] | None = None) -> WebResponse:
        if self.settings.mode == 'off':
            raise NetworkError('Public web access is disabled.')
        for hop in range(4):
            scheme, _, _, _ = validate_url(url)
            self.check_outgoing_text(url)
            result = await self._send(url, headers or {})
            if result.redirect_target is None:
                return result
            if headers or hop == 3:
                raise NetworkError('Redirect limit exceeded or credentialed redirect blocked.')
            next_url = urljoin(url, result.redirect_target)
            next_scheme, _, _, _ = validate_url(next_url)
            if scheme == 'https' and next_scheme != 'https':
                raise NetworkError('HTTPS downgrade blocked.')
            url = next_url
        raise NetworkError('Redirect limit exceeded.')
