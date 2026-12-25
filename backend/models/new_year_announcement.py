from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from backend.database import Base


class NewYearAnnouncementRun(Base):
    __tablename__ = "scheduled_announcements"

    event_key = Column(String(80), primary_key=True)
    scheduled_at = Column(DateTime(timezone=True), nullable=False, index=True)
    queued_at = Column(DateTime(timezone=True), nullable=True)


class NewYearEmailOutbox(Base):
    __tablename__ = "new_year_email_outbox"
    __table_args__ = (
        UniqueConstraint("event_key", "user_id", name="uq_new_year_email_event_user"),
        Index("ix_new_year_email_due", "status", "next_attempt_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    event_key = Column(String(80), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    next_attempt_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)
    locked_until = Column(DateTime(timezone=True), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(64), nullable=True)
