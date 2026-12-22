from __future__ import annotations

import asyncio
import html
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select

from backend.core.config import settings
from backend.core.mailer import send_email
from backend.database import async_session
from backend.models import AirtimeCashReviewOutbox, AirtimeCashSale, User

logger = logging.getLogger(__name__)
_POLL_SECONDS = 5
_LOCK_SECONDS = 120
_MAX_RETRY_SECONDS = 6 * 60 * 60


def schedule_airtime_cash_review_email(outbox_id: int) -> None:
    task = asyncio.create_task(process_airtime_cash_review_outbox(outbox_ids=[outbox_id]))

    def report_result(result: asyncio.Task) -> None:
        try:
            result.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Airtime2Cash review email dispatch failed (error_type=%s)", type(exc).__name__)

    task.add_done_callback(report_result)


async def process_airtime_cash_review_outbox(*, outbox_ids: list[int] | None = None) -> int:
    now = datetime.now(timezone.utc)
    due = or_(
        and_(AirtimeCashReviewOutbox.status == "pending", AirtimeCashReviewOutbox.next_attempt_at <= now),
        and_(AirtimeCashReviewOutbox.status == "sending", AirtimeCashReviewOutbox.locked_until <= now),
    )
    async with async_session() as db:
        query = select(AirtimeCashReviewOutbox).where(due).order_by(AirtimeCashReviewOutbox.id).limit(40)
        if outbox_ids is not None:
            if not outbox_ids:
                return 0
            query = query.where(AirtimeCashReviewOutbox.id.in_(outbox_ids))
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


async def ensure_airtime_cash_review_email_job(db, sale: AirtimeCashSale) -> tuple[int, bool]:
    """Create one operations email job after a transfer is actually reported.

    A quote alone is not evidence that airtime was sent. The unique sale_id
    constraint plus the lookup makes repeated confirms and SMS callbacks safe.
    Returns (outbox_id, created).
    """
    result = await db.execute(
        select(AirtimeCashReviewOutbox).where(AirtimeCashReviewOutbox.sale_id == sale.id)
    )
    existing = result.scalars().first()
    if existing is not None:
        return int(existing.id), False

    row = AirtimeCashReviewOutbox(
        sale_id=sale.id,
        idempotency_key=f"airtime-cash:{sale.id}:operations-review",
    )
    db.add(row)
    await db.flush()
    return int(row.id), True


async def _deliver_one(outbox_id: int) -> None:
    async with async_session() as db:
        row = await db.get(AirtimeCashReviewOutbox, outbox_id)
        if row is None or row.status != "sending":
            return
        sale = await db.get(AirtimeCashSale, row.sale_id)
        user = await db.get(User, sale.user_id) if sale else None
        if sale is None or user is None:
            row.status = "failed"
            row.last_error = "order_record_unavailable"
            row.locked_until = None
            await db.commit()
            return

        try:
            recipient = str(settings.AIRTIME_ORDER_EMAIL or "Cybercashspace@gmail.com").strip()
            if not recipient:
                raise ValueError("missing recipient")
            name = html.escape(str(user.full_name or "CyberCash user"))
            email = html.escape(str(user.email or "Unavailable"))
            network = html.escape(str(sale.network or "Unknown"))
            phone = html.escape(str(sale.phone or "Unavailable"))
            merchant_number = html.escape(str(sale.merchant_number or "Unavailable"))
            currency = html.escape(str(sale.currency or "GHS"))
            reference = html.escape(f"A2C-{sale.id}")
            created = sale.created_at
            created_text = created.strftime("%Y-%m-%d %H:%M UTC") if created else "Unavailable"
            subject = f"Airtime2Cash manual review {reference}"
            body = (
                "<h2>Airtime2Cash order requires manual handling</h2>"
                "<p>Verify the incoming airtime and complete the payout manually after confirmation.</p>"
                f"<p><strong>Customer:</strong> {name}<br>"
                f"<strong>Account email:</strong> {email}<br>"
                f"<strong>Network:</strong> {network}<br>"
                f"<strong>Sender number:</strong> {phone}<br>"
                f"<strong>Send airtime to:</strong> {merchant_number}<br>"
                f"<strong>Airtime amount:</strong> {currency} {float(sale.amount):,.2f}<br>"
                f"<strong>Estimated payout:</strong> {currency} {float(sale.payout_amount):,.2f}<br>"
                f"<strong>Reference:</strong> {reference}<br>"
                f"<strong>Current status:</strong> {html.escape(str(sale.status or 'pending')).replace('_', ' ').title()}<br>"
                f"<strong>Order created:</strong> {html.escape(created_text)}</p>"
                "<p>This order is not paid automatically. Please verify receipt and complete the payout through the authorized process.</p>"
            )
            result = await send_email(subject, [recipient], body, idempotency_key=row.idempotency_key)
        except Exception as exc:
            logger.warning("Airtime2Cash email preparation failed (error_type=%s)", type(exc).__name__)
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


def _retry(row: AirtimeCashReviewOutbox) -> None:
    exponent = min(max(int(row.attempts or 1) - 1, 0), 10)
    row.status = "pending"
    row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=min(30 * (2**exponent), _MAX_RETRY_SECONDS))
    row.locked_until = None
    row.last_error = "email_provider_unavailable"


async def run_airtime_cash_review_email_worker() -> None:
    logger.info("Airtime2Cash review email outbox worker started")
    while True:
        try:
            await process_airtime_cash_review_outbox()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Airtime2Cash review email worker poll failed (error_type=%s)", type(exc).__name__)
        await asyncio.sleep(_POLL_SECONDS)

