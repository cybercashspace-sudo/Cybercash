"""Add durable operations email delivery for manual airtime orders.

Revision ID: b6d9a3c41e20
Revises: a2c7f0129b31
Create Date: 2026-12-01
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b6d9a3c41e20"
down_revision: Union[str, Sequence[str], None] = "a2c7f0129b31"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "airtime_order_email_outbox",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("transaction_id", sa.Integer(), nullable=False, unique=True),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["transaction_id"], ["transactions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_airtime_order_email_outbox_idempotency"),
    )
    op.create_index("ix_airtime_order_email_outbox_id", "airtime_order_email_outbox", ["id"])
    op.create_index("ix_airtime_order_email_outbox_transaction_id", "airtime_order_email_outbox", ["transaction_id"])
    op.create_index("ix_airtime_order_email_outbox_next_attempt_at", "airtime_order_email_outbox", ["next_attempt_at"])
    op.create_index("ix_airtime_order_email_outbox_due", "airtime_order_email_outbox", ["status", "next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_airtime_order_email_outbox_due", table_name="airtime_order_email_outbox")
    op.drop_index("ix_airtime_order_email_outbox_next_attempt_at", table_name="airtime_order_email_outbox")
    op.drop_index("ix_airtime_order_email_outbox_transaction_id", table_name="airtime_order_email_outbox")
    op.drop_index("ix_airtime_order_email_outbox_id", table_name="airtime_order_email_outbox")
    op.drop_table("airtime_order_email_outbox")
