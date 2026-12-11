"""Policy tools: keyword search over sections, and one full article."""

from __future__ import annotations

from pydantic import BaseModel, Field

from src.domains.agent.runner import RunContext
from src.domains.agent.tool_registry import ToolError, ToolSpec
from src.domains.policies.services import policy_search_service
from src.llm import fault_injection


class SearchPolicyInput(BaseModel):
    query: str = Field(
        min_length=2, max_length=200, description="Keywords, for example 'return window sale items'."
    )


class GetPolicyInput(BaseModel):
    slug: str = Field(description="The policy_slug from a search_policy result, for example 'returns'.")


def search_policy(ctx: RunContext, args: SearchPolicyInput) -> dict:
    fault = fault_injection.current().take("policy_search")
    if fault and fault != "empty":
        raise RuntimeError("injected fault: policy search failed")
    sections = [] if fault == "empty" else policy_search_service.search_policy(ctx.db, args.query)
    if not sections:
        return {
            "sections": [],
            "note": "No policy section matched. Try other keywords once. If there is still nothing, do not "
            "state a policy from memory: say you could not find it in the policy articles, and use "
            "outcome cannot_complete because the question was not answered.",
        }
    return {"sections": sections}


def get_policy(ctx: RunContext, args: GetPolicyInput) -> dict:
    if fault_injection.current().take("policy_search"):
        raise ToolError(
            "POLICY_UNAVAILABLE",
            "The policy articles cannot be read right now. Do not state a policy from memory: tell the "
            "customer you could not check the policy and use outcome cannot_complete.",
        )
    policy = policy_search_service.get_policy(ctx.db, args.slug)
    if policy is None:
        slugs = ", ".join(policy_search_service.list_policy_slugs(ctx.db))
        raise ToolError("POLICY_NOT_FOUND", f"No policy with that slug. Available slugs: {slugs}.")
    return policy


TOOLS = [
    ToolSpec(
        name="search_policy",
        description="Search StepUp Shoes' policy articles (returns, refunds, exchanges, final sale, "
        "damaged or defective items, warranty, shipping, lost packages, cancellation, sizing) and get "
        "the best-matching sections. Use it before stating any policy.",
        input_model=SearchPolicyInput,
        handler=search_policy,
    ),
    ToolSpec(
        name="get_policy",
        description="Get one full policy article by its slug, when a search result is not enough.",
        input_model=GetPolicyInput,
        handler=get_policy,
    ),
]
