from __future__ import annotations

from api.client import APIClient


class _Response:
    status_code = 200
    content = b"{}"

    @staticmethod
    def json():
        return {}


class _Session:
    def __init__(self):
        self.calls = []

    def request(self, **kwargs):
        self.calls.append(kwargs)
        return _Response()


def test_api_requests_force_english_language_header():
    client = APIClient("https://www.cybercash.space")
    fake = _Session()
    client.session = fake

    client.request(
        "GET",
        "/health",
        headers={"Accept-Language": "fr"},
        failover=False,
    )
    client.request_multipart(
        "POST",
        "/profile/document",
        data={},
        files={},
        headers={"Accept-Language": "es"},
        failover=False,
    )

    assert [call["headers"]["Accept-Language"] for call in fake.calls] == ["en", "en"]



def test_successful_wallet_payload_is_not_rewritten_by_error_sanitizer():
    from api.client import _sanitize_error_result

    result = {
        "ok": True,
        "status_code": 200,
        "data": {"balance": 123.45, "currency": "GHS", "wallet_id": "WALLET-9"},
    }
    assert _sanitize_error_result(result) is result
    assert result["data"] == {"balance": 123.45, "currency": "GHS", "wallet_id": "WALLET-9"}


def test_raw_backend_error_is_replaced_without_leaking_connection_details():
    from api.client import _sanitize_error_result

    result = {
        "ok": False,
        "status_code": 500,
        "data": {"detail": "postgresql://user:secret@internal-db/app"},
    }
    cleaned = _sanitize_error_result(result)
    assert cleaned["data"] == {"detail": "Something went wrong on the server. Please try again.", "title": "Service Error"}
