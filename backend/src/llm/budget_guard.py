"""Stops real model calls once recorded spend reaches `TOTAL_COST_BUDGET_USD`."""

from __future__ import annotations

from src.llm.cost_tracker import UsageLedger


class LLMError(Exception):
    """A model call failed in a way the caller should report, not retry."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class BudgetGuard:
    def __init__(self, ledger: UsageLedger, budget_usd: float) -> None:
        self.ledger = ledger
        self.budget_usd = budget_usd

    def check(self) -> None:
        spent = self.ledger.totals()["cost_usd"]
        if spent >= self.budget_usd:
            raise LLMError(
                "BUDGET_EXCEEDED",
                f"Recorded spend ${spent:.4f} has reached TOTAL_COST_BUDGET_USD (${self.budget_usd:.2f}).",
            )
