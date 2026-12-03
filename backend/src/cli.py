"""Headless entry point. Run from `backend/`.

uv run python -m src.cli chat --customer maya@example.com "I want to return my running shoes"
uv run python -m src.cli chat --customer maya@example.com --runner raw "Where is my order 1088?"
uv run python -m src.cli usage
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from src.core.clock import SystemClock
from src.core.config import get_settings
from src.core.database import create_all, get_engine, get_session_factory
from src.domains.agent.factory import RUNNER_NAMES, build_runner
from src.domains.agent.runner import RunContext
from src.domains.agent.trace import format_trace
from src.domains.orders import repositories
from src.llm.budget_guard import LLMError
from src.llm.cost_tracker import UsageLedger


async def chat(args: argparse.Namespace) -> int:
    settings = get_settings()
    create_all(get_engine())
    with get_session_factory()() as db:
        customer = repositories.get_customer_by_email(db, args.customer)
        if customer is None:
            emails = ", ".join(c.email for c in repositories.list_customers(db))
            print(f"No customer '{args.customer}'. Seeded: {emails or 'none - run scripts/seed_data.py'}")
            return 1
        try:
            runner = build_runner(settings, args.runner, source=f"cli:{args.runner or settings.agent_runner}")
        except LLMError as exc:
            print(f"{exc.code}: {exc.message}")
            return 1
        context = RunContext(
            customer_id=customer.id,
            customer_name=customer.name,
            message=args.message,
            db=db,
            clock=SystemClock(),
            settings=settings,
        )
        try:
            run = await runner.run(context)
        finally:
            await runner.aclose()

    print(f"\nCustomer ({customer.email}): {args.message}")
    print(f"Agent: {run.reply}\n")
    if args.json:
        print(json.dumps(run.steps, indent=2, ensure_ascii=False))
    elif not args.no_trace:
        print(format_trace(run))
    return 0 if run.exit_reason == "completed" else 2


def usage(_: argparse.Namespace) -> int:
    totals = UsageLedger().totals()
    print(f"Recorded model calls: {totals['calls']}")
    print(f"Tokens in/out: {totals['input_tokens']}/{totals['output_tokens']}")
    print(f"Cost: ${totals['cost_usd']:.6f} of ${get_settings().total_cost_budget_usd:.2f} budget")
    for source, bucket in sorted(totals["by_source"].items()):
        print(f"  {source:<20} calls={bucket['calls']:<4} cost=${bucket['cost_usd']:.6f}")
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="src.cli", description="Support Resolution Agent CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    chat_parser = sub.add_parser(
        "chat", help="Run one customer message through the agent and print the trace"
    )
    chat_parser.add_argument("message")
    chat_parser.add_argument("--customer", required=True, help="Seeded customer email, e.g. maya@example.com")
    chat_parser.add_argument("--runner", choices=RUNNER_NAMES, default=None, help="Defaults to AGENT_RUNNER")
    chat_parser.add_argument("--no-trace", action="store_true")
    chat_parser.add_argument("--json", action="store_true", help="Print the raw trace steps as JSON")

    sub.add_parser("usage", help="Show recorded model calls and spend")

    args = parser.parse_args()
    if args.command == "chat":
        return asyncio.run(chat(args))
    return usage(args)


if __name__ == "__main__":
    raise SystemExit(main())
