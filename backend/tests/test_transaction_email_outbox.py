import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

from backend.models import (
    CryptoTransaction,
    CryptoTransactionEmailOutbox,
    Transaction,
    TransactionEmailOutbox,
    User,
    Wallet,
)
from backend.services.transaction_email_outbox import (
    process_crypto_transaction_email_outbox,
    process_transaction_email_outbox,
    _transaction_email_presentation,
)


def test_completed_transaction_is_queued_and_email_retries_once(db_session, monkeypatch):
    user = User(
        email="transaction-outbox@example.com",
        full_name="Transaction Customer",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, balance=0, currency="GHS")
    db_session.add(wallet)
    db_session.commit()
    transaction = Transaction(
        user_id=user.id,
        wallet_id=wallet.id,
        type="deposit",
        entry_type="credit",
        amount=25,
        currency="GHS",
        status="pending",
        provider_reference="DEP-OUTBOX-25",
        metadata_json='{"reference":"DEP-OUTBOX-25"}',
    )
    db_session.add(transaction)
    db_session.commit()
    assert db_session.query(TransactionEmailOutbox).filter_by(transaction_id=transaction.id).count() == 0

    transaction.status = "completed"
    db_session.commit()
    job = db_session.query(TransactionEmailOutbox).filter_by(transaction_id=transaction.id, user_id=user.id).one()

    send_mock = AsyncMock(
        side_effect=[
            {"status": "error", "detail": "temporary provider failure"},
            {"status": "queued", "provider": "resend"},
        ]
    )
    monkeypatch.setattr(
        "backend.services.transaction_email_outbox.NotificationService.send_transaction_notification",
        send_mock,
    )

    assert asyncio.run(process_transaction_email_outbox(outbox_ids=[job.id])) == 1
    db_session.refresh(job)
    assert job.status == "pending"
    job.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()

    assert asyncio.run(process_transaction_email_outbox(outbox_ids=[job.id])) == 1
    assert asyncio.run(process_transaction_email_outbox(outbox_ids=[job.id])) == 0
    db_session.refresh(job)
    assert job.status == "sent"
    assert send_mock.await_count == 2
    _, kwargs = send_mock.await_args
    assert kwargs["reference"] == "DEP-OUTBOX-25"
    assert kwargs["idempotency_key"] == f"transaction:{transaction.id}:user:{user.id}:success"


def test_unexpected_delivery_error_releases_claim_for_retry(db_session, monkeypatch):
    user = User(
        email="transaction-recovery@example.com",
        full_name="Recovery Customer",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, balance=0, currency="GHS")
    db_session.add(wallet)
    db_session.commit()
    transaction = Transaction(
        user_id=user.id,
        wallet_id=wallet.id,
        type="deposit",
        entry_type="credit",
        amount=10,
        currency="GHS",
        status="completed",
    )
    db_session.add(transaction)
    db_session.commit()
    job = db_session.query(TransactionEmailOutbox).filter_by(transaction_id=transaction.id).one()

    async def fail_before_delivery(_outbox_id):
        raise RuntimeError("temporary processing error")

    monkeypatch.setattr("backend.services.transaction_email_outbox._deliver_one", fail_before_delivery)

    assert asyncio.run(process_transaction_email_outbox(outbox_ids=[job.id])) == 1
    db_session.refresh(job)
    assert job.status == "pending"
    assert job.locked_until is None
    assert job.attempts == 1
    retry_at = job.next_attempt_at
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    assert retry_at > datetime.now(timezone.utc)


def test_wallet_p2p_transaction_uses_only_dedicated_transfer_outbox(db_session):
    user = User(
        email="p2p-outbox@example.com",
        full_name="P2P Customer",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, balance=0, currency="GHS")
    db_session.add(wallet)
    db_session.commit()
    transaction = Transaction(
        user_id=user.id,
        wallet_id=wallet.id,
        type="TRANSFER",
        entry_type="debit",
        amount=-10,
        currency="GHS",
        status="completed",
        metadata_json='{"transfer_kind":"wallet_transfer","direction":"send"}',
    )
    db_session.add(transaction)
    db_session.commit()

    assert db_session.query(TransactionEmailOutbox).filter_by(transaction_id=transaction.id).count() == 0


