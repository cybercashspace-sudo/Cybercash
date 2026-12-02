"""Add durable email notifications for completed transactions.

Revision ID: d41e6b07a2f9
Revises: c981af23d661
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d41e6b07a2f9"
down_revision: Union[str, Sequence[str], None] = "c981af23d661"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "transaction_email_outbox",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("transaction_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("event_kind", sa.String(length=24), server_default="owner", nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["transaction_id"], ["transactions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("transaction_id", "user_id", "event_kind", name="uq_transaction_email_outbox_event"),
        sa.UniqueConstraint("idempotency_key", name="uq_transaction_email_outbox_idempotency"),
    )
    op.create_index("ix_transaction_email_outbox_id", "transaction_email_outbox", ["id"])
    op.create_index("ix_transaction_email_outbox_transaction_id", "transaction_email_outbox", ["transaction_id"])
    op.create_index("ix_transaction_email_outbox_user_id", "transaction_email_outbox", ["user_id"])
    op.create_index("ix_transaction_email_outbox_next_attempt_at", "transaction_email_outbox", ["next_attempt_at"])
    op.create_index("ix_transaction_email_outbox_due", "transaction_email_outbox", ["status", "next_attempt_at"])

    op.create_table(
        "crypto_transaction_email_outbox",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("crypto_transaction_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["crypto_transaction_id"], ["crypto_transactions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("crypto_transaction_id", "user_id", name="uq_crypto_tx_email_event"),
        sa.UniqueConstraint("idempotency_key", name="uq_crypto_tx_email_idempotency"),
    )
    op.create_index("ix_crypto_transaction_email_outbox_id", "crypto_transaction_email_outbox", ["id"])
    op.create_index("ix_crypto_transaction_email_outbox_crypto_transaction_id", "crypto_transaction_email_outbox", ["crypto_transaction_id"])
    op.create_index("ix_crypto_transaction_email_outbox_user_id", "crypto_transaction_email_outbox", ["user_id"])
    op.create_index("ix_crypto_transaction_email_outbox_next_attempt_at", "crypto_transaction_email_outbox", ["next_attempt_at"])
    op.create_index("ix_crypto_tx_email_due", "crypto_transaction_email_outbox", ["status", "next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_crypto_tx_email_due", table_name="crypto_transaction_email_outbox")
    op.drop_index("ix_crypto_transaction_email_outbox_next_attempt_at", table_name="crypto_transaction_email_outbox")
    op.drop_index("ix_crypto_transaction_email_outbox_user_id", table_name="crypto_transaction_email_outbox")
    op.drop_index("ix_crypto_transaction_email_outbox_crypto_transaction_id", table_name="crypto_transaction_email_outbox")
    op.drop_index("ix_crypto_transaction_email_outbox_id", table_name="crypto_transaction_email_outbox")
    op.drop_table("crypto_transaction_email_outbox")
    op.drop_index("ix_transaction_email_outbox_due", table_name="transaction_email_outbox")
    op.drop_index("ix_transaction_email_outbox_next_attempt_at", table_name="transaction_email_outbox")
    op.drop_index("ix_transaction_email_outbox_user_id", table_name="transaction_email_outbox")
    op.drop_index("ix_transaction_email_outbox_transaction_id", table_name="transaction_email_outbox")
    op.drop_index("ix_transaction_email_outbox_id", table_name="transaction_email_outbox")
    op.drop_table("transaction_email_outbox")
