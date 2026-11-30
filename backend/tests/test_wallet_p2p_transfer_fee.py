from decimal import Decimal

from backend.core.security import create_access_token
from backend.core.transaction_types import TransactionType
from backend.models import Transaction, User, UserNotification, Wallet


def _auth_headers(user_id: int) -> dict:
    token = create_access_token(data={"sub": str(user_id)})
    return {"Authorization": f"Bearer {token}"}


def _create_user_with_wallet(
    db_session,
    *,
    email: str,
    phone_number: str,
    balance: float,
) -> User:
    user = User(
        email=email,
        phone_number=phone_number,
        password_hash="hash",
        is_active=True,
        is_verified=True,
        role="user",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    wallet = Wallet(user_id=user.id, currency="GHS", balance=balance)
    db_session.add(wallet)
    db_session.commit()
    return user


def test_p2p_transfer_rejects_amount_below_one_ghs(client, db_session):
    sender = _create_user_with_wallet(
        db_session,
        email="p2p_sender_min@test.com",
        phone_number="0242000001",
        balance=20.0,
    )
    _create_user_with_wallet(
        db_session,
        email="p2p_recipient_min@test.com",
        phone_number="0242000002",
        balance=0.0,
    )

    response = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0242000002",
            "amount": 0.99,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": False,
        },
        headers=_auth_headers(sender.id),
    )

    assert response.status_code == 400
    assert "minimum p2p transfer amount is ghs 1.00" in response.json()["detail"].lower()


def test_p2p_transfer_rejects_non_existent_recipient(client, db_session):
    sender = _create_user_with_wallet(
        db_session,
        email="p2p_sender_missing@test.com",
        phone_number="0242000011",
        balance=20.0,
    )

    response = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0242999999",
            "amount": 5.0,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": False,
        },
        headers=_auth_headers(sender.id),
    )

    assert response.status_code == 404
    assert "recipient user not found" in response.json()["detail"].lower()


def test_p2p_transfer_is_free_under_daily_limit(client, db_session):
    sender = _create_user_with_wallet(
        db_session,
        email="p2p_sender_success@test.com",
        phone_number="0242000021",
        balance=200.0,
    )
    recipient = _create_user_with_wallet(
        db_session,
        email="p2p_recipient_success@test.com",
        phone_number="0242000022",
        balance=0.0,
    )

    response = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0242000022",
            "amount": 10.0,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": False,
        },
        headers=_auth_headers(sender.id),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["recipient_is_agent"] is False
    assert payload["recipient_wallet_id"] == "0242000022"
    assert float(payload["transfer_fee"]) == 0.0
    assert float(payload["transfer_fee_rate"]) == 0.005
    assert float(payload["total_debited"]) == 10.0
    assert float(payload["p2p_daily_free_limit"]) == 100.0
    assert float(payload["p2p_total_sent_today_before"]) == 0.0
    assert float(payload["p2p_free_remaining_before"]) == 100.0
    assert float(payload["p2p_fee_free_amount"]) == 10.0
    assert float(payload["p2p_feeable_amount"]) == 0.0

    sender_wallet = db_session.query(Wallet).filter(Wallet.user_id == sender.id).first()
    recipient_wallet = db_session.query(Wallet).filter(Wallet.user_id == recipient.id).first()
    assert sender_wallet is not None
    assert recipient_wallet is not None
    assert float(sender_wallet.balance) == 190.0
    assert float(recipient_wallet.balance) == 10.0


