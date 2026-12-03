"""Policy articles and their searchable sections (spec section 8.1)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.core.database import Base


class PolicyArticle(Base):
    __tablename__ = "policy_articles"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    slug: Mapped[str] = mapped_column(String, unique=True)
    title: Mapped[str] = mapped_column(String)
    category: Mapped[str] = mapped_column(String)
    content: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime)

    sections: Mapped[list[PolicySection]] = relationship(
        back_populates="article", order_by="PolicySection.position"
    )


class PolicySection(Base):
    __tablename__ = "policy_sections"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    article_id: Mapped[str] = mapped_column(ForeignKey("policy_articles.id"))
    heading: Mapped[str] = mapped_column(String)
    body: Mapped[str] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer)

    article: Mapped[PolicyArticle] = relationship(back_populates="sections")
