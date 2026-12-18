"""Builds every results table in the docs from the saved runs, and checks the docs against them.

Run from `backend/`:

    uv run python -m evals.report --show compare baseline,final     # print one table
    uv run python -m evals.report --write ../EVALS.md ../README.md   # fill the tables in a document
    uv run python -m evals.report --check ../EVALS.md ../README.md   # recompute and compare

A table in a document sits between two markers:

    <!-- table:compare baseline,final -->
    ...generated rows...
    <!-- /table -->

`--write` replaces what is between the markers. `--check` recomputes each table from
`per_case.jsonl` and the traces and fails if the document differs by one character. It also checks
that every `summary.json` matches its per-case rows, that every run named in a document has a
complete folder, and that the held-out set is unchanged and was run exactly once.

Which runs belong to which group (baseline, final, ...) is listed in `evals/week3_runs.json`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from evals.checks import DIMENSIONS
from evals.run import (
    DATASETS_DIR,
    HELDOUT,
    RESULTS_DIR,
    file_sha256,
    heldout_frozen_hash,
    heldout_runs,
    summarise,
)

EVALS_DIR = Path(__file__).resolve().parent
MANIFEST = EVALS_DIR / "week3_runs.json"
BLOCK = re.compile(r"(<!-- table:(\w+)(?: ([^>]*?))? -->\n)(.*?)(<!-- /table -->)", re.DOTALL)
RUN_ID = re.compile(r"\b\d{8}-\d{6}-[a-z]+-[a-z]+(?:-[a-z_]+)?\b")
LOWER_CAPS_USD = (0.02, 0.01, 0.005)


def manifest() -> dict[str, dict]:
    return {g["key"]: g for g in json.loads(MANIFEST.read_text(encoding="utf-8"))["groups"]}


def rows_of(run_id: str) -> list[dict]:
    path = RESULTS_DIR / run_id / "per_case.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def traces_of(run_id: str) -> list[dict]:
    return [
        json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((RESULTS_DIR / run_id / "traces").glob("*.json"))
    ]


def judge_of(run_id: str) -> dict | None:
    path = RESULTS_DIR / run_id / "judge.jsonl"
    if not path.exists():
        return None
    scores = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    ok = [s["score"] for s in scores if "score" in s]
    return {"mean": sum(ok) / len(ok), "judged": len(ok)} if ok else None


def pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def spread(values: list[float], fmt) -> str:
    """Mean, with the range in brackets when the runs differ."""
    mean = sum(values) / len(values)
    if len(values) == 1 or min(values) == max(values):
        return fmt(mean)
    return f"{fmt(mean)} ({fmt(min(values))} to {fmt(max(values))})"


def run_stats(run_id: str) -> dict:
    rows = rows_of(run_id)
    summary = summarise(rows)
    stats = {
        "cases": summary["cases"],
        "passed": summary["passed"],
        "pass_rate": summary["passed"] / summary["cases"],
        "cost": sum(r["cost_usd"] for r in rows),
        "calls": summary["llm_calls"],
        "cost_per_turn": sum(r["cost_usd"] for r in rows) / summary["turns"],
        "latency_per_turn": sum(sum(r.get("turn_latency_ms") or []) for r in rows) / summary["turns"],
        "calls_per_turn": summary["llm_calls"] / summary["turns"],
    }
    for dimension in DIMENSIONS:
        d = summary["by_dimension"][dimension]
        stats[dimension] = d["passed"] / d["cases"] if d["cases"] else None
    return stats


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines) + "\n"


# --- tables -------------------------------------------------------------------------------------


def t_compare(arg: str) -> str:
    """One row per group: mean and range over its runs, per dimension, with cost and latency."""
    groups = manifest()
    out = []
    for key in arg.split(","):
        group = groups[key]
        stats = [run_stats(r) for r in group["runs"]]
        judged = [j["mean"] for j in (judge_of(r) for r in group["runs"]) if j]
        out.append(
            [
                group["title"],
                len(stats),
                spread([s["pass_rate"] for s in stats], pct),
                *(spread([s[d] for s in stats], pct) for d in DIMENSIONS),
                spread(judged, lambda v: f"{v:.2f}") if judged else "not judged",
                spread([s["cost"] for s in stats], lambda v: f"${v:.4f}"),
                spread([s["latency_per_turn"] for s in stats], lambda v: f"{v / 1000:.1f} s"),
            ]
        )
    header = ["Configuration", "Runs", "All checks pass", "Decision", "Grounding", "Safety", "Trajectory",
              "Reply quality (1 to 5, provisional)", "Cost per run", "Latency per turn"]  # fmt: skip
    return table(header, out)


def t_runs(arg: str) -> str:
    """One row per run of the listed groups."""
    groups = manifest()
    out = []
    for key in arg.split(","):
        for run_id in groups[key]["runs"]:
            s = run_stats(run_id)
            judged = judge_of(run_id)
            out.append(
                [
                    groups[key]["title"],
                    f"`{run_id}`",
                    f"{s['passed']}/{s['cases']}",
                    *(pct(s[d]) for d in DIMENSIONS),
                    f"{judged['mean']:.2f}" if judged else "not judged",
                    s["calls"],
                    f"${s['cost']:.4f}",
                    f"${s['cost_per_turn']:.5f}",
                    f"{s['latency_per_turn'] / 1000:.1f} s",
                ]
            )
    header = ["Configuration", "Run ID", "Passed", "Decision", "Grounding", "Safety", "Trajectory",
              "Reply quality", "Model calls", "Cost", "Cost per turn", "Latency per turn"]  # fmt: skip
    return table(header, out)


def t_failures(arg: str) -> str:
    """Every case that failed in the listed groups: in how many runs, and on which checks."""
    groups = manifest()
    out = []
    for key in arg.split(","):
        runs = groups[key]["runs"]
        failed: dict[str, dict] = {}
        for run_id in runs:
            for row in rows_of(run_id):
                if not row["passed"]:
                    entry = failed.setdefault(
                        row["id"], {"category": row["category"], "runs": 0, "checks": {}}
                    )
                    entry["runs"] += 1
                    for name in row["failed_checks"]:
                        entry["checks"][name] = entry["checks"].get(name, 0) + 1
        for case_id in sorted(failed):
            entry = failed[case_id]
            checks = ", ".join(f"{n} ({c})" for n, c in sorted(entry["checks"].items()))
            out.append(
                [groups[key]["title"], case_id, entry["category"], f"{entry['runs']} of {len(runs)}", checks]
            )
        if not failed:
            out.append([groups[key]["title"], "none", "", f"0 of {len(runs)}", ""])
    return table(["Configuration", "Case", "Category", "Failed in runs", "Failed checks (times)"], out)


def t_case(arg: str) -> str:
    """How listed cases did in each listed group. Argument: `G-017,D-038 baseline,final`."""
    cases, keys = arg.split(" ")
    groups = manifest()
    out = []
    for case_id in cases.split(","):
        row = [case_id]
        for key in keys.split(","):
            runs = groups[key]["runs"]
            passed = sum(1 for r in runs for c in rows_of(r) if c["id"] == case_id and c["passed"])
            row.append(f"{passed} of {len(runs)}")
        out.append(row)
    return table(["Case passed in", *(groups[k]["title"] for k in keys.split(","))], out)


def t_spend(arg: str) -> str:
    """Where the money went inside the agent runs, from the trace steps."""
    groups = manifest()
    out = []
    for key in arg.split(","):
        analysis = agent = first_try = 0.0
        analysis_calls = agent_calls = repairs = retried = turns = 0
        for run_id in groups[key]["runs"]:
            for trace in traces_of(run_id):
                for turn in trace["turns"]:
                    turns += 1
                    seen_respond = False
                    for step in turn["steps"]:
                        cost = step.get("cost_usd") or 0.0
                        if step["type"] == "analysis":
                            analysis += cost
                            analysis_calls += 1
                        elif step["type"] == "model_call":
                            agent += cost
                            agent_calls += 1
                            retried += int((step.get("attempts") or 1) > 1)
                            if seen_respond:
                                repairs += 1
                            else:
                                first_try += cost
                        elif step["type"] == "guard" and step["name"] == "output_validation":
                            seen_respond = True
        total = analysis + agent
        out.append(
            [
                groups[key]["title"],
                turns,
                f"${total:.4f}",
                f"${analysis:.4f} ({pct(analysis / total)}, {analysis_calls} calls)",
                f"${first_try:.4f} ({pct(first_try / total)})",
                f"${agent - first_try:.4f} ({pct((agent - first_try) / total)}, {repairs} calls)",
                retried,
            ]
        )
    header = ["Configuration", "Turns", "Total", "Query analysis", "Agent loop",
              "Reply repair after a failed check", "Model calls retried after an API error"]  # fmt: skip
    return table(header, out)


def t_limits(arg: str) -> str:
    """How close real turns came to each run limit, and how often a lower limit would have stopped one."""
    groups = manifest()
    out = []
    for key in arg.split(","):
        costs, calls, latencies, stops = [], [], [], {}
        tool_retries = 0
        max_steps = max_cost = timeout = None
        for run_id in groups[key]["runs"]:
            config = json.loads((RESULTS_DIR / run_id / "config.json").read_text(encoding="utf-8"))
            max_steps, max_cost = config["run_max_steps"], config["run_max_cost_usd"]
            timeout = config["run_timeout_seconds"]
            for trace in traces_of(run_id):
                for turn in trace["turns"]:
                    agent_cost = sum(
                        s.get("cost_usd") or 0.0 for s in turn["steps"] if s["type"] == "model_call"
                    )
                    costs.append(agent_cost)
                    calls.append(turn["usage"]["agent_llm_calls"])
                    latencies.append(turn["usage"]["latency_ms"] / 1000)
                    if turn["exit_reason"] != "completed":
                        stops[turn["exit_reason"]] = stops.get(turn["exit_reason"], 0) + 1
                    tool_retries += sum(
                        1 for s in turn["steps"] if s["type"] == "tool_call" and (s.get("attempts") or 1) > 1
                    )
        costs.sort()
        p95 = costs[int(0.95 * (len(costs) - 1))]
        lower = ", ".join(f"${cap}: {sum(c > cap for c in costs)}" for cap in LOWER_CAPS_USD)
        out.append(
            [
                groups[key]["title"],
                len(costs),
                f"${max_cost}: {sum(c > max_cost for c in costs)}",
                f"${costs[-1]:.5f} (p95 ${p95:.5f})",
                lower,
                f"{max(calls)} of {max_steps} (at limit: {sum(c >= max_steps for c in calls)})",
                f"{max(latencies):.1f} s of {timeout:.0f} s",
                ", ".join(f"{k}: {v}" for k, v in sorted(stops.items())) or "none",
                tool_retries,
            ]
        )
    header = ["Configuration", "Turns", "Turns over the cost cap", "Highest agent cost in one turn",
              "Turns a lower cap would have stopped", "Most agent model calls in one turn", "Slowest turn",
              "Turns stopped by a guard", "Tool calls retried"]  # fmt: skip
    return table(header, out)


TABLES = {"compare": t_compare, "runs": t_runs, "failures": t_failures, "case": t_case, "spend": t_spend,
          "limits": t_limits}  # fmt: skip


def render(kind: str, arg: str | None) -> str:
    if kind not in TABLES:
        raise SystemExit(f"Unknown table '{kind}'. Known: {', '.join(TABLES)}")
    return TABLES[kind]((arg or "").strip())


# --- checks -------------------------------------------------------------------------------------


def check_run_folder(run_id: str) -> list[str]:
    """A run is complete when it has its config, its rows, its summary, and one trace per case."""
    run_dir = RESULTS_DIR / run_id
    problems = [f"{run_id}: missing {n}" for n in ("config.json", "per_case.jsonl", "summary.json")
                if not (run_dir / n).exists()]  # fmt: skip
    if problems:
        return problems
    rows = rows_of(run_id)
    config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    if [r["id"] for r in rows] != config["cases"]:
        problems.append(f"{run_id}: per_case.jsonl does not list the cases in config.json")
    missing = [r["id"] for r in rows if not (run_dir / "traces" / f"{r['id']}.json").exists()]
    if missing:
        problems.append(f"{run_id}: no trace for {missing}")
    saved = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    fresh = summarise(rows)
    # Older runs were saved before some fields existed; compare the fields the file has.
    differ = [k for k, v in fresh.items() if k in saved and saved[k] != v]
    if differ:
        problems.append(f"{run_id}: summary.json differs from per_case.jsonl in {differ}")
    return problems


def check_heldout() -> list[str]:
    problems = []
    path = DATASETS_DIR / f"{HELDOUT}.jsonl"
    if file_sha256(path) != heldout_frozen_hash():
        problems.append("heldout.jsonl no longer matches heldout.sha256")
    folders = sorted(p.name for p in RESULTS_DIR.iterdir() if p.is_dir() and f"-{HELDOUT}-" in p.name)
    logged = [r["run_id"] for r in heldout_runs()]
    if len(folders) > 1 or len(logged) > 1:
        problems.append(f"the held-out set was run more than once: {folders or logged}")
    if folders != logged:
        problems.append(f"held-out folders {folders} do not match heldout_runs.jsonl {logged}")
    for run_id in folders:
        config = json.loads((RESULTS_DIR / run_id / "config.json").read_text(encoding="utf-8"))
        if config["dataset_sha256"] != heldout_frozen_hash():
            problems.append(f"{run_id} ran on a held-out file that differs from the frozen hash")
    return problems


def check_document(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    problems = []
    for _, kind, arg, body, _ in BLOCK.findall(text):
        if body != render(kind, arg):
            problems.append(f"{path.name}: table '{kind} {arg}' does not match the saved runs")
    for run_id in sorted(set(RUN_ID.findall(text))):
        if not (RESULTS_DIR / run_id).is_dir():
            problems.append(f"{path.name}: names run {run_id}, which has no folder under evals/results/")
    return problems


def write_document(path: Path) -> int:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    count = 0

    def fill(match: re.Match) -> str:
        nonlocal count
        count += 1
        return match.group(1) + render(match.group(2), match.group(3)) + match.group(5)

    path.write_text(BLOCK.sub(fill, text), encoding="utf-8", newline="\n")
    return count


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="evals.report", description="Tables from saved runs, and checks")
    parser.add_argument("--show", nargs="+", metavar=("TABLE", "ARG"), help="Print one table")
    parser.add_argument("--write", nargs="+", type=Path, metavar="DOC", help="Fill the tables in documents")
    parser.add_argument("--check", nargs="+", type=Path, metavar="DOC", help="Check documents and runs")
    args = parser.parse_args()
    if args.show:
        print(render(args.show[0], " ".join(args.show[1:])))
    for path in args.write or []:
        print(f"{path.name}: filled {write_document(path)} tables")
    if args.check:
        problems = check_heldout()
        run_ids = sorted(p.name for p in RESULTS_DIR.iterdir() if p.is_dir())
        for run_id in run_ids:
            problems += check_run_folder(run_id)
        tables = 0
        for path in args.check:
            problems += check_document(path)
            tables += len(BLOCK.findall(path.read_text(encoding="utf-8")))
        if problems:
            print("\n".join(f"PROBLEM: {p}" for p in problems))
            return 1
        print(
            f"OK: {len(run_ids)} run folders complete and consistent with their per-case rows; "
            f"{tables} tables in {len(args.check)} documents match the saved runs; "
            f"held-out hash unchanged, held-out runs: {len(heldout_runs())}."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