def test_p2p_transaction_history_shows_sender_and_receiver_names_without_leaking_metadata(
    client, db_session, monkeypatch
):
    email_calls = []

    async def capture_transaction_email(self, user, transaction_type, amount, **kwargs):
        email_calls.append((user.id, transaction_type, amount, kwargs))
        return {"status": "queued", "provider": "email"}

    monkeypatch.setattr(
        "backend.routes.wallet.NotificationService.send_transaction_notification",
        capture_transaction_email,
    )
    sender = _create_user_with_wallet(
        db_session,
        email="p2p_names_sender@test.com",
        phone_number="0242000051",
        balance=50.0,
    )
    sender.full_name = "Sender Example"
    recipient = _create_user_with_wallet(
        db_session,
        email="p2p_names_receiver@test.com",
        phone_number="0242000052",
        balance=0.0,
    )
    recipient.full_name = "Receiver Example"
    db_session.commit()

    transfer = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": recipient.phone_number,
            "amount": 5.0,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": False,
        },
        headers=_auth_headers(sender.id),
    )
    assert transfer.status_code == 200, transfer.text

    sender_history = client.get("/wallet/transactions/me", headers=_auth_headers(sender.id))
    recipient_history = client.get("/wallet/transactions/me", headers=_auth_headers(recipient.id))
    assert sender_history.status_code == recipient_history.status_code == 200
    sent = next(row for row in sender_history.json() if row["type"] == "TRANSFER")
    received = next(row for row in recipient_history.json() if row["type"] == "TRANSFER")

    assert sent["sender_name"] == "Sender Example"
    assert sent["receiver_name"] == "Receiver Example"
    assert sent["sender_number"] == sender.phone_number
    assert sent["receiver_number"] == recipient.phone_number
    assert sent["counterparty_role"] == "Receiver"
    assert sent["description"] == "Sent to Receiver Example"
    assert sent["fee"] == 0.0
    assert sent["reference"] == f"TRX-{sent['id']}"
    assert received["sender_name"] == "Sender Example"
    assert received["receiver_name"] == "Receiver Example"
    assert received["sender_number"] == sender.phone_number
    assert received["receiver_number"] == recipient.phone_number
    assert received["counterparty_role"] == "Sender"
    assert received["description"] == "Received from Sender Example"
    assert received["fee"] == 0.0
    assert received["reference"] == f"TRX-{sent['id']}"
    assert "metadata_json" not in sent and "metadata_json" not in received
    assert "p2p_names_receiver@test.com" not in str(sent)
    assert "p2p_names_sender@test.com" not in str(received)
    sender_notice = (
        db_session.query(UserNotification)
        .filter(UserNotification.user_id == sender.id, UserNotification.transaction_id == sent["id"])
        .one()
    )
    recipient_notice = (
        db_session.query(UserNotification)
        .filter(UserNotification.user_id == recipient.id, UserNotification.transaction_id == received["id"])
        .one()
    )
    assert "to Receiver Example (0242000052)" in sender_notice.message
    assert "from Sender Example (0242000051)" in recipient_notice.message
    assert "@test.com" not in sender_notice.message + recipient_notice.message
    assert len(email_calls) == 2
    email_by_user = {user_id: kwargs for user_id, _kind, _amount, kwargs in email_calls}
    assert set(email_by_user) == {sender.id, recipient.id}
    assert all(kind == "transfer" and amount == Decimal("5.00") for _user_id, kind, amount, _kwargs in email_calls)
    assert email_by_user[sender.id]["sender_name"] == "Sender Example"
    assert email_by_user[sender.id]["sender_number"] == sender.phone_number
    assert email_by_user[sender.id]["receiver_name"] == "Receiver Example"
    assert email_by_user[sender.id]["receiver_number"] == recipient.phone_number
    assert email_by_user[sender.id]["fee"] == Decimal("0.00")
    assert email_by_user[sender.id]["reference"] == f"TRX-{sent['id']}"
    assert email_by_user[sender.id]["direction"] == "send"
    assert email_by_user[sender.id]["subject"] == "Transfer sent"
    assert email_by_user[recipient.id]["sender_name"] == "Sender Example"
    assert email_by_user[recipient.id]["sender_number"] == sender.phone_number
    assert email_by_user[recipient.id]["receiver_name"] == "Receiver Example"
    assert email_by_user[recipient.id]["receiver_number"] == recipient.phone_number
    assert email_by_user[recipient.id]["fee"] == Decimal("0.00")
    assert email_by_user[recipient.id]["reference"] == f"TRX-{sent['id']}"
    assert email_by_user[recipient.id]["direction"] == "receive"
    assert email_by_user[recipient.id]["subject"] == "Transfer received"
    assert email_by_user[sender.id]["idempotency_key"] != email_by_user[recipient.id]["idempotency_key"]


def test_p2p_transfer_idempotency_replays_success_without_duplicate_debit(client, db_session):
    sender = _create_user_with_wallet(
        db_session,
        email="p2p_sender_idempotent@test.com",
        phone_number="0242000041",
        balance=100.0,
    )
    recipient = _create_user_with_wallet(
        db_session,
        email="p2p_recipient_idempotent@test.com",
        phone_number="0242000042",
        balance=0.0,
    )
    headers = {**_auth_headers(sender.id), "Idempotency-Key": "p2p-test-retry-001"}
    body = {
        "recipient_wallet_id": "0242000042",
        "amount": 10.0,
        "currency": "GHS",
        "source_balance": "balance",
        "recipient_must_be_agent": False,
    }

    first = client.post("/wallet/transfer", json=body, headers=headers)
    replay = client.post("/wallet/transfer", json=body, headers=headers)

    assert first.status_code == replay.status_code == 200
    assert replay.json()["transfer_reference"] == first.json()["transfer_reference"]
    sender_wallet = db_session.query(Wallet).filter(Wallet.user_id == sender.id).first()
    recipient_wallet = db_session.query(Wallet).filter(Wallet.user_id == recipient.id).first()
    sender_transfers = (
        db_session.query(Transaction)
        .filter(Transaction.user_id == sender.id, Transaction.type == TransactionType.TRANSFER)
        .count()
    )
    assert float(sender_wallet.balance) == 90.0
    assert float(recipient_wallet.balance) == 10.0
    assert sender_transfers == 1


def test_p2p_transfer_charges_fee_only_above_daily_free_limit(client, db_session):
    sender = _create_user_with_wallet(
        db_session,
        email="p2p_sender_over_limit@test.com",
        phone_number="0242000031",
        balance=200.0,
    )
    recipient = _create_user_with_wallet(
        db_session,
        email="p2p_recipient_over_limit@test.com",
        phone_number="0242000032",
        balance=0.0,
    )

    first = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0242000032",
            "amount": 90.0,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": False,
        },
        headers=_auth_headers(sender.id),
    )
    assert first.status_code == 200
    assert float(first.json()["transfer_fee"]) == 0.0

    second = client.post(
        "/wallet/transfer",
        json={
            "recipient_wallet_id": "0242000032",
            "amount": 20.0,
            "currency": "GHS",
            "source_balance": "balance",
            "recipient_must_be_agent": False,
        },
        headers=_auth_headers(sender.id),
    )

    assert second.status_code == 200
    payload = second.json()
    assert float(payload["transfer_fee"]) == 0.05
    assert float(payload["transfer_fee_rate"]) == 0.005
    assert float(payload["total_debited"]) == 20.05
    assert float(payload["p2p_total_sent_today_before"]) == 90.0
    assert float(payload["p2p_free_remaining_before"]) == 10.0
    assert float(payload["p2p_fee_free_amount"]) == 10.0
    assert float(payload["p2p_feeable_amount"]) == 10.0

    sender_wallet = db_session.query(Wallet).filter(Wallet.user_id == sender.id).first()
    recipient_wallet = db_session.query(Wallet).filter(Wallet.user_id == recipient.id).first()
    assert float(sender_wallet.balance) == 89.95
    assert float(recipient_wallet.balance) == 110.0
