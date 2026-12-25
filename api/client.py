import os
import re
import threading
from urllib.parse import urlsplit

import requests
from requests.adapters import HTTPAdapter

from core.config import config as app_config
from core.environment import (
    Environment,
    _is_mobile_platform,
    load_runtime_environment,
    resolve_api_base_url,
    resolve_api_urls as resolve_environment_api_urls,
    resolve_environment,
)
from core.session import session
from core.message_sanitizer import extract_backend_message, message_subject, sanitize_backend_message

load_runtime_environment()

try:
    from urllib3.util.retry import Retry
except Exception:
    Retry = None

DEFAULT_CONNECT_TIMEOUT_SECONDS = 4
DEFAULT_READ_TIMEOUT_SECONDS = int(getattr(app_config, "request_timeout", 15) or 15)
DEFAULT_TIMEOUT = (DEFAULT_CONNECT_TIMEOUT_SECONDS, DEFAULT_READ_TIMEOUT_SECONDS)
FAST_TIMEOUT = (2, 6)
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)
FAILOVER_STATUS_CODES = (502, 503, 504)
PAYSTACK_FAILOVER_STATUS_CODES = (500, 502, 503, 504)
AUTH_FAILOVER_STATUS_CODES = (401, 403)
DEFAULT_API_URL = "https://www.cybercash.space"


APPROVED_API_HOSTS = {"www.cybercash.space", "cybercash.space", "api.cybercash.space"}


def _normalize_api_url(value: str | None) -> str:
    cleaned = str(value or "").strip().rstrip("/")
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if lowered.startswith(("javascript:", "data:", "file:")):
        return ""
    if "://" not in cleaned:
        cleaned = f"https://{cleaned}"
    try:
        parts = urlsplit(cleaned)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return ""

    if not host or parts.username or parts.password or parts.query or parts.fragment:
        return ""

    desktop_development = (
        not _is_mobile_platform()
        and resolve_environment() == Environment.DEVELOPMENT
    )
    local_desktop_development = host in {"localhost", "127.0.0.1", "::1"}
    # Reserved .test domains support isolated desktop/unit-test endpoints only.
    # They are never accepted by packaged mobile builds or production config.
    isolated_test_endpoint = host.endswith(".test")
    if desktop_development and (local_desktop_development or isolated_test_endpoint):
        if parts.scheme.lower() not in {"http", "https"}:
            return ""
        if port not in {None, 80, 443, 8000, 8080}:
            return ""
        return cleaned

    # Mobile and deployed builds only send bearer credentials to the official
    # Cyber Cash HTTPS endpoints. This prevents a repackaged client or injected
    # runtime URL setting from forwarding user tokens to a lookalike server.
    if parts.scheme.lower() != "https" or host not in APPROVED_API_HOSTS or port not in {None, 443}:
        return ""
    return cleaned

def _load_app_config() -> dict:
    try:
        from core.environment import _load_app_config as _core_load_app_config

        return _core_load_app_config()
    except Exception:
        return {}


def resolve_api_url() -> str:
    for env_name in ("CYBERCASH_API_URL", "KIVY_API_URL", "BACKEND_URL"):
        value = _normalize_api_url(os.getenv(env_name))
        if value:
            return value

    config = _load_app_config()
    for key in ("api_url", "backend_url", "base_url"):
        value = _normalize_api_url(config.get(key))
        if value:
            return value

    from core.environment import resolve_api_base_url

    value = _normalize_api_url(resolve_api_base_url())
    if value:
        return value

    return _normalize_api_url(DEFAULT_API_URL)


def resolve_api_urls() -> list[str]:
    # Use exactly one backend for reads and writes. Failing a request over to a
    # second deployment can return a different auth contract or stale data.
    primary = _normalize_api_url(resolve_api_url())
    return [primary] if primary else []


def _is_payment_reference_path(path: str) -> bool:
    lower_path = str(path or "").lower()
    if lower_path.startswith("/paystack/") or "/paystack/" in lower_path:
        return True
    if lower_path.startswith("/api/paystack/") or "/api/paystack/" in lower_path:
        return True
    if lower_path.startswith("/api/wallet/topup/paystack/"):
        return True
    return lower_path == "/agents/register" or lower_path.startswith("/agents/register/")


def _coerce_timeout(timeout):
    if timeout is None:
        return DEFAULT_TIMEOUT
    if isinstance(timeout, (tuple, list)) and len(timeout) == 2:
        return float(timeout[0]), float(timeout[1])
    return DEFAULT_CONNECT_TIMEOUT_SECONDS, float(timeout)


