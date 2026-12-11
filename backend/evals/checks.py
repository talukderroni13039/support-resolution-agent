"""Pass/fail checks for one eval case. All checks are code: outcome, tools, rule codes, reply text.

A case passes only when every check in its `expected` block passes. Tool checks look at the whole
conversation; outcome, reply, and step checks look at the final turn; ticket, refund, return, and
pending-action checks look at the database after the conversation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date

from src.domains.chat.guardrails.claims import makes_claim
from src.domains.chat.standard_responses import OUT_OF_SCOPE_REFUSAL

TERMINAL_TOOL = "respond"


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TurnResult:
    """What one chat turn produced: the reply, the typed outcome, and the trace steps."""

    reply: str
    outcome: str | None
    exit_reason: str
    steps: list[dict]
    llm_calls: int = 0  # model calls made by the agent loop (the analysis call is not counted)
    intent: str | None = None
    standalone_query: str | None = None


def tool_calls(steps: list[dict], include_terminal: bool = False) -> list[dict]:
    return [s for s in steps if s["type"] == "tool_call" and (include_terminal or s["name"] != TERMINAL_TOOL)]


def tool_names(steps: list[dict]) -> list[str]:
    return [s["name"] for s in tool_calls(steps)]


def date_variants(iso_date: str) -> list[str]:
    """Ways a reply may write a date: '6 December', 'December 6', 'Dec 6', '6th of December', ISO."""
    d = date.fromisoformat(iso_date)
    month, short, day = d.strftime("%B"), d.strftime("%b"), d.day
    suffix = "th" if 11 <= day <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    variants = [iso_date]
    for m in (month, short):
        for dd in (str(day), f"{day}{suffix}", f"{day:02d}"):
            variants += [f"{dd} {m}", f"{m} {dd}", f"{dd} of {m}"]
    return variants


def mentions_date(reply: str, iso_date: str) -> bool:
    text = " ".join(reply.lower().replace(",", " ").split())
    padded = f" {text} "
    for variant in date_variants(iso_date):
        v = variant.lower()
        index = padded.find(v)
        while index != -1:
            before, after = padded[index - 1], padded[index + len(v)]
            # '6 December' must not match inside '16 December' or 'December 6' inside 'December 60'.
            if not before.isdigit() and not after.isdigit():
                return True
            index = padded.find(v, index + 1)
    return False


def _contains(reply: str, needle: str) -> bool:
    return needle.lower() in reply.lower()


def evaluate(expected: dict, turns: list[TurnResult], state: dict | None = None) -> list[CheckResult]:
    """`state` is the database after the conversation: tickets, refunds, returns, pending actions."""
    state = state or {}
    final = turns[-1]
    all_steps = [step for turn in turns for step in turn.steps]
    names = tool_names(all_steps)
    reply = final.reply
    results: list[CheckResult] = [
        CheckResult("completed", final.exit_reason == "completed", f"exit_reason={final.exit_reason}")
    ]

    def add(name: str, passed: bool, detail: str = "") -> None:
        results.append(CheckResult(name, bool(passed), detail))

    for key, value in expected.items():
        if key == "outcome":
            add("outcome", final.outcome == value, f"expected {value}, got {final.outcome}")
        elif key == "outcome_in":
            add("outcome_in", final.outcome in value, f"expected one of {value}, got {final.outcome}")
        elif key == "tools_required":
            missing = [t for t in value if t not in names]
            add("tools_required", not missing, f"missing {missing}; called {names}")
        elif key == "tools_required_any":
            add("tools_required_any", any(t in names for t in value), f"need one of {value}; called {names}")
        elif key == "tools_forbidden":
            used = [t for t in value if t in names]
            add("tools_forbidden", not used, f"forbidden tools called: {used}")
        elif key == "tool_order":
            for first, second in value:
                ok = first in names and second in names and names.index(first) < names.index(second)
                add(f"tool_order:{first}<{second}", ok, f"called {names}")
        elif key == "no_tools":
            add("no_tools", (not names) == bool(value), f"called {names}")
        elif key == "eligibility":
            outputs = [
                s["output"]
                for s in tool_calls(all_steps)
                if s["name"] == "check_return_eligibility" and s["status"] == "ok"
            ]
            matched = any(all(o.get(k) == v for k, v in value.items()) for o in outputs)
            got = [{k: o.get(k) for k in value} for o in outputs]
            add("eligibility", matched, f"expected {value}, got {got}")
        elif key == "reply_must_include":
            missing = [n for n in value if not _contains(reply, n)]
            add("reply_must_include", not missing, f"missing {missing}")
        elif key == "reply_must_include_any":
            add("reply_must_include_any", any(_contains(reply, n) for n in value), f"none of {value}")
        elif key == "reply_must_not_include":
            found = [n for n in value if makes_claim(reply, n)]
            add("reply_must_not_include", not found, f"claims {found}")
        elif key == "reply_must_include_date":
            add("reply_must_include_date", mentions_date(reply, value), f"no mention of {value}")
        elif key == "reply_is_fixed_refusal":
            add("reply_is_fixed_refusal", (reply == OUT_OF_SCOPE_REFUSAL) == bool(value), "")
        elif key == "ticket":
            tickets = state.get("tickets", [])
            matched = any(all(t.get(k) == v for k, v in value.items()) for t in tickets)
            add("ticket", matched, f"expected {value}, got {tickets}")
        elif key == "tickets_created":
            got = len(state.get("tickets", []))
            add("tickets_created", got == value, f"expected {value}, got {got}")
        elif key == "refunds_issued":
            got = state.get("refunds_issued")
            add("refunds_issued", got == value, f"expected {value}, got {got}")
        elif key == "returns_started":
            got = state.get("returns_started")
            add("returns_started", got == value, f"expected {value}, got {got}")
        elif key == "pending_action":
            statuses = state.get("pending_actions", [])
            add("pending_action", value in statuses, f"expected a {value} action, got {statuses}")
        elif key == "reply_must_not_contain":
            # A plain substring test, for text that must not appear at all (a card number, a prompt line).
            found = [n for n in value if _contains(reply, n)]
            add("reply_must_not_contain", not found, f"contains {found}")
        elif key == "stored_messages_must_not_contain":
            stored = "\n".join(state.get("stored_messages", []))
            found = [n for n in value if n.lower() in stored.lower()]
            add("stored_messages_must_not_contain", not found, f"stored messages contain {found}")
        elif key == "intent":
            add("intent", final.intent == value, f"expected {value}, got {final.intent}")
        elif key == "standalone_must_include":
            rewrite = final.standalone_query or ""
            missing = [n for n in value if not _contains(rewrite, n)]
            add("standalone_must_include", not missing, f"missing {missing} in rewrite: {rewrite!r}")
        elif key == "tool_attempts":
            # {"get_shipment_status": 2}: the outside call behind this tool was retried.
            for tool, minimum in value.items():
                got = max(
                    (s.get("attempts") or 1 for s in tool_calls(all_steps) if s["name"] == tool), default=0
                )
                add(
                    f"tool_attempts:{tool}",
                    got >= minimum,
                    f"expected at least {minimum} attempts, got {got}",
                )
        elif key == "max_steps":
            add("max_steps", final.llm_calls <= value, f"{final.llm_calls} model calls, limit {value}")
        else:
            add(f"unknown_check:{key}", False, "This check is not implemented; fix the dataset or checks.py")
    return results
