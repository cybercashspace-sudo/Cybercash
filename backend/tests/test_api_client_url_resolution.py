from api import client


class _FakeResponse:
    def __init__(self, status_code: int, payload: object):
        self.status_code = status_code
        self._payload = payload
        self.content = b"{}"

    def json(self):
        return self._payload


class _FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.urls = []
        self.calls = []

    def request(self, **kwargs):
        self.calls.append(kwargs)
        self.urls.append(kwargs["url"])
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def test_normalize_api_url_adds_https_to_bare_domain():
    assert client._normalize_api_url("www.cybercash.space") == "https://www.cybercash.space"


def test_resolve_api_url_normalizes_default_backend(monkeypatch):
    for env_name in ("KIVY_API_URL", "CYBERCASH_API_URL", "BACKEND_URL"):
        monkeypatch.delenv(env_name, raising=False)

    monkeypatch.setattr(client, "_load_app_config", lambda: {})
    monkeypatch.setattr(client, "DEFAULT_API_URL", "www.cybercash.space")

    assert client.resolve_api_url() == "https://www.cybercash.space"


def test_authenticated_request_tries_fallback_after_unauthorized():
    api = client.APIClient(base_url="https://primary.test")
    api.base_urls = ["https://primary.test", "https://fallback.test"]
    api.session = _FakeSession([
        _FakeResponse(401, {"detail": "Could not validate credentials"}),
        _FakeResponse(200, {"first_name": "Ama"}),
    ])

    result = api.get("/auth/me", headers={"Authorization": "Bearer token-from-fallback"})

    assert result["ok"] is True
    assert result["status_code"] == 200
    assert result["data"] == {"first_name": "Ama"}
    assert api.base_url == "https://fallback.test"
    assert api.session.urls == [
        "https://primary.test/auth/me",
        "https://fallback.test/auth/me",
    ]


def test_request_starts_with_last_successful_backend():
    api = client.APIClient(base_url="https://primary.test")
    api.base_urls = ["https://primary.test", "https://fallback.test"]
    api.base_url = "https://fallback.test"
    api.session = _FakeSession([
        _FakeResponse(200, {"status": "ok"}),
    ])

    result = api.get("/health")

    assert result["ok"] is True
    assert api.session.urls == ["https://fallback.test/health"]


def test_authenticated_fallback_rejection_after_timeout_does_not_clear_session():
    api = client.APIClient(base_url="https://primary.test")
    api.base_urls = ["https://primary.test", "https://fallback.test"]
    api.session = _FakeSession([
        client.requests.exceptions.ReadTimeout("primary timed out"),
        _FakeResponse(401, {"detail": "Could not validate credentials"}),
    ])

    result = api.get("/auth/me", headers={"Authorization": "Bearer saved-token"})

    assert result["ok"] is False
    assert result["status_code"] == 0
    assert "connection" in result["data"]["detail"].lower()
    assert api.base_url == "https://primary.test"
    assert api.session.urls == [
        "https://primary.test/auth/me",
        "https://fallback.test/auth/me",
    ]


def test_warmup_only_checks_active_backend():
    api = client.APIClient(base_url="https://primary.test")
    api.base_urls = ["https://primary.test", "https://fallback.test"]
    api.session = _FakeSession([
        client.requests.exceptions.ReadTimeout("primary timed out"),
    ])

    api.warmup()

    assert api.session.urls == ["https://primary.test/health"]


def test_paystack_request_stays_on_primary_after_server_error():
    api = client.APIClient(base_url="https://primary.test")
    api.base_urls = ["https://primary.test", "https://fallback.test"]
    api.session = _FakeSession([
        _FakeResponse(500, {"detail": "Paystack secret key is not configured."}),
    ])

    result = api.request(
        "POST",
        "/paystack/initiate",
        payload={"amount": 1.0},
        headers={"Authorization": "Bearer saved-token"},
    )

    assert result["ok"] is False
    assert result["status_code"] == 500
    assert result["data"] == {"detail": "Paystack secret key is not configured."}
    assert api.base_url == "https://primary.test"
    assert api.session.urls == ["https://primary.test/paystack/initiate"]


def test_paystack_request_uses_last_successful_authenticated_backend():
    api = client.APIClient(base_url="https://primary.test")
    api.base_urls = ["https://primary.test", "https://fallback.test"]
    api.base_url = "https://fallback.test"
    api.session = _FakeSession([
        _FakeResponse(200, {"reference": "fallback_ref"}),
    ])

    result = api.request(
        "GET",
        "/paystack/verify/fallback_ref",
        headers={"Authorization": "Bearer saved-token"},
    )

    assert result["ok"] is True
    assert result["data"] == {"reference": "fallback_ref"}
    assert api.base_url == "https://fallback.test"
    assert api.session.urls == ["https://fallback.test/paystack/verify/fallback_ref"]


