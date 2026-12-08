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
_DELIVERY_CONCURRENCY = 5
_COMPLETED_STATUSES = {"completed", "success", "successful"}
_TRANSFER_TYPES = {"transfer", "transfer_send", "transfer_receive", "transfer_sent", "transfer_received"}


_TRANSACTION_EMAIL_SUBJECTS = {
    "FUNDING": "Deposit successful",
    "AGENT_DEPOSIT": "Agent cash deposit received",
    "AGENT_WITHDRAWAL": "Agent cash withdrawal completed",
    "WITHDRAWAL": "Withdrawal successful",
    "WITHDRAW": "Withdrawal successful",
    "AIRTIME": "Airtime purchase completed",
    "DATA": "Data bundle purchase completed",
    "AGENT_DATA_BUNDLE_SALE": "Data bundle sale completed",
    "ESCROW_CREATE": "Escrow funded",
    "ESCROW_RELEASE": "Escrow released",
    "CARD_SPEND": "Card payment completed",
    "CARD_LOAD": "Card load completed",
    "CARD_WITHDRAW": "Card withdrawal completed",
    "VIRTUAL_CARD_ISSUANCE_FEE": "Virtual card setup completed",
    "BTC_DEPOSIT": "Bitcoin deposit confirmed",
    "BTC_WITHDRAW": "Bitcoin withdrawal processed",
    "LOAN_DISBURSE": "Loan disbursed",
    "LOAN_REPAY": "Loan repayment completed",
    "INVESTMENT_CREATE": "Investment started",
    "INVESTMENT_PAYOUT": "Investment payout completed",
    "MOBILE_MONEY": "Mobile Money withdrawal processed",
    "ESCROW_FEE": "Escrow fee charged",
}


def _transaction_email_presentation(transaction: Transaction, metadata: dict) -> tuple[str, str, str | None]:
    """Keep email receipt labels aligned with each user's actual transaction."""
    tx_type = normalize_transaction_type(transaction.type)
    direction = str(metadata.get("direction") or "").strip().lower()
    transfer_kind = str(metadata.get("transfer_kind") or "").strip().lower()
    agent_float_withdrawal = (
        transfer_kind == "withdraw_to_agent"
        or metadata.get("recipient_must_be_agent") is True
        or str(metadata.get("destination_account") or "").strip().lower() == "agent_float"
    )
    if tx_type == "TRANSFER" and agent_float_withdrawal:
        return ("AGENT_FLOAT_CREDIT", "Agent float credited", None) if direction == "receive" else (
            "WITHDRAWAL", "Withdrawal successful", None
        )
    if tx_type == "TRANSFER":
        return "TRANSFER", ("Transfer received" if direction == "receive" else "Transfer sent"), direction or None

    label = "DATA" if tx_type == "AGENT_DATA_BUNDLE_SALE" else tx_type
    subject = _TRANSACTION_EMAIL_SUBJECTS.get(tx_type)
    if subject:
        return label, subject, direction or None
    readable = " ".join(part.capitalize() for part in tx_type.lower().split("_")) or "Transaction"
    return label, f"{readable} completed", direction or None


def _transaction_email_details(transaction: Transaction, metadata: dict, event_type: str) -> dict[str, str]:
    """Include useful service-specific context while never exposing full card credentials."""
    details: dict[str, str] = {}
    if event_type == "AIRTIME":
        network = metadata.get("network")
        beneficiary = metadata.get("phone") or metadata.get("beneficiary")
        if network:
            details["Network"] = str(network).replace("_", " ").title()
        if beneficiary:
            details["Mobile number"] = str(beneficiary)
    elif event_type == "DATA":
        network = metadata.get("network")
        beneficiary = metadata.get("phone") or metadata.get("beneficiary") or metadata.get("phone_number")
        package = metadata.get("bundle_name") or metadata.get("package_name") or metadata.get("bundle_description")
        if network:
            details["Network"] = str(network).replace("_", " ").title()
        if beneficiary:
            details["Mobile number"] = str(beneficiary)
        if package:
            details["Bundle"] = str(package)
    elif event_type.startswith("LOAN_"):
        if metadata.get("loan_id"):
            details["Loan reference"] = f"LN-{metadata['loan_id']}"
        if metadata.get("repayment_duration"):
            details["Repayment period"] = f"{metadata['repayment_duration']} days"
        if metadata.get("repayment_due_date"):
            details["Due date"] = str(metadata["repayment_due_date"])
    elif event_type.startswith("CARD_") or event_type == "VIRTUAL_CARD_ISSUANCE_FEE":
        card_id = metadata.get("card_id") or metadata.get("virtual_card_id")
        if card_id:
            details["Card"] = f"Virtual card ID {card_id}"
    provider_reference = metadata.get("provider_reference") or metadata.get("order_id")
    if provider_reference:
        details["Provider reference"] = str(provider_reference)
    return details


