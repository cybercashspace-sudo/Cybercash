import asyncio
import json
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
from backend.services.notification import NotificationService
from backend.services.transaction_email_outbox import (
    process_crypto_transaction_email_outbox,
    process_transaction_email_outbox,
)


def _completed_transfer(db_session):
    sender = User(email="sender@example.com", full_name="Sender Person", phone_number="0240000001", password_hash="test")
    receiver = User(email="receiver@example.com", full_name="Receiver Person", phone_number="0240000002", password_hash="test")
    db_session.add_all([sender, receiver])
    db_session.commit()
    sender_wallet = Wallet(user_id=sender.id, balance=0, currency="GHS")
    receiver_wallet = Wallet(user_id=receiver.id, balance=0, currency="GHS")
    db_session.add_all([sender_wallet, receiver_wallet])
    db_session.commit()
    transfer_metadata = {
        "transfer_kind": "wallet_transfer",
        "transferred_amount": "45.00",
        "transfer_fee": "0.25",
        "reference": "TRX-EMAIL-1",
        "sender_name": sender.full_name,
        "sender_number": sender.phone_number,
        "recipient_name": receiver.full_name,
        "recipient_number": receiver.phone_number,
    }
    sent = Transaction(
        user_id=sender.id,
        wallet_id=sender_wallet.id,
        type="TRANSFER",
        amount=-45.25,
        currency="GHS",
        status="completed",
        metadata_json=json.dumps({**transfer_metadata, "direction": "send"}),
    )
    received = Transaction(
        user_id=receiver.id,
        wallet_id=receiver_wallet.id,
        type="TRANSFER",
        amount=45,
        currency="GHS",
        status="completed",
        metadata_json=json.dumps({**transfer_metadata, "direction": "receive"}),
    )
    db_session.add_all([sent, received])
    db_session.commit()
    return sender, receiver, sent, received


def test_completed_transfer_queues_one_email_for_each_party(db_session, monkeypatch):
    sender, receiver, sent, received = _completed_transfer(db_session)
    rows = db_session.query(TransactionEmailOutbox).order_by(TransactionEmailOutbox.id).all()
    assert [(row.transaction_id, row.user_id) for row in rows] == [
        (sent.id, sender.id),
        (received.id, receiver.id),
    ]
    assert rows[0].idempotency_key != rows[1].idempotency_key

    calls = []

    async def queued(_self, user, _transaction_type, _amount, **kwargs):
        calls.append((user.id, kwargs))
        return {"status": "queued", "provider": "resend"}

    monkeypatch.setattr(NotificationService, "send_transaction_notification", queued)
    assert asyncio.run(process_transaction_email_outbox()) == 2
    db_session.expire_all()
    assert {row.status for row in db_session.query(TransactionEmailOutbox).all()} == {"sent"}
    assert {user_id for user_id, _ in calls} == {sender.id, receiver.id}
    by_user = {user_id: kwargs for user_id, kwargs in calls}
    assert by_user[sender.id]["receiver_name"] == receiver.full_name
    assert by_user[sender.id]["receiver_number"] == receiver.phone_number
    assert by_user[receiver.id]["sender_name"] == sender.full_name
    assert by_user[receiver.id]["sender_number"] == sender.phone_number
    for _, kwargs in calls:
        assert kwargs["reference"] == "TRX-EMAIL-1"
        assert kwargs["fee"] == "0.25"
        assert kwargs["idempotency_key"]


def test_notification_retry_is_idempotent_and_eventually_sent(db_session, monkeypatch):
    sender, _, sent, _ = _completed_transfer(db_session)
    row = db_session.query(TransactionEmailOutbox).filter_by(transaction_id=sent.id, user_id=sender.id).one()
    send_mock = AsyncMock(side_effect=[
        {"status": "error", "detail": "temporary provider failure"},
        {"status": "queued", "provider": "resend"},
    ])
    monkeypatch.setattr(NotificationService, "send_transaction_notification", send_mock)

    assert asyncio.run(process_transaction_email_outbox(outbox_ids=[row.id])) == 1
    db_session.refresh(row)
    assert row.status == "pending"
    row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    assert asyncio.run(process_transaction_email_outbox(outbox_ids=[row.id])) == 1
    assert asyncio.run(process_transaction_email_outbox(outbox_ids=[row.id])) == 0
    db_session.refresh(row)
    assert row.status == "sent"
    assert send_mock.await_count == 2
    assert send_mock.await_args.kwargs["idempotency_key"] == row.idempotency_key


