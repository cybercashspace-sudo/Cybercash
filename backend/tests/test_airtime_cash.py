import asyncio
from unittest.mock import patch

from backend.core.security import create_access_token
from backend.models import AirtimeCashReviewOutbox, AirtimeCashSale, User


def _auth_headers(user, **extra):
    return {
        "Authorization": f"Bearer {create_access_token(data={'sub': user.email})}",
        **extra,
    }


def test_airtime_cash_emails_operations_only_after_transfer_confirmation(client, db_session, monkeypatch):
    user = User(
        email="airtime-cash-user@example.com",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
    )
    db_session.add(user)
    db_session.commit()
    headers = _auth_headers(user, **{"Idempotency-Key": "airtime-cash-quote-test-once"})

    from backend.routes import airtime as airtime_routes

    monkeypatch.setattr(
        airtime_routes,
        "AIRTIME_CASH_MERCHANT_NUMBERS",
        {"MTN": "0247689184", "TELECEL": "0500560074", "AIRTELTIGO": "0279000000"},
    )

    with patch("backend.services.airtime_cash_review_outbox.schedule_airtime_cash_review_email") as schedule, patch(
        "backend.services.notification.NotificationService.send_to_user"
    ):
        quote = client.post(
            "/api/airtime/cash/quote",
            json={"phone": "0241234567", "network": "MTN", "amount": 20, "currency": "GHS"},
            headers=headers,
        )
        quote_retry = client.post(
            "/api/airtime/cash/quote",
            json={"phone": "0241234567", "network": "MTN", "amount": 20, "currency": "GHS"},
            headers=headers,
        )

        assert quote.status_code == 201, quote.text
        assert quote_retry.status_code == 201, quote_retry.text
        quote_data = quote.json()
        assert quote_retry.json()["sale_id"] == quote_data["sale_id"]
        assert quote_data["merchant_number"] == "0247689184"
        assert quote_data["status"] == "pending"
        assert db_session.query(AirtimeCashSale).filter_by(id=quote_data["sale_id"], user_id=user.id).count() == 1
        assert db_session.query(AirtimeCashReviewOutbox).filter_by(sale_id=quote_data["sale_id"]).count() == 0
        schedule.assert_not_called()

        confirmed = client.post(
            "/api/airtime/cash/confirm",
            json={"sale_id": quote_data["sale_id"]},
            headers=headers,
        )
        duplicate_confirm = client.post(
            "/api/airtime/cash/confirm",
            json={"sale_id": quote_data["sale_id"]},
            headers=headers,
        )

    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "manual_review"
    assert duplicate_confirm.status_code == 200, duplicate_confirm.text
    review_job = db_session.query(AirtimeCashReviewOutbox).filter_by(sale_id=quote_data["sale_id"]).one()
    assert review_job.idempotency_key == f"airtime-cash:{quote_data['sale_id']}:operations-review"
    assert schedule.call_count == 1
    schedule.assert_called_once_with(review_job.id)


def test_airtime_cash_sms_marks_manual_review_and_queues_operations_email(client, db_session):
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

    with patch("backend.services.momo.MomoService.initiate_withdrawal") as payout, patch(
        "backend.services.airtime_cash_review_outbox.schedule_airtime_cash_review_email"
    ) as schedule:
        response = client.post(
            "/api/airtime/cash/sms",
            json={"sender": "0241234567", "message": "GHS 20.00 airtime from 0241234567"},
        )

    assert response.status_code == 202, response.text
    db_session.refresh(sale)
    assert sale.status == "manual_review"
    assert sale.paid_at is None
    assert sale.payout_provider is None
    job = db_session.query(AirtimeCashReviewOutbox).filter_by(sale_id=sale.id).one()
    schedule.assert_called_once_with(job.id)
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
        status="manual_review",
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


def test_telecel_quote_uses_configured_manual_number_without_emailing_before_confirmation(client, db_session, monkeypatch):
    user = User(email="airtime-cash-telecel@example.com", password_hash="test-hash", is_active=True, is_verified=True)
    db_session.add(user)
    db_session.commit()
    headers = _auth_headers(user)

    from backend.routes import airtime as airtime_routes

    monkeypatch.setattr(
        airtime_routes,
        "AIRTIME_CASH_MERCHANT_NUMBERS",
        {"MTN": "0247689184", "TELECEL": "0500560074", "AIRTELTIGO": "0279000000"},
    )

    with patch("backend.services.airtime_cash_review_outbox.schedule_airtime_cash_review_email") as schedule:
        response = client.post(
            "/api/airtime/cash/quote",
            json={"phone": "0501234567", "network": "TELECEL", "amount": 20, "currency": "GHS"},
            headers=headers,
        )
    assert response.status_code == 201, response.text
    assert response.json()["merchant_number"] == "0500560074"
    assert db_session.query(AirtimeCashReviewOutbox).filter_by(sale_id=response.json()["sale_id"]).count() == 0
    schedule.assert_not_called()


def test_airtime_cash_quote_rejects_paused_airteltigo(client, db_session):
    user = User(email="airtime-cash-paused@example.com", password_hash="test-hash", is_active=True, is_verified=True)
    db_session.add(user)
    db_session.commit()
    response = client.post(
        "/api/airtime/cash/quote",
        json={"phone": "0271234567", "network": "AIRTELTIGO", "amount": 20, "currency": "GHS"},
        headers=_auth_headers(user),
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
    response = client.post(
        "/api/airtime/cash/quote",
        json={"phone": "123", "network": "MTN", "amount": 20, "currency": "GHS"},
        headers=_auth_headers(user),
    )
    assert response.status_code == 422
    assert db_session.query(AirtimeCashSale).filter_by(user_id=user.id).count() == 0

