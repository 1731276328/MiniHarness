"""OpenAI-compatible Chat Completions adapter using httpx (no Agent frameworks)."""

from __future__ import annotations

import json
import time
from typing import Any, Callable

import httpx

from harness.config import ModelConfig
from harness.context.budget import TokenEstimator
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

    def _request_parts(
        self, messages: list[Message], tools: list[dict[str, Any]] | None,
        max_tokens: int | None,
    ) -> tuple[dict[str, str], dict[str, Any]]:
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

        return headers, body

    def _decode_response(self, data: dict[str, Any], latency_ms: float) -> ModelResponse:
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

    async def generate(
        self, messages: list[Message], tools: list[dict[str, Any]] | None = None,
        *, max_tokens: int | None = None,
    ) -> ModelResponse:
        headers, body = self._request_parts(messages, tools, max_tokens)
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

        return self._decode_response(data, latency_ms)

    async def generate_stream(
        self, messages: list[Message], tools: list[dict[str, Any]] | None = None,
        *, max_tokens: int | None = None, on_delta: Callable[[str], None],
    ) -> ModelResponse:
        """Read real SSE chunks, assembling complete tool calls before returning.

        Only visible assistant content is forwarded. Incremental tool arguments
        and provider reasoning are never executed or sent as text to the UI.
        The old generate() path remains unchanged for CLI/benchmark clients.
        """
        headers, body = self._request_parts(messages, tools, max_tokens)
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
        headers = {**headers, "Accept": "text/event-stream, application/json"}
        start = time.perf_counter()
        # A few compatible endpoints reject the optional usage flag. Retry only
        # on an explicit pre-stream request rejection (never after receiving text).
        while True:
            try:
                async with self._client.stream("POST", self.endpoint_url, headers=headers, json=body) as response:
                    if response.status_code >= 400:
                        error_body = (await response.aread()).decode("utf-8", errors="replace")[:500]
                        if response.status_code == 429:
                            raise ModelRateLimitError(f"Model API rate limited (HTTP 429): {error_body}")
                        if response.status_code in (400, 422) and "stream_options" in error_body.lower() and "stream_options" in body:
                            body.pop("stream_options")
                            continue
                        if response.status_code in (400, 422, 501) and (
                            "streaming is not supported" in error_body.lower()
                            or "streaming not supported" in error_body.lower()
                            or "stream is not supported" in error_body.lower()
                            or "stream not supported" in error_body.lower()
                        ):
                            # An explicitly non-streaming provider can still answer.
                            if body.get("stream") is True:
                                body.pop("stream", None)
                                body.pop("stream_options", None)
                                headers["Accept"] = "application/json"
                                continue
                        raise ModelAPIError(
                            f"Model API error (HTTP {response.status_code}): {error_body}",
                            status_code=response.status_code,
                        )
                    if not body.get("stream") or "application/json" in response.headers.get("content-type", "").lower():
                        # Proxies occasionally ignore stream=true and return JSON.
                        try:
                            data = json.loads(await response.aread())
                        except ValueError as exc:
                            raise ModelAPIError("Model API returned malformed JSON") from exc
                        result = self._decode_response(data, round((time.perf_counter() - start) * 1000, 2))
                        return self._ensure_stream_usage(result, data.get("usage") or {}, messages, tools)
                    return await self._read_sse(response, messages, tools, on_delta, start)
            except httpx.TimeoutException as exc:
                raise ModelTimeoutError(f"Model stream timed out after {self.config.timeout_seconds}s") from exc
            except httpx.HTTPError as exc:
                raise ModelAPIError(f"HTTP error while reading model stream: {exc}") from exc

    @staticmethod
    def _ensure_stream_usage(
        result: ModelResponse, usage: dict[str, Any], messages: list[Message],
        tools: list[dict[str, Any]] | None, reasoning_tokens: int = 0,
    ) -> ModelResponse:
        # Some providers omit the usage trailer. Do not silently treat missing
        # counts as zero, which would bypass run token caps.
        estimator = TokenEstimator()
        missing_input = not isinstance(usage.get("prompt_tokens"), int)
        missing_output = not isinstance(usage.get("completion_tokens"), int)
        if missing_input or missing_output:
            result.usage_estimated = True
            if missing_input:
                result.input_tokens = estimator.count_messages(messages) + estimator.count_tools(tools)
            if missing_output:
                result.output_tokens = estimator.count_message(result.to_message()) + reasoning_tokens
        return result

    async def _read_sse(
        self, response: httpx.Response, messages: list[Message], tools: list[dict[str, Any]] | None,
        on_delta: Callable[[str], None], start: float,
    ) -> ModelResponse:
        chunks: list[str] = []
        reasoning_chunks: list[str] = []
        calls: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] = {}
        model = self.config.model
        raw_finish: str | None = None
        done = False
        data_lines: list[str] = []

        def consume_frame() -> None:
            nonlocal raw_finish, model, usage, done
            if not data_lines:
                return
            payload = "\n".join(data_lines)
            data_lines.clear()
            if payload.strip() == "[DONE]":
                done = True
                return
            try:
                data = json.loads(payload)
            except (ValueError, TypeError) as exc:
                raise ModelAPIError("Malformed SSE model chunk") from exc
            if not isinstance(data, dict):
                raise ModelAPIError("Invalid SSE model chunk")
            if data.get("error"):
                raise ModelAPIError(f"Provider streaming error: {str(data['error'])[:500]}")
            model = data.get("model") or model
            if isinstance(data.get("usage"), dict):
                usage.update(data["usage"])
            for choice in data.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if isinstance(content, str) and content:
                    chunks.append(content)
                    on_delta(content)
                reasoning = delta.get("reasoning_content")
                if isinstance(reasoning, str) and reasoning:
                    reasoning_chunks.append(reasoning)
                for ordinal, part in enumerate(delta.get("tool_calls") or []):
                    index = part.get("index", ordinal)
                    if not isinstance(index, int) or index < 0:
                        raise ModelAPIError("Invalid streaming tool-call index")
                    item = calls.setdefault(index, {"id": "", "function": {"name": "", "arguments": ""}})
                    # IDs and names can themselves be split across SSE chunks.
                    for key, dest in (("id", item), ("name", item["function"])):
                        value = part.get("id") if key == "id" else (part.get("function") or {}).get("name")
                        if isinstance(value, str) and value:
                            dest[key] += value
                    args = (part.get("function") or {}).get("arguments")
                    if args is not None:
                        if not isinstance(args, str):
                            raise ModelAPIError("Streaming tool arguments must be text fragments")
                        item["function"]["arguments"] += args
                if choice.get("finish_reason") is not None:
                    raw_finish = str(choice["finish_reason"])

        async for line in response.aiter_lines():
            if not line:
                consume_frame()
                if done:
                    break
            elif line.startswith("data:"):
                value = line[5:]
                data_lines.append(value[1:] if value.startswith(" ") else value)
        if data_lines and not done:
            consume_frame()
        # EOF without finish_reason is an interrupted attempt, not a valid final
        # answer. Never hand partially assembled calls to the Agent.
        if raw_finish is None:
            raise ModelAPIError("Model stream ended before a finish_reason was received")
        final_calls = [calls[index] for index in sorted(calls)]
        if any(not c["id"] or not c["function"]["name"] for c in final_calls):
            raise ModelAPIError("Model stream returned an incomplete tool-call identity")
        if len({c["id"] for c in final_calls}) != len(final_calls):
            raise ModelAPIError("Model stream returned duplicate tool-call IDs")
        if any(not c["function"]["arguments"].strip() for c in final_calls):
            raise ModelAPIError("Model stream returned empty tool-call arguments")
        finish_reason = _parse_finish_reason(raw_finish)
        if final_calls and finish_reason == FinishReason.STOP:
            finish_reason = FinishReason.TOOL_CALLS
        result = ModelResponse(
            content="".join(chunks) if chunks else None,
            tool_calls=_parse_tool_calls(final_calls),
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            cached_tokens=_extract_cached_tokens(usage),
            finish_reason=finish_reason,
            raw_finish_reason=raw_finish,
            model=model,
            latency_ms=round((time.perf_counter() - start) * 1000, 2),
        )
        return self._ensure_stream_usage(result, usage, messages, tools, TokenEstimator().count_text("".join(reasoning_chunks)))

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
