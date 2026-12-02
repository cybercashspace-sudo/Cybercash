from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from backend.database import Base


class AirtimeCashReviewOutbox(Base):
    """Durable, once-per-sale operations email for Airtime2Cash orders."""

    __tablename__ = "airtime_cash_review_outbox"
    __table_args__ = (
        UniqueConstraint("sale_id", name="uq_airtime_cash_review_outbox_sale"),
        UniqueConstraint("idempotency_key", name="uq_airtime_cash_review_outbox_idempotency"),
        Index("ix_airtime_cash_review_outbox_due", "status", "next_attempt_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    sale_id = Column(String, ForeignKey("airtime_cash_sales.id", ondelete="CASCADE"), nullable=False, index=True)
    idempotency_key = Column(String(200), nullable=False)
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    next_attempt_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)
    locked_until = Column(DateTime(timezone=True), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(64), nullable=True)
