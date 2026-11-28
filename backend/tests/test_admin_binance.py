from __future__ import annotations

import asyncio

import pytest

from backend.core.security import create_access_token
from backend.models import User


def test_binance_admin_requires_admin(client, db_session):
    user = User(
        email="basic@example.com",
        password_hash="hashedpassword",
        is_admin=False,
        is_active=True,
        role="user",
        status="active",
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)

    token = create_access_token(data={"sub": user.email})
    headers = {"Authorization": f"Bearer {token}"}

    resp = client.get("/admin/binance/health", headers=headers)
    assert resp.status_code == 403


def test_binance_admin_health_ok(client, admin_auth_headers, monkeypatch):
    from backend.routes import binance_admin as binance_admin_route

    monkeypatch.setattr(binance_admin_route.binance_service, "is_configured", lambda: False)
    resp = client.get("/admin/binance/health", headers=admin_auth_headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert "configured" in payload
    assert payload["connected"] is False
    assert payload["base_url"]


def test_binance_health_verifies_private_read_connection(client, admin_auth_headers, monkeypatch):
    from backend.routes import binance_admin as binance_admin_route

    monkeypatch.setattr(binance_admin_route.binance_service, "is_configured", lambda: True)

    async def _fake_account():
        return {"accountType": "SPOT", "balances": []}

    monkeypatch.setattr(binance_admin_route.binance_service, "get_account", _fake_account)

    resp = client.get("/admin/binance/health", headers=admin_auth_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["configured"] is True
    assert resp.json()["connected"] is True
    assert resp.json()["message"] == "Binance connection verified."


def test_binance_health_hides_provider_error_details(client, admin_auth_headers, monkeypatch):
    from backend.routes import binance_admin as binance_admin_route
    monkeypatch.setattr(binance_admin_route.binance_service, "is_configured", lambda: True)

    async def _rejected_account():
        raise RuntimeError("secret-value and provider internals")

    monkeypatch.setattr(binance_admin_route.binance_service, "get_account", _rejected_account)

    resp = client.get("/admin/binance/health", headers=admin_auth_headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["configured"] is True
    assert payload["connected"] is False
    assert "secret-value" not in resp.text
    assert "provider internals" not in resp.text


def test_binance_admin_balance_uses_service(client, admin_auth_headers, monkeypatch):
    from backend.routes import binance_admin as binance_admin_route

    monkeypatch.setattr(binance_admin_route.binance_service, "is_configured", lambda: True, raising=True)
    binance_admin_route._BTC_DASHBOARD_CACHE.update(ts=0.0, payload=None)

    async def _fake_balance(asset: str) -> dict:
        assert asset == "BTC"
        return {"asset": "BTC", "free": "1.25", "locked": "0.0"}

    monkeypatch.setattr(binance_admin_route.binance_service, "get_asset_balance", _fake_balance, raising=True)

    resp = client.get("/admin/binance/balance/BTC", headers=admin_auth_headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["asset"] == "BTC"
    assert payload["free"] == 1.25


def test_binance_withdraw_disabled_by_default(client, admin_auth_headers):
    resp = client.post(
        "/admin/binance/withdraw",
        headers=admin_auth_headers,
        json={"coin": "BTC", "address": "bc1qexample", "amount": 0.01},
    )
    assert resp.status_code == 403


def test_binance_admin_btc_dashboard_combines_fields(client, admin_auth_headers, monkeypatch):
    from backend.routes import binance_admin as binance_admin_route

    monkeypatch.setattr(binance_admin_route.binance_service, "is_configured", lambda: True, raising=True)
    binance_admin_route._BTC_DASHBOARD_CACHE.update(ts=0.0, payload=None)

    async def _fake_price(symbol: str) -> float:
        assert symbol == "BTCUSDT"
        return 100000.0

    async def _fake_balance(asset: str) -> dict:
        assert asset == "BTC"
        return {"asset": "BTC", "free": "0.5", "locked": "0.1"}

    async def _fake_address(*, coin: str, network=None) -> dict:
        assert coin == "BTC"
        assert network == "BTC"
        return {"address": "bc1qexampleaddress", "network": "BTC", "tag": None}

    monkeypatch.setattr(binance_admin_route.binance_service, "get_symbol_price", _fake_price, raising=True)
    monkeypatch.setattr(binance_admin_route.binance_service, "get_asset_balance", _fake_balance, raising=True)
    monkeypatch.setattr(binance_admin_route.binance_service, "get_deposit_address", _fake_address, raising=True)

    resp = client.get("/admin/binance/btc/dashboard", headers=admin_auth_headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["configured"] is True
    assert payload["btc_balance"] == 0.5
    assert payload["usd_price"] == 100000.0
    assert payload["address"] == "bc1qexampleaddress"
    assert payload["address_status"] == "ready"
    assert payload["balance_available"] is True


def test_binance_btc_dashboard_explains_missing_address(client, admin_auth_headers, monkeypatch):
    from backend.routes import binance_admin as binance_admin_route

    binance_admin_route._BTC_DASHBOARD_CACHE.update(ts=0.0, payload=None)
    monkeypatch.setattr(binance_admin_route.binance_service, "is_configured", lambda: True)

    async def _fake_price(_symbol: str) -> float:
        return 100000.0

    async def _fake_balance(_asset: str) -> dict:
        return {"asset": "BTC", "free": "0.25", "locked": "0"}

    async def _missing_address(*, coin: str, network=None) -> dict:
        return {"coin": coin, "network": network or "BTC", "address": ""}

    monkeypatch.setattr(binance_admin_route.binance_service, "get_symbol_price", _fake_price)
    monkeypatch.setattr(binance_admin_route.binance_service, "get_asset_balance", _fake_balance)
    monkeypatch.setattr(binance_admin_route.binance_service, "get_deposit_address", _missing_address)

    resp = client.get("/admin/binance/btc/dashboard", headers=admin_auth_headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["address"] is None
    assert payload["address_status"] == "missing"
    assert "did not return" in payload["address_message"]
    assert payload["btc_balance"] == 0.25


def test_binance_btc_dashboard_hides_address_provider_error(client, admin_auth_headers, monkeypatch):
    from backend.routes import binance_admin as binance_admin_route
    from backend.services.binance_service import BinanceApiError

    binance_admin_route._BTC_DASHBOARD_CACHE.update(ts=0.0, payload=None)
    monkeypatch.setattr(binance_admin_route.binance_service, "is_configured", lambda: True)

    async def _fake_price(_symbol: str) -> float:
        return 100000.0

    async def _fake_balance(_asset: str) -> dict:
        return {"asset": "BTC", "free": "0.25", "locked": "0"}

    async def _failed_address(*, coin: str, network=None) -> dict:
        raise BinanceApiError("private provider detail must not leak")

    monkeypatch.setattr(binance_admin_route.binance_service, "get_symbol_price", _fake_price)
    monkeypatch.setattr(binance_admin_route.binance_service, "get_asset_balance", _fake_balance)
    monkeypatch.setattr(binance_admin_route.binance_service, "get_deposit_address", _failed_address)

    resp = client.get("/admin/binance/btc/dashboard", headers=admin_auth_headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["address_status"] == "error"
    assert "private provider detail" not in resp.text
    assert "API read permission" in payload["address_message"]


def test_binance_btc_dashboard_keeps_address_when_price_feed_fails(client, admin_auth_headers, monkeypatch):
    from backend.routes import binance_admin as binance_admin_route

    binance_admin_route._BTC_DASHBOARD_CACHE.update(ts=0.0, payload=None)
    monkeypatch.setattr(binance_admin_route.binance_service, "is_configured", lambda: True)

    async def _failed_price(_symbol: str) -> float:
        raise RuntimeError("private upstream detail")

    async def _fake_balance(_asset: str) -> dict:
        return {"asset": "BTC", "free": "0.25", "locked": "0"}

    async def _fake_address(*, coin: str, network=None) -> dict:
        assert coin == "BTC"
        assert network == "BTC"
        return {"address": "bc1qexampleaddress", "network": "BTC"}

    monkeypatch.setattr(binance_admin_route.binance_service, "get_symbol_price", _failed_price)
    monkeypatch.setattr(binance_admin_route.binance_service, "get_asset_balance", _fake_balance)
    monkeypatch.setattr(binance_admin_route.binance_service, "get_deposit_address", _fake_address)

    resp = client.get("/admin/binance/btc/dashboard", headers=admin_auth_headers)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["price_available"] is False
    assert payload["address_status"] == "ready"
    assert payload["address"] == "bc1qexampleaddress"
    assert "private upstream detail" not in resp.text


def test_binance_market_price_uses_public_data_host_then_fallback(monkeypatch):
    from backend.services.binance_service import BinanceApiError, BinanceService

    service = BinanceService()
    requested_bases = []

    async def _fake_request(_method, _path, *, signed=False, params=None, base_url=None, **_kwargs):
        assert signed is False
        requested_bases.append(base_url)
        if base_url == service.PUBLIC_MARKET_BASE_URL:
            raise BinanceApiError("public market host unavailable")
        return {"symbol": "BTCUSDT", "price": "65000"}

    monkeypatch.setattr(service, "_request", _fake_request)

    assert asyncio.run(service.get_symbol_price("BTCUSDT")) == 65000.0
    assert requested_bases == [service.PUBLIC_MARKET_BASE_URL, None]