def _sanitize_error_result(result: dict) -> dict:
    """Reduce API failures to safe English text and non-sensitive error codes."""
    if not isinstance(result, dict):
        return result
    try:
        status_code = int(result.get("status_code", 0) or 0)
    except (TypeError, ValueError):
        status_code = 0
    if 200 <= status_code < 400:
        return result

    data = result.get("data")
    clean_detail = extract_backend_message(data)
    cleaned = {"detail": clean_detail, "title": message_subject(clean_detail)}
    if isinstance(data, dict):
        for key in ("code", "error_code"):
            value = data.get(key)
            if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", value):
                cleaned[key] = value
        retry_after = data.get("retry_after")
        if isinstance(retry_after, (int, float)) and 0 <= retry_after <= 86400:
            cleaned["retry_after"] = retry_after
    safe_result = dict(result)
    safe_result["data"] = cleaned
    safe_result["ok"] = False
    return safe_result


API_URL = resolve_api_url()


class APIClient:
    def __init__(self, base_url: str | None = None):
        normalized_base_url = _normalize_api_url(base_url or API_URL)
        if not normalized_base_url:
            raise ValueError("Unsupported Cyber Cash API URL.")
        self.base_url = normalized_base_url
        self.base_urls = [self.base_url]
        if base_url is None:
            self.base_urls = resolve_api_urls()
            if not self.base_urls:
                raise ValueError("No trusted Cyber Cash API endpoint is configured.")
            self.base_url = self.base_urls[0]
        self.session = requests.Session()
        self._default_session = self.session
        self._thread_sessions = threading.local()
        self._install_retries(self.session)

    def _install_retries(self, session_obj=None) -> None:
        if Retry is None:
            return

        retry = Retry(
            total=1,
            connect=1,
            read=0,
            status=1,
            backoff_factor=0.25,
            status_forcelist=RETRY_STATUS_CODES,
            # POST can create money movements, API credentials, or other
            # one-time resources. Replaying after a server error may duplicate
            # an operation that committed before its response was lost.
            allowed_methods=frozenset({"GET", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        target_session = session_obj or self.session
        target_session.mount("https://", adapter)
        target_session.mount("http://", adapter)

    def _request_session(self):
        """Use a worker-local session so one slow request cannot block other screens."""
        if self.session is not self._default_session or threading.current_thread() is threading.main_thread():
            return self.session
        request_session = getattr(self._thread_sessions, "session", None)
        if request_session is None:
            request_session = requests.Session()
            self._install_retries(request_session)
            self._thread_sessions.session = request_session
        return request_session

    @staticmethod
    def _safe_json(response):
        try:
            return response.json() if response.content else {}
        except Exception:
            text = (response.text or "").strip()
            return {"detail": sanitize_backend_message(text or f"HTTP {response.status_code}")}

    @staticmethod
    def _timeout_message(exc: Exception) -> str:
        message = sanitize_backend_message(exc)
        if isinstance(exc, requests.exceptions.Timeout) or "timed out" in message.lower():
            return "Backend connection timed out. Please check your internet connection and try again."
        return message

    def _ordered_base_urls(self) -> list[str]:
        urls = []
        active = _normalize_api_url(self.base_url)
        if active:
            urls.append(active)
        for base_url in self.base_urls:
            normalized = _normalize_api_url(base_url)
            if normalized and normalized not in urls:
                urls.append(normalized)
        return urls

    @staticmethod
    def _has_auth_header(headers: dict | None) -> bool:
        if not headers:
            return False
        return bool(str(headers.get("Authorization", "") or "").strip())

    def request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        params: dict | None = None,
        headers: dict | None = None,
        timeout=DEFAULT_TIMEOUT,
        failover: bool = True,
    ) -> dict:
        last_result = None
        request_headers = dict(headers or {})
        request_headers.setdefault("Content-Type", "application/json")
        request_headers["Accept-Language"] = "en"
        if session.authenticated() and not self._has_auth_header(request_headers):
            request_headers["Authorization"] = f"Bearer {session.token}"
        has_auth_header = self._has_auth_header(request_headers)
        transport_error_seen = False
        is_paystack_path = _is_payment_reference_path(path)
        ordered_base_urls = self._ordered_base_urls()
        if is_paystack_path:
            # Paystack references must be created, verified, and recovered on
            # the same backend/database. Use the backend that last accepted the
            # current app session so a valid user is not sent to another host
            # and rejected as unauthenticated.
            ordered_base_urls = ordered_base_urls[:1]
            failover = False
        elif not failover:
            ordered_base_urls = ordered_base_urls[:1]
        failover_status_codes = PAYSTACK_FAILOVER_STATUS_CODES if is_paystack_path else FAILOVER_STATUS_CODES

        for index, base_url in enumerate(ordered_base_urls):
            try:
                response = self._request_session().request(
                    method=method.upper(),
                    url=f"{base_url}{path}",
                    json=payload,
                    params=params,
                    headers=request_headers,
                    timeout=_coerce_timeout(timeout),
                    allow_redirects=False,
                )
                data = self._safe_json(response)
                result = {
                    "ok": 200 <= response.status_code < 300,
                    "status_code": response.status_code,
                    "data": data,
                }
                result = _sanitize_error_result(result)
                if 200 <= response.status_code < 300:
                    self.base_url = base_url
                    return result
                last_result = result

                if has_auth_header and response.status_code in AUTH_FAILOVER_STATUS_CODES:
                    if transport_error_seen or index > 0:
                        last_result = {
                            "ok": False,
                            "status_code": 0,
                            "data": {
                                "detail": (
                                    "Backend connection failed. Please check your internet connection "
                                    "and try again."
                                )
                            },
                        }
                        continue

                should_failover = response.status_code in failover_status_codes or (
                    has_auth_header and response.status_code in AUTH_FAILOVER_STATUS_CODES
                )
                if not failover or not should_failover:
                    return result
            except Exception as exc:
                transport_error_seen = True
                last_result = {
                    "ok": False,
                    "status_code": 0,
                    "data": {"detail": self._timeout_message(exc)},
                }

        return last_result or {
            "ok": False,
            "status_code": 0,
            "data": {"detail": "Backend connection failed. Please check your internet connection and try again."},
        }

    def request_multipart(
        self,
        method: str,
        path: str,
        *,
        data: dict,
        files: dict,
        headers: dict | None = None,
        timeout=DEFAULT_TIMEOUT,
        failover: bool = True,
    ) -> dict:
        """Send authenticated multipart uploads without exposing file bytes in logs."""
        request_headers = dict(headers or {})
        request_headers["Accept-Language"] = app_config.language
        if session.authenticated() and not self._has_auth_header(request_headers):
            request_headers["Authorization"] = f"Bearer {session.token}"
        has_auth_header = self._has_auth_header(request_headers)
        last_result = None
        urls = self._ordered_base_urls() if failover else self._ordered_base_urls()[:1]
        transport_error_seen = False
        for index, base_url in enumerate(urls):
            try:
                for file_spec in files.values():
                    stream = file_spec[1] if isinstance(file_spec, tuple) and len(file_spec) > 1 else file_spec
                    if hasattr(stream, "seek"):
                        stream.seek(0)
                response = self._request_session().request(
                    method=str(method or "POST").upper(),
                    url=f"{base_url}{path}",
                    data=data,
                    files=files,
                    headers=request_headers,
                    timeout=_coerce_timeout(timeout),
                    allow_redirects=False,
                )
                result = {
                    "ok": 200 <= response.status_code < 300,
                    "status_code": response.status_code,
                    "data": self._safe_json(response),
                }
                result = _sanitize_error_result(result)
                if 200 <= response.status_code < 300:
                    self.base_url = base_url
                    return result
                last_result = result
                retryable = response.status_code in FAILOVER_STATUS_CODES or (
                    has_auth_header and response.status_code in AUTH_FAILOVER_STATUS_CODES
                )
                if not failover or not retryable:
                    return result
                if has_auth_header and response.status_code in AUTH_FAILOVER_STATUS_CODES and (transport_error_seen or index > 0):
                    return {
                        "ok": False,
                        "status_code": 0,
                        "data": {"detail": "Backend connection failed. Please check your internet connection and try again."},
                    }
            except Exception as exc:
                transport_error_seen = True
                last_result = {
                    "ok": False,
                    "status_code": 0,
                    "data": {"detail": self._timeout_message(exc)},
                }
        return last_result or {
            "ok": False,
            "status_code": 0,
            "data": {"detail": "Backend connection failed. Please check your internet connection and try again."},
        }

    def warmup(self) -> None:
        self.request("GET", "/health", timeout=FAST_TIMEOUT, failover=False)

    def post(self, path: str, payload: dict, headers: dict | None = None, timeout=DEFAULT_TIMEOUT):
        return self.request("POST", path, payload=payload, headers=headers, timeout=timeout)["data"]

    def get(
        self,
        path: str,
        params: dict | None = None,
        headers: dict | None = None,
        timeout=DEFAULT_TIMEOUT,
    ):
        return self.request("GET", path, params=params, headers=headers, timeout=timeout)

    def put(self, path: str, payload: dict, headers: dict | None = None, timeout=DEFAULT_TIMEOUT):
        return self.request("PUT", path, payload=payload, headers=headers, timeout=timeout)

    def patch(self, path: str, payload: dict, headers: dict | None = None, timeout=DEFAULT_TIMEOUT):
        return self.request("PATCH", path, payload=payload, headers=headers, timeout=timeout)


api_client = APIClient()

