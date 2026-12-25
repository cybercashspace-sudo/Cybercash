"""Schedule the CYBER CASH New Year 2027 announcement.

Revision ID: 20261225_newyear
Revises: e8f7c6b5a4d3
Create Date: 2026-12-25
"""
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20261225_newyear"
down_revision: Union[str, Sequence[str], None] = "e8f7c6b5a4d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "scheduled_announcements",
        sa.Column("event_key", sa.String(length=80), primary_key=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_scheduled_announcements_scheduled_at",
        "scheduled_announcements",
        ["scheduled_at"],
    )
    op.create_table(
        "new_year_email_outbox",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_key", sa.String(length=80), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_key", "user_id", name="uq_new_year_email_event_user"),
    )
    op.create_index("ix_new_year_email_outbox_id", "new_year_email_outbox", ["id"])
    op.create_index("ix_new_year_email_outbox_event_key", "new_year_email_outbox", ["event_key"])
    op.create_index("ix_new_year_email_outbox_user_id", "new_year_email_outbox", ["user_id"])
    op.create_index("ix_new_year_email_outbox_next_attempt_at", "new_year_email_outbox", ["next_attempt_at"])
    op.create_index("ix_new_year_email_due", "new_year_email_outbox", ["status", "next_attempt_at"])
    op.bulk_insert(
        sa.table(
            "scheduled_announcements",
            sa.column("event_key", sa.String(length=80)),
            sa.column("scheduled_at", sa.DateTime(timezone=True)),
        ),
        [
            {
                "event_key": "new-year-2027",
                "scheduled_at": datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
            }
        ],
    )


def downgrade() -> None:
    op.drop_index("ix_new_year_email_due", table_name="new_year_email_outbox")
    op.drop_index("ix_new_year_email_outbox_next_attempt_at", table_name="new_year_email_outbox")
    op.drop_index("ix_new_year_email_outbox_user_id", table_name="new_year_email_outbox")
    op.drop_index("ix_new_year_email_outbox_event_key", table_name="new_year_email_outbox")
    op.drop_index("ix_new_year_email_outbox_id", table_name="new_year_email_outbox")
    op.drop_table("new_year_email_outbox")
    op.drop_index("ix_scheduled_announcements_scheduled_at", table_name="scheduled_announcements")
    op.drop_table("scheduled_announcements")
