from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import quote

import httpx

from backend.core.config import settings


class IDataApiError(RuntimeError):
    """Safe provider error; never includes credentials or raw provider payloads."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response: Any | None = None,
        provider_code: str | None = None,
        outcome_unknown: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response = response
        self.provider_code = provider_code
        self.outcome_unknown = bool(outcome_unknown)


class IDataService:
    """Small pooled iDataGH client. All credentials stay on the backend."""

    _shared_client: httpx.AsyncClient | None = None
    _shared_client_factory: Any = None

    def __init__(self) -> None:
        self.api_key = str(getattr(settings, "IDATA_API_KEY", "") or "").strip()
        self.base_url = str(getattr(settings, "IDATA_BASE_URL", "") or "").strip().rstrip("/")
        for endpoint in ("place-order", "airtime-order", "afa-order", "checker-order"):
            if self.base_url.lower().endswith("/" + endpoint):
                self.base_url = self.base_url[: -(len(endpoint) + 1)].rstrip("/")
                break
        self.timeout_seconds = max(3.0, min(float(getattr(settings, "IDATA_TIMEOUT_SECONDS", 12.0) or 12.0), 25.0))

    def is_configured(self) -> bool:
        return bool(self.api_key and self.base_url)

    def _api_root(self) -> str:
        root = str(self.base_url or "").strip().rstrip("/")
        for endpoint in ("place-order", "airtime-order", "afa-order", "checker-order"):
            if root.lower().endswith("/" + endpoint):
                return root[: -(len(endpoint) + 1)].rstrip("/")
        return root

    @classmethod
    async def close_shared_client(cls) -> None:
        client, cls._shared_client = cls._shared_client, None
        cls._shared_client_factory = None
        if client is not None and not bool(getattr(client, "is_closed", False)):
            close = getattr(client, "aclose", None)
            if callable(close):
                await close()

    def _client(self) -> httpx.AsyncClient:
        client = type(self)._shared_client
        if (
            client is None
            or bool(getattr(client, "is_closed", False))
            or type(self)._shared_client_factory is not httpx.AsyncClient
        ):
            timeout = httpx.Timeout(
                self.timeout_seconds,
                connect=min(3.0, self.timeout_seconds),
                read=min(8.0, self.timeout_seconds),
                write=min(5.0, self.timeout_seconds),
                pool=min(3.0, self.timeout_seconds),
            )
            client = httpx.AsyncClient(
                timeout=timeout,
                limits=httpx.Limits(max_connections=30, max_keepalive_connections=10, keepalive_expiry=20.0),
                follow_redirects=False,
            )
            type(self)._shared_client = client
            type(self)._shared_client_factory = httpx.AsyncClient
        return client

    @staticmethod
    def order_receipt(data: dict[str, Any]) -> dict[str, Any]:
        allowed = ("status", "order_status", "order_id", "amount", "network", "beneficiary")
        return {key: data[key] for key in allowed if data.get(key) not in (None, "")}

    async def _request(
        self,
        method: str,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        client_reference: str | None = None,
        idempotent: bool = False,
    ) -> Any:
        if not self.is_configured():
            raise IDataApiError("The service is temporarily unavailable. Please try again shortly.", status_code=503)
        url = f"{self._api_root()}/{endpoint.strip('/')}"
        headers = {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if client_reference:
            headers["Idempotency-Key"] = str(client_reference)[:100]

        attempts = 2 if method.upper() == "GET" or (idempotent and client_reference) else 1
        last_error: Exception | None = None
        for attempt in range(attempts):
            try:
                client = self._client()
                if method.upper() == "GET":
                    response = await client.get(url, params=params or {}, headers=headers)
                else:
                    response = await client.post(url, json=payload, headers=headers)
                try:
                    data = response.json()
                except ValueError:
                    data = None

                if response.status_code >= 400:
                    provider_code = None
                    if isinstance(data, dict):
                        provider_code = str(data.get("code") or data.get("error") or "").strip()[:80] or None
                    reference_conflict = response.status_code == 409 and provider_code in {
                        "duplicate_order", "request_in_progress"
                    }
                    transient = response.status_code in {408, 425, 429, 500, 502, 503, 504} or reference_conflict
                    if transient and attempt + 1 < attempts:
                        await asyncio.sleep(0.25 * (attempt + 1))
                        continue
                    raise IDataApiError(
                        "The provider is still confirming this request. Check its status before retrying."
                        if transient
                        else "The provider could not accept this request. Check the details and try again.",
                        status_code=response.status_code,
                        provider_code=provider_code,
                        outcome_unknown=(transient or reference_conflict) and method.upper() == "POST",
                    )
                if not isinstance(data, dict):
                    raise IDataApiError(
                        "The provider returned an unreadable response. Check the order status before retrying.",
                        status_code=response.status_code,
                        outcome_unknown=method.upper() == "POST",
                    )
                if str(data.get("status") or "").strip().lower() in {"error", "failed"}:
                    provider_code = str(data.get("code") or data.get("error") or "").strip()[:80] or None
                    raise IDataApiError(
                        "The provider could not accept this request. Check the details and try again.",
                        status_code=response.status_code,
                        provider_code=provider_code,
                        response=data,
                    )
                return data
            except IDataApiError:
                raise
            except (httpx.TimeoutException, httpx.NetworkError, httpx.ProtocolError) as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.25 * (attempt + 1))
                    continue
                raise IDataApiError(
                    "The provider is still confirming this request. Check the order status before retrying."
                    if method.upper() == "POST"
                    else "The provider is temporarily unavailable. Please refresh shortly.",
                    outcome_unknown=method.upper() == "POST",
                ) from exc
            except httpx.HTTPError as exc:
                raise IDataApiError(
                    "The provider is temporarily unavailable. Please try again shortly.",
                    outcome_unknown=method.upper() == "POST",
                ) from exc
        raise IDataApiError("The provider is temporarily unavailable.", outcome_unknown=bool(last_error))

    async def place_order(self, *, network: str, beneficiary: str, bundle_package_id: int) -> dict[str, Any]:
        return await self._request(
            "POST",
            "place-order",
            payload={
                "network": str(network or "").strip().lower(),
                "beneficiary": str(beneficiary or "").strip(),
                "pa_data-bundle-packages": int(bundle_package_id),
            },
        )

    async def place_airtime_order(
        self, *, network: str, beneficiary: str, amount: float, client_reference: str
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "airtime-order",
            payload={
                "network": str(network or "").strip().lower(),
                "beneficiary": str(beneficiary or "").strip(),
                "amount": float(amount),
                "client_reference": str(client_reference)[:100],
            },
            client_reference=client_reference,
            idempotent=True,
        )

    async def airtime_info(self) -> dict[str, Any]:
        data = await self._request("GET", "airtime-info")
        if not isinstance(data.get("networks"), list):
            raise IDataApiError("Live airtime options are temporarily unavailable.")
        return data

    async def airtime_status(
        self, *, reference: str | None = None, client_reference: str | None = None
    ) -> dict[str, Any]:
        if reference:
            endpoint = f"airtime-status/{quote(str(reference).strip(), safe='')}"
            params = None
        elif client_reference:
            endpoint = "airtime-status"
            params = {"client_reference": str(client_reference)[:100]}
        else:
            raise IDataApiError("An airtime order reference is required to check status.")
        data = await self._request("GET", endpoint, params=params)
        if not data.get("order_status"):
            raise IDataApiError("The provider has not returned an airtime status yet.", response=data)
        return data

    async def afa_order(self, *, fields: dict[str, str]) -> dict[str, Any]:
        required = ("full_name", "phone_number", "town", "occupation", "id_type", "idnumber")
        payload = {key: str(fields.get(key) or "").strip() for key in required}
        if any(not payload[key] for key in required):
            raise IDataApiError("Complete all required registration details.", status_code=400)
        return await self._request("POST", "afa-order", payload=payload)

    async def checker_info(self) -> dict[str, Any]:
        data = await self._request("GET", "checker-info")
        if not isinstance(data.get("exams"), list):
            raise IDataApiError("Live checker prices are temporarily unavailable.")
        return data

    async def checker_order(self, *, exam: str, phone: str | None, client_reference: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "exam": str(exam or "").strip().lower(),
            "client_reference": str(client_reference)[:100],
        }
        if phone:
            payload["phone"] = str(phone).strip()
        return await self._request(
            "POST", "checker-order", payload=payload,
            client_reference=client_reference, idempotent=True,
        )

    async def checker_retrieve(self, *, order_id: int | str) -> dict[str, Any]:
        value = str(order_id or "").strip()
        if not value.isdigit():
            raise IDataApiError("A valid checker order number is required.", status_code=400)
        return await self._request("GET", f"checker-order/{quote(value, safe='')}")

    async def _get(self, endpoint: str, *, params: dict[str, Any] | None = None) -> Any:
        return await self._request("GET", endpoint, params=params)

    async def fetch_packages(self, *, network: str) -> list[dict[str, Any]]:
        data = await self._get("packages", params={"network": str(network or "").strip().lower()})
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict):
            for key in ("packages", "data", "results", "items"):
                value = data.get(key)
                if isinstance(value, list):
                    return [item for item in value if isinstance(item, dict)]
        raise IDataApiError("Live data packages are temporarily unavailable.")

    async def wallet_balance(self) -> dict[str, Any]:
        data = await self._get("wallet-balance")
        if not isinstance(data, dict):
            raise IDataApiError("Provider wallet information is temporarily unavailable.")
        return data

    async def order_status(self, *, order_id: int | str) -> dict[str, Any]:
        value = str(order_id or "").strip()
        if not value:
            raise IDataApiError("A provider order reference is required to check status.")
        data = await self._get(f"order-status/{quote(value, safe='')}")
        if not isinstance(data, dict):
            raise IDataApiError("The provider has not returned an order status yet.")
        return data


