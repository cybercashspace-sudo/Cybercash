from __future__ import annotations

import json

import pytest

from backend.core.security import create_access_token
from backend.models import Agent, BundleCatalog, DataBundleEmailOutbox, DataOrder, Payment, Transaction, User, Wallet


@pytest.mark.asyncio
async def test_agent_can_purchase_idata_bundle(client, db_session, monkeypatch):
    monkeypatch.setattr("backend.services.data_bundle_email_outbox.schedule_data_bundle_email", lambda _outbox_id: None)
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
        amount=8.3,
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
    assert payload["order"]["status"] == "pending"
    assert payload["order"]["status_label"] == "Pending"
    assert payload["order"]["provider"] == "manual"
    assert payload["provider_response"]["fulfillment"] == "manual"
    assert float(payload["order"]["amount"]) == 7.47

    db_session.refresh(wallet)
    assert float(wallet.balance) == 42.53

    # Order + transaction persisted.
    order_row = db_session.query(DataOrder).filter(DataOrder.id == payload["order"]["id"]).first()
    assert order_row is not None
    assert order_row.bundle_catalog_id == bundle.id
    assert order_row.bundle_id == 5

    tx_row = db_session.query(Transaction).filter(Transaction.id == payload["transaction_id"]).first()
    assert tx_row is not None
    assert tx_row.provider == "manual"
    assert tx_row.status == "pending"
    assert tx_row.commission_earned == 0
    assert db_session.query(DataBundleEmailOutbox).filter_by(transaction_id=tx_row.id).count() == 1

    payment_row = db_session.query(Payment).filter(Payment.id == payload["payment_id"]).first()
    assert payment_row is not None
    assert payment_row.processor == "manual"
    assert payment_row.status == "pending"


@pytest.mark.asyncio
async def test_agent_idata_order_status_label_shows_ordered_when_provider_reports_ordered(client, db_session, monkeypatch):
    monkeypatch.setattr("backend.services.data_bundle_email_outbox.schedule_data_bundle_email", lambda _outbox_id: None)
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
    assert payload["order"]["status_label"] == "Pending"
    assert payload["provider_response"]["status"] == "pending"
    assert payload["provider_response"]["fulfillment"] == "manual"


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
    monkeypatch.setattr("backend.services.data_bundle_email_outbox.schedule_data_bundle_email", lambda _outbox_id: None)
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
        amount=4.5,
        currency="GHS",
        status="pending",
        provider="idata",
    )
    db_session.add(pending_order)
    db_session.commit()

    token = create_access_token(data={"sub": user.email})
    response = client.post(
        "/agent/data",
        json={"network": "mtn", "phone": "0241234567", "bundle_id": bundle.id},
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 409, response.text
    assert "awaiting manual completion" in response.json()["detail"]
    db_session.refresh(wallet)
    db_session.refresh(agent)
    assert wallet.balance == 50.0
    assert agent.float_balance == 0.0
