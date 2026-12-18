from unittest.mock import AsyncMock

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


def _mock_idata(monkeypatch, *, provider_charge=None, provider_status="processing"):
    from backend.routes import airtime as airtime_route

    monkeypatch.setattr(airtime_route.idata_service, "is_configured", lambda: True)
    async def _place(*, network, beneficiary, amount, client_reference):
        return {
            "status": "success",
            "type": "airtime",
            "reference": "ANT-TEST-REF-001",
            "client_reference": client_reference,
            "order_status": provider_status,
            "network": network,
            "beneficiary": beneficiary,
            "amount": amount,
            "discount": 0,
            "charged": amount if provider_charge is None else provider_charge,
        }

    order = AsyncMock(side_effect=_place)
    monkeypatch.setattr(airtime_route.idata_service, "place_airtime_order", order)
    return order


def test_airtime_purchase_uses_idata_and_holds_funds_once(client, db_session, monkeypatch):
    user, wallet, headers = _airtime_user(db_session)
    headers["Idempotency-Key"] = "airtime-order-001"
    provider_order = _mock_idata(monkeypatch)

    response = client.post(
        "/api/airtime/purchase",
        json={"network": "MTN", "phone": "0240000000", "amount": 20.0},
        headers=headers,
    )

    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["status"] == "processing"
    assert payload["type"] == "AIRTIME"
    provider_order.assert_awaited_once()
    sent = provider_order.await_args.kwargs
    assert sent["network"] == "mtn"
    assert sent["beneficiary"] == "0240000000"
    assert sent["amount"] == 20.0
    assert sent["client_reference"].startswith("cc-air-")

    db_session.refresh(wallet)
    assert float(wallet.balance) == 80.0
    transaction = db_session.query(Transaction).filter(Transaction.user_id == user.id).one()
    assert transaction.status == "processing"
    assert transaction.provider == "idata"
    assert transaction.provider_reference == "ANT-TEST-REF-001"
    assert db_session.query(AirtimeOrderEmailOutbox).count() == 0


def test_airtime_purchase_idempotency_reuses_provider_reference_without_double_debit(client, db_session, monkeypatch):
    _user, wallet, headers = _airtime_user(db_session, email="airtime_dedupe@test.com")
    headers["Idempotency-Key"] = "airtime-order-same-request"
    provider_order = _mock_idata(monkeypatch)
    request = {"network": "VODAFONE", "phone": "0201111111", "amount": 12.5}

    first = client.post("/api/airtime/purchase", json=request, headers=headers)
    second = client.post("/api/airtime/purchase", json=request, headers=headers)

    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert provider_order.await_count == 2
    refs = [call.kwargs["client_reference"] for call in provider_order.await_args_list]
    assert refs[0] == refs[1]
    db_session.refresh(wallet)
    assert float(wallet.balance) == 87.5
    assert db_session.query(Transaction).count() == 1
    assert db_session.query(AirtimeOrderEmailOutbox).count() == 0


def test_airtime_purchase_rejects_reused_key_for_different_order(client, db_session, monkeypatch):
    _user, wallet, headers = _airtime_user(db_session, email="airtime_conflict@test.com")
    headers["Idempotency-Key"] = "airtime-order-conflict"
    provider_order = _mock_idata(monkeypatch)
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
    assert provider_order.await_count == 1
    db_session.refresh(wallet)
    assert float(wallet.balance) == 90.0


def test_airtime_purchase_insufficient_balance_does_not_call_provider(client, db_session, monkeypatch):
    user, _wallet, headers = _airtime_user(db_session, email="airtime_low@test.com", balance=5.0)
    provider_order = _mock_idata(monkeypatch)
    response = client.post(
        "/api/airtime/purchase",
        json={"network": "AirtelTigo", "phone": "0272222222", "amount": 20.0},
        headers=headers,
    )
    assert response.status_code == 400
    assert "balance is too low" in response.json()["detail"].lower()
    assert db_session.query(Transaction).filter_by(user_id=user.id).count() == 0
    provider_order.assert_not_awaited()


def test_airtime_purchase_rejects_amount_below_one_ghs(client, db_session):
    _user, _wallet, headers = _airtime_user(db_session, email="airtime_min@test.com", balance=10.0)
    response = client.post(
        "/api/airtime/purchase",
        json={"network": "MTN", "phone": "0240000000", "amount": 0.5},
        headers=headers,
    )
    assert response.status_code == 422


def test_legacy_transaction_airtime_route_uses_same_idata_flow(client, db_session, monkeypatch):
    user, wallet, headers = _airtime_user(db_session, email="legacy_airtime@test.com")
    headers["Idempotency-Key"] = "legacy-airtime-001"
    provider_order = _mock_idata(monkeypatch)
    response = client.post(
        "/transactions/airtime",
        json={"network": "MTN", "phone_number": "0240000000", "amount": 15.0},
        headers=headers,
    )

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "processing"
    provider_order.assert_awaited_once()
    db_session.refresh(wallet)
    assert float(wallet.balance) == 85.0
    transaction = db_session.query(Transaction).filter_by(user_id=user.id).one()
    assert transaction.provider == "idata"
    assert db_session.query(AirtimeOrderEmailOutbox).count() == 0

