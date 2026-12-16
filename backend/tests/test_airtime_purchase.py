import asyncio
from unittest.mock import AsyncMock, patch

from backend.models import AirtimeOrderEmailOutbox, Transaction, User, Wallet


def _airtime_user(db_session, email="airtime_user@test.com", balance=100.0):
    user = User(email=email, password_hash="hash", is_active=True, is_verified=True, full_name="Airtime Customer")
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    wallet = Wallet(user_id=user.id, balance=balance, currency="GHS")
    db_session.add(wallet)
    db_session.commit()
    from backend.core.security import create_access_token

    return user, wallet, {"Authorization": f"Bearer {create_access_token(data={'sub': str(user.id)})}"}


def test_airtime_purchase_creates_manual_order_and_reserves_funds(client, db_session):
    user, wallet, headers = _airtime_user(db_session)
    headers["Idempotency-Key"] = "airtime-order-001"

    with patch("backend.services.airtime_order_email_outbox.schedule_airtime_order_email") as schedule:
        response = client.post(
            "/api/airtime/purchase",
            json={"network": "MTN", "phone": "0240000000", "amount": 20.0},
            headers=headers,
        )

    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "pending"
    assert data["type"] == "AIRTIME"
    db_session.refresh(wallet)
    assert float(wallet.balance) == 80.0

    transaction = db_session.query(Transaction).filter(Transaction.user_id == user.id).one()
    assert transaction.status == "pending"
    assert transaction.provider is None
    assert transaction.idempotency_key
    assert "manual" in transaction.metadata_json
    job = db_session.query(AirtimeOrderEmailOutbox).filter_by(transaction_id=transaction.id).one()
    assert job.status == "pending"
    schedule.assert_called_once_with(job.id)


def test_airtime_purchase_idempotency_does_not_double_charge_or_email(client, db_session):
    _user, wallet, headers = _airtime_user(db_session, email="airtime_dedupe@test.com")
    headers["Idempotency-Key"] = "airtime-order-same-request"

    with patch("backend.services.airtime_order_email_outbox.schedule_airtime_order_email") as schedule:
        first = client.post(
            "/api/airtime/purchase",
            json={"network": "VODAFONE", "phone": "0201111111", "amount": 12.5},
            headers=headers,
        )
        second = client.post(
            "/api/airtime/purchase",
            json={"network": "VODAFONE", "phone": "0201111111", "amount": 12.5},
            headers=headers,
        )

    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    db_session.refresh(wallet)
    assert float(wallet.balance) == 87.5
    assert db_session.query(Transaction).count() == 1
    assert db_session.query(AirtimeOrderEmailOutbox).count() == 1
    schedule.assert_called_once()


def test_manual_airtime_order_email_is_delivered_once_with_order_details(client, db_session, monkeypatch):
    import backend.core.config as config
    from backend.services.airtime_order_email_outbox import process_airtime_order_email_outbox

    monkeypatch.setattr(config.settings, "AIRTIME_ORDER_EMAIL", "Cybercashspace@gmail.com")
    user, _wallet, headers = _airtime_user(db_session, email="airtime_mail@test.com")
    headers["Idempotency-Key"] = "airtime-order-mail"
    with patch("backend.services.airtime_order_email_outbox.schedule_airtime_order_email"):
        response = client.post(
            "/api/airtime/purchase",
            json={"network": "MTN", "phone": "0240000000", "amount": 14.5},
            headers=headers,
        )
    assert response.status_code == 201
    job = db_session.query(AirtimeOrderEmailOutbox).one()
    send_mock = AsyncMock(return_value={"status": "queued", "provider": "resend"})
    with patch("backend.services.airtime_order_email_outbox.send_email", new=send_mock):
        assert asyncio.run(process_airtime_order_email_outbox(outbox_ids=[job.id])) == 1

    send_mock.assert_awaited_once()
    subject, recipients, body = send_mock.await_args.args
    assert subject == f"Manual airtime order AIR-{response.json()['id']}"
    assert recipients == ["Cybercashspace@gmail.com"]
    assert "Airtime Customer" in body
    assert "airtime_mail@test.com" in body
    assert "0240000000" in body
    assert "GHS 14.50" in body
    assert "Pending manual completion" in body
    assert "pin" not in body.lower()
    assert send_mock.await_args.kwargs["idempotency_key"] == job.idempotency_key
    db_session.refresh(job)
    assert job.status == "sent"


def test_airtime_idempotency_key_cannot_be_reused_for_different_order(client, db_session):
    _user, wallet, headers = _airtime_user(db_session, email="airtime_conflict@test.com")
    headers["Idempotency-Key"] = "airtime-order-conflict"
    with patch("backend.services.airtime_order_email_outbox.schedule_airtime_order_email"):
        first = client.post(
            "/api/airtime/purchase",
            json={"network": "MTN", "phone": "0240000000", "amount": 10.0},
            headers=headers,
        )
        conflict = client.post(
            "/api/airtime/purchase",
            json={"network": "MTN", "phone": "0240000000", "amount": 11.0},
            headers=headers,
        )

    assert first.status_code == 201
    assert conflict.status_code == 409
    db_session.refresh(wallet)
    assert float(wallet.balance) == 90.0


def test_airtime_purchase_insufficient_balance_does_not_create_order(client, db_session):
    user, _wallet, headers = _airtime_user(db_session, email="airtime_low@test.com", balance=5.0)
    response = client.post(
        "/api/airtime/purchase",
        json={"network": "AirtelTigo", "phone": "0272222222", "amount": 20.0},
        headers=headers,
    )
    assert response.status_code == 400
    assert "Insufficient wallet balance" in response.json()["detail"]
    assert db_session.query(Transaction).filter_by(user_id=user.id).count() == 0
    assert db_session.query(AirtimeOrderEmailOutbox).count() == 0


def test_airtime_purchase_rejects_amount_below_one_ghs(client, db_session):
    _user, _wallet, headers = _airtime_user(db_session, email="airtime_min@test.com", balance=10.0)
    response = client.post(
        "/api/airtime/purchase",
        json={"network": "MTN", "phone": "0240000000", "amount": 0.5},
        headers=headers,
    )
    assert response.status_code == 422


def test_legacy_transaction_airtime_route_queues_manual_order(client, db_session):
    user, wallet, headers = _airtime_user(db_session, email="legacy_airtime@test.com")
    headers["Idempotency-Key"] = "legacy-airtime-001"
    with patch("backend.services.airtime_order_email_outbox.schedule_airtime_order_email") as schedule:
        response = client.post(
            "/transactions/airtime",
            json={"network": "MTN", "phone_number": "0240000000", "amount": 15.0},
            headers=headers,
        )
    assert response.status_code == 201
    assert response.json()["status"] == "pending"
    db_session.refresh(wallet)
    assert float(wallet.balance) == 85.0
    transaction = db_session.query(Transaction).filter_by(user_id=user.id).one()
    job = db_session.query(AirtimeOrderEmailOutbox).filter_by(transaction_id=transaction.id).one()
    assert "manual" in transaction.metadata_json
    schedule.assert_called_once_with(job.id)
