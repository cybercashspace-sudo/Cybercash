from __future__ import annotations

import json

import pytest

from backend.core.security import create_access_token
from backend.models import Agent, BundleCatalog, Commission, DataOrder, Payment, Transaction, User, Wallet


@pytest.mark.asyncio
async def test_agent_can_purchase_idata_bundle(client, db_session, monkeypatch):
    # Arrange: agent user + wallet
    user = User(
        email="agent@example.com",
        password_hash="hashedpassword",
        is_active=True,
        is_agent=True,
        role="agent",
        status="active",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    wallet = Wallet(user_id=user.id, balance=50.0, currency="GHS")
    db_session.add(wallet)

    agent = Agent(user_id=user.id, status="active", commission_rate=0.02, float_balance=0.0, commission_balance=0.0)
    db_session.add(agent)

    bundle = BundleCatalog(
        network="MTN",
        bundle_code="IDATA_TEST",
        amount=5.0,
        currency="GHS",
        provider="idata",
        is_active=True,
        metadata_json=json.dumps({"idata_package_id": 5}),
    )
    db_session.add(bundle)
    db_session.commit()
    db_session.refresh(wallet)
    db_session.refresh(agent)
    db_session.refresh(bundle)

    # The rate is explicitly set so this regression is independent of deploy env.
    from backend.core.config import settings
    from backend.routes import data_orders as data_orders_route

    monkeypatch.setattr(settings, "AGENT_DATA_BUNDLE_COMMISSION_PERCENTAGE", 0.10, raising=False)
    data_orders_route.idata_service.api_key = "test_idata_key"
    data_orders_route.idata_service.base_url = "https://idatagh.test/wp-json/custom/v1"

    async def _fake_place_order(*, network: str, beneficiary: str, bundle_package_id: int) -> dict:
        assert network == "mtn"
        assert beneficiary == "0241234567"
        assert bundle_package_id == 5
        return {"status": "success", "order_id": "IDATA_ORDER_123"}

    async def _fake_wallet_balance() -> dict:
        return {"balance": 1000.0}

    monkeypatch.setattr(data_orders_route.idata_service, "place_order", _fake_place_order, raising=True)
    monkeypatch.setattr(data_orders_route.idata_service, "wallet_balance", _fake_wallet_balance, raising=True)

    token = create_access_token(data={"sub": user.email})
    headers = {"Authorization": f"Bearer {token}"}

    # Act
    response = client.post(
        "/agent/data",
        json={"network": "mtn", "phone": "0241234567", "bundle_id": bundle.id},
        headers=headers,
    )

    # Assert
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["order"]["status"] == "completed"
    assert payload["order"]["status_label"] == "Complete"
    assert payload["order"]["provider"] == "idata"
    assert payload["provider_response"]["order_id"] == "IDATA_ORDER_123"
    assert float(payload["order"]["amount"]) == 5.0
    assert float(payload["commission_earned"]) == 0.5
    assert float(payload["commission_balance"]) == 0.5
    assert float(payload["effective_price"]) == 4.5

    db_session.refresh(wallet)
    db_session.refresh(agent)
    assert wallet.balance == 45.0
    assert agent.commission_balance == 0.5

    # Order + transaction persisted.
    order_row = db_session.query(DataOrder).filter(DataOrder.id == payload["order"]["id"]).first()
    assert order_row is not None
    assert order_row.bundle_catalog_id == bundle.id
    assert order_row.bundle_id == 5

    tx_row = db_session.query(Transaction).filter(Transaction.id == payload["transaction_id"]).first()
    assert tx_row is not None
    assert tx_row.provider == "idata"
    assert float(tx_row.amount) == 5.0
    assert float(tx_row.commission_earned) == 0.5

    commission_row = db_session.query(Commission).filter(Commission.transaction_id == tx_row.id).one()
    assert float(commission_row.amount) == 0.5
    assert commission_row.status == "accrued"

    payment_row = db_session.query(Payment).filter(Payment.id == payload["payment_id"]).first()
    assert payment_row is not None
    assert payment_row.processor == "idata"


@pytest.mark.asyncio
async def test_agent_idata_order_status_label_shows_ordered_when_provider_reports_ordered(client, db_session, monkeypatch):
    user = User(
        email="agent-ordered@example.com",
        password_hash="hashedpassword",
        is_active=True,
        is_agent=True,
        role="agent",
        status="active",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    wallet = Wallet(user_id=user.id, balance=50.0, currency="GHS")
    db_session.add(wallet)

    agent = Agent(user_id=user.id, status="active", commission_rate=0.02, float_balance=0.0, commission_balance=0.0)
    db_session.add(agent)

    bundle = BundleCatalog(
        network="MTN",
        bundle_code="IDATA_ORDERED",
        amount=5.0,
        currency="GHS",
        provider="idata",
        is_active=True,
        metadata_json=json.dumps({"idata_package_id": 5}),
    )
    db_session.add(bundle)
    db_session.commit()
    db_session.refresh(wallet)
    db_session.refresh(agent)
    db_session.refresh(bundle)

    from backend.routes import data_orders as data_orders_route

    data_orders_route.idata_service.api_key = "test_idata_key"
    data_orders_route.idata_service.base_url = "https://idatagh.test/wp-json/custom/v1"

    async def _fake_place_order(*, network: str, beneficiary: str, bundle_package_id: int) -> dict:
        assert network == "mtn"
        assert beneficiary == "0241234567"
        assert bundle_package_id == 5
        return {"status": "ordered", "order_id": "IDATA_ORDER_456"}

    async def _fake_wallet_balance() -> dict:
        return {"balance": 1000.0}

    monkeypatch.setattr(data_orders_route.idata_service, "place_order", _fake_place_order, raising=True)
    monkeypatch.setattr(data_orders_route.idata_service, "wallet_balance", _fake_wallet_balance, raising=True)

    token = create_access_token(data={"sub": user.email})
    headers = {"Authorization": f"Bearer {token}"}

    response = client.post(
        "/agent/data",
        json={"network": "mtn", "phone": "0241234567", "bundle_id": bundle.id},
        headers=headers,
    )

    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["order"]["status"] == "pending"
    assert payload["order"]["status_label"] == "Ordered"
    assert payload["provider_response"]["status"] == "ordered"
    assert float(payload["commission_earned"]) == 0.0
    assert float(payload["commission_balance"]) == 0.0
    assert float(payload["effective_price"]) == 5.0
    db_session.refresh(wallet)
    db_session.refresh(agent)
    assert wallet.balance == 45.0
    assert agent.commission_balance == 0.0


def test_non_agent_cannot_purchase_idata_bundle(client, db_session):
    user = User(
        email="user@example.com",
        password_hash="hashedpassword",
        is_active=True,
        is_agent=False,
        role="user",
        status="active",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    token = create_access_token(data={"sub": user.email})
    headers = {"Authorization": f"Bearer {token}"}

    response = client.post(
        "/agent/data",
        json={"network": "mtn", "phone": "0241234567", "bundle_id": 1},
        headers=headers,
    )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_agent_cannot_repeat_matching_pending_idata_order(client, db_session, monkeypatch):
    user = User(
        email="agent-pending@example.com",
        password_hash="hashedpassword",
        is_active=True,
        is_agent=True,
        role="agent",
        status="active",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    wallet = Wallet(user_id=user.id, balance=50.0, currency="GHS")
    agent = Agent(user_id=user.id, status="active", float_balance=0.0, commission_balance=0.0)
    bundle = BundleCatalog(
        network="MTN",
        bundle_code="IDATA_PENDING",
        amount=5.0,
        currency="GHS",
        provider="idata",
        is_active=True,
        metadata_json=json.dumps({"idata_package_id": 5}),
    )
    db_session.add_all([wallet, agent, bundle])
    db_session.commit()
    db_session.refresh(wallet)
    db_session.refresh(agent)
    db_session.refresh(bundle)

    pending_order = DataOrder(
        user_id=user.id,
        agent_id=agent.id,
        bundle_catalog_id=bundle.id,
        network="mtn",
        phone="0241234567",
        bundle_id=5,
        amount=5.0,
        currency="GHS",
        status="pending",
        provider="idata",
    )
    db_session.add(pending_order)
    db_session.commit()

    from backend.routes import data_orders as data_orders_route

    data_orders_route.idata_service.api_key = "test_idata_key"
    data_orders_route.idata_service.base_url = "https://idatagh.test/wp-json/custom/v1"

    async def _unexpected_provider_call(**_kwargs):
        raise AssertionError("A duplicate pending order must not reach iData.")

    monkeypatch.setattr(data_orders_route.idata_service, "place_order", _unexpected_provider_call)

    token = create_access_token(data={"sub": user.email})
    response = client.post(
        "/agent/data",
        json={"network": "mtn", "phone": "0241234567", "bundle_id": bundle.id},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 409, response.text
    assert "still processing" in response.json()["detail"]
    db_session.refresh(wallet)
    db_session.refresh(agent)
    assert wallet.balance == 50.0
    assert agent.float_balance == 0.0
