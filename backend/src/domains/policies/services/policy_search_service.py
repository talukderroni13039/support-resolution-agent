"""Keyword search over policy sections with SQLite FTS5 (deterministic, no model download)."""

from __future__ import annotations

import re

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from src.core.database import FTS_TABLE
from src.domains.policies.models import PolicyArticle, PolicySection

_STOPWORDS = {
    "a", "an", "and", "are", "can", "do", "does", "for", "how", "i", "if", "in", "is", "it", "my", "of",
    "on", "or", "the", "to", "what", "when", "with", "your", "you", "me", "have", "has", "be", "that",
}  # fmt: skip


def build_match_query(query: str) -> str | None:
    """Turn free text into a safe FTS5 query: quoted terms joined with OR."""
    terms = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if t not in _STOPWORDS and len(t) > 1]
    if not terms:
        return None
    return " OR ".join(f'"{t}"' for t in dict.fromkeys(terms))


def search_policy(db: Session, query: str, limit: int = 3) -> list[dict]:
    match = build_match_query(query)
    if match is None:
        return []
    rows = db.execute(
        text(
            f"SELECT section_id FROM {FTS_TABLE} WHERE {FTS_TABLE} MATCH :q "
            f"ORDER BY bm25({FTS_TABLE}, 0.0, 4.0, 1.0) LIMIT :n"
        ),
        {"q": match, "n": limit},
    ).all()
    results = []
    for (section_id,) in rows:
        section = db.get(PolicySection, section_id)
        if section is None:
            continue
        results.append(
            {
                "policy_slug": section.article.slug,
                "policy_title": section.article.title,
                "heading": section.heading,
                "body": section.body,
            }
        )
    return results


def list_policy_slugs(db: Session) -> list[str]:
    return list(db.scalars(select(PolicyArticle.slug).order_by(PolicyArticle.slug)))


def get_policy(db: Session, slug: str) -> dict | None:
    article = db.scalar(select(PolicyArticle).where(PolicyArticle.slug == slug.strip().lower()))
    if article is None:
        return None
    return {
        "policy_slug": article.slug,
        "title": article.title,
        "category": article.category,
        "version": article.version,
        "content": article.content,
    }
