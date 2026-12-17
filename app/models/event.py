from datetime import datetime, timezone

from sqlalchemy import DateTime, Index, JSON, Select, String, select
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Event(Base):
    """Source-of-truth log of accepted business events (supports edits and soft deletes)."""

    __tablename__ = "events"
    __table_args__ = (
        Index("ix_events_business_id_deleted_at", "business_id", "deleted_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    business_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    data: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )


def active_events_query(business_id: str | None = None) -> Select[tuple[Event]]:
    """Return a SELECT for non-deleted events, optionally scoped to one business."""
    stmt = select(Event).where(Event.deleted_at.is_(None))
    if business_id is not None:
        stmt = stmt.where(Event.business_id == business_id)
    return stmt
