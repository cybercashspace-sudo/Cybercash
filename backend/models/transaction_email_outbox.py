from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from backend.database import Base


class TransactionEmailOutbox(Base):
    """Durable email notices for successful wallet transactions."""

    __tablename__ = "transaction_email_outbox"
    __table_args__ = (
        UniqueConstraint(
            "transaction_id",
            "user_id",
            "event_kind",
            name="uq_transaction_email_outbox_event",
        ),
        UniqueConstraint("idempotency_key", name="uq_transaction_email_outbox_idempotency"),
        Index("ix_transaction_email_outbox_due", "status", "next_attempt_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    transaction_id = Column(Integer, ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    event_kind = Column(String(24), nullable=False, default="owner", server_default="owner")
    idempotency_key = Column(String(200), nullable=False)
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    next_attempt_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)
    locked_until = Column(DateTime(timezone=True), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(64), nullable=True)
