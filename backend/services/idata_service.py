from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

import httpx
import time

from backend.core.config import settings


_logger = logging.getLogger(__name__)
_PROVIDER_ERROR_CODES = {
    "invalid_request",
    "invalid_network",
    "invalid_beneficiary",
    "invalid_amount",
    "no_key",
    "invalid_key",
    "access_denied",
    "low_balance",
    "network_disabled",
    "duplicate_order",
    "request_in_progress",
    "api_paused",
    "invalid_exam",
    "invalid_phone",
    "out_of_stock",
}


def _provider_error_code(data: Any) -> str | None:
    """Read only a documented, allowlisted code from provider JSON."""
    if not isinstance(data, dict):
        return None
    for key in ("code", "error_code", "error"):
        value = data.get(key)
        if isinstance(value, str) and value.strip().lower() in _PROVIDER_ERROR_CODES:
            return value.strip().lower()
        if isinstance(value, dict):
            nested = _provider_error_code(value)
            if nested:
                return nested
    for key in ("data", "details"):
        nested = _provider_error_code(data.get(key))
        if nested:
            return nested
    return None


class IDataApiError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response: Any | None = None,
        outcome_unknown: bool = False,
        provider_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response = response
        self.outcome_unknown = bool(outcome_unknown)
        self.provider_code = provider_code if provider_code in _PROVIDER_ERROR_CODES else None

    def public_order_rejection(self, *, refunded: bool) -> str:
        """Return safe, actionable text without exposing provider response details."""
        if self.provider_code is None and self.status_code == 404:
            message = "The data service endpoint is unavailable. Please contact support before trying again."
        else:
            messages = {
            "invalid_request": "Please refresh the bundle list and try again.",
            "invalid_network": "Bundles for this network are temporarily unavailable.",
            "invalid_beneficiary": "Check the recipient phone number and try again.",
            "invalid_amount": "This bundle price is unavailable. Refresh the list and choose another bundle.",
            "no_key": "Data purchases are temporarily unavailable. Please try again later.",
            "invalid_key": "Data purchases are temporarily unavailable. Please try again later.",
            "access_denied": "Data purchases are temporarily unavailable. Please try again later.",
            "low_balance": "The data provider is temporarily unable to complete purchases. Please try again later.",
            "network_disabled": "Bundles for this network are temporarily unavailable.",
            "duplicate_order": "A matching request was declined. Check your transactions before trying again.",
            "request_in_progress": "The data provider is busy. Please wait a moment before trying again.",
            "api_paused": "The data provider is undergoing maintenance. Please try again later.",
            }
            message = messages.get(
                self.provider_code,
                "We couldn't submit this data order. Please try again shortly.",
            )
        if refunded:
            return f"{message} Your balance has been refunded."
        return message


