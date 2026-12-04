"""Decides in code whether a short customer message confirms or cancels a pending action.

Only clear, short answers count. Anything else ("yes but can you change the size?") goes to the
agent as a normal message and the pending action stays as it is.
"""

from __future__ import annotations

import re
from typing import Literal

YES_PHRASES = {
    "yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed", "go ahead", "do it",
    "please do", "yes please", "yes go ahead", "yes confirm", "ok go ahead", "sure go ahead",
    "yes do it", "yes start it", "start it", "start the return", "yes start the return",
}  # fmt: skip
NO_PHRASES = {
    "no", "n", "nope", "nah", "cancel", "stop", "dont", "do not", "no thanks", "no thank you",
    "not now", "never mind", "nevermind", "cancel it", "no cancel", "no cancel it", "no dont",
    "please cancel", "cancel that",
}  # fmt: skip


def normalise(message: str) -> str:
    text = message.lower().replace("'", "").replace("’", "")
    return " ".join(re.sub(r"[^a-z ]", " ", text).split())


def classify(message: str) -> Literal["confirm", "cancel"] | None:
    text = normalise(message)
    if text in YES_PHRASES:
        return "confirm"
    if text in NO_PHRASES:
        return "cancel"
    return None
