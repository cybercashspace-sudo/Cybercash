from __future__ import annotations

import json

from backend.core.security import create_access_token
from backend.models import BundleCatalog, Transaction, User, Wallet


def test_user_can_purchase_idata_bundle_via_bundles_route(client, db_session, monkeypatch):
    user = User(
        email="idata_user@example.com",
        password_hash="hashedpassword",
        is_active=True,
        is_verified=True,
        role="user",
        status="active",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    wallet = Wallet(user_id=user.id, balance=20.0, currency="GHS")
    db_session.add(wallet)

    bundle = BundleCatalog(
        network="MTN",
        bundle_code="1GB",
        amount=5.0,
        currency="GHS",
        provider="idata",
        is_active=True,
        metadata_json=json.dumps({"idata_package_id": 5}),
    )
    db_session.add(bundle)
    db_session.commit()
    db_session.refresh(wallet)
    db_session.refresh(bundle)

    from backend.routes import bundles as bundles_route

    bundles_route.idata_service.api_key = "test_idata_key"
    bundles_route.idata_service.base_url = "https://idatagh.test/wp-json/custom/v1"
    provider_calls = []

    async def _fake_place_order(*, network: str, beneficiary: str, bundle_package_id: int) -> dict:
        provider_calls.append((network, beneficiary, bundle_package_id))
        assert network == "mtn"
        assert beneficiary == "0241234567"
        assert bundle_package_id == 5
        return {
            "status": "success",
            "order_id": 1669242,
            "amount": 8.3,
            "network": "MTN",
            "beneficiary": "0241234567",
            "provider_debug": "must not be persisted",
        }

    monkeypatch.setattr(bundles_route.idata_service, "place_order", _fake_place_order, raising=True)

    async def _fake_sync_idata_catalog(db, *, network: str) -> list:
        return []

    monkeypatch.setattr(bundles_route, "_sync_idata_catalog", _fake_sync_idata_catalog, raising=True)

    token = create_access_token(data={"sub": user.email})
    headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "same-bundle-tap-001"}

    response = client.post(
        "/api/bundles/purchase",
        json={"network": "MTN", "bundle_code": "1GB", "phone": "0241234567"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["status"] == "completed"
    assert payload["type"].lower() == "data"
    assert float(payload["amount"]) == 5.0
    public_metadata = json.loads(payload["metadata_json"])
    assert public_metadata["provider_order_id"] == "1669242"
    assert "idata_package_id" not in public_metadata
    assert "provider_debug" not in public_metadata

    db_session.refresh(wallet)
    assert wallet.balance == 15.0

    tx_row = db_session.query(Transaction).filter(Transaction.id == payload["id"]).first()
    assert tx_row is not None
    assert tx_row.status == "completed"
    assert tx_row.provider == "idata"
    assert tx_row.provider_reference
    stored = json.loads(tx_row.metadata_json)
    assert stored["provider_response"]["order_id"] == 1669242
    assert "provider_debug" not in stored["provider_response"]

    retry_response = client.post(
        "/api/bundles/purchase",
        json={"network": "MTN", "bundle_code": "1GB", "phone": "0241234567"},
        headers=headers,
    )
    assert retry_response.status_code == 201, retry_response.text
    assert retry_response.json()["id"] == payload["id"]
    assert len(provider_calls) == 1
    db_session.refresh(wallet)
    assert wallet.balance == 15.0


def test_terminal_idata_failure_refunds_wallet_once(client, db_session, monkeypatch):
    user = User(
        email="idata_status_user@example.com",
        password_hash="hashedpassword",
        is_active=True,
        is_verified=True,
        role="user",
        status="active",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    wallet = Wallet(user_id=user.id, balance=15.0, currency="GHS")
    db_session.add(wallet)
    db_session.commit()
    db_session.refresh(wallet)

    transaction = Transaction(
        user_id=user.id,
        wallet_id=wallet.id,
        type="DATA",
        entry_type="debit",
        amount=5.0,
        currency="GHS",
        status="pending",
        provider="idata",
        provider_reference="1669242",
        metadata_json=json.dumps({"provider_response": {"order_id": 1669242, "status": "pending"}}),
    )
    db_session.add(transaction)
    db_session.commit()
    db_session.refresh(transaction)

    from backend.routes import bundles as bundles_route

    bundles_route.idata_service.api_key = "test_idata_key"
    bundles_route.idata_service.base_url = "https://idatagh.test/wp-json/custom/v1"

    async def _fake_order_status(*, order_id: int | str) -> dict:
        assert str(order_id) == "1669242"
        return {"status": "success", "order_id": 1669242, "order_status": "failed"}

    monkeypatch.setattr(bundles_route.idata_service, "order_status", _fake_order_status, raising=True)
    token = create_access_token(data={"sub": user.email})
    headers = {"Authorization": f"Bearer {token}"}

    response = client.get(f"/api/bundles/order-status/{transaction.id}", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "failed"
    db_session.refresh(wallet)
    assert wallet.balance == 20.0

    second_response = client.get(f"/api/bundles/order-status/{transaction.id}", headers=headers)
    assert second_response.status_code == 200, second_response.text
    db_session.refresh(wallet)
    assert wallet.balance == 20.0