def test_missing_account_email_is_stopped_without_retries(db_session, monkeypatch):
    sender, _, sent, _ = _completed_transfer(db_session)
    sender.email = None
    db_session.commit()
    row = db_session.query(TransactionEmailOutbox).filter_by(transaction_id=sent.id, user_id=sender.id).one()

    send_mock = AsyncMock(return_value={
        "status": "error",
        "detail": "A valid account email is required for notifications.",
    })
    monkeypatch.setattr(NotificationService, "send_transaction_notification", send_mock)
    assert asyncio.run(process_transaction_email_outbox(outbox_ids=[row.id])) == 1
    db_session.refresh(row)
    assert row.status == "failed"
    assert row.last_error == "account_email_missing"
    assert asyncio.run(process_transaction_email_outbox(outbox_ids=[row.id])) == 0


def test_transaction_email_contains_safe_party_fee_and_reference_details(monkeypatch):
    captured = {}

    async def capture_email(subject, recipients, body, **kwargs):
        captured.update(subject=subject, recipients=recipients, body=body, **kwargs)
        return {"status": "queued", "provider": "resend"}

    monkeypatch.setattr("backend.services.notification.send_email", capture_email)
    user = User(id=8, email="receiver@example.com")
    result = asyncio.run(
        NotificationService().send_transaction_notification(
            user,
            "transfer",
            "45.00",
            direction="receive",
            sender_name="Sender <script>",
            sender_number="0240000001",
            receiver_name="Receiver",
            receiver_number="0240000002",
            fee="0.25",
            reference="TRX-EMAIL-1",
            idempotency_key="notification:test:8",
        )
    )

    assert result["status"] == "queued"
    assert captured["recipients"] == ["receiver@example.com"]
    assert "GHS 45.00" in captured["body"]
    assert "Sender &lt;script&gt; (0240000001)" in captured["body"]
    assert "Receiver: Receiver (0240000002)" in captured["body"]
    assert "Fee: GHS 0.25" in captured["body"]
    assert "Reference: TRX-EMAIL-1" in captured["body"]
    assert "<script>" not in captured["body"]
    assert captured["idempotency_key"] == "notification:test:8"


def test_confirmed_crypto_deposit_is_queued_and_emailed(db_session, monkeypatch):
    user = User(email="crypto@example.com", full_name="Crypto Customer", password_hash="test")
    db_session.add(user)
    db_session.commit()
    transaction = CryptoTransaction(
        user_id=user.id,
        coin_type="BTC",
        type="deposit",
        amount=0.002,
        transaction_hash="btc-hash-safe-ref",
        status="pending",
    )
    db_session.add(transaction)
    db_session.commit()
    assert db_session.query(CryptoTransactionEmailOutbox).filter_by(crypto_transaction_id=transaction.id).count() == 0

    transaction.status = "confirmed"
    db_session.commit()
    row = db_session.query(CryptoTransactionEmailOutbox).filter_by(
        crypto_transaction_id=transaction.id, user_id=user.id
    ).one()
    send_mock = AsyncMock(return_value={"status": "queued", "provider": "resend"})
    monkeypatch.setattr(NotificationService, "send_transaction_notification", send_mock)

    assert asyncio.run(process_crypto_transaction_email_outbox(outbox_ids=[row.id])) == 1
    db_session.refresh(row)
    assert row.status == "sent"
    assert send_mock.await_args.kwargs["currency"] == "BTC"
    assert send_mock.await_args.kwargs["reference"] == "btc-hash-safe-ref"
    assert send_mock.await_args.kwargs["idempotency_key"] == row.idempotency_key
