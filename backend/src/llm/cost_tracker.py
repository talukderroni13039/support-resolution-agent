"""Token prices, per-call cost, and a local ledger of every real model call.

The ledger (`data/usage_ledger.jsonl`, not committed) is what the budget guard and the
`usage` CLI command read, so spend is reported from records rather than estimated.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from src.core.config import BACKEND_DIR

# USD per million tokens (input, output). Source: Anthropic pricing for prompts up to 100K tokens,
# checked 2026-12-04. Unknown models fall back to the Haiku 5.5 rate and are flagged in the ledger.
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}
DEFAULT_PRICE = PRICES_PER_MTOK["claude-haiku-5-5"]

LEDGER_PATH = BACKEND_DIR / "data" / "usage_ledger.jsonl"


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = PRICES_PER_MTOK.get(model, DEFAULT_PRICE)
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


class UsageLedger:
    def __init__(self, path: Path = LEDGER_PATH) -> None:
        self.path = path

    def record(self, *, model: str, source: str, input_tokens: int, output_tokens: int) -> float:
        cost = cost_usd(model, input_tokens, output_tokens)
        entry = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "model": model,
            "source": source,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_usd": round(cost, 8),
            "priced": model in PRICES_PER_MTOK,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
        return cost

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        with self.path.open(encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def totals(self) -> dict:
        entries = self.entries()
        by_source: dict[str, dict] = {}
        for entry in entries:
            bucket = by_source.setdefault(entry["source"], {"calls": 0, "cost_usd": 0.0})
            bucket["calls"] += 1
            bucket["cost_usd"] = round(bucket["cost_usd"] + entry["cost_usd"], 8)
        return {
            "calls": len(entries),
            "input_tokens": sum(e["input_tokens"] for e in entries),
            "output_tokens": sum(e["output_tokens"] for e in entries),
            "cost_usd": round(sum(e["cost_usd"] for e in entries), 6),
            "by_source": by_source,
        }
