from __future__ import annotations

import pytest

from backend.models import BundleCatalog, User
from backend.routes import bundles as bundles_route
from backend.services import idata_service as idata_service_module
from backend.services.idata_service import IDataService


class _Response:
    status_code = 200

    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


class _AsyncClient:
    calls = []
    response_body = {}

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def get(self, url, *, params=None, headers=None):
        self.calls.append(("GET", url, params, headers, None))
        if url.endswith("/packages"):
            return _Response({"status": "success", "packages": [{"package_id": 10501}]})
        return _Response(self.response_body)

    async def post(self, url, *, json=None, headers=None):
        self.calls.append(("POST", url, None, headers, json))
        return _Response(self.response_body)


@pytest.mark.asyncio
async def test_idata_service_uses_documented_package_order_and_status_endpoints(monkeypatch):
    _AsyncClient.calls = []
    _AsyncClient.response_body = {"status": "success", "order_id": 1669242}
    monkeypatch.setattr(idata_service_module.httpx, "AsyncClient", _AsyncClient)

    service = IDataService()
    service.api_key = "test-key"
    service.base_url = "https://idatagh.test/wp-json/custom/v1/place-order"

    packages = await service.fetch_packages(network="telecel")
    order = await service.place_order(network="telecel", beneficiary="0241234567", bundle_package_id=10501)
    status = await service.order_status(order_id=1669242)

    assert packages == [{"package_id": 10501}]
    assert order["order_id"] == 1669242
    assert status["order_id"] == 1669242
    assert [(call[0], call[1]) for call in _AsyncClient.calls] == [
        ("GET", "https://idatagh.test/wp-json/custom/v1/packages"),
        ("POST", "https://idatagh.test/wp-json/custom/v1/place-order"),
        ("GET", "https://idatagh.test/wp-json/custom/v1/order-status/1669242"),
    ]
    assert _AsyncClient.calls[0][2] == {"network": "telecel"}
    assert _AsyncClient.calls[1][4] == {
        "network": "telecel",
        "beneficiary": "0241234567",
        "pa_data-bundle-packages": 10501,
    }
    assert _AsyncClient.calls[0][3]["Authorization"] == "Bearer test-key"


def _auth_headers(user):
    from backend.core.security import create_access_token

    return {"Authorization": f"Bearer {create_access_token(data={'sub': user.email})}"}


@pytest.mark.parametrize(
    ("network", "provider_network"),
    (("MTN", "mtn"), ("TELECEL", "telecel"), ("AIRTELTIGO", "airteltigo")),
)
def test_live_catalog_shows_every_provider_size_with_clear_name_and_price(
    client, db_session, monkeypatch, network, provider_network
):
    user = User(
        email="idata-packages@example.com",
        password_hash="test-hash",
        is_active=True,
        is_verified=True,
        role="user",
        status="active",
    )
    db_session.add(user)
    db_session.commit()

    sizes = (1, 2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 50)
    packages = [
        {
            "package_id": 10490 + index,
            "label": str(size),
            "price": round(size * 4.15, 2),
            "data_size": size,
        }
        for index, size in enumerate(sizes)
    ]

    async def _fake_fetch_packages(*, network: str):
        assert network == provider_network
        return packages

    monkeypatch.setattr(bundles_route.idata_service, "api_key", "test-key")
    monkeypatch.setattr(bundles_route.idata_service, "base_url", "https://idatagh.test/wp-json/custom/v1")
    monkeypatch.setattr(bundles_route.idata_service, "fetch_packages", _fake_fetch_packages)

    response = client.get(
        f"/api/bundles/catalog?network={network}&provider=idata",
        headers=_auth_headers(user),
    )

    assert response.status_code == 200, response.text
    catalog = response.json()
    expected_codes = [f"{size}GB" for size in sizes]
    assert [item["bundle_code"] for item in catalog] == expected_codes
    assert [item["network"] for item in catalog] == [network] * len(sizes)
    assert all(item["amount"] > 0 and item["currency"] == "GHS" for item in catalog)
    persisted = [
        db_session.query(BundleCatalog).filter_by(network=network, bundle_code=code).one()
        for code in expected_codes
    ]
    assert [item.metadata_json for item in persisted]
    import json
    assert [json.loads(item.metadata_json)["idata_package_id"] for item in persisted] == [
        item["package_id"] for item in packages
    ]


