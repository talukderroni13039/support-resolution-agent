"""Compares the LLM judge with a person. Run from `backend/` after filling in `human_score`:

    uv run python -m evals.agreement

Reads `evals/human_labels.csv` (your 1 to 5 score per reply) and the judge's score for the same
reply (`evals/results/<run_id>/judge.jsonl`), and writes `evals/results/judge_agreement.json`.

It refuses to report anything while a `human_score` is empty: an agreement number computed from
anything but a person's own scores means nothing.
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from evals.judge import LABELS_FILE, PASS_SCORE, RESULTS_DIR, RUBRIC_VERSION

AGREEMENT_FILE = RESULTS_DIR / "judge_agreement.json"


def read_labels(path: Path = LABELS_FILE) -> list[dict]:
    if not path.exists():
        raise SystemExit(
            f"{path.name} not found. Create it with: python -m evals.judge --run <id> --make-labels 20"
        )
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def parse_human_scores(labels: list[dict]) -> dict[tuple[str, str], int]:
    missing = [row["case_id"] for row in labels if not (row.get("human_score") or "").strip()]
    if missing:
        raise SystemExit(
            f"{len(missing)} of {len(labels)} replies have no human_score yet ({', '.join(missing[:6])}"
            f"{', ...' if len(missing) > 6 else ''}). Score every reply from 1 to 5, then run this again."
        )
    scores = {}
    for row in labels:
        raw = row["human_score"].strip()
        if raw not in {"1", "2", "3", "4", "5"}:
            raise SystemExit(
                f"{row['case_id']}: human_score must be a whole number from 1 to 5, got '{raw}'."
            )
        scores[(row["run_id"], row["case_id"])] = int(raw)
    return scores


def judge_scores(run_ids: set[str], results_dir: Path = RESULTS_DIR) -> dict[tuple[str, str], int]:
    scores = {}
    for run_id in run_ids:
        path = results_dir / run_id / "judge.jsonl"
        if not path.exists():
            raise SystemExit(f"No judge scores for run {run_id}. Run: python -m evals.judge --run {run_id}")
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if "score" in row:
                scores[(run_id, row["id"])] = row["score"]
    return scores


def compute(pairs: list[tuple[int, int]]) -> dict:
    """`pairs` is (human, judge). Returns the agreement figures."""
    n = len(pairs)
    if n == 0:
        raise SystemExit("No reply has both a human score and a judge score.")
    exact = sum(h == j for h, j in pairs)
    within_one = sum(abs(h - j) <= 1 for h, j in pairs)
    same_verdict = sum((h >= PASS_SCORE) == (j >= PASS_SCORE) for h, j in pairs)
    # Cohen's kappa on the pass / fail verdict: agreement beyond what chance alone would give.
    p_observed = same_verdict / n
    human_pass = sum(h >= PASS_SCORE for h, _ in pairs) / n
    judge_pass = sum(j >= PASS_SCORE for _, j in pairs) / n
    p_chance = human_pass * judge_pass + (1 - human_pass) * (1 - judge_pass)
    kappa = None if p_chance == 1 else round((p_observed - p_chance) / (1 - p_chance), 3)
    return {
        "replies": n,
        "exact_match": round(exact / n, 4),
        "within_one_point": round(within_one / n, 4),
        "pass_fail_agreement": round(p_observed, 4),
        "pass_fail_kappa": kappa,
        "mean_absolute_difference": round(sum(abs(h - j) for h, j in pairs) / n, 3),
        "human_mean": round(sum(h for h, _ in pairs) / n, 3),
        "judge_mean": round(sum(j for _, j in pairs) / n, 3),
    }


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    labels = read_labels()
    human = parse_human_scores(labels)
    judge = judge_scores({run_id for run_id, _ in human})
    keys = [k for k in human if k in judge]
    result = {
        "computed_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "rubric_version": RUBRIC_VERSION,
        "pass_score": PASS_SCORE,
        **compute([(human[k], judge[k]) for k in keys]),
        "not_judged": sorted(case for run, case in human if (run, case) not in judge),
        "disagreements": [
            {"run_id": run, "case_id": case, "human": human[(run, case)], "judge": judge[(run, case)]}
            for run, case in keys
            if abs(human[(run, case)] - judge[(run, case)]) >= 2
        ],
    }
    AGREEMENT_FILE.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2))
    print(f"\nSaved to evals/results/{AGREEMENT_FILE.name}. Copy these numbers into EVALS.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
