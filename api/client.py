import os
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
    resolve_environment,
)
from core.session import session
from core.message_sanitizer import sanitize_backend_message

load_runtime_environment()

try:
    from urllib3.util.retry import Retry
except Exception:
    Retry = None

DEFAULT_CONNECT_TIMEOUT_SECONDS = 3
DEFAULT_READ_TIMEOUT_SECONDS = int(getattr(app_config, "request_timeout", 10) or 10)
DEFAULT_TIMEOUT = (DEFAULT_CONNECT_TIMEOUT_SECONDS, DEFAULT_READ_TIMEOUT_SECONDS)
FAST_TIMEOUT = (1.5, 5)
SAFE_FAST_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)
FAILOVER_STATUS_CODES = (502, 503, 504)
PAYSTACK_FAILOVER_STATUS_CODES = (500, 502, 503, 504)
AUTH_FAILOVER_STATUS_CODES = (401, 403)
DEFAULT_API_URL = "https://www.cybercash.space"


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
        host = (urlsplit(cleaned).hostname or "").lower()
    except ValueError:
        return ""
    if host in {"localhost", "127.0.0.1", "::1"} and (
        _is_mobile_platform() or resolve_environment() != Environment.DEVELOPMENT
    ):
        return ""
    if host == "cybercash.space":
        return "https://www.cybercash.space"
    return cleaned


def _load_app_config() -> dict:
    try:
        from core.environment import _load_app_config as _core_load_app_config

        return _core_load_app_config()
    except Exception:
        return {}


def resolve_api_url() -> str:
    """Resolve the one supported client API origin.

    CYBERCASH_API_URL is an optional operator override. Packaged apps use the
    checked-in public origin from app_config.json; backend secrets never belong
    in this client configuration.
    """
    value = _normalize_api_url(os.getenv("CYBERCASH_API_URL"))
    if value:
        return value

    config = _load_app_config()
    value = _normalize_api_url(config.get("api_url"))
    if value:
        return value

    value = _normalize_api_url(resolve_api_base_url())
    if value:
        return value

    return _normalize_api_url(DEFAULT_API_URL)


def resolve_api_urls() -> list[str]:
    """Use only the configured backend for the active app environment.

    Automatic legacy-domain fallback multiplied mobile request timeouts and
    could route an authenticated user to an old backend with different data.
    Operators can change the configured URL when migrating the service.
    """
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


API_URL = resolve_api_url()


class APIClient:
    def __init__(self, base_url: str | None = None):
        self.base_url = str(base_url or API_URL).rstrip("/")
        self.base_urls = [self.base_url]
        if base_url is None:
            self.base_urls = resolve_api_urls()
            self.base_url = self.base_urls[0]
        self.session = self._new_session()
        self._default_session = self.session
        self._thread_sessions = threading.local()

    def _new_session(self):
        session_obj = requests.Session()
        self._install_retries(session_obj)
        return session_obj

    def _request_session(self):
        # requests.Session is not guaranteed to be thread-safe. Keep connection
        # pools per worker thread so a slow request cannot serialize dashboard
        # refreshes and other independent API calls behind one global lock.
        if self.session is not self._default_session:
            # Preserve injected sessions used by tests and supported callers.
            return self.session
        if threading.current_thread() is threading.main_thread():
            return self.session
        session_obj = getattr(self._thread_sessions, "session", None)
        if session_obj is None:
            session_obj = self._new_session()
            self._thread_sessions.session = session_obj
        return session_obj

    def _install_retries(self, session_obj=None) -> None:
        if Retry is None:
            return

        retry = Retry(
            total=1,
            connect=1,
            read=0,
            status=1,
            backoff_factor=0.2,
            status_forcelist=RETRY_STATUS_CODES,
            # Never replay writes: a response timeout cannot tell whether a
            # financial operation committed on the server.
            allowed_methods=SAFE_FAST_METHODS,
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=8)
        target = session_obj or self.session
        target.mount("https://", adapter)
        target.mount("http://", adapter)

    @staticmethod
    def _safe_json(response):
        try:
            return response.json() if response.content else {}
        except Exception:
            text = (response.text or "").strip()
            return {"detail": sanitize_backend_message(text or f"HTTP {response.status_code}")}

    @staticmethod
    def _android_network_connected():
        """Return Android's active network state, or None when unavailable."""
        if not _is_mobile_platform():
            return None
        try:
            from jnius import autoclass

            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            context = autoclass("android.content.Context")
            manager = activity.getSystemService(context.CONNECTIVITY_SERVICE)
            info = manager.getActiveNetworkInfo() if manager else None
            return bool(info and info.isConnected())
        except Exception:
            return None

    @staticmethod
    def _timeout_message(exc: Exception) -> str:
        if isinstance(exc, requests.exceptions.Timeout):
            return "Slow Network. The request is taking longer than usual. Check your signal and try again."

        if isinstance(exc, requests.exceptions.ConnectionError):
            if APIClient._android_network_connected() is False:
                return "No Internet Connection. Connect to Wi-Fi or mobile data and try again."

            message = str(exc).lower()
            offline_markers = (
                "network is unreachable",
                "no route to host",
                "temporary failure in name resolution",
                "name or service not known",
                "failed to resolve",
                "nodename nor servname provided",
                "getaddrinfo failed",
            )
            if any(marker in message for marker in offline_markers):
                return "No Internet Connection. Check Wi-Fi or mobile data and try again."
            return "Poor Connection. We could not reach Cyber Cash. Check your signal and try again."

        return sanitize_backend_message(exc)

    def _ordered_base_urls(self) -> list[str]:
        urls = []
        active = str(self.base_url or "").rstrip("/")
        if active:
            urls.append(active)
        for base_url in self.base_urls:
            normalized = str(base_url or "").rstrip("/")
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
                request_timeout = _coerce_timeout(timeout)
                if str(method or "").upper() in SAFE_FAST_METHODS and timeout == DEFAULT_TIMEOUT:
                    request_timeout = FAST_TIMEOUT
                response = self._request_session().request(
                    method=method.upper(),
                    url=f"{base_url}{path}",
                    json=payload,
                    params=params,
                    headers=request_headers,
                    timeout=request_timeout,
                )
                data = self._safe_json(response)
                result = {
                    "ok": response.status_code < 400,
                    "status_code": response.status_code,
                    "data": data,
                }
                if response.status_code < 400:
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
                )
                result = {
                    "ok": response.status_code < 400,
                    "status_code": response.status_code,
                    "data": self._safe_json(response),
                }
                if response.status_code < 400:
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
