"""Context compaction for long runs (spec section 7).

When the last model request came close to `RUN_MAX_INPUT_TOKENS`, older tool results are replaced by
a short summary of the fields that matter. The newest round of results is kept in full, and the trace
always keeps every result in full: only what the model is re-sent gets smaller.

`claude-haiku-5-5` ties a thinking block to everything sent before it, so a request that replays a
thinking block after an earlier message was edited can be rejected. Compaction therefore also drops
the thinking blocks from the first edited point onwards (see DECISIONS.md, 2026-12-11).
"""

from __future__ import annotations

import json
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, ThinkingPart, ToolReturnPart

from src.core.config import Settings

COMPACT_AT_FRACTION = 0.8
MAX_STRING = 120
MAX_LIST_ITEMS = 5
# Fields worth keeping from a list of records; long free text (policy bodies, notes) is dropped.
KEEP_KEYS = (
    "order_number", "status", "item_id", "product", "size", "price_paid", "is_final_sale",
    "return_status", "heading", "policy_slug", "title", "delivered_at", "days_since_delivery",
    "total_amount", "ticket_number", "route", "rule_code", "refund_amount",
)  # fmt: skip


def should_compact(last_input_tokens: int, settings: Settings) -> bool:
    return last_input_tokens >= settings.run_max_input_tokens * COMPACT_AT_FRACTION


def summarise(value: Any, top: bool = True) -> Any:
    """The same result with long text cut and nested records reduced to their key fields."""
    if isinstance(value, str):
        return value if len(value) <= MAX_STRING else value[:MAX_STRING] + "…"
    if isinstance(value, list):
        items = [summarise(v, top=False) for v in value[:MAX_LIST_ITEMS]]
        if len(value) > MAX_LIST_ITEMS:
            items.append(f"… {len(value) - MAX_LIST_ITEMS} more")
        return items
    if isinstance(value, dict):
        if "error" in value:  # errors are short and the model may still need the hint
            return value
        keys = value if top else [k for k in value if k in KEEP_KEYS]
        out = {k: summarise(value[k], top=False) for k in keys}
        if top:
            out["_compacted"] = True
        return out
    return value


def _summarise_json_text(text: str) -> str:
    try:
        return json.dumps(summarise(json.loads(text)), ensure_ascii=False)
    except (TypeError, ValueError):
        return summarise(text)


def _is_tool_result_message(message: dict) -> bool:
    content = message.get("content")
    return (
        message.get("role") == "user"
        and isinstance(content, list)
        and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
    )


def _block_type(block: Any) -> str | None:
    return block.get("type") if isinstance(block, dict) else getattr(block, "type", None)


def compact_anthropic_messages(messages: list[dict]) -> int:
    """Raw loop. Summarise every tool result except the newest round, in place.

    Returns how many results were compacted (0 when there was nothing left to shrink).
    """
    rounds = [i for i, m in enumerate(messages) if _is_tool_result_message(m)]
    if len(rounds) < 2:
        return 0
    compacted = 0
    first_edit: int | None = None
    for index in rounds[:-1]:
        for block in messages[index]["content"]:
            if not (isinstance(block, dict) and block.get("type") == "tool_result"):
                continue
            content = block.get("content")
            if not isinstance(content, str) or '"_compacted": true' in content:
                continue
            block["content"] = _summarise_json_text(content)
            compacted += 1
            first_edit = index if first_edit is None else first_edit
    if first_edit is not None:
        for message in messages[first_edit:]:
            if message.get("role") == "assistant" and isinstance(message.get("content"), list):
                message["content"] = [
                    b for b in message["content"] if _block_type(b) not in ("thinking", "redacted_thinking")
                ]
    return compacted


def compact_model_messages(messages: list[ModelMessage]) -> tuple[list[ModelMessage], int]:
    """Framework runner. The same rule over Pydantic AI's message objects; returns a new list."""
    rounds = [
        i
        for i, m in enumerate(messages)
        if isinstance(m, ModelRequest) and any(isinstance(p, ToolReturnPart) for p in m.parts)
    ]
    if len(rounds) < 2:
        return messages, 0
    older = set(rounds[:-1])
    first_edit: int | None = None
    compacted = 0
    out: list[ModelMessage] = []
    for index, message in enumerate(messages):
        if index in older and isinstance(message, ModelRequest):
            parts = []
            for part in message.parts:
                already = isinstance(part, ToolReturnPart) and (
                    isinstance(part.content, dict) and part.content.get("_compacted")
                )
                if isinstance(part, ToolReturnPart) and not already:
                    content = summarise(part.content)
                    part = ToolReturnPart(
                        tool_name=part.tool_name, content=content, tool_call_id=part.tool_call_id
                    )
                    compacted += 1
                    first_edit = index if first_edit is None else first_edit
                parts.append(part)
            message = ModelRequest(parts=parts, instructions=message.instructions)
        elif first_edit is not None and isinstance(message, ModelResponse):
            kept = [p for p in message.parts if not isinstance(p, ThinkingPart)]
            if len(kept) != len(message.parts):
                message = ModelResponse(
                    parts=kept, usage=message.usage, model_name=message.model_name,
                    timestamp=message.timestamp, finish_reason=message.finish_reason,
                )  # fmt: skip
        out.append(message)
    return out, compacted
