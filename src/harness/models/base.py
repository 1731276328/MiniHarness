"""Abstract base interface for LLM model adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from harness.messages import Message, ModelResponse


class BaseModelAdapter(ABC):
    """Unified async interface for invoking an LLM with tool calling support.

    Concrete vendor adapters (OpenAI-compatible, Anthropic, Gemini, etc.)
    translate between MiniHarness's internal ``Message``/``ModelResponse``
    protocol and each provider's native API format.
    """

    @abstractmethod
    async def generate(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        *,
        max_tokens: int | None = None,
    ) -> ModelResponse:
        """Generate the next assistant turn given messages, tool schemas, and optional max_tokens cap."""

    async def aclose(self) -> None:
        """Release underlying network resources if applicable."""

    async def __aenter__(self) -> BaseModelAdapter:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()