class IDataService:
    def __init__(self) -> None:
        self.api_key = str(getattr(settings, "IDATA_API_KEY", "") or "").strip()
        self.base_url = str(getattr(settings, "IDATA_BASE_URL", "") or "").strip().rstrip("/")
        if self.base_url.lower().endswith("/place-order"):
            self.base_url = self.base_url[: -len("/place-order")]
        self.timeout_seconds = float(getattr(settings, "IDATA_TIMEOUT_SECONDS", 12.0) or 12.0)
        self._airtime_info_cache = None
        self._airtime_info_cached_at = 0.0

    def is_configured(self) -> bool:
        return bool(self.api_key and self.base_url)

    def _api_root(self) -> str:
        """Use the documented API root even when config contains /place-order."""
        root = str(self.base_url or "").strip().rstrip("/")
        if root.lower().endswith("/place-order"):
            root = root[:-len("/place-order")].rstrip("/")
        return root

    @staticmethod
    def order_receipt(data: dict[str, Any]) -> dict[str, Any]:
        """Keep only fields required by the app; omit provider internals."""
        allowed = ("status", "order_status", "order_id", "amount", "network", "beneficiary")
        return {key: data[key] for key in allowed if data.get(key) not in (None, "")}

    async def place_order(self, *, network: str, beneficiary: str, bundle_package_id: int) -> dict:
        if not self.api_key:
            raise IDataApiError("IDATA_API_KEY is not configured.")
        if not self.base_url:
            raise IDataApiError("IDATA_BASE_URL is not configured.")

        # Accept either the documented API root or the complete endpoint URL.
        url = f"{self._api_root()}/place-order"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "network": str(network or "").strip(),
            "beneficiary": str(beneficiary or "").strip(),
            "pa_data-bundle-packages": int(bundle_package_id),
        }

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_seconds)) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.ConnectTimeout as exc:
            raise IDataApiError("The data provider is temporarily unavailable. Please try again shortly.") from exc
        except httpx.TimeoutException as exc:
            raise IDataApiError(
                "The provider is still confirming this order. Check its status before retrying.",
                outcome_unknown=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise IDataApiError(
                "The provider is still confirming this order. Check its status before retrying.",
                outcome_unknown=True,
            ) from exc

        try:
            data = response.json()
        except ValueError:
            data = None

        if response.status_code >= 400:
            code = _provider_error_code(data)
            if response.status_code < 500:
                _logger.warning(
                    "iData bundle order rejected (HTTP %s, provider code %s)",
                    response.status_code,
                    code or "unclassified",
                )
            raise IDataApiError(
                "The data provider could not accept this order. No bundle was purchased."
                if response.status_code < 500
                else "The provider is still confirming this order. Check its status before retrying.",
                status_code=response.status_code,
                outcome_unknown=response.status_code >= 500,
                provider_code=code,
            )

        # Some provider errors are returned in a 2xx JSON envelope. Treat an
        # explicit rejection as definitive so both app users and agents receive
        # the same safe message and the backend follows its refund path.
        provider_status = str(data.get("status") or "").strip().lower() if isinstance(data, dict) else ""
        if provider_status in {"error", "failed", "failure", "rejected", "cancelled", "canceled"}:
            code = _provider_error_code(data)
            _logger.warning(
                "iData bundle order rejected (HTTP %s, provider code %s)",
                response.status_code,
                code or "unclassified",
            )
            raise IDataApiError(
                "The data provider could not accept this order. No bundle was purchased.",
                status_code=response.status_code,
                provider_code=code,
            )

        if not isinstance(data, dict):
            raise IDataApiError(
                "The data provider returned an unreadable response. Check order status before retrying.",
                status_code=response.status_code,
                outcome_unknown=True,
            )

        return data

    async def register_afa(
        self,
        *,
        full_name: str,
        phone_number: str,
        town: str,
        occupation: str,
        id_type: str,
        idnumber: str,
    ) -> dict[str, Any]:
        """Submit AFA details to iData without persisting or logging identity data."""
        if not self.api_key or not self.base_url:
            raise IDataApiError("AFA registration is temporarily unavailable.")

        url = f"{self.base_url}/afa-order"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "full_name": str(full_name or "").strip(),
            "phone_number": str(phone_number or "").strip(),
            "town": str(town or "").strip(),
            "occupation": str(occupation or "").strip(),
            "id_type": str(id_type or "").strip(),
            "idnumber": str(idnumber or "").strip(),
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_seconds)) as client:
                response = await client.post(url, json=payload, headers=headers)
        except httpx.ConnectTimeout as exc:
            raise IDataApiError("The AFA service is temporarily unavailable. Please try again shortly.") from exc
        except (httpx.TimeoutException, httpx.HTTPError) as exc:
            raise IDataApiError(
                "The provider may still be processing this registration. Do not submit it again yet; contact support with your phone number.",
                outcome_unknown=True,
            ) from exc

        try:
            data = response.json()
        except ValueError:
            data = None

        if response.status_code >= 500:
            raise IDataApiError(
                "The provider may still be processing this registration. Do not submit it again yet; contact support.",
                status_code=response.status_code,
                outcome_unknown=True,
            )
        if response.status_code >= 400:
            raise IDataApiError(
                "The AFA registration was not accepted. Check the details and provider availability.",
                status_code=response.status_code,
            )
        if not isinstance(data, dict):
            raise IDataApiError(
                "The provider response could not confirm this registration. Do not submit it again yet; contact support.",
                status_code=response.status_code,
                outcome_unknown=True,
            )
        provider_status = str(data.get("status") or "").strip().lower()
        if provider_status not in {"success", "successful", "completed", "ok"}:
            raise IDataApiError(
                "The provider did not accept this AFA registration. Check the details and try again later.",
                status_code=response.status_code,
            )
        if data.get("order_id") in (None, ""):
            raise IDataApiError(
                "The provider may have accepted this registration but returned no order reference. Do not submit it again; contact support.",
                status_code=response.status_code,
                outcome_unknown=True,
            )

        # Keep the identity number out of the response and application logs.
        return {
            "status": "success",
            "order_id": str(data["order_id"])[:80],
            "amount": data.get("amount"),
            "type": "AFA",
            "full_name": payload["full_name"],
            "phone_number": payload["phone_number"],
        }

    @staticmethod
    def _checker_website(exam: str) -> str:
        return (
            "https://eresults.waecgh.org/"
            if str(exam or "").strip().lower() == "bece"
            else "https://ghana.waecdirect.org/"
        )

    async def checker_info(self) -> dict[str, Any]:
        """Return only supported checker prices and stock, never provider balance."""
        if not self.is_configured():
            raise IDataApiError("Results checker purchases are temporarily unavailable.")
        data = await self._get("checker-info")
        if not isinstance(data, dict) or not isinstance(data.get("exams"), list):
            raise IDataApiError("Live results checker availability is temporarily unavailable.")
        exams = []
        for item in data["exams"]:
            if not isinstance(item, dict):
                continue
            exam = str(item.get("exam") or "").strip().lower()
            if exam not in {"bece", "wassce"}:
                continue
            try:
                price = round(float(item.get("price")), 2)
            except (TypeError, ValueError):
                continue
            raw_stock = item.get("in_stock")
            in_stock = raw_stock is True or str(raw_stock or "").strip().lower() in {"1", "true", "yes", "available"}
            exams.append({
                "exam": exam,
                "name": "BECE" if exam == "bece" else "WASSCE",
                "price": price,
                "in_stock": in_stock,
                "website": self._checker_website(exam),
            })
        return {"status": "success", "currency": "GHS", "exams": exams}

    async def place_checker_order(
        self,
        *,
        exam: str,
        phone: str = "",
        client_reference: str,
    ) -> dict[str, Any]:
        """Buy a checker using provider idempotency; never persist or log credentials."""
        if not self.is_configured():
            raise IDataApiError("Results checker purchases are temporarily unavailable.")
        normalized_exam = str(exam or "").strip().lower()
        reference = str(client_reference or "").strip()
        if normalized_exam not in {"bece", "wassce"}:
            raise IDataApiError("Choose BECE or WASSCE.")
        if not reference or len(reference) > 100:
            raise IDataApiError("A valid order reference is required.")

        payload: dict[str, Any] = {
            "exam": normalized_exam,
            "client_reference": reference,
        }
        if phone:
            payload["phone"] = str(phone).strip()
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_seconds)) as client:
                response = await client.post(
                    f"{self.base_url}/checker-order",
                    json=payload,
                    headers=headers,
                )
        except httpx.ConnectTimeout as exc:
            raise IDataApiError(
                "The purchase could not be confirmed. Retry using the same request reference.",
                outcome_unknown=True,
            ) from exc
        except (httpx.TimeoutException, httpx.HTTPError) as exc:
            raise IDataApiError(
                "The purchase could not be confirmed. Retry using the same request reference.",
                outcome_unknown=True,
            ) from exc

        try:
            data = response.json()
        except ValueError:
            data = None

        code = _provider_error_code(data)
        provider_status = str(data.get("status") or "").strip().lower() if isinstance(data, dict) else ""
        if response.status_code >= 500:
            raise IDataApiError(
                "The purchase could not be confirmed. Retry using the same request reference.",
                status_code=response.status_code,
                outcome_unknown=True,
                provider_code=code,
            )
        if response.status_code >= 400 or provider_status in {"error", "failed", "failure", "rejected"}:
            raise IDataApiError(
                "The provider did not accept this checker purchase.",
                status_code=response.status_code,
                provider_code=code,
            )
        if not isinstance(data, dict) or provider_status not in {"success", "successful", "completed", "ok"}:
            raise IDataApiError(
                "The purchase could not be confirmed. Retry using the same request reference.",
                status_code=response.status_code,
                outcome_unknown=True,
                provider_code=code,
            )

        order_id = str(data.get("order_id") or "").strip()
        pin = str(data.get("pin") or "").strip()
        serial = str(data.get("serial") or "").strip()
        if not order_id or not pin or not serial:
            raise IDataApiError(
                "The provider may have accepted the purchase but did not return the checker details. Retry using the same request reference.",
                status_code=response.status_code,
                outcome_unknown=True,
            )

        # PIN and serial are returned only for this authenticated purchase
        # response. They are never stored or written to logs.
        return {
            "status": "success",
            "type": "checker",
            "order_id": order_id[:80],
            "client_reference": reference,
            "exam": "BECE" if normalized_exam == "bece" else "WASSCE",
            "pin": pin[:64],
            "serial": serial[:64],
            "amount": data.get("amount"),
            "website": self._checker_website(normalized_exam),
            **({"duplicate": True} if data.get("duplicate") is True else {}),
        }

    async def retrieve_checker(self, *, order_id: str | int) -> dict[str, Any]:
        """Retrieve an owned provider order; callers enforce local agent ownership."""
        value = str(order_id or "").strip()
        if not value or not value.isdigit():
            raise IDataApiError("A valid checker order number is required.")
        data = await self._get(f"checker-order/{quote(value, safe='')}")
        if not isinstance(data, dict) or str(data.get("status") or "").strip().lower() not in {"success", "successful", "completed", "ok"}:
            raise IDataApiError("The checker details are not available for this order.")
        exam = str(data.get("exam") or "").strip().lower()
        if exam not in {"bece", "wassce"}:
            raise IDataApiError("The checker details are not available for this order.")
        pin = str(data.get("pin") or "").strip()
        serial = str(data.get("serial") or "").strip()
        if not pin or not serial:
            raise IDataApiError("The checker details are not available for this order.")
        return {
            "status": "success",
            "type": "checker",
            "order_id": value,
            "exam": "BECE" if exam == "bece" else "WASSCE",
            "pin": pin[:64],
            "serial": serial[:64],
            "amount": data.get("amount"),
            "website": self._checker_website(exam),
            **({"order_status": str(data.get("order_status"))[:40]} if data.get("order_status") else {}),
        }

    async def airtime_info(self) -> dict[str, Any]:
        if self._airtime_info_cache is not None and time.monotonic() - self._airtime_info_cached_at < 45:
            return dict(self._airtime_info_cache)
        data = await self._get("airtime-info")
        if not isinstance(data, dict) or not isinstance(data.get("networks"), list):
            raise IDataApiError("Live airtime options are temporarily unavailable.")
        self._airtime_info_cache = dict(data)
        self._airtime_info_cached_at = time.monotonic()
        return data

    async def place_airtime_order(self, *, network: str, beneficiary: str, amount: float, client_reference: str) -> dict[str, Any]:
        if not self.is_configured():
            raise IDataApiError("Airtime purchases are temporarily unavailable.")
        payload = {
            "network": str(network or "").strip().lower(),
            "beneficiary": str(beneficiary or "").strip(),
            "amount": round(float(amount), 2),
            "client_reference": str(client_reference or "").strip()[:100],
        }
        if not payload["client_reference"]:
            raise IDataApiError("An order reference could not be created.")
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_seconds)) as client:
                response = await client.post(f"{self.base_url}/airtime-order", json=payload, headers=headers)
        except httpx.ConnectTimeout as exc:
            raise IDataApiError("The airtime provider is unavailable. Please try shortly.") from exc
        except (httpx.TimeoutException, httpx.HTTPError) as exc:
            raise IDataApiError("Your order is being confirmed. Check its status before retrying.", outcome_unknown=True) from exc
        try:
            data = response.json()
        except ValueError:
            data = None
        if response.status_code >= 500:
            raise IDataApiError("Your order is being confirmed. Check its status before retrying.", status_code=response.status_code, outcome_unknown=True)
        if response.status_code >= 400:
            raise IDataApiError("The airtime provider could not accept this order.", status_code=response.status_code)
        if not isinstance(data, dict) or str(data.get("status", "")).lower() != "success":
            raise IDataApiError("The provider response is incomplete. Check the order status.", outcome_unknown=True)
        return data

    async def airtime_status(self, *, reference: str | None = None, client_reference: str | None = None) -> dict[str, Any]:
        if reference:
            data = await self._get(f"airtime-status/{quote(str(reference).strip(), safe='')}")
        elif client_reference:
            data = await self._get("airtime-status", params={"client_reference": str(client_reference).strip()})
        else:
            raise IDataApiError("An airtime order reference is required.")
        if not isinstance(data, dict):
            raise IDataApiError("The provider returned an unreadable status.")
        return data

    async def _get(self, endpoint: str, *, params: dict[str, Any] | None = None) -> Any:
        if not self.api_key:
            raise IDataApiError("IDATA_API_KEY is not configured.")
        if not self.base_url:
            raise IDataApiError("IDATA_BASE_URL is not configured.")

        url = f"{self._api_root()}/{endpoint.strip('/')}"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_seconds)) as client:
                response = await client.get(url, params=params or {}, headers=headers)
        except httpx.TimeoutException as exc:
            raise IDataApiError("The data provider is taking longer than expected. Please try again shortly.") from exc
        except httpx.HTTPError as exc:
            raise IDataApiError("The data provider is temporarily unavailable. Please try again shortly.") from exc

        try:
            data = response.json()
        except ValueError:
            data = None

        if response.status_code >= 400:
            raise IDataApiError(
                "Live data bundle information is temporarily unavailable. Please refresh shortly.",
                status_code=response.status_code,
            )

        return data

    async def fetch_packages(self, *, network: str) -> list[dict[str, Any]]:
        data = await self._get("packages", params={"network": str(network or "").strip().lower()})
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        if isinstance(data, dict):
            for key in ("packages", "data", "results", "items"):
                value = data.get(key)
                if isinstance(value, list):
                    return [item for item in value if isinstance(item, dict)]
        raise IDataApiError("Unexpected iData packages response format.", response=data)

    async def wallet_balance(self) -> dict[str, Any]:
        data = await self._get("wallet-balance")
        if not isinstance(data, dict):
            raise IDataApiError("Unexpected iData wallet response format.", response=data)
        return data

    async def order_status(self, *, order_id: int | str) -> dict[str, Any]:
        value = str(order_id or "").strip()
        if not value:
            raise IDataApiError("A provider order reference is required to check status.")
        # iData documents this as /order-status/{order_id}, not a query string.
        data = await self._get(f"order-status/{quote(value, safe='')}")
        if not isinstance(data, dict):
            raise IDataApiError("Unexpected iData order status response format.", response=data)
        return data
