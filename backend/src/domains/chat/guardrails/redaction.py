"""Masks card-like numbers before a message reaches the model, the logs, or the database."""

from __future__ import annotations

import re

CARD_MASK = "[card number removed]"
# 13 to 19 digits, optionally grouped with spaces or dashes: "4111 1111 1111 1111", "4111-1111-...".
_CARD_LIKE = re.compile(r"(?<![\d-])\d(?:[ -]?\d){12,18}(?![\d-])")


def mask_card_numbers(text: str) -> tuple[str, int]:
    """(masked text, how many numbers were masked)."""
    return _CARD_LIKE.subn(CARD_MASK, text)