def _metadata(transaction: Transaction) -> dict:
    try:
        value = json.loads(transaction.metadata_json or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def _is_completed_transition(session: Session, transaction: Transaction) -> bool:
    status = str(transaction.status or "").strip().lower()
    if status not in _COMPLETED_STATUSES:
        return False
    if transaction in session.new:
        return True
    history = inspect(transaction).attrs.status.history
    return history.has_changes() and any(str(value).lower() in _COMPLETED_STATUSES for value in history.added)


def _queue_row(session: Session, transaction: Transaction, user_id: int, event_kind: str) -> None:
    if not transaction.id or not user_id:
        return
    marker = (int(transaction.id), int(user_id), event_kind)
    queued = session.info.setdefault("transaction_email_events_queued", set())
    if marker in queued:
        return
    queued.add(marker)
    suffix = "airtime_processing" if event_kind == "airtime_processing" else "success"
    session.add(
        TransactionEmailOutbox(
            transaction_id=int(transaction.id),
            user_id=int(user_id),
            event_kind=event_kind,
            idempotency_key=f"transaction:{transaction.id}:user:{user_id}:{suffix}",
        )
    )


async def queue_airtime_processing_email(db, transaction: Transaction) -> None:
    """Queue one quick receipt when iData accepts an airtime order for processing."""
    if not transaction.id or not transaction.user_id:
        return
    event_kind = "airtime_processing"
    session = db.sync_session
    marker = (int(transaction.id), int(transaction.user_id), event_kind)
    queued = session.info.setdefault("transaction_email_events_queued", set())
    if marker in queued:
        return
    queued.add(marker)
    values = {
        "transaction_id": int(transaction.id),
        "user_id": int(transaction.user_id),
        "event_kind": event_kind,
        "idempotency_key": f"transaction:{transaction.id}:user:{transaction.user_id}:airtime_processing",
    }
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert

        statement = dialect_insert(TransactionEmailOutbox).values(**values).on_conflict_do_nothing(
            constraint="uq_transaction_email_outbox_event"
        )
        result = await db.execute(statement)
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert

        statement = dialect_insert(TransactionEmailOutbox).values(**values).on_conflict_do_nothing(
            index_elements=["transaction_id", "user_id", "event_kind"]
        )
        result = await db.execute(statement)
    else:
        existing = await db.execute(
            select(TransactionEmailOutbox.id).where(
                TransactionEmailOutbox.transaction_id == int(transaction.id),
                TransactionEmailOutbox.user_id == int(transaction.user_id),
                TransactionEmailOutbox.event_kind == event_kind,
            )
        )
        if existing.first():
            return
        db.add(TransactionEmailOutbox(**values))
        result = None
    if result is None or result.rowcount:
        session.info["transaction_email_outbox_pending"] = True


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
        normalized_type = normalize_transaction_type(transaction.type)
        metadata = _metadata(transaction)
        transfer_kind = str(metadata.get("transfer_kind") or "").strip().lower()
        is_transfer = normalized_type == "TRANSFER" or str(transaction.type or "").strip().lower() in _TRANSFER_TYPES
        # Wallet P2P transactions have a dedicated outbox with richer sender/receiver receipts.
        if is_transfer and transfer_kind in {"wallet_transfer", "withdraw_to_agent"}:
            continue

        _queue_row(session, transaction, int(transaction.user_id), "owner")
        recipient_key = "receiver_id" if metadata.get("receiver_id") is not None else "recipient_id"
        recipient_id = metadata.get(recipient_key)
        if recipient_id is not None:
            try:
                recipient_id = int(recipient_id)
            except (TypeError, ValueError):
                recipient_id = None
        if recipient_id and recipient_id != int(transaction.user_id):
            event_kind = "escrow_release" if normalized_type == "ESCROW_RELEASE" else (
                "escrow_offer" if normalized_type == "ESCROW_CREATE" else "transfer_receive"
            )
            _queue_row(session, transaction, recipient_id, event_kind)
        session.info["transaction_email_outbox_pending"] = True

    for transaction in tuple(session.new) + tuple(session.dirty):
        if not isinstance(transaction, CryptoTransaction) or str(transaction.status or "").strip().lower() != "confirmed":
            continue
        if transaction in session.new:
            is_confirmation = True
        else:
            history = inspect(transaction).attrs.status.history
            is_confirmation = history.has_changes() and any(
                str(value).lower() == "confirmed" for value in history.added
            )
        if str(transaction.type or "").strip().lower() == "deposit" and is_confirmation:
            _queue_crypto_row(session, transaction)
            session.info["transaction_email_outbox_pending"] = True


@event.listens_for(Session, "after_commit")
def _dispatch_transaction_email_outbox(session: Session) -> None:
    if os.environ.get("RUNNING_TESTS") == "true":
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

    def report_result(result: asyncio.Task) -> None:
        try:
            result.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("Transaction email dispatch failed (error_type=%s)", type(exc).__name__)

    task.add_done_callback(report_result)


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

    semaphore = asyncio.Semaphore(_DELIVERY_CONCURRENCY)

    async def deliver_safely(outbox_id: int) -> None:
        async with semaphore:
            try:
                await _deliver_one(outbox_id)
            except Exception as exc:
                # Keep one bad row from aborting the batch and leaving every
                # claimed message locked until the full lease expires.
                logger.warning(
                    "Transaction email outbox delivery failed (outbox_id=%s, error_type=%s)",
                    outbox_id,
                    type(exc).__name__,
                )
                await _release_for_retry(TransactionEmailOutbox, outbox_id)

    await asyncio.gather(*(deliver_safely(outbox_id) for outbox_id in claimed))
    return len(claimed)


async def _process_all_transaction_email_outboxes() -> None:
    await process_transaction_email_outbox()
    await process_crypto_transaction_email_outbox()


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

    semaphore = asyncio.Semaphore(_DELIVERY_CONCURRENCY)

    async def deliver_safely(outbox_id: int) -> None:
        async with semaphore:
            try:
                await _deliver_crypto_one(outbox_id)
            except Exception as exc:
                logger.warning(
                    "Crypto transaction email outbox delivery failed (outbox_id=%s, error_type=%s)",
                    outbox_id,
                    type(exc).__name__,
                )
                await _release_for_retry(CryptoTransactionEmailOutbox, outbox_id)

    await asyncio.gather(*(deliver_safely(outbox_id) for outbox_id in claimed))
    return len(claimed)


async def _release_for_retry(outbox_model, outbox_id: int) -> None:
    """Release a failed delivery claim so the worker can retry promptly."""
    try:
        async with async_session() as db:
            row = await db.get(outbox_model, outbox_id)
            # A provider may have accepted the message before a later database
            # error. Never replace a successfully persisted sent state.
            if row is None or row.status != "sending":
                return
            _schedule_retry(row)
            await db.commit()
    except Exception as exc:
        # If the database itself is unavailable, the claim lease remains the
        # recovery mechanism. Keep this log free of provider and user data.
        logger.warning(
            "Could not release email outbox claim (outbox_id=%s, error_type=%s)",
            outbox_id,
            type(exc).__name__,
        )


async def _deliver_crypto_one(outbox_id: int) -> None:
    async with async_session() as db:
        row = await db.get(CryptoTransactionEmailOutbox, outbox_id)
        if row is None or row.status != "sending":
            return
        transaction = await db.get(CryptoTransaction, row.crypto_transaction_id)
        user = await db.get(User, row.user_id)
        if (
            transaction is None
            or user is None
            or str(transaction.status or "").lower() != "confirmed"
            or str(transaction.type or "").lower() != "deposit"
        ):
            row.status = "failed"
            row.last_error = "transaction_record_unavailable"
            row.locked_until = None
            await db.commit()
            return
        try:
            result = await NotificationService().send_transaction_notification(
                user,
                f"{transaction.coin_type} deposit",
                transaction.amount,
                currency=str(transaction.coin_type or "BTC"),
                subject=f"{transaction.coin_type} deposit successful",
                reference=transaction.transaction_hash or f"CRYPTO-{transaction.id}",
                fee=transaction.fee,
                idempotency_key=row.idempotency_key,
            )
        except Exception as exc:
            logger.warning("Crypto transaction email attempt failed (outbox_id=%s, error_type=%s)", outbox_id, type(exc).__name__)
            _schedule_retry(row)
            await db.commit()
            return

        if isinstance(result, dict) and result.get("status") == "queued":
            row.status = "sent"
            row.sent_at = datetime.now(timezone.utc)
            row.locked_until = None
            row.last_error = None
        else:
            _schedule_retry(row)
        await db.commit()


async def _deliver_one(outbox_id: int) -> None:
    async with async_session() as db:
        row = await db.get(TransactionEmailOutbox, outbox_id)
        if row is None or row.status != "sending":
            return
        transaction = await db.get(Transaction, row.transaction_id)
        user = await db.get(User, row.user_id)
        transaction_status = str(transaction.status or "").lower() if transaction else ""
        if transaction is None or user is None:
            row.status = "failed"
            row.last_error = "transaction_record_unavailable"
            row.locked_until = None
            await db.commit()
            return
        if row.event_kind == "airtime_processing":
            if transaction_status in _COMPLETED_STATUSES:
                # The final-delivery receipt supersedes an older queued processing note.
                row.status = "sent"
                row.sent_at = datetime.now(timezone.utc)
                row.locked_until = None
                row.last_error = None
                await db.commit()
                return
            if transaction_status not in {"pending", "processing"}:
                row.status = "failed"
                row.last_error = "airtime_order_no_longer_processing"
                row.locked_until = None
                await db.commit()
                return
        elif transaction_status not in _COMPLETED_STATUSES:
            row.status = "failed"
            row.last_error = "transaction_record_unavailable"
            row.locked_until = None
            await db.commit()
            return

        data = _metadata(transaction)
        notification_type, subject, direction = _transaction_email_presentation(transaction, data)
        if row.event_kind == "airtime_processing":
            notification_type = "airtime"
            subject = "Airtime order received"
        reference = str(data.get("reference") or transaction.provider_reference or f"TRX-{transaction.id}")
        fee = data.get("transfer_fee", data.get("fee", data.get("transaction_fee")))
        notification = NotificationService()
        try:
            if row.event_kind == "escrow_offer":
                result = await notification.send_to_user(
                    user,
                    f"A new escrow deal is ready for you. Reference: {reference}.",
                    subject="New escrow deal",
                    idempotency_key=row.idempotency_key,
                )
            elif row.event_kind == "escrow_release":
                amount = max(Decimal(str(transaction.amount or 0)) - Decimal(str(fee or 0)), Decimal("0.00"))
                result = await notification.send_transaction_notification(
                    user,
                    "escrow release",
                    amount,
                    currency=str(transaction.currency or "GHS"),
                    subject="Escrow payment released",
                    reference=reference,
                    idempotency_key=row.idempotency_key,
                )
            else:
                result = await notification.send_transaction_notification(
                    user,
                    notification_type,
                    transaction.amount,
                    currency=str(transaction.currency or "GHS"),
                    subject=subject,
                    direction=direction,
                    sender_name=data.get("sender_name"),
                    sender_number=data.get("sender_number") or data.get("sender_wallet_id"),
                    receiver_name=data.get("receiver_name") or data.get("recipient_name"),
                    receiver_number=data.get("receiver_number") or data.get("recipient_number") or data.get("recipient_wallet_id"),
                    fee=fee,
                    reference=reference,
                    details={
                        **_transaction_email_details(transaction, data, notification_type),
                        **({"Order status": "Processing"} if row.event_kind == "airtime_processing" else {}),
                    },
                    **({"status": "processing"} if row.event_kind == "airtime_processing" else {}),
                    idempotency_key=row.idempotency_key,
                )
        except Exception as exc:
            logger.warning("Transaction email attempt failed (outbox_id=%s, error_type=%s)", outbox_id, type(exc).__name__)
            _schedule_retry(row)
            await db.commit()
            return

        if isinstance(result, dict) and result.get("status") == "queued":
            row.status = "sent"
            row.sent_at = datetime.now(timezone.utc)
            row.locked_until = None
            row.last_error = None
        else:
            _schedule_retry(row)
        await db.commit()


def _schedule_retry(row: TransactionEmailOutbox) -> None:
    exponent = min(max(int(row.attempts or 1) - 1, 0), 10)
    row.status = "pending"
    row.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=min(30 * (2**exponent), _MAX_RETRY_SECONDS))
    row.locked_until = None
    row.last_error = "email_provider_unavailable"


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
