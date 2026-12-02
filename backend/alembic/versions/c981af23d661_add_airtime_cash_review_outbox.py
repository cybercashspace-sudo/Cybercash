"""Add durable operations email delivery for Airtime2Cash orders.

Revision ID: c981af23d661
Revises: b6d9a3c41e20
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c981af23d661"
down_revision: Union[str, Sequence[str], None] = "b6d9a3c41e20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("airtime_cash_sales", sa.Column("idempotency_key", sa.String(length=200), nullable=True))
    op.create_index("ix_airtime_cash_sales_idempotency_key", "airtime_cash_sales", ["idempotency_key"], unique=True)
    op.create_table(
        "airtime_cash_review_outbox",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("sale_id", sa.String(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["sale_id"], ["airtime_cash_sales.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sale_id", name="uq_airtime_cash_review_outbox_sale"),
        sa.UniqueConstraint("idempotency_key", name="uq_airtime_cash_review_outbox_idempotency"),
    )
    op.create_index("ix_airtime_cash_review_outbox_id", "airtime_cash_review_outbox", ["id"])
    op.create_index("ix_airtime_cash_review_outbox_sale_id", "airtime_cash_review_outbox", ["sale_id"])
    op.create_index("ix_airtime_cash_review_outbox_next_attempt_at", "airtime_cash_review_outbox", ["next_attempt_at"])
    op.create_index("ix_airtime_cash_review_outbox_due", "airtime_cash_review_outbox", ["status", "next_attempt_at"])


def downgrade() -> None:
    op.drop_index("ix_airtime_cash_review_outbox_due", table_name="airtime_cash_review_outbox")
    op.drop_index("ix_airtime_cash_review_outbox_next_attempt_at", table_name="airtime_cash_review_outbox")
    op.drop_index("ix_airtime_cash_review_outbox_sale_id", table_name="airtime_cash_review_outbox")
    op.drop_index("ix_airtime_cash_review_outbox_id", table_name="airtime_cash_review_outbox")
    op.drop_table("airtime_cash_review_outbox")
    op.drop_index("ix_airtime_cash_sales_idempotency_key", table_name="airtime_cash_sales")
    op.drop_column("airtime_cash_sales", "idempotency_key")
