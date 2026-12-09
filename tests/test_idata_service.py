from __future__ import annotations

import pytest
import httpx

from backend.services.idata_service import IDataApiError, IDataService


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "base_url",
    [
        "https://idatagh.com/wp-json/custom/v1",
        "https://idatagh.com/wp-json/custom/v1/place-order",
    ],
)
async def test_place_order_uses_documented_contract_and_endpoint(monkeypatch, base_url):
    captured = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {
                "status": "success",
                "order_id": 1669242,
                "amount": 8.3,
                "network": "MTN",
                "beneficiary": "0547264035",
            }

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, *, json, headers):
            captured.update(url=url, json=json, headers=headers)
            return FakeResponse()

    monkeypatch.setattr("backend.services.idata_service.httpx.AsyncClient", FakeClient)
    service = IDataService()
    service.api_key = "provider-test-key"
    service.base_url = base_url

    response = await service.place_order(
        network="mtn",
        beneficiary="0547264035",
        bundle_package_id=2,
    )

    assert captured["url"] == "https://idatagh.com/wp-json/custom/v1/place-order"
    assert captured["json"] == {
        "network": "mtn",
        "beneficiary": "0547264035",
        "pa_data-bundle-packages": 2,
    }
    assert captured["headers"]["Authorization"] == "Bearer provider-test-key"
    assert response["order_id"] == 1669242
    assert IDataService.order_receipt({**response, "debug": "private provider detail"}) == {
        "status": "success",
        "order_id": 1669242,
        "amount": 8.3,
        "network": "MTN",
        "beneficiary": "0547264035",
    }


@pytest.mark.asyncio
async def test_place_order_does_not_expose_provider_error_body(monkeypatch):
    class FakeResponse:
        status_code = 401
        text = "secret provider diagnostic"

        @staticmethod
        def json():
            return {"code": "invalid_key", "message": "secret provider diagnostic"}

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, *_args, **_kwargs):
            return FakeResponse()

    monkeypatch.setattr("backend.services.idata_service.httpx.AsyncClient", FakeClient)
    service = IDataService()
    service.api_key = "provider-test-key"
    service.base_url = "https://idatagh.com/wp-json/custom/v1"

    with pytest.raises(IDataApiError) as error:
        await service.place_order(network="mtn", beneficiary="0547264035", bundle_package_id=2)

    assert "secret provider diagnostic" not in str(error.value)
    assert error.value.response is None
    assert error.value.provider_code == "invalid_key"
    public_message = error.value.public_order_rejection(refunded=True)
    assert "temporarily unavailable" in public_message
    assert "balance has been refunded" in public_message
    assert "secret provider diagnostic" not in public_message


@pytest.mark.asyncio
async def test_place_order_classifies_2xx_provider_rejection(monkeypatch):
    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"status": "error", "data": {"code": "invalid_beneficiary"}}

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, *_args, **_kwargs):
            return FakeResponse()

    monkeypatch.setattr("backend.services.idata_service.httpx.AsyncClient", FakeClient)
    service = IDataService()
    service.api_key = "provider-test-key"
    service.base_url = "https://idatagh.com/wp-json/custom/v1"

    with pytest.raises(IDataApiError) as error:
        await service.place_order(network="mtn", beneficiary="0547264035", bundle_package_id=2)

    assert error.value.status_code == 200
    assert error.value.provider_code == "invalid_beneficiary"
    assert "recipient phone number" in error.value.public_order_rejection(refunded=True)
    assert "balance has been refunded" in error.value.public_order_rejection(refunded=True)


@pytest.mark.asyncio
async def test_404_message_is_specific_without_exposing_provider_body():
    error = IDataApiError("private", status_code=404, response={"message": "secret"})
    message = error.public_order_rejection(refunded=True)
    assert "endpoint is unavailable" in message
    assert "balance has been refunded" in message
    assert "secret" not in message


@pytest.mark.asyncio
async def test_uncertain_provider_timeout_is_marked_for_status_check(monkeypatch):
    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, *_args, **_kwargs):
            raise httpx.ReadTimeout("private transport details")

    monkeypatch.setattr("backend.services.idata_service.httpx.AsyncClient", FakeClient)
    service = IDataService()
    service.api_key = "provider-test-key"
    service.base_url = "https://idatagh.com/wp-json/custom/v1"

    with pytest.raises(IDataApiError) as error:
        await service.place_order(network="mtn", beneficiary="0547264035", bundle_package_id=2)

    assert error.value.outcome_unknown is True
    assert "private transport details" not in str(error.value)


@pytest.mark.asyncio
async def test_order_status_uses_documented_order_id_path(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"status": "success", "order_id": 1669242, "order_status": "Completed"}

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, url, *, params, headers):
            captured.update(url=url, params=params, headers=headers)
            return FakeResponse()

    monkeypatch.setattr("backend.services.idata_service.httpx.AsyncClient", FakeClient)
    service = IDataService()
    service.api_key = "provider-test-key"
    service.base_url = "https://idatagh.com/wp-json/custom/v1"

    response = await service.order_status(order_id="1669242")

    assert captured["url"] == "https://idatagh.com/wp-json/custom/v1/order-status/1669242"
    assert captured["params"] == {}
    assert captured["headers"]["Authorization"] == "Bearer provider-test-key"
    assert response["order_status"] == "Completed"


