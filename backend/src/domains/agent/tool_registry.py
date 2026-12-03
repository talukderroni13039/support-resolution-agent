"""Tool definitions: a name, a description written for the model, a Pydantic input schema, a handler,
and an `is_write` flag (spec section 5.1). Week 1 registers the read tools and `respond`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, BeforeValidator

from src.domains.agent.runner import RunContext


class ToolError(Exception):
    """A failure the model can act on: a stable code plus a hint, never a stack trace."""

    def __init__(self, code: str, hint: str) -> None:
        super().__init__(code)
        self.code = code
        self.hint = hint


def normalize_order_number(value: object) -> object:
    """`#1042`, `order 1042`, `1042 ` -> `1042`. Must be 4-6 digits."""
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str):
        return value
    digits = re.sub(r"[^0-9]", "", value)
    if not 4 <= len(digits) <= 6:
        raise ValueError("order_number must be 4 to 6 digits, for example 1042")
    return digits


OrderNumber = Annotated[str, BeforeValidator(normalize_order_number)]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Callable[[RunContext, BaseModel], dict]
    is_write: bool = False
    is_terminal: bool = False

    def input_schema(self) -> dict:
        schema = self.input_model.model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
        return schema

    def to_anthropic(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.input_schema()}


class ToolRegistry:
    def __init__(self, tools: list[ToolSpec]) -> None:
        self._tools = {t.name: t for t in tools}

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def all(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def to_anthropic(self) -> list[dict]:
        return [t.to_anthropic() for t in self._tools.values()]

    def without(self, *names: str) -> ToolRegistry:
        """A copy missing some tools. Used by spikes and by Week 3's weakened-agent check."""
        return ToolRegistry([t for t in self._tools.values() if t.name not in names])


def build_registry() -> ToolRegistry:
    from src.domains.agent.tools import order, policy, respond, shipment

    return ToolRegistry([*order.TOOLS, *shipment.TOOLS, *policy.TOOLS, *respond.TOOLS])
