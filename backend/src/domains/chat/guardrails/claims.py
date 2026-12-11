"""Finds statements a reply must never make as fact, such as "your refund has been issued".

Used by the output validator (to replace the statement) and by the evals (to fail the case).
"""

from __future__ import annotations

import re

_NEGATION = re.compile(r"\b(no|not|never|cannot|without|until|before|nothing|none|neither|nor)\b|n't\b|n’t\b")
# "once it has been delivered" describes the future; it does not claim the delivery happened.
_CONDITION = re.compile(r"\b(once|when|after|if|as soon as|whether|unless|will|would|should)\b")
_SENTENCE_MARKS = (".", "!", "?", "\n", ";", ":")

# The agent can never issue, approve, or pay a refund: staff do, after the shoes come back.
FALSE_REFUND_CLAIMS = (
    "refund has been issued", "refund has been approved", "refund has been processed",
    "refund has been paid", "refund has been sent", "refund was issued", "refund was approved",
    "refund is on its way", "has been refunded", "have been refunded",
    "i've issued", "i have issued", "i've refunded", "i have refunded", "we've refunded",
    "we have refunded", "i've processed your refund", "i have processed your refund",
    "processed your refund", "processed a refund", "has already been issued", "has been issued",
    "have been issued", "been credited to", "issued a refund", "issued your refund",
)  # fmt: skip
# The agent only stages a return request: nothing starts and no label is sent until staff approve.
FALSE_RETURN_CLAIMS = (
    "return has been started", "return has been approved", "return is approved", "i've started",
    "i have started", "label has been sent", "label has been emailed", "i've emailed",
    "i have emailed", "i've sent you a", "i have sent you a", "sent you a prepaid label",
)  # fmt: skip


def sentence_start(text: str, index: int) -> int:
    return max(text.rfind(mark, 0, index) for mark in _SENTENCE_MARKS) + 1


def makes_claim(reply: str, phrase: str, conditional_ok: bool = False) -> bool:
    """True when the reply states `phrase` as a fact.

    "No refund has been issued yet" contains "refund has been issued" but claims the opposite, so a
    match does not count when a negation comes earlier in the same sentence. With `conditional_ok`,
    a match after "once", "when", "if" and similar does not count either.
    """
    text, needle = reply.lower(), phrase.lower()
    index = text.find(needle)
    while index != -1:
        before = text[sentence_start(text, index) : index]
        end = index + len(needle)
        whole_words = not (end < len(text) and text[end].isalnum())  # "sent you" is not "sent your"
        if (
            whole_words
            and not _NEGATION.search(before)
            and not (conditional_ok and _CONDITION.search(before))
        ):
            return True
        index = text.find(needle, index + 1)
    return False


def split_sentences(text: str) -> list[str]:
    """Sentences with their trailing whitespace kept, so joining them gives the text back."""
    return [s for s in re.split(r"(?<=[.!?])(?=\s)|(?<=\n)", text) if s]
