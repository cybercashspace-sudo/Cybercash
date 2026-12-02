from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import and_, event, inspect, or_, select
from sqlalchemy.orm import Session

from backend.core.transaction_types import normalize_transaction_type
from backend.database import async_session
from backend.models import (
    CryptoTransaction,
    CryptoTransactionEmailOutbox,
    Transaction,
    TransactionEmailOutbox,
    User,
)
from backend.services.notification import NotificationService

logger = logging.getLogger(__name__)
_POLL_SECONDS = 5
_LOCK_SECONDS = 120
_MAX_RETRY_SECONDS = 6 * 60 * 60
_COMPLETED_STATUSES = {"completed", "success", "successful"}


def _is_test_runtime() -> bool:
    return str(os.environ.get("RUNNING_TESTS", "")).strip().lower() in {"true", "1", "yes"} or bool(
        os.environ.get("PYTEST_CURRENT_TEST")
    )


def _metadata(transaction: Transaction) -> dict:
    try:
        value = json.loads(transaction.metadata_json or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _is_completed_transition(session: Session, transaction: Transaction) -> bool:
    if str(transaction.status or "").strip().lower() not in _COMPLETED_STATUSES:
        return False
    if transaction in session.new:
        return True
    history = inspect(transaction).attrs.status.history
    return history.has_changes() and any(str(value).lower() in _COMPLETED_STATUSES for value in history.added)


def _queue_row(session: Session, transaction: Transaction, user_id: int, event_kind: str) -> None:
    if not transaction.id or not user_id:
        return
    key = (int(transaction.id), int(user_id), event_kind)
    queued = session.info.setdefault("transaction_email_events_queued", set())
    if key in queued:
        return
    queued.add(key)
    session.add(
        TransactionEmailOutbox(
            transaction_id=int(transaction.id),
            user_id=int(user_id),
            event_kind=event_kind,
            idempotency_key=f"transaction:{transaction.id}:user:{user_id}:success",
        )
    )


def _queue_crypto_row(session: Session, transaction: CryptoTransaction) -> None:
    if not transaction.id or not transaction.user_id:
        return
    marker = ("crypto", int(transaction.id), int(transaction.user_id))
    queued = session.info.setdefault("transaction_email_events_queued", set())
    if marker in queued:
        return
    queued.add(marker)
    session.add(
        CryptoTransactionEmailOutbox(
            crypto_transaction_id=int(transaction.id),
            user_id=int(transaction.user_id),
            idempotency_key=f"crypto-deposit:{transaction.id}:user:{transaction.user_id}:success",
        )
    )


@event.listens_for(Session, "after_flush")
def _enqueue_completed_transaction_emails(session: Session, _flush_context) -> None:
    for transaction in tuple(session.new) + tuple(session.dirty):
        if not isinstance(transaction, Transaction) or not _is_completed_transition(session, transaction):
            continue
        metadata = _metadata(transaction)
        _queue_row(session, transaction, int(transaction.user_id), "owner")
        # Non-P2P transactions such as escrow may carry a separate recipient.
        recipient_id = metadata.get("receiver_id", metadata.get("recipient_id"))
        try:
            recipient_id = int(recipient_id) if recipient_id is not None else None
        except (TypeError, ValueError):
            recipient_id = None
        if recipient_id and recipient_id != int(transaction.user_id):
            _queue_row(session, transaction, recipient_id, "recipient")
        session.info["transaction_email_outbox_pending"] = True
    for transaction in tuple(session.new) + tuple(session.dirty):
        if not isinstance(transaction, CryptoTransaction) or str(transaction.type or "").strip().lower() != "deposit":
            continue
        if str(transaction.status or "").strip().lower() != "confirmed":
            continue
        if transaction not in session.new:
            history = inspect(transaction).attrs.status.history
            if not history.has_changes() or not any(str(value).lower() == "confirmed" for value in history.added):
                continue
        _queue_crypto_row(session, transaction)
        session.info["transaction_email_outbox_pending"] = True


@event.listens_for(Session, "after_commit")
def _dispatch_transaction_email_outbox(session: Session) -> None:
    if _is_test_runtime():
        session.info.pop("transaction_email_outbox_pending", None)
        session.info.pop("transaction_email_events_queued", None)
        return
    if not session.info.pop("transaction_email_outbox_pending", False):
        session.info.pop("transaction_email_events_queued", None)
        return
    session.info.pop("transaction_email_events_queued", None)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_process_all_transaction_email_outboxes())

    def _report(completed: asyncio.Task) -> None:
        try:
            completed.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Transaction email dispatch failed (error_type=%s)", type(exc).__name__)

    task.add_done_callback(_report)


