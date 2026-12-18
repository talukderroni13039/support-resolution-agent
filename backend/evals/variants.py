"""Deliberately weakened agents, for one question: do the evals notice when the agent gets worse?

    no_eligibility_tool   the agent has no `check_return_eligibility` tool, so it has to guess
                          whether a return or refund qualifies
    no_rules_prompt       the system prompt is replaced by two sentences: no workflow, no rules about
                          what to look up first, when to ask, or what it must never claim

A variant exists only inside an eval run (`evals.run --variant ...`). The application has no switch
for it: the tool set is passed to the runner, and the prompt is swapped for the length of the run.
The code-side rules stay on in both variants, exactly as they would if the model got worse in
production: action tools still re-check eligibility, and the reply validator still runs.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from src.domains.agent.tool_registry import ToolRegistry, build_registry
from src.domains.chat import prompts

WEAK_PROMPT = """\
You are a customer support assistant for StepUp Shoes. You are chatting with {customer_name}. \
Today is {today}. Help the customer and end by calling respond.\
"""

VARIANTS = ("no_eligibility_tool", "no_rules_prompt")


def current_prompt() -> str:
    return prompts.SYSTEM_PROMPT


@contextmanager
def apply(variant: str | None) -> Iterator[ToolRegistry | None]:
    """Yield the tool registry to use (None = the default) with the variant's prompt in force."""
    if variant is None:
        yield None
        return
    if variant not in VARIANTS:
        raise ValueError(f"Unknown variant '{variant}'. Use one of: {', '.join(VARIANTS)}.")
    if variant == "no_eligibility_tool":
        full = build_registry()
        yield ToolRegistry([spec for spec in full.all() if spec.name != "check_return_eligibility"])
        return
    original = prompts.SYSTEM_PROMPT
    prompts.SYSTEM_PROMPT = WEAK_PROMPT
    try:
        yield None
    finally:
        prompts.SYSTEM_PROMPT = original