def test_paystack_alias_request_uses_last_successful_authenticated_backend():
    api = client.APIClient(base_url="https://primary.test")
    api.base_urls = ["https://primary.test", "https://fallback.test"]
    api.base_url = "https://fallback.test"
    api.session = _FakeSession([
        _FakeResponse(200, {"reference": "wallet_ref"}),
    ])

    result = api.request(
        "POST",
        "/api/paystack/wallet/initialize",
        payload={"amount": 25.0},
        headers={"Authorization": "Bearer saved-token"},
    )

    assert result["ok"] is True
    assert result["data"] == {"reference": "wallet_ref"}
    assert api.base_url == "https://fallback.test"
    assert api.session.urls == ["https://fallback.test/api/paystack/wallet/initialize"]


def test_resolve_api_urls_deduplicates_and_rejects_backend_leaks(monkeypatch):
    monkeypatch.setenv("CYBERCASH_API_URL", "https://api.cybercash.space")
    monkeypatch.setenv("KIVY_API_URL", "https://api.cybercash.space/")
    monkeypatch.setenv("BACKEND_URL", "http://localhost:8000")
    monkeypatch.setattr(client, "_load_app_config", lambda: {"api_url": "cybercash.space", "backend_url": "https://api.cybercash.space"})

    urls = client.resolve_api_urls()

    assert urls == ["https://api.cybercash.space"]
    assert all("localhost" not in url for url in urls)
    assert all("onrender.com" not in url for url in urls)
    assert all("javascript:" not in url.lower() for url in urls)


def test_agent_registration_payment_request_stays_on_primary_after_server_error():
    api = client.APIClient(base_url="https://primary.test")
    api.base_urls = ["https://primary.test", "https://fallback.test"]
    api.session = _FakeSession([
        _FakeResponse(500, {"detail": "Paystack secret key is not configured."}),
    ])

    result = api.request(
        "POST",
        "/agents/register",
        headers={"Authorization": "Bearer saved-token"},
    )

    assert result["ok"] is False
    assert result["status_code"] == 500
    assert api.base_url == "https://primary.test"
    assert api.session.urls == ["https://primary.test/agents/register"]


def test_http_adapter_does_not_retry_post_requests():
    from api.client import APIClient

    api = APIClient(base_url="https://primary.test")
    retry = api.session.get_adapter("https://").max_retries
    assert "POST" not in retry.allowed_methods


def test_agent_registration_verify_uses_last_successful_authenticated_backend():
    api = client.APIClient(base_url="https://primary.test")
    api.base_urls = ["https://primary.test", "https://fallback.test"]
    api.base_url = "https://fallback.test"
    api.session = _FakeSession([
        _FakeResponse(200, {"status": "active"}),
    ])

    result = api.request(
        "GET",
        "/agents/register/verify/agent_ref",
        headers={"Authorization": "Bearer saved-token"},
    )

    assert result["ok"] is True
    assert result["data"] == {"status": "active"}
    assert api.base_url == "https://fallback.test"
    assert api.session.urls == ["https://fallback.test/agents/register/verify/agent_ref"]

def test_environment_api_urls_only_return_configured_backend(monkeypatch):
    from core import environment

    monkeypatch.setattr(environment, "load_runtime_environment", lambda: None)
    monkeypatch.setattr(environment, "resolve_environment", lambda: environment.Environment.PRODUCTION)
    monkeypatch.setattr(
        environment,
        "resolve_api_base_url",
        lambda _env: "https://api.cybercash.space",
    )

    assert environment.resolve_api_urls() == ["https://api.cybercash.space"]

def test_app_startup_splash_uses_requested_duration():
    from core.config import config

    assert config.startup_splash_seconds == 3.5


def test_timeout_feedback_is_specific_and_user_facing(monkeypatch):
    monkeypatch.setattr(client.APIClient, "_android_network_connected", staticmethod(lambda: None))

    assert client.APIClient._timeout_message(
        client.requests.exceptions.ReadTimeout("read timed out")
    ).startswith("Slow Network.")
    assert client.APIClient._timeout_message(
        client.requests.exceptions.ConnectionError("connection reset")
    ).startswith("Poor Connection.")


def test_offline_android_connection_error_is_reported_as_no_internet(monkeypatch):
    monkeypatch.setattr(client, "_is_mobile_platform", lambda: True)
    monkeypatch.setattr(client.APIClient, "_android_network_connected", staticmethod(lambda: False))

    message = client.APIClient._timeout_message(
        client.requests.exceptions.ConnectionError("connection failed")
    )

    assert message.startswith("No Internet Connection.")


def test_android_connection_error_with_network_is_reported_as_poor_connection(monkeypatch):
    monkeypatch.setattr(client, "_is_mobile_platform", lambda: True)
    monkeypatch.setattr(client.APIClient, "_android_network_connected", staticmethod(lambda: True))

    message = client.APIClient._timeout_message(
        client.requests.exceptions.ConnectionError("connection reset")
    )

    assert message.startswith("Poor Connection.")


