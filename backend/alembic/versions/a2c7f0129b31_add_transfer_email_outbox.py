"""Add a durable email outbox for wallet transfers.

Revision ID: a2c7f0129b31
Revises: 63d4e69ec360
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a2c7f0129b31"
down_revision: Union[str, Sequence[str], None] = "63d4e69ec360"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "transfer_email_outbox",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("transaction_id", sa.Integer(), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["transaction_id"], ["transactions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_transfer_email_outbox_idempotency"),
    )
    op.create_index("ix_transfer_email_outbox_id", "transfer_email_outbox", ["id"])
    op.create_index("ix_transfer_email_outbox_user_id", "transfer_email_outbox", ["user_id"])
    op.create_index("ix_transfer_email_outbox_transaction_id", "transfer_email_outbox", ["transaction_id"])
    op.create_index("ix_transfer_email_outbox_next_attempt_at", "transfer_email_outbox", ["next_attempt_at"])
    op.create_index("ix_transfer_email_outbox_due", "transfer_email_outbox", ["status", "next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_transfer_email_outbox_due", table_name="transfer_email_outbox")
    op.drop_index("ix_transfer_email_outbox_next_attempt_at", table_name="transfer_email_outbox")
    op.drop_index("ix_transfer_email_outbox_transaction_id", table_name="transfer_email_outbox")
    op.drop_index("ix_transfer_email_outbox_user_id", table_name="transfer_email_outbox")
    op.drop_index("ix_transfer_email_outbox_id", table_name="transfer_email_outbox")
    op.drop_table("transfer_email_outbox")
