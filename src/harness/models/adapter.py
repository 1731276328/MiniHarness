"""OpenAI-compatible Chat Completions adapter using httpx (no Agent frameworks)."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from harness.config import ModelConfig
from harness.exceptions import ModelAPIError, ModelRateLimitError, ModelTimeoutError
from harness.messages import FinishReason, Message, ModelResponse, Role, ToolCall
from harness.models.base import BaseModelAdapter


def _serialize_message(message: Message) -> dict[str, Any]:
    """Convert a unified Message into OpenAI Chat Completions wire format."""
    payload: dict[str, Any] = {"role": message.role.value}

    if message.role == Role.TOOL:
        payload["tool_call_id"] = message.tool_call_id or ""
        payload["content"] = message.content or ""
        if message.name:
            payload["name"] = message.name
        return payload

    if message.role == Role.ASSISTANT and message.tool_calls:
        payload["content"] = message.content
        payload["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {
                    "name": tc.name,
                    "arguments": json.dumps(tc.arguments, ensure_ascii=False, sort_keys=True),
                },
            }
            for tc in message.tool_calls
        ]
        return payload

    payload["content"] = message.content if message.content is not None else ""
    return payload


def _parse_finish_reason(raw: str | None) -> FinishReason:
    if raw is None:
        return FinishReason.UNKNOWN
    normalized = str(raw).strip().lower()
    mapping = {
        "stop": FinishReason.STOP,
        "end_turn": FinishReason.STOP,
        "tool_calls": FinishReason.TOOL_CALLS,
        "function_call": FinishReason.TOOL_CALLS,
        "tool_use": FinishReason.TOOL_CALLS,
        "length": FinishReason.LENGTH,
        "max_tokens": FinishReason.LENGTH,
        "model_length": FinishReason.LENGTH,
        "content_filter": FinishReason.CONTENT_FILTER,
        "safety": FinishReason.CONTENT_FILTER,
        "recitation": FinishReason.CONTENT_FILTER,
    }
    return mapping.get(normalized, FinishReason.UNKNOWN)


def _parse_tool_calls(raw_calls: list[dict[str, Any]] | None) -> list[ToolCall]:
    if not raw_calls:
        return []

    parsed: list[ToolCall] = []
    for index, item in enumerate(raw_calls):
        call_id = str(item.get("id") or f"call_{index}")
        fn = item.get("function") or {}
        name = str(fn.get("name") or "")
        raw_args = fn.get("arguments", "{}")

        arguments: dict[str, Any] = {}
        parse_error: str | None = None

        if isinstance(raw_args, dict):
            arguments = raw_args
        elif isinstance(raw_args, str):
            stripped = raw_args.strip()
            if not stripped:
                arguments = {}
            else:
                try:
                    loaded = json.loads(stripped)
                    if isinstance(loaded, dict):
                        arguments = loaded
                    else:
                        parse_error = f"Tool arguments must be a JSON object, got {type(loaded).__name__}."
                except json.JSONDecodeError as exc:
                    parse_error = f"Invalid JSON in tool arguments: {exc}"
        else:
            parse_error = f"Unsupported arguments type: {type(raw_args).__name__}."

        parsed.append(
            ToolCall(
                id=call_id,
                name=name,
                arguments=arguments,
                parse_error=parse_error,
            )
        )
    return parsed


def _extract_cached_tokens(usage: dict[str, Any]) -> int | None:
    """Read provider-reported prompt cache token hits when available."""
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict) and isinstance(details.get("cached_tokens"), int):
        return details["cached_tokens"]
    if isinstance(usage.get("prompt_cache_hit_tokens"), int):
        return usage["prompt_cache_hit_tokens"]
    return None


class OpenAICompatibleAdapter(BaseModelAdapter):
    """Adapter for any OpenAI-compatible ``/chat/completions`` API.

    Compatible with OpenAI, DeepSeek, Qwen (DashScope), OpenRouter, Kimi,
    SiliconFlow, vLLM, Ollama, and other Function-Calling endpoints.
    """

    def __init__(
        self,
        config: ModelConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(config.timeout_seconds)
        )

    @property
    def endpoint_url(self) -> str:
        return f"{self.config.base_url.rstrip('/')}/chat/completions"

    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
    ) -> ModelResponse:
        if not self.config.api_key:
            raise ModelAPIError(
                "API key is not configured. Set MINIHARNESS_API_KEY (or OPENAI_API_KEY)."
            )

        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
            **self.config.extra_headers,
        }

        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": [_serialize_message(m) for m in messages],
            "temperature": self.config.temperature,
        }
        effective_max_tokens: int | None = None
        if self.config.max_tokens is not None and max_tokens is not None:
            effective_max_tokens = min(self.config.max_tokens, max_tokens)
        elif max_tokens is not None:
            effective_max_tokens = max_tokens
        elif self.config.max_tokens is not None:
            effective_max_tokens = self.config.max_tokens

        if effective_max_tokens is not None:
            body["max_tokens"] = effective_max_tokens
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"

        start = time.perf_counter()
        try:
            response = await self._client.post(
                self.endpoint_url,
                headers=headers,
                json=body,
            )
        except httpx.TimeoutException as exc:
            raise ModelTimeoutError(f"Model request timed out after {self.config.timeout_seconds}s") from exc
        except httpx.HTTPError as exc:
            raise ModelAPIError(f"HTTP error while calling model API: {exc}") from exc

        latency_ms = round((time.perf_counter() - start) * 1000.0, 2)

        if response.status_code == 429:
            raise ModelRateLimitError(
                f"Model API rate limited (HTTP 429): {response.text[:500]}"
            )
        if response.status_code >= 400:
            raise ModelAPIError(
                f"Model API error (HTTP {response.status_code}): {response.text[:500]}",
                status_code=response.status_code,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise ModelAPIError(f"Model API returned non-JSON response: {exc}") from exc

        choices = data.get("choices")
        if not choices or not isinstance(choices, list):
            raise ModelAPIError(f"Model API response missing 'choices': {data}")

        choice = choices[0]
        raw_message = choice.get("message") or {}
        content = raw_message.get("content")
        tool_calls = _parse_tool_calls(raw_message.get("tool_calls"))
        raw_finish = choice.get("finish_reason")
        finish_reason = _parse_finish_reason(raw_finish)
        if tool_calls and finish_reason == FinishReason.STOP:
            finish_reason = FinishReason.TOOL_CALLS

        usage = data.get("usage") or {}
        return ModelResponse(
            content=content,
            tool_calls=tool_calls,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            cached_tokens=_extract_cached_tokens(usage),
            finish_reason=finish_reason,
            raw_finish_reason=str(raw_finish) if raw_finish is not None else None,
            model=data.get("model") or self.config.model,
            latency_ms=latency_ms,
        )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