@pytest.mark.asyncio
async def test_order_status_encodes_path_parameter(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"status": "success"}

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def get(self, url, **_kwargs):
            captured["url"] = url
            return FakeResponse()

    monkeypatch.setattr("backend.services.idata_service.httpx.AsyncClient", FakeClient)
    service = IDataService()
    service.api_key = "provider-test-key"
    service.base_url = "https://idatagh.com/wp-json/custom/v1"

    await service.order_status(order_id="ref/with spaces")

    assert captured["url"].endswith("/order-status/ref%2Fwith%20spaces")


@pytest.mark.asyncio
async def test_airtime_order_posts_documented_body_and_bearer_key(monkeypatch):
    captured={}
    class Response:
        status_code=201
        @staticmethod
        def json(): return {"status":"success","reference":"ANT-1","order_status":"processing"}
    class Client:
        def __init__(self,**_kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*_args): return False
        async def post(self,url,*,json,headers):
            captured.update(url=url,json=json,headers=headers);return Response()
    monkeypatch.setattr("backend.services.idata_service.httpx.AsyncClient",Client)
    service=IDataService();service.api_key="test-key";service.base_url="https://idatagh.com/wp-json/custom/v1"
    result=await service.place_airtime_order(network="telecel",beneficiary="0201111111",amount=9,client_reference="cc-air-123")
    assert captured["url"].endswith("/airtime-order")
    assert captured["json"]=={"network":"telecel","beneficiary":"0201111111","amount":9.0,"client_reference":"cc-air-123"}
    assert captured["headers"]["Authorization"]=="Bearer test-key"
    assert result["reference"]=="ANT-1"


@pytest.mark.asyncio
async def test_airtime_status_uses_encoded_provider_reference(monkeypatch):
    captured={}
    class Response:
        status_code=200
        @staticmethod
        def json(): return {"status":"success","order_status":"delivered"}
    class Client:
        def __init__(self,**_kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*_args): return False
        async def get(self,url,*,params,headers): captured.update(url=url,params=params);return Response()
    monkeypatch.setattr("backend.services.idata_service.httpx.AsyncClient",Client)
    service=IDataService();service.api_key="test-key";service.base_url="https://idatagh.com/wp-json/custom/v1"
    result=await service.airtime_status(reference="ANT/123")
    assert captured["url"].endswith("/airtime-status/ANT%2F123")
    assert result["order_status"]=="delivered"



@pytest.mark.asyncio
async def test_register_afa_uses_documented_contract_and_omits_identity_number(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {
                "status": "success",
                "order_id": 1669243,
                "amount": 5,
                "type": "AFA",
                "full_name": "Kofi Mensah",
                "phone_number": "0241234567",
            }

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, url, *, json, headers):
            captured.update(url=url, json=json, headers=headers)
            return FakeResponse()

    monkeypatch.setattr("backend.services.idata_service.httpx.AsyncClient", FakeClient)
    service = IDataService()
    service.api_key = "provider-test-key"
    service.base_url = "https://idatagh.com/wp-json/custom/v1"

    receipt = await service.register_afa(
        full_name=" Kofi Mensah ",
        phone_number="0241234567",
        town="Kumasi",
        occupation="Trader",
        id_type="Ghana Card",
        idnumber="GHA-123456789-0",
    )

    assert captured["url"] == "https://idatagh.com/wp-json/custom/v1/afa-order"
    assert captured["headers"]["Authorization"] == "Bearer provider-test-key"
    assert captured["json"] == {
        "full_name": "Kofi Mensah",
        "phone_number": "0241234567",
        "town": "Kumasi",
        "occupation": "Trader",
        "id_type": "Ghana Card",
        "idnumber": "GHA-123456789-0",
    }
    assert receipt == {
        "status": "success",
        "order_id": "1669243",
        "amount": 5,
        "type": "AFA",
        "full_name": "Kofi Mensah",
        "phone_number": "0241234567",
    }
    assert "idnumber" not in receipt
    assert "GHA-123456789-0" not in str(receipt)


@pytest.mark.asyncio
async def test_register_afa_marks_timeouts_as_unknown_without_leaking_identity(monkeypatch):
    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def post(self, *_args, **_kwargs):
            raise httpx.ReadTimeout("private ID GHA-123456789-0")

    monkeypatch.setattr("backend.services.idata_service.httpx.AsyncClient", FakeClient)
    service = IDataService()
    service.api_key = "provider-test-key"
    service.base_url = "https://idatagh.com/wp-json/custom/v1"

    with pytest.raises(IDataApiError) as error:
        await service.register_afa(
            full_name="Kofi Mensah",
            phone_number="0241234567",
            town="Kumasi",
            occupation="Trader",
            id_type="Ghana Card",
            idnumber="GHA-123456789-0",
        )

    assert error.value.outcome_unknown is True
    assert "GHA-123456789-0" not in str(error.value)
