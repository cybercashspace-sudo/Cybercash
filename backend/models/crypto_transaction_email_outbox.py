from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from backend.database import Base


class CryptoTransactionEmailOutbox(Base):
    """Durable email notices for confirmed crypto deposits."""

    __tablename__ = "crypto_transaction_email_outbox"
    __table_args__ = (
        UniqueConstraint("crypto_transaction_id", "user_id", name="uq_crypto_tx_email_event"),
        UniqueConstraint("idempotency_key", name="uq_crypto_tx_email_idempotency"),
        Index("ix_crypto_tx_email_due", "status", "next_attempt_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    crypto_transaction_id = Column(
        Integer, ForeignKey("crypto_transactions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    idempotency_key = Column(String(200), nullable=False)
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    next_attempt_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)
    locked_until = Column(DateTime(timezone=True), nullable=True)
    sent_at = Column(DateTime(timezone=True), nullable=True)
    last_error = Column(String(64), nullable=True)