def test_confirmed_crypto_deposit_uses_durable_email_outbox(db_session, monkeypatch):
    user = User(
        email="crypto-outbox@example.com",
        full_name="Crypto Customer",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    transaction = CryptoTransaction(
        user_id=user.id,
        coin_type="BTC",
        type="deposit",
        amount=0.002,
        transaction_hash="crypto-outbox-reference",
        status="pending",
    )
    db_session.add(transaction)
    db_session.commit()
    assert db_session.query(CryptoTransactionEmailOutbox).filter_by(crypto_transaction_id=transaction.id).count() == 0

    transaction.status = "confirmed"
    db_session.commit()
    job = db_session.query(CryptoTransactionEmailOutbox).filter_by(crypto_transaction_id=transaction.id).one()
    send_mock = AsyncMock(return_value={"status": "queued", "provider": "resend"})
    monkeypatch.setattr(
        "backend.services.transaction_email_outbox.NotificationService.send_transaction_notification",
        send_mock,
    )

    assert asyncio.run(process_crypto_transaction_email_outbox(outbox_ids=[job.id])) == 1
    db_session.refresh(job)
    assert job.status == "sent"
    _, kwargs = send_mock.await_args
    assert kwargs["reference"] == "crypto-outbox-reference"
    assert kwargs["idempotency_key"] == f"crypto-deposit:{transaction.id}:user:{user.id}:success"


def test_transaction_receipt_subjects_match_service_and_never_mislabel_withdrawal():
    from types import SimpleNamespace

    cases = [
        ("withdrawal", "Withdrawal successful", "WITHDRAWAL"),
        ("AIRTIME_PURCHASE", "Airtime purchase completed", "AIRTIME"),
        ("DATA_PURCHASE", "Data bundle purchase completed", "DATA"),
        ("LOAN_DISBURSEMENT", "Loan disbursed", "LOAN_DISBURSE"),
        ("VIRTUAL_CARD_LOAD", "Card load completed", "CARD_LOAD"),
    ]
    for tx_type, expected_subject, expected_label in cases:
        label, subject, _direction = _transaction_email_presentation(
            SimpleNamespace(type=tx_type),
            {},
        )
        assert label == expected_label
        assert subject == expected_subject



def test_pending_airtime_processing_email_is_sent_with_accurate_status(db_session, monkeypatch):
    user = User(
        email="airtime-processing@example.com",
        full_name="Airtime Customer",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, balance=0, currency="GHS")
    db_session.add(wallet)
    db_session.commit()
    transaction = Transaction(
        user_id=user.id,
        wallet_id=wallet.id,
        type="AIRTIME",
        entry_type="debit",
        amount=10,
        currency="GHS",
        status="pending",
        provider_reference="ANT-PENDING-123",
        metadata_json='{"network":"mtn","phone":"0240000000","reference":"ANT-PENDING-123"}',
    )
    db_session.add(transaction)
    db_session.commit()
    job = TransactionEmailOutbox(
        transaction_id=transaction.id,
        user_id=user.id,
        event_kind="airtime_processing",
        idempotency_key=f"transaction:{transaction.id}:user:{user.id}:airtime_processing",
    )
    db_session.add(job)
    db_session.commit()

    send_mock = AsyncMock(return_value={"status": "queued", "provider": "resend"})
    monkeypatch.setattr(
        "backend.services.transaction_email_outbox.NotificationService.send_transaction_notification",
        send_mock,
    )

    assert asyncio.run(process_transaction_email_outbox(outbox_ids=[job.id])) == 1
    db_session.refresh(job)
    assert job.status == "sent"
    _, kwargs = send_mock.await_args
    assert kwargs["subject"] == "Airtime order received"
    assert kwargs["status"] == "processing"
    assert kwargs["details"]["Order status"] == "Processing"
    assert kwargs["reference"] == "ANT-PENDING-123"
    assert kwargs["idempotency_key"] == job.idempotency_key



def test_airtime_processing_receipt_enqueue_is_idempotent_across_sessions(db_session):
    from backend.services.transaction_email_outbox import queue_airtime_processing_email

    user = User(
        email="airtime-idempotency@example.com",
        full_name="Airtime Customer",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    wallet = Wallet(user_id=user.id, balance=0, currency="GHS")
    db_session.add(wallet)
    db_session.commit()
    transaction = Transaction(
        user_id=user.id,
        wallet_id=wallet.id,
        type="AIRTIME",
        entry_type="debit",
        amount=5,
        currency="GHS",
        status="pending",
        metadata_json='{"network":"telecel","phone":"0500000000"}',
    )
    db_session.add(transaction)
    db_session.commit()

    queue_airtime_processing_email(db_session, transaction)
    db_session.commit()
    queue_airtime_processing_email(db_session, transaction)
    db_session.commit()

    assert db_session.query(TransactionEmailOutbox).filter_by(
        transaction_id=transaction.id,
        user_id=user.id,
        event_kind="airtime_processing",
    ).count() == 1
