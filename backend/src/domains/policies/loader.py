"""Loads the predefined Markdown policy files into articles, sections, and the FTS5 index.

File format: `# Title`, an optional `Category: x` line, then `## Heading` sections.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from src.core.database import FTS_TABLE
from src.domains.policies.models import PolicyArticle, PolicySection


def parse_policy(markdown: str) -> tuple[str, str, list[tuple[str, str]]]:
    """Return (title, category, [(heading, body), ...])."""
    title, category = "Untitled", "general"
    sections: list[tuple[str, list[str]]] = []
    for line in markdown.splitlines():
        if line.startswith("# ") and title == "Untitled":
            title = line[2:].strip()
        elif line.startswith("## "):
            sections.append((line[3:].strip(), []))
        elif (match := re.match(r"^Category:\s*(.+)$", line)) and not sections:
            category = match.group(1).strip()
        elif sections:
            sections[-1][1].append(line)
        elif line.strip():
            sections.append(("Overview", [line]))
    return title, category, [(h, "\n".join(b).strip()) for h, b in sections if "\n".join(b).strip()]


def load_policies(db: Session, policies_dir: Path, now: datetime) -> int:
    count = 0
    for index, path in enumerate(sorted(policies_dir.glob("*.md")), start=1):
        content = path.read_text(encoding="utf-8")
        title, category, sections = parse_policy(content)
        article = PolicyArticle(
            id=f"pol_{index:02d}",
            slug=path.stem,
            title=title,
            category=category,
            content=content,
            version=1,
            updated_at=now,
        )
        db.add(article)
        for position, (heading, body) in enumerate(sections, start=1):
            section_id = f"sec_{index:02d}_{position:02d}"
            db.add(
                PolicySection(
                    id=section_id, article_id=article.id, heading=heading, body=body, position=position
                )
            )
            db.execute(
                text(f"INSERT INTO {FTS_TABLE} (section_id, heading, body) VALUES (:id, :h, :b)"),
                {"id": section_id, "h": f"{title}: {heading}", "b": body},
            )
        count += 1
    return count