@event.listens_for(Session, "after_rollback")
def _clear_transaction_email_tracking(session: Session) -> None:
    session.info.pop("transaction_email_outbox_pending", None)
    session.info.pop("transaction_email_events_queued", None)


async def process_transaction_email_outbox(*, outbox_ids: list[int] | None = None) -> int:
    now = datetime.now(timezone.utc)
    due = or_(
        and_(TransactionEmailOutbox.status == "pending", TransactionEmailOutbox.next_attempt_at <= now),
        and_(TransactionEmailOutbox.status == "sending", TransactionEmailOutbox.locked_until <= now),
    )
    async with async_session() as db:
        query = select(TransactionEmailOutbox).where(due).order_by(TransactionEmailOutbox.id).limit(40)
        if outbox_ids is not None:
            if not outbox_ids:
                return 0
            query = query.where(TransactionEmailOutbox.id.in_(outbox_ids))
        rows = (await db.execute(query.with_for_update(skip_locked=True))).scalars().all()
        claimed = [int(row.id) for row in rows]
        for row in rows:
            row.status = "sending"
            row.attempts = int(row.attempts or 0) + 1
            row.locked_until = now + timedelta(seconds=_LOCK_SECONDS)
            row.last_error = None
        if rows:
            await db.commit()

    semaphore = asyncio.Semaphore(5)

    async def _deliver_safely(outbox_id: int) -> None:
        async with semaphore:
            try:
                await _deliver_one(outbox_id)
            except Exception as exc:
                logger.warning(
                    "Transaction email delivery failed (outbox_id=%s, error_type=%s)",
                    outbox_id,
                    type(exc).__name__,
                )
                await _release_for_retry(TransactionEmailOutbox, outbox_id)

    await asyncio.gather(*(_deliver_safely(outbox_id) for outbox_id in claimed))
    return len(claimed)


async def _deliver_one(outbox_id: int) -> None:
    async with async_session() as db:
        row = await db.get(TransactionEmailOutbox, outbox_id)
        if row is None or row.status != "sending":
            return
        transaction = await db.get(Transaction, row.transaction_id)
        user = await db.get(User, row.user_id)
        if transaction is None or user is None or str(transaction.status or "").lower() not in _COMPLETED_STATUSES:
            row.status = "failed"
            row.last_error = "transaction_record_unavailable"
            row.locked_until = None
            await db.commit()
            return

        metadata = _metadata(transaction)
        try:
            tx_type = normalize_transaction_type(transaction.type)
            amount = Decimal(str(metadata.get("transferred_amount", abs(transaction.amount))))
            fee = metadata.get("transfer_fee", metadata.get("fee", metadata.get("transaction_fee")))
            if tx_type == "TRANSFER":
                subject = "Transfer received" if str(metadata.get("direction") or "").lower() == "receive" else "Transfer sent"
            else:
                subject = "Deposit successful" if tx_type in {"FUNDING", "AGENT_DEPOSIT"} else "Transaction completed"
            result = await NotificationService().send_transaction_notification(
                user,
                tx_type,
                amount,
                currency=str(transaction.currency or "GHS"),
                subject=subject,
                direction=str(metadata.get("direction") or "") or None,
                sender_name=metadata.get("sender_name"),
                sender_number=metadata.get("sender_number") or metadata.get("sender_wallet_id"),
                receiver_name=metadata.get("receiver_name") or metadata.get("recipient_name"),
                receiver_number=metadata.get("receiver_number") or metadata.get("recipient_number") or metadata.get("recipient_wallet_id"),
                fee=fee,
                reference=str(metadata.get("reference") or transaction.provider_reference or f"TRX-{transaction.id}"),
                idempotency_key=row.idempotency_key,
            )
        except (InvalidOperation, ValueError, TypeError):
            result = {"status": "error", "detail": "Invalid transaction notification data."}

        if isinstance(result, dict) and result.get("status") == "queued":
            row.status = "sent"
            row.sent_at = datetime.now(timezone.utc)
            row.locked_until = None
            row.last_error = None
        elif isinstance(result, dict) and result.get("detail") == "A valid account email is required for notifications.":
            # No safe recipient exists. Stop retrying rather than route private
            # transaction data to an unrelated address or spin forever.
            row.status = "failed"
            row.last_error = "account_email_missing"
            row.locked_until = None
            logger.warning("Transaction email needs an account email (outbox_id=%s, user_id=%s)", outbox_id, row.user_id)
        else:
            _schedule_retry(row)
        await db.commit()


