import asyncio

from backend.core.security import create_access_token
from backend.models import AirtimeCashReviewOutbox, AirtimeCashSale, User


def test_authenticated_user_can_generate_a_persisted_airtime_cash_number(client, db_session, monkeypatch):
    user = User(
        email="airtime-cash-user@example.com",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    headers = {
        "Authorization": f"Bearer {create_access_token(data={'sub': user.email})}",
        "Idempotency-Key": "airtime-cash-quote-test-once",
    }

    from unittest.mock import patch

    from backend.routes import airtime as airtime_routes

    monkeypatch.setattr(
        airtime_routes,
        "AIRTIME_CASH_MERCHANT_NUMBERS",
        {"MTN": "0247689184", "TELECEL": "0500560074", "AIRTELTIGO": "0279000000"},
    )

    with patch("backend.services.airtime_cash_review_outbox.schedule_airtime_cash_review_email") as schedule:
        response = client.post(
            "/api/airtime/cash/quote",
            json={"phone": "0241234567", "network": "MTN", "amount": 20, "currency": "GHS"},
            headers=headers,
        )
        retry_response = client.post(
            "/api/airtime/cash/quote",
            json={"phone": "0241234567", "network": "MTN", "amount": 20, "currency": "GHS"},
            headers=headers,
        )

    assert response.status_code == 201, response.text
    assert retry_response.status_code == 201, retry_response.text
    payload = response.json()
    assert retry_response.json()["sale_id"] == payload["sale_id"]
    assert payload["sale_id"]
    assert payload["merchant_number"]
    assert payload["merchant_number"] == "0247689184"
    assert payload["status"] == "pending"
    assert db_session.query(AirtimeCashSale).filter_by(id=payload["sale_id"], user_id=user.id).count() == 1
    review_job = db_session.query(AirtimeCashReviewOutbox).filter_by(sale_id=payload["sale_id"]).one()
    assert review_job.idempotency_key == f"airtime-cash:{payload['sale_id']}:operations-review"
    schedule.assert_called_once_with(review_job.id)
    assert db_session.query(AirtimeCashSale).filter_by(user_id=user.id).count() == 1


def test_airtime_cash_sms_marks_manual_review_without_starting_payout(client, db_session):
    from unittest.mock import patch

    user = User(email="airtime-cash-sms@example.com", password_hash="test-hash", is_active=True, is_verified=True)
    db_session.add(user)
    db_session.commit()
    sale = AirtimeCashSale(
        user_id=user.id,
        phone="0241234567",
        network="MTN",
        amount=20,
        payout_amount=16,
        payout_rate=0.8,
        currency="GHS",
        status="pending",
        merchant_number="0247689184",
    )
    db_session.add(sale)
    db_session.commit()

    with patch("backend.services.momo.MomoService.initiate_withdrawal") as payout:
        response = client.post(
            "/api/airtime/cash/sms",
            json={"sender": "0241234567", "message": "GHS 20.00 airtime from 0241234567"},
        )

    assert response.status_code == 202, response.text
    db_session.refresh(sale)
    assert sale.status == "manual_review"
    assert sale.paid_at is None
    assert sale.payout_provider is None
    payout.assert_not_called()


def test_airtime_cash_operations_email_retries_from_outbox_once(db_session, monkeypatch):
    from unittest.mock import AsyncMock

    from backend.services.airtime_cash_review_outbox import process_airtime_cash_review_outbox

    monkeypatch.setattr("backend.services.airtime_cash_review_outbox.settings.AIRTIME_ORDER_EMAIL", "Cybercashspace@gmail.com")
    send_mock = AsyncMock(return_value={"status": "queued", "provider": "resend"})
    monkeypatch.setattr("backend.services.airtime_cash_review_outbox.send_email", send_mock)
    user = User(
        email="airtime-cash-review@example.com",
        full_name="Airtime Customer",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    sale = AirtimeCashSale(
        user_id=user.id,
        phone="0241234567",
        network="MTN",
        amount=20,
        payout_amount=16,
        payout_rate=0.8,
        currency="GHS",
        status="pending",
        merchant_number="0247689184",
    )
    db_session.add(sale)
    db_session.commit()
    job = AirtimeCashReviewOutbox(
        sale_id=sale.id,
        idempotency_key=f"airtime-cash:{sale.id}:operations-review",
    )
    db_session.add(job)
    db_session.commit()

    assert asyncio.run(process_airtime_cash_review_outbox(outbox_ids=[job.id])) == 1
    assert asyncio.run(process_airtime_cash_review_outbox(outbox_ids=[job.id])) == 0
    args, kwargs = send_mock.call_args
    assert args[1] == ["Cybercashspace@gmail.com"]
    assert f"A2C-{sale.id}" in args[2]
    assert kwargs["idempotency_key"] == job.idempotency_key


def test_telecel_quote_uses_the_configured_manual_number(client, db_session, monkeypatch):
    user = User(email="airtime-cash-telecel@example.com", password_hash="test-hash", is_active=True, is_verified=True)
    db_session.add(user)
    db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': user.email})}"}

    from unittest.mock import patch
    from backend.routes import airtime as airtime_routes

    monkeypatch.setattr(
        airtime_routes,
        "AIRTIME_CASH_MERCHANT_NUMBERS",
        {"MTN": "0247689184", "TELECEL": "0500560074", "AIRTELTIGO": "0279000000"},
    )

    with patch("backend.services.airtime_cash_review_outbox.schedule_airtime_cash_review_email"):
        response = client.post(
            "/api/airtime/cash/quote",
            json={"phone": "0501234567", "network": "TELECEL", "amount": 20, "currency": "GHS"},
            headers=headers,
        )
    assert response.status_code == 201, response.text
    assert response.json()["merchant_number"] == "0500560074"


def test_airtime_cash_quote_rejects_paused_airteltigo(client, db_session):
    user = User(email="airtime-cash-paused@example.com", password_hash="test-hash", is_active=True, is_verified=True)
    db_session.add(user)
    db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': user.email})}"}

    response = client.post(
        "/api/airtime/cash/quote",
        json={"phone": "0271234567", "network": "AIRTELTIGO", "amount": 20, "currency": "GHS"},
        headers=headers,
    )
    assert response.status_code == 400
    assert "temporarily unavailable" in response.json()["detail"].lower()
    assert db_session.query(AirtimeCashSale).filter_by(user_id=user.id).count() == 0


def test_airtime_cash_quote_rejects_invalid_phone_without_creating_a_sale(client, db_session):
    user = User(
        email="airtime-cash-invalid@example.com",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    headers = {"Authorization": f"Bearer {create_access_token(data={'sub': user.email})}"}

    response = client.post(
        "/api/airtime/cash/quote",
        json={"phone": "123", "network": "MTN", "amount": 20, "currency": "GHS"},
        headers=headers,
    )

    assert response.status_code == 422
    assert db_session.query(AirtimeCashSale).filter_by(user_id=user.id).count() == 0
