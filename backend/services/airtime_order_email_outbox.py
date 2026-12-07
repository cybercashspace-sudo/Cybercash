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
from backend.models import AirtimeOrderEmailOutbox, Transaction, User


logger = logging.getLogger(__name__)
_POLL_SECONDS = 5
_LOCK_SECONDS = 120
_MAX_RETRY_SECONDS = 6 * 60 * 60


def schedule_airtime_order_email(outbox_id: int) -> None:
    """Attempt delivery after the order commits; the polling worker is the fallback."""
    task = asyncio.create_task(process_airtime_order_email_outbox(outbox_ids=[outbox_id]))

    def report_task(task_result: asyncio.Task) -> None:
        try:
            task_result.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Airtime order email dispatch failed (error_type=%s)", type(exc).__name__)

    task.add_done_callback(report_task)


async def process_airtime_order_email_outbox(*, outbox_ids: list[int] | None = None) -> int:
    now = datetime.now(timezone.utc)
    due = or_(
        and_(AirtimeOrderEmailOutbox.status == "pending", AirtimeOrderEmailOutbox.next_attempt_at <= now),
        and_(AirtimeOrderEmailOutbox.status == "sending", AirtimeOrderEmailOutbox.locked_until <= now),
    )
    async with async_session() as db:
        query = select(AirtimeOrderEmailOutbox).where(due).order_by(AirtimeOrderEmailOutbox.id).limit(40)
        if outbox_ids is not None:
            if not outbox_ids:
                return 0
            query = query.where(AirtimeOrderEmailOutbox.id.in_(outbox_ids))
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
        row = await db.get(AirtimeOrderEmailOutbox, outbox_id)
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
            recipient = str(settings.AIRTIME_ORDER_EMAIL or "").strip()
            if not recipient:
                raise ValueError("missing recipient")
            amount = Decimal(str(metadata.get("recipient_amount") or transaction.amount)).quantize(Decimal("0.01"))
            paid_amount = Decimal(str(transaction.amount)).quantize(Decimal("0.01"))
            network = html.escape(str(metadata.get("network") or "Unknown"))
            phone = html.escape(str(metadata.get("phone") or metadata.get("phone_number") or metadata.get("beneficiary") or "Unavailable"))
            name = html.escape(str(user.full_name or "CyberCash user"))
            user_email = html.escape(str(user.email or "Unavailable"))
            reference = html.escape(str(metadata.get("reference") or f"AIR-{transaction.id}"))
            created = transaction.timestamp
            created_text = created.strftime("%Y-%m-%d %H:%M UTC") if created else "Unavailable"
            subject = f"Manual airtime order {reference}"
            body = (
                "<h2>Manual airtime order</h2>"
                "<p>The airtime provider reported a failed, refunded order. Please complete this order manually.</p>"
                f"<p><strong>Customer:</strong> {name}<br>"
                f"<strong>Account email:</strong> {user_email}<br>"
                f"<strong>Network:</strong> {network}<br>"
                f"<strong>Recipient number:</strong> {phone}<br>"
                f"<strong>Recipient airtime:</strong> {html.escape(str(transaction.currency or 'GHS'))} {amount:.2f}<br>"
                f"<strong>Amount paid:</strong> {html.escape(str(transaction.currency or 'GHS'))} {paid_amount:.2f}<br>"
                f"<strong>Reference:</strong> {reference}<br>"
                f"<strong>Provider failure:</strong> {html.escape(str(metadata.get('failure_reason') or 'Failed and refunded'))}<br>"
                f"<strong>Order status:</strong> Manual completion required<br>"
                f"<strong>Funding source:</strong> {html.escape(str(metadata.get('funding_source') or 'wallet'))}<br>"
                f"<strong>Submitted:</strong> {html.escape(created_text)}</p>"
                "<p>Complete the airtime order, then update its transaction status through the authorized operations process.</p>"
            )
            result = await send_email(
                subject,
                [recipient],
                body,
                idempotency_key=row.idempotency_key,
            )
        except Exception as exc:
            logger.warning("Airtime order email preparation failed (error_type=%s)", type(exc).__name__)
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


def _retry(row: AirtimeOrderEmailOutbox) -> None:
    delay = min(30 * (2 ** min(max(int(row.attempts or 1) - 1, 0), 10)), _MAX_RETRY_SECONDS)
    row.status = "pending"
    row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    row.locked_until = None
    row.last_error = "email_provider_unavailable"


async def run_airtime_order_email_outbox_worker() -> None:
    logger.info("Airtime order email outbox worker started")
    while True:
        try:
            await process_airtime_order_email_outbox()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Airtime order email worker poll failed (error_type=%s)", type(exc).__name__)
        await asyncio.sleep(_POLL_SECONDS)
