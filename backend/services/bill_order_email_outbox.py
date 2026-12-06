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
from backend.models import BillOrderEmailOutbox, Transaction, User


logger = logging.getLogger(__name__)
_POLL_SECONDS = 5
_LOCK_SECONDS = 120
_MAX_RETRY_SECONDS = 6 * 60 * 60


def schedule_bill_order_email(outbox_id: int) -> None:
    """Try delivery after commit; the worker retries if the mail provider is unavailable."""
    task = asyncio.create_task(process_bill_order_email_outbox(outbox_ids=[outbox_id]))

    def report_task(task_result: asyncio.Task) -> None:
        try:
            task_result.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Bill order email dispatch failed (error_type=%s)", type(exc).__name__)

    task.add_done_callback(report_task)


async def process_bill_order_email_outbox(*, outbox_ids: list[int] | None = None) -> int:
    now = datetime.now(timezone.utc)
    due = or_(
        and_(BillOrderEmailOutbox.status == "pending", BillOrderEmailOutbox.next_attempt_at <= now),
        and_(BillOrderEmailOutbox.status == "sending", BillOrderEmailOutbox.locked_until <= now),
    )
    async with async_session() as db:
        query = select(BillOrderEmailOutbox).where(due).order_by(BillOrderEmailOutbox.id).limit(40)
        if outbox_ids is not None:
            if not outbox_ids:
                return 0
            query = query.where(BillOrderEmailOutbox.id.in_(outbox_ids))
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
        row = await db.get(BillOrderEmailOutbox, outbox_id)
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
            recipient = str(settings.BILL_ORDER_EMAIL or "").strip()
            if not recipient:
                raise ValueError("missing recipient")
            amount = Decimal(str(transaction.amount)).quantize(Decimal("0.01"))
            biller = html.escape(str(metadata.get("biller") or "Unknown"))
            account = html.escape(str(metadata.get("account_number") or "Unavailable"))
            reference_note = html.escape(str(metadata.get("reference") or "Not provided"))
            reference_code = html.escape(str(metadata.get("reference_code") or f"BILL-{transaction.id}"))
            customer_name = html.escape(str(user.full_name or "CyberCash user"))
            customer_email = html.escape(str(user.email or "Unavailable"))
            customer_phone = html.escape(str(getattr(user, "momo_number", None) or getattr(user, "phone_number", None) or "Unavailable"))
            created = transaction.timestamp
            created_text = created.strftime("%Y-%m-%d %H:%M UTC") if created else "Unavailable"
            subject = f"Manual bill order {reference_code}"
            body = (
                "<h2>Manual bill order</h2>"
                "<p>A bill request is waiting for manual payment and completion.</p>"
                f"<p><strong>Customer:</strong> {customer_name}<br>"
                f"<strong>Account email:</strong> {customer_email}<br>"
                f"<strong>Customer phone:</strong> {html.escape(customer_phone)}<br>"
                f"<strong>Biller:</strong> {biller}<br>"
                f"<strong>Account or meter:</strong> {account}<br>"
                f"<strong>Amount:</strong> {html.escape(str(transaction.currency or 'GHS'))} {amount:.2f}<br>"
                f"<strong>Customer reference:</strong> {reference_note}<br>"
                f"<strong>Order reference:</strong> {reference_code}<br>"
                "<strong>Status:</strong> Pending manual completion<br>"
                f"<strong>Submitted:</strong> {html.escape(created_text)}</p>"
                "<p>Complete the bill payment, then update the order through the authorized operations process.</p>"
            )
            result = await send_email(
                subject,
                [recipient],
                body,
                idempotency_key=row.idempotency_key,
            )
        except Exception as exc:
            logger.warning("Bill order email preparation failed (error_type=%s)", type(exc).__name__)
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


def _retry(row: BillOrderEmailOutbox) -> None:
    delay = min(30 * (2 ** min(max(int(row.attempts or 1) - 1, 0), 10)), _MAX_RETRY_SECONDS)
    row.status = "pending"
    row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    row.locked_until = None
    row.last_error = "email_provider_unavailable"


async def run_bill_order_email_outbox_worker() -> None:
    logger.info("Bill order email outbox worker started")
    while True:
        try:
            await process_bill_order_email_outbox()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Bill order email worker poll failed (error_type=%s)", type(exc).__name__)
        await asyncio.sleep(_POLL_SECONDS)
