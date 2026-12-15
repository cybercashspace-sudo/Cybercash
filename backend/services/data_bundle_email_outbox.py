from __future__ import annotations

import asyncio
import html
import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import and_, or_, select

from backend.core.config import settings
from backend.core.mailer import send_email
from backend.database import async_session
from backend.models import DataBundleEmailOutbox, Transaction, User


logger = logging.getLogger(__name__)
_POLL_SECONDS = 8
_LOCK_SECONDS = 120
_MAX_RETRY_SECONDS = 6 * 60 * 60


def schedule_data_bundle_email(outbox_id: int) -> None:
    if not outbox_id:
        return
    task = asyncio.create_task(process_data_bundle_email_outbox(outbox_ids=[outbox_id]))

    def report_task(result: asyncio.Task) -> None:
        try:
            result.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Data bundle email dispatch failed (error_type=%s)", type(exc).__name__)

    task.add_done_callback(report_task)


async def process_data_bundle_email_outbox(*, outbox_ids: list[int] | None = None) -> int:
    now = datetime.now(timezone.utc)
    due = or_(
        and_(DataBundleEmailOutbox.status == "pending", DataBundleEmailOutbox.next_attempt_at <= now),
        and_(DataBundleEmailOutbox.status == "sending", DataBundleEmailOutbox.locked_until <= now),
    )
    async with async_session() as db:
        query = select(DataBundleEmailOutbox).where(due).order_by(DataBundleEmailOutbox.id).limit(40)
        if outbox_ids is not None:
            if not outbox_ids:
                return 0
            query = query.where(DataBundleEmailOutbox.id.in_(outbox_ids))
        rows = (await db.execute(query.with_for_update(skip_locked=True))).scalars().all()
        claimed = [int(row.id) for row in rows]
        for row in rows:
            row.status = "sending"
            row.attempts = int(row.attempts or 0) + 1
            row.locked_until = now + timedelta(seconds=_LOCK_SECONDS)
            row.last_error = None
        if rows:
            await db.commit()

    await asyncio.gather(*(_deliver_one(row_id) for row_id in claimed))
    return len(claimed)


async def _deliver_one(outbox_id: int) -> None:
    async with async_session() as db:
        row = await db.get(DataBundleEmailOutbox, outbox_id)
        if row is None or row.status != "sending":
            return
        transaction = await db.get(Transaction, row.transaction_id)
        user = await db.get(User, transaction.user_id) if transaction else None
        if transaction is None or user is None:
            row.status = "failed"
            row.last_error = "order_record_unavailable"
            row.locked_until = None
            await db.commit()
            return
        try:
            metadata = json.loads(transaction.metadata_json or "{}")
            if not isinstance(metadata, dict):
                raise ValueError("invalid metadata")
            recipient = str(settings.DATA_BUNDLE_ORDER_EMAIL or "").strip()
            if not recipient:
                raise ValueError("missing recipient")
            amount = Decimal(str(transaction.amount)).quantize(Decimal("0.01"))
            network = html.escape(str(metadata.get("network") or "Unavailable"))
            bundle = html.escape(str(metadata.get("bundle_code") or metadata.get("bundle_name") or "Data bundle"))
            phone = html.escape(str(metadata.get("phone") or metadata.get("phone_number") or "Unavailable"))
            name = html.escape(str(user.full_name or "CyberCash user"))
            email = html.escape(str(user.email or "Unavailable"))
            reference = html.escape(str(metadata.get("reference") or f"DATA-{transaction.id}"))
            created = transaction.timestamp
            created_text = created.strftime("%Y-%m-%d %H:%M UTC") if created else "Unavailable"
            subject = f"Manual data bundle order {reference}"
            body = (
                "<div style='font-family:Arial,sans-serif;color:#172033;max-width:600px'>"
                "<h2>Cyber Cash data bundle order</h2>"
                "<p>A customer data bundle order is waiting for manual completion.</p>"
                "<table style='border-collapse:collapse;width:100%'>"
                f"<tr><td><strong>Customer</strong></td><td>{name}</td></tr>"
                f"<tr><td><strong>Account email</strong></td><td>{email}</td></tr>"
                f"<tr><td><strong>Network</strong></td><td>{network}</td></tr>"
                f"<tr><td><strong>Bundle</strong></td><td>{bundle}</td></tr>"
                f"<tr><td><strong>Recipient number</strong></td><td>{phone}</td></tr>"
                f"<tr><td><strong>Amount charged</strong></td><td>{html.escape(str(transaction.currency or 'GHS'))} {amount:.2f}</td></tr>"
                f"<tr><td><strong>Reference</strong></td><td>{reference}</td></tr>"
                "<tr><td><strong>Status</strong></td><td>Pending manual completion</td></tr>"
                f"<tr><td><strong>Submitted</strong></td><td>{html.escape(created_text)}</td></tr>"
                "</table><p>Please complete the bundle manually and retain this reference for reconciliation.</p>"
                "</div>"
            )
            result = await send_email(subject, [recipient], body, idempotency_key=row.idempotency_key)
        except Exception as exc:
            logger.warning("Data bundle email preparation failed (error_type=%s)", type(exc).__name__)
            _retry(row)
            await db.commit()
            return

        if isinstance(result, dict) and result.get("status") == "queued":
            row.status = "sent"
            row.sent_at = datetime.now(timezone.utc)
            row.locked_until = None
            row.last_error = None
        else:
            _retry(row)
        await db.commit()


def _retry(row: DataBundleEmailOutbox) -> None:
    delay = min(30 * (2 ** min(max(int(row.attempts or 1) - 1, 0), 10)), _MAX_RETRY_SECONDS)
    row.status = "pending"
    row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    row.locked_until = None
    row.last_error = "email_provider_unavailable"


async def run_data_bundle_email_outbox_worker() -> None:
    logger.info("Data bundle email outbox worker started")
    while True:
        try:
            await process_data_bundle_email_outbox()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Data bundle email worker poll failed (error_type=%s)", type(exc).__name__)
        await asyncio.sleep(_POLL_SECONDS)
