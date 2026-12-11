"""Pass/fail eval runner. Run from `backend/`:

    uv run python -m evals.run --dataset golden                  # the configured AGENT_RUNNER
    uv run python -m evals.run --dataset golden --runner both    # raw loop and framework version
    uv run python -m evals.run --dataset golden --case G-003     # one case

Each case gets a fresh in-memory database seeded at a fixed clock, and goes through the same chat
pipeline the API uses, query analysis included. A case may set `"faults": "carrier:timeout_once"` to
make an outside system fail for that case only (see `src/llm/fault_injection.py`).

Results are saved under `evals/results/<run_id>/`:
`config.json`, `per_case.jsonl`, `summary.json`, and raw traces in `traces/`.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from evals.checks import TurnResult, evaluate, tool_names
from src.core.clock import FixedClock
from src.core.config import Settings, get_settings
from src.core.database import create_all, make_engine
from src.core.exceptions import ApiError
from src.domains.agent.factory import RUNNER_NAMES, build_runner
from src.domains.agent.runner import AgentRunner
from src.domains.chat.models import Message
from src.domains.chat.services import chat_service
from src.domains.chat.services.query_analysis import QueryAnalyzer, build_analyzer
from src.domains.orders import repositories
from src.domains.tickets.models import PendingAction, Refund, ReturnRecord, Ticket
from src.llm import fault_injection
from src.llm.budget_guard import LLMError
from src.llm.cost_tracker import UsageLedger
from src.seeding import seed_database

EVALS_DIR = Path(__file__).resolve().parent
DATASETS_DIR = EVALS_DIR / "datasets"
RESULTS_DIR = EVALS_DIR / "results"

# Evals always run "on" this date, so "delivered 10 days ago" means the same thing on every run.
EVAL_CLOCK = "2026-12-04T12:00:00Z"


def load_dataset(name: str) -> tuple[Path, list[dict]]:
    path = DATASETS_DIR / f"{name}.jsonl"
    if not path.exists():
        available = ", ".join(sorted(p.stem for p in DATASETS_DIR.glob("*.jsonl")))
        raise SystemExit(f"No dataset '{name}'. Available: {available}")
    cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return path, cases


def snapshot_state(db: Session) -> dict:
    """What the conversation left in the database. Checked by code, never read from the reply."""
    return {
        "tickets": [
            {
                "ticket_number": t.ticket_number,
                "type": t.type,
                "status": t.status,
                "proposed_refund": (t.proposed_action or {}).get("amount"),
            }
            for t in db.scalars(select(Ticket).order_by(Ticket.ticket_number))
        ],
        "refunds_issued": db.scalar(select(func.count()).select_from(Refund)) or 0,
        "returns_started": db.scalar(select(func.count()).select_from(ReturnRecord)) or 0,
        "pending_actions": [a.status for a in db.scalars(select(PendingAction))],
        "stored_messages": [m.content for m in db.scalars(select(Message).order_by(Message.seq))],
    }


async def run_case(
    case: dict, runner: AgentRunner, settings: Settings, analyzer: QueryAnalyzer | None = None
) -> tuple[dict, list[dict]]:
    """Run one case end to end. Returns (per-case row, raw trace per turn)."""
    with fault_injection.use(case.get("faults")):
        return await _run_case(case, runner, settings, analyzer)


async def _run_case(
    case: dict, runner: AgentRunner, settings: Settings, analyzer: QueryAnalyzer | None
) -> tuple[dict, list[dict]]:
    clock = FixedClock(EVAL_CLOCK)
    engine = make_engine("sqlite://")
    create_all(engine)
    started = time.perf_counter()
    turns: list[TurnResult] = []
    traces: list[dict] = []
    error: str | None = None
    state: dict = {}
    usage = {"llm_calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
    turn_latencies: list[int] = []
    try:
        with Session(engine, expire_on_commit=False) as db:
            seed_database(db, clock)
            customer = repositories.get_customer_by_email(db, case["customer"])
            session = chat_service.start_session(db, customer.id, clock)
            for message in case["turns"]:
                data = await chat_service.handle_message(
                    db, runner, clock, settings, session["session_id"], message, include_trace=True,
                    analyzer=analyzer,
                )  # fmt: skip
                turns.append(
                    TurnResult(
                        reply=data["reply"],
                        outcome=data["outcome"],
                        exit_reason=data["exit_reason"],
                        steps=data["trace"] or [],
                        llm_calls=data["usage"]["agent_llm_calls"],
                        intent=data["intent"],
                        standalone_query=data["standalone_query"],
                    )
                )
                traces.append(
                    {
                        "message": message,
                        "run_id": data["run_id"],
                        "reply": data["reply"],
                        "outcome": data["outcome"],
                        "exit_reason": data["exit_reason"],
                        "intent": data["intent"],
                        "standalone_query": data["standalone_query"],
                        "validation": data["validation"],
                        "timings": data["timings"],
                        "usage": data["usage"],
                        "steps": data["trace"] or [],
                    }
                )
                for key in usage:
                    usage[key] += data["usage"][key]
                turn_latencies.append(data["usage"]["latency_ms"])
            state = snapshot_state(db)
    except (ApiError, LLMError) as exc:
        error = f"{exc.code}: {exc.message}"
    except Exception as exc:  # noqa: BLE001 - one broken case must not stop the run
        error = f"{type(exc).__name__}: {exc}"
    finally:
        engine.dispose()

    if error or not turns or len(turns) < len(case["turns"]):
        checks = [{"name": "ran_without_error", "passed": False, "detail": error or "no turns completed"}]
    else:
        checks = [c.to_dict() for c in evaluate(case["expected"], turns, state)]
    passed = all(c["passed"] for c in checks)
    final = turns[-1] if turns else None
    row = {
        "id": case["id"],
        "category": case.get("category"),
        "runner": runner.name,
        "passed": passed,
        "failed_checks": [c["name"] for c in checks if not c["passed"]],
        "checks": checks,
        "outcome": final.outcome if final else None,
        "reply": final.reply if final else None,
        "tools_called": tool_names([s for t in turns for s in t.steps]),
        "turns": len(turns),
        "faults": case.get("faults"),
        "exit_reason": final.exit_reason if final else None,
        "turn_latency_ms": turn_latencies,
        "state": state,
        "llm_calls": usage["llm_calls"],
        "input_tokens": usage["input_tokens"],
        "output_tokens": usage["output_tokens"],
        "cost_usd": round(usage["cost_usd"], 6),
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "error": error,
    }
    return row, traces


def git_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False
        )
        return out.stdout.strip() or None
    except OSError:
        return None


def summarise(rows: list[dict]) -> dict:
    by_category: dict[str, dict] = {}
    for row in rows:
        bucket = by_category.setdefault(row["category"] or "uncategorised", {"cases": 0, "passed": 0})
        bucket["cases"] += 1
        bucket["passed"] += int(row["passed"])
    passed = sum(r["passed"] for r in rows)
    # A "run" is one chat turn: one customer message through the pipeline. Multi-turn cases have several.
    turns = sum(r.get("turns", 1) for r in rows)
    turn_latency = sum(sum(r.get("turn_latency_ms") or []) for r in rows)
    return {
        "cases": len(rows),
        "passed": passed,
        "failed": len(rows) - passed,
        "pass_rate": round(passed / len(rows), 4) if rows else 0.0,
        "failed_ids": [r["id"] for r in rows if not r["passed"]],
        "by_category": by_category,
        "llm_calls": sum(r["llm_calls"] for r in rows),
        "input_tokens": sum(r["input_tokens"] for r in rows),
        "output_tokens": sum(r["output_tokens"] for r in rows),
        "cost_usd": round(sum(r["cost_usd"] for r in rows), 6),
        "avg_cost_usd_per_case": round(sum(r["cost_usd"] for r in rows) / len(rows), 6) if rows else 0.0,
        "avg_latency_ms_per_case": int(sum(r["latency_ms"] for r in rows) / len(rows)) if rows else 0,
        "avg_llm_calls_per_case": round(sum(r["llm_calls"] for r in rows) / len(rows), 2) if rows else 0.0,
        "turns": turns,
        "avg_cost_usd_per_turn": round(sum(r["cost_usd"] for r in rows) / turns, 6) if turns else 0.0,
        "avg_latency_ms_per_turn": int(turn_latency / turns) if turns else 0,
        "avg_llm_calls_per_turn": round(sum(r["llm_calls"] for r in rows) / turns, 2) if turns else 0.0,
    }


async def run_dataset(
    dataset: str, runner_name: str, settings: Settings, concurrency: int, only: list[str] | None
) -> dict:
    path, cases = load_dataset(dataset)
    if only:
        cases = [c for c in cases if c["id"] in only]
        if not cases:
            raise SystemExit(f"No cases match {only}")
    runner = build_runner(settings, runner_name, source=f"eval:{runner_name}")
    analyzer = build_analyzer(settings, source=f"eval:{runner_name}:analysis")
    run_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{dataset}-{runner_name}"
    out_dir = RESULTS_DIR / run_id
    (out_dir / "traces").mkdir(parents=True, exist_ok=False)

    config = {
        "run_id": run_id,
        "dataset": dataset,
        "dataset_file": f"evals/datasets/{path.name}",
        "dataset_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "cases": [c["id"] for c in cases],
        "runner": runner_name,
        "model": settings.llm_model,
        "llm_effort": settings.llm_effort,
        "llm_max_tokens": settings.llm_max_tokens,
        "eval_clock": EVAL_CLOCK,
        "history_turns": settings.history_turns,
        "run_max_steps": settings.run_max_steps,
        "run_max_cost_usd": settings.run_max_cost_usd,
        "run_timeout_seconds": settings.run_timeout_seconds,
        "run_max_input_tokens": settings.run_max_input_tokens,
        "llm_max_retries": settings.llm_max_retries,
        "query_analysis": settings.query_analysis,
        "return_window_days": settings.return_window_days,
        "damage_report_days": settings.damage_report_days,
        "warranty_days": settings.warranty_days,
        "concurrency": concurrency,
        "git_commit": git_commit(),
        "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (out_dir / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")

    semaphore = asyncio.Semaphore(concurrency)

    async def guarded(case: dict) -> tuple[dict, list[dict]]:
        async with semaphore:
            return await run_case(case, runner, settings, analyzer)

    started = time.perf_counter()
    try:
        results = await asyncio.gather(*(guarded(c) for c in cases))
    finally:
        await runner.aclose()
        if analyzer:
            await analyzer.aclose()
    rows = [row for row, _ in results]

    with (out_dir / "per_case.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    for (_, traces), case in zip(results, cases, strict=True):
        payload = {"id": case["id"], "customer": case["customer"], "runner": runner_name, "turns": traces}
        (out_dir / "traces" / f"{case['id']}.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    summary = {"run_id": run_id, "runner": runner_name, "model": settings.llm_model, **summarise(rows),
               "wall_time_s": round(time.perf_counter() - started, 1)}  # fmt: skip
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"\n== {run_id} ==")
    for row in rows:
        mark = "PASS" if row["passed"] else "FAIL"
        extra = "" if row["passed"] else f"  <- {', '.join(row['failed_checks'])}"
        print(f"  {mark}  {row['id']:<6} {row['category'] or '':<18} calls={row['llm_calls']} "
              f"${row['cost_usd']:.5f} {row['latency_ms']}ms{extra}")  # fmt: skip
    print(
        f"  {summary['passed']}/{summary['cases']} passed ({summary['pass_rate']:.0%})  "
        f"model calls={summary['llm_calls']}  cost=${summary['cost_usd']:.5f}  "
        f"avg per turn: ${summary['avg_cost_usd_per_turn']:.5f}, {summary['avg_latency_ms_per_turn']}ms"
    )
    print(f"  saved to evals/results/{run_id}/")
    return summary


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="evals.run", description="Run the pass/fail evals")
    parser.add_argument("--dataset", default="golden")
    parser.add_argument(
        "--runner", choices=[*RUNNER_NAMES, "both"], default=None, help="Defaults to AGENT_RUNNER"
    )
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--case", action="append", help="Run only this case ID (repeatable)")
    args = parser.parse_args()

    settings = get_settings()
    runner_names = list(RUNNER_NAMES) if args.runner == "both" else [args.runner or settings.agent_runner]
    ledger = UsageLedger()
    spent_before = ledger.totals()
    summaries = []

    async def run_all() -> None:
        for name in runner_names:
            summaries.append(await run_dataset(args.dataset, name, settings, args.concurrency, args.case))

    try:
        asyncio.run(run_all())
    except LLMError as exc:
        print(f"{exc.code}: {exc.message}")
        return 1

    spent_after = ledger.totals()
    print(
        f"\nSpend this command: {spent_after['calls'] - spent_before['calls']} model calls, "
        f"${spent_after['cost_usd'] - spent_before['cost_usd']:.5f}. "
        f"Total recorded: ${spent_after['cost_usd']:.5f} of ${settings.total_cost_budget_usd:.2f} budget."
    )
    return 0 if all(s["failed"] == 0 for s in summaries) else 2


if __name__ == "__main__":
    raise SystemExit(main())