def test_network_errors_get_clear_popup_titles():
    from core.popup_manager import _friendly_title

    assert _friendly_title("Request failed", "No Internet Connection. Try Wi-Fi.") == "No Internet"
    assert _friendly_title("Request failed", "Poor Connection. Retry.") == "Poor Connection"
    assert _friendly_title("Request failed", "Slow Network. Retry.") == "Slow Network"


def test_safe_read_requests_use_short_timeout_and_worker_sessions_are_isolated():
    import threading

    api = client.APIClient(base_url="https://primary.test")
    fake = _FakeSession([_FakeResponse(200, {"status": "ok"})])
    api.session = fake

    result = api.get("/health")

    assert result["ok"] is True
    # Injected sessions remain supported; real sessions in worker threads are
    # isolated so one slow dashboard refresh cannot block another request.
    assert fake.urls == ["https://primary.test/health"]
    assert fake.calls[0]["timeout"] == client.FAST_TIMEOUT

    api = client.APIClient(base_url="https://primary.test")
    worker_sessions = []
    worker = threading.Thread(target=lambda: worker_sessions.append(api._request_session()))
    worker.start()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert worker_sessions and worker_sessions[0] is not api.session


def test_auth_error_feedback_uses_clear_user_facing_titles():
    from core.auth_feedback import classify_auth_error

    assert classify_auth_error({"detail": "Invalid PIN"}) == (
        "Wrong PIN",
        "Wrong PIN. Check your 4-digit PIN and try again.",
    )
    assert classify_auth_error({"detail": "Account not found"}) == (
        "Invalid User",
        "No account was found for that MoMo number. Check the number or create an account.",
    )
    assert classify_auth_error({"detail": "Slow Network. Please retry."}) == (
        "Timeout",
        "Sign-in took too long. Check your connection and try again.",
    )
    assert classify_auth_error({"detail": "No Internet Connection. Try Wi-Fi."})[0] == "No Internet"
    assert classify_auth_error({"detail": "Poor Connection. Retry."})[0] == "Poor Connection"


def test_login_role_payload_skips_extra_profile_request():
    from features.auth.auth_controller import AuthController

    class _AuthService:
        def login(self, *_args, **_kwargs):
            return {"access_token": "test-token", "role": "user", "first_name": "Ama"}

    from features.auth import auth_controller as auth_module

    calls = []
    original_get = auth_module.api_client.get
    auth_module.api_client.get = lambda *args, **kwargs: calls.append(args) or {}
    try:
        result = AuthController(service=_AuthService()).login(
            "0241234567",
            "2580",
            defer_apply=True,
        )
    finally:
        auth_module.api_client.get = original_get

    assert result["role"] == "user"
    assert calls == []


def test_login_controller_preserves_wrong_pin_backend_detail():
    import pytest

    from core.exceptions import AuthenticationError
    from features.auth.auth_controller import AuthController

    class _AuthService:
        def login(self, *_args, **_kwargs):
            return {"detail": "Invalid PIN"}

    with pytest.raises(AuthenticationError, match="Incorrect PIN"):
        AuthController(service=_AuthService()).login("0241234567", "2580", defer_apply=True)


def test_wallet_balance_reflection_requires_an_authoritative_finite_value():
    from core.screen_actions import ActionScreen

    assert ActionScreen._confirmed_wallet_balance({"balance": "123.45"}) == 123.45
    assert ActionScreen._confirmed_wallet_balance({"wallet_balance": 0}) == 0.0
    assert ActionScreen._confirmed_wallet_balance({"balance": "unknown"}) is None
    assert ActionScreen._confirmed_wallet_balance({"amount": 50}) is None


def test_help_support_uses_official_whatsapp_group_link(monkeypatch):
    from screens.settings import SUPPORT_GROUP_URL, SettingsScreen

    opened = []
    monkeypatch.setattr(
        SettingsScreen,
        "_launch_external_url",
        staticmethod(lambda url: opened.append(url) or True),
    )
    class _SettingsHarness:
        open_section = SettingsScreen.open_section
        open_support_group = SettingsScreen.open_support_group

        def _launch_external_url(self, url):
            opened.append(url)
            return True

    _SettingsHarness().open_section("Support")

    assert opened == [SUPPORT_GROUP_URL]
    assert SUPPORT_GROUP_URL == "https://chat.whatsapp.com/LNkUaZ0k8i9DS72a3QXtXM?s=cl&p=a&iam=2"


def test_confirmed_wallet_balance_only_uses_wallet_fields_or_transfer_balance():
    from core.screen_actions import ActionScreen

    assert ActionScreen._confirmed_wallet_balance({"wallet_balance": "12.50"}) == 12.5
    assert ActionScreen._confirmed_wallet_balance(
        {"balance": "12.50"}, method="POST", path="/wallet/transfer"
    ) == 12.5
    assert ActionScreen._confirmed_wallet_balance(
        {"balance": "12.50"}, method="POST", path="/investments"
    ) is None
    assert ActionScreen._confirmed_wallet_balance(
        {"balance": "12.50"}, method="GET", path="/wallet/transfer"
    ) is None