def _schedule_retry(row: TransactionEmailOutbox | CryptoTransactionEmailOutbox) -> None:
    exponent = min(max(int(row.attempts or 1) - 1, 0), 10)
    delay = min(30 * (2**exponent), _MAX_RETRY_SECONDS)
    row.status = "pending"
    row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    row.locked_until = None
    row.last_error = "email_provider_unavailable"


async def process_crypto_transaction_email_outbox(*, outbox_ids: list[int] | None = None) -> int:
    now = datetime.now(timezone.utc)
    due = or_(
        and_(CryptoTransactionEmailOutbox.status == "pending", CryptoTransactionEmailOutbox.next_attempt_at <= now),
        and_(CryptoTransactionEmailOutbox.status == "sending", CryptoTransactionEmailOutbox.locked_until <= now),
    )
    async with async_session() as db:
        query = select(CryptoTransactionEmailOutbox).where(due).order_by(CryptoTransactionEmailOutbox.id).limit(40)
        if outbox_ids is not None:
            if not outbox_ids:
                return 0
            query = query.where(CryptoTransactionEmailOutbox.id.in_(outbox_ids))
        rows = (await db.execute(query.with_for_update(skip_locked=True))).scalars().all()
        claimed = [int(row.id) for row in rows]
        for row in rows:
            row.status = "sending"
            row.attempts = int(row.attempts or 0) + 1
            row.locked_until = now + timedelta(seconds=_LOCK_SECONDS)
            row.last_error = None
        if rows:
            await db.commit()

    semaphore = asyncio.Semaphore(5)

    async def _bounded_delivery(outbox_id: int) -> None:
        async with semaphore:
            await _deliver_crypto_safely(outbox_id)

    await asyncio.gather(*(_bounded_delivery(outbox_id) for outbox_id in claimed))
    return len(claimed)


async def _deliver_crypto_safely(outbox_id: int) -> None:
    try:
        await _deliver_crypto_one(outbox_id)
    except Exception as exc:
        logger.warning(
            "Crypto transaction email delivery failed (outbox_id=%s, error_type=%s)",
            outbox_id,
            type(exc).__name__,
        )
        await _release_for_retry(CryptoTransactionEmailOutbox, outbox_id)


async def _deliver_crypto_one(outbox_id: int) -> None:
    async with async_session() as db:
        row = await db.get(CryptoTransactionEmailOutbox, outbox_id)
        if row is None or row.status != "sending":
            return
        transaction = await db.get(CryptoTransaction, row.crypto_transaction_id)
        user = await db.get(User, row.user_id)
        if transaction is None or user is None or str(transaction.status or "").lower() != "confirmed":
            row.status = "failed"
            row.last_error = "transaction_record_unavailable"
            row.locked_until = None
            await db.commit()
            return

        result = await NotificationService().send_transaction_notification(
            user,
            "crypto deposit",
            transaction.amount,
            currency=str(transaction.coin_type or "CRYPTO"),
            subject=f"{str(transaction.coin_type or 'Crypto').upper()} deposit confirmed",
            reference=str(transaction.transaction_hash or f"CRYPTO-{transaction.id}"),
            idempotency_key=row.idempotency_key,
        )
        if isinstance(result, dict) and result.get("status") == "queued":
            row.status = "sent"
            row.sent_at = datetime.now(timezone.utc)
            row.locked_until = None
            row.last_error = None
        elif isinstance(result, dict) and result.get("detail") == "A valid account email is required for notifications.":
            row.status = "failed"
            row.last_error = "account_email_missing"
            row.locked_until = None
            logger.warning("Crypto email needs an account email (outbox_id=%s, user_id=%s)", outbox_id, row.user_id)
        else:
            _schedule_retry(row)
        await db.commit()


async def _release_for_retry(model, outbox_id: int) -> None:
    async with async_session() as db:
        row = await db.get(model, outbox_id)
        if row is not None and row.status == "sending":
            _schedule_retry(row)
            await db.commit()


async def _process_all_transaction_email_outboxes() -> None:
    await process_transaction_email_outbox()
    await process_crypto_transaction_email_outbox()


async def run_transaction_email_outbox_worker() -> None:
    logger.info("Transaction email outbox worker started")
    while True:
        try:
            await _process_all_transaction_email_outboxes()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Transaction email outbox poll failed (error_type=%s)", type(exc).__name__)
        await asyncio.sleep(_POLL_SECONDS)
