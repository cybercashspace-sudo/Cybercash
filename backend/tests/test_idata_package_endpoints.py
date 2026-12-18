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


@pytest.mark.asyncio
async def test_idata_service_uses_documented_airtime_afa_and_checker_endpoints(monkeypatch):
    _AsyncClient.calls = []
    _AsyncClient.response_body = {
        "status": "success",
        "order_status": "delivered",
        "order_id": 1669250,
        "reference": "ANT-TEST-REF",
        "pin": "123456789012",
        "serial": "BEC2612345678",
        "amount": 10,
        "exams": [{"exam": "bece", "price": 10, "in_stock": True}],
        "networks": [{"network": "mtn", "name": "MTN", "discount": 2.5}],
    }
    monkeypatch.setattr(idata_service_module.httpx, "AsyncClient", _AsyncClient)

    service = IDataService()
    service.api_key = "test-key"
    service.base_url = "https://idatagh.test/wp-json/custom/v1"

    airtime = await service.place_airtime_order(
        network="mtn", beneficiary="0241234567", amount=10, client_reference="cc-air-test-001"
    )
    info = await service.airtime_info()
    airtime_status = await service.airtime_status(reference="ANT-TEST-REF")
    afa = await service.afa_order(fields={
        "full_name": "Kofi Mensah", "phone_number": "0241234567", "town": "Kumasi",
        "occupation": "Trader", "id_type": "Ghana Card", "idnumber": "GHA-123456789-0",
    })
    checker_info = await service.checker_info()
    checker = await service.checker_order(exam="bece", phone="0241234567", client_reference="cc-checker-001")
    retrieved = await service.checker_retrieve(order_id=1669250)

    assert airtime["reference"] == "ANT-TEST-REF"
    assert info["networks"][0]["network"] == "mtn"
    assert airtime_status["order_status"] == "delivered"
    assert afa["order_id"] == 1669250
    assert checker_info["exams"][0]["exam"] == "bece"
    assert checker["pin"] == "123456789012"
    assert retrieved["serial"] == "BEC2612345678"

    assert [(call[0], call[1]) for call in _AsyncClient.calls] == [
        ("POST", "https://idatagh.test/wp-json/custom/v1/airtime-order"),
        ("GET", "https://idatagh.test/wp-json/custom/v1/airtime-info"),
        ("GET", "https://idatagh.test/wp-json/custom/v1/airtime-status/ANT-TEST-REF"),
        ("POST", "https://idatagh.test/wp-json/custom/v1/afa-order"),
        ("GET", "https://idatagh.test/wp-json/custom/v1/checker-info"),
        ("POST", "https://idatagh.test/wp-json/custom/v1/checker-order"),
        ("GET", "https://idatagh.test/wp-json/custom/v1/checker-order/1669250"),
    ]
    assert _AsyncClient.calls[0][4] == {
        "network": "mtn", "beneficiary": "0241234567", "amount": 10.0,
        "client_reference": "cc-air-test-001",
    }
    assert _AsyncClient.calls[0][3]["Idempotency-Key"] == "cc-air-test-001"
    assert _AsyncClient.calls[3][4]["idnumber"] == "GHA-123456789-0"
    assert _AsyncClient.calls[4][2] == {} or _AsyncClient.calls[4][2] is None
    assert _AsyncClient.calls[5][4] == {
        "exam": "bece", "client_reference": "cc-checker-001", "phone": "0241234567",
    }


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



