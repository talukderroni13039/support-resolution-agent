"""The model interface the raw loop talks to, and its Anthropic implementation.

Tests swap in a scripted fake that satisfies `ChatModel`, so they make no API calls.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import anthropic

from src.core.config import Settings
from src.llm.budget_guard import BudgetGuard, LLMError
from src.llm.cost_tracker import UsageLedger


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class ModelTurn:
    text: str
    tool_calls: list[ToolCall]
    content: list[Any]  # the assistant content blocks, appended back to `messages` unchanged
    stop_reason: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    extra: dict = field(default_factory=dict)


class ChatModel(Protocol):
    model: str

    async def complete(self, *, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn: ...


RETRYABLE_STATUS = (408, 409, 429)


def require_api_key(settings: Settings) -> str:
    if not settings.has_api_key:
        raise LLMError(
            "LLM_ERROR",
            "ANTHROPIC_API_KEY is not set. Copy .env.example to .env in the repo root and add your key.",
        )
    return settings.anthropic_api_key  # type: ignore[return-value]


class AnthropicChatModel:
    """One Messages API call per `complete`, with a per-call timeout.

    The SDK's own retries are off: the runner retries transient errors itself, with backoff, so every
    attempt shows up in the trace and counts against the run's time cap.
    """

    def __init__(self, settings: Settings, source: str = "raw", ledger: UsageLedger | None = None) -> None:
        self.model = settings.llm_model
        self._settings = settings
        self._source = source
        self._ledger = ledger or UsageLedger()
        self._budget = BudgetGuard(self._ledger, settings.total_cost_budget_usd)
        self._client = anthropic.AsyncAnthropic(
            api_key=require_api_key(settings),
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
        )

    async def aclose(self) -> None:
        await self._client.close()

    async def complete(self, *, system: str, messages: list[dict], tools: list[dict]) -> ModelTurn:
        self._budget.check()
        started = time.perf_counter()
        try:
            # No temperature: claude-haiku-5-5 rejects non-default sampling parameters. Depth is set
            # with `effort`; thinking stays adaptive (the default), so thinking blocks are replayed as-is.
            response = await self._client.messages.create(
                model=self.model,
                max_tokens=self._settings.llm_max_tokens,
                system=system,
                messages=messages,
                tools=tools,
                output_config={"effort": self._settings.llm_effort},
            )
        except anthropic.APITimeoutError as exc:
            raise LLMError("LLM_TIMEOUT", "The model did not answer in time.", retryable=True) from exc
        except anthropic.AuthenticationError as exc:
            raise LLMError("LLM_ERROR", "The Anthropic API key was rejected.") from exc
        except anthropic.RateLimitError as exc:
            raise LLMError(
                "LLM_ERROR", "The model is rate limited. Try again shortly.", retryable=True
            ) from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(
                "LLM_ERROR",
                f"The model API returned an error ({exc.status_code}).",
                retryable=exc.status_code in RETRYABLE_STATUS or exc.status_code >= 500,
            ) from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("LLM_ERROR", "Could not reach the model API.", retryable=True) from exc
        latency_ms = int((time.perf_counter() - started) * 1000)

        usage = response.usage
        input_tokens = (
            usage.input_tokens
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
            + (getattr(usage, "cache_read_input_tokens", 0) or 0)
        )
        cost = self._ledger.record(
            model=self.model,
            source=self._source,
            input_tokens=input_tokens,
            output_tokens=usage.output_tokens,
        )
        text = "".join(block.text for block in response.content if block.type == "text")
        tool_calls = [
            ToolCall(id=block.id, name=block.name, input=dict(block.input or {}))
            for block in response.content
            if block.type == "tool_use"
        ]
        return ModelTurn(
            text=text,
            tool_calls=tool_calls,
            content=list(response.content),
            stop_reason=response.stop_reason,
            input_tokens=input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=cost,
            latency_ms=latency_ms,
        )
