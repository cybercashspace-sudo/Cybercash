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

