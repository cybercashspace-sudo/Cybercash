from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import and_, or_, select

from backend.database import async_session
from backend.models import Transaction, TransferEmailOutbox, User
from backend.services.notification import NotificationService


logger = logging.getLogger(__name__)
_BATCH_SIZE = 40
_LOCK_SECONDS = 120
_POLL_SECONDS = 5
_MAX_RETRY_SECONDS = 6 * 60 * 60
_DELIVERY_CONCURRENCY = 5


def schedule_transfer_email_delivery(outbox_ids: list[int]) -> None:
    """Try queued messages after the HTTP response; the database worker is the fallback."""
    if not outbox_ids:
        return
    task = asyncio.create_task(process_transfer_email_outbox(outbox_ids=outbox_ids))

    def _log_task_result(completed: asyncio.Task) -> None:
        try:
            completed.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Transfer email dispatch failed (error_type=%s)", type(exc).__name__)

    task.add_done_callback(_log_task_result)


async def process_transfer_email_outbox(*, outbox_ids: list[int] | None = None) -> int:
    """Claim due transfer emails once, then send and persist a retry schedule on failure."""
    now = datetime.now(timezone.utc)
    due_condition = or_(
        and_(TransferEmailOutbox.status == "pending", TransferEmailOutbox.next_attempt_at <= now),
        and_(TransferEmailOutbox.status == "sending", TransferEmailOutbox.locked_until <= now),
    )
    async with async_session() as db:
        query = select(TransferEmailOutbox).where(due_condition).order_by(TransferEmailOutbox.id).limit(_BATCH_SIZE)
        if outbox_ids is not None:
            if not outbox_ids:
                return 0
            query = query.where(TransferEmailOutbox.id.in_(outbox_ids))
        rows = (await db.execute(query.with_for_update(skip_locked=True))).scalars().all()
        claimed_ids = [int(row.id) for row in rows]
        for row in rows:
            row.status = "sending"
            row.attempts = int(row.attempts or 0) + 1
            row.locked_until = now + timedelta(seconds=_LOCK_SECONDS)
            row.last_error = None
        if rows:
            await db.commit()

    semaphore = asyncio.Semaphore(_DELIVERY_CONCURRENCY)

    async def _bounded_delivery(outbox_id: int) -> None:
        async with semaphore:
            try:
                await _deliver_one(outbox_id)
            except Exception as exc:
                logger.warning(
                    "Transfer email outbox %s delivery failed (error_type=%s)",
                    outbox_id,
                    type(exc).__name__,
                )

    await asyncio.gather(*(_bounded_delivery(outbox_id) for outbox_id in claimed_ids))
    return len(claimed_ids)


async def _deliver_one(outbox_id: int) -> None:
    async with async_session() as db:
        row = await db.get(TransferEmailOutbox, outbox_id)
        if row is None or row.status != "sending":
            return
        transaction = await db.get(Transaction, row.transaction_id)
        user = await db.get(User, row.user_id)
        if transaction is None or user is None or transaction.status != "completed":
            _mark_permanent_failure(row, "transfer_record_unavailable")
            await db.commit()
            return

        try:
            metadata = json.loads(transaction.metadata_json or "{}")
            if not isinstance(metadata, dict):
                raise ValueError("invalid transfer metadata")
            sender_id = int(metadata["sender_user_id"])
            receiver_id = int(metadata["recipient_user_id"])
            if row.direction not in {"send", "receive"}:
                raise ValueError("invalid direction")
            expected_user_id = sender_id if row.direction == "send" else receiver_id
            if int(user.id) != expected_user_id:
                raise ValueError("outbox user does not match transfer participant")
            sender = await db.get(User, sender_id)
            receiver = await db.get(User, receiver_id)
            if sender is None or receiver is None:
                raise ValueError("transfer participant unavailable")
            amount = Decimal(str(metadata.get("transferred_amount", abs(transaction.amount))))
            fee = Decimal(str(metadata.get("transfer_fee", "0")))
            reference = str(metadata.get("reference") or f"TRX-{transaction.id}")
        except (KeyError, TypeError, ValueError, InvalidOperation, json.JSONDecodeError):
            _mark_permanent_failure(row, "invalid_transfer_record")
            await db.commit()
            logger.warning("Transfer email outbox %s has invalid transaction data", outbox_id)
            return

        subject = "Transfer sent" if row.direction == "send" else "Transfer received"
        try:
            delivery = await NotificationService().send_transaction_notification(
                user,
                "transfer",
                amount,
                currency=str(transaction.currency or "GHS"),
                subject=subject,
                direction=row.direction,
                sender_name=str(sender.full_name or "").strip(),
                sender_number=str(sender.momo_number or sender.phone_number or "").strip(),
                receiver_name=str(receiver.full_name or "").strip(),
                receiver_number=str(receiver.momo_number or receiver.phone_number or "").strip(),
                fee=fee,
                reference=reference,
                idempotency_key=row.idempotency_key,
                occurred_at=transaction.timestamp,
                status="completed",
            )
        except Exception as exc:
            # Release the claim on unexpected transport errors instead of waiting for the lock to expire.
            logger.warning(
                "Transfer email attempt failed (outbox_id=%s, error_type=%s)",
                outbox_id,
                type(exc).__name__,
            )
            _schedule_retry(row)
            await db.commit()
            return
        if isinstance(delivery, dict) and delivery.get("status") == "queued":
            row.status = "sent"
            row.sent_at = datetime.now(timezone.utc)
            row.locked_until = None
            row.last_error = None
        else:
            _schedule_retry(row)
        await db.commit()


def _mark_permanent_failure(row: TransferEmailOutbox, reason: str) -> None:
    row.status = "failed"
    row.locked_until = None
    row.last_error = reason


def _schedule_retry(row: TransferEmailOutbox) -> None:
    delay = min(30 * (2 ** min(max(int(row.attempts or 1) - 1, 0), 10)), _MAX_RETRY_SECONDS)
    row.status = "pending"
    row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    row.locked_until = None
    row.last_error = "email_provider_unavailable"


async def run_transfer_email_outbox_worker() -> None:
    """Poll durable transfer email work; safe for multiple app instances."""
    logger.info("Transfer email outbox worker started")
    while True:
        try:
            await process_transfer_email_outbox()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Transfer email outbox poll failed (error_type=%s)", type(exc).__name__)
        await asyncio.sleep(_POLL_SECONDS)
