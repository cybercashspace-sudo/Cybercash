from datetime import datetime, timezone
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from backend.core.config import settings
from backend.dependencies.auth import require_admin
from backend.models import User
from backend.services.binance_service import BinanceApiError, BinanceService


router = APIRouter(prefix="/admin/binance", tags=["Admin Binance"])
logger = logging.getLogger(__name__)
binance_service = BinanceService()
_BTC_DASHBOARD_CACHE: dict = {"ts": 0.0, "payload": None}
_BTC_DASHBOARD_TTL_SECONDS = 8.0


class BinanceWithdrawRequest(BaseModel):
    coin: str = Field(default="BTC", min_length=2, max_length=20)
    address: str = Field(..., min_length=6, max_length=256)
    amount: float = Field(..., gt=0)
    network: str | None = Field(default=None, min_length=2, max_length=64)
    address_tag: str | None = Field(default=None, min_length=1, max_length=128)
    name: str | None = Field(default=None, min_length=1, max_length=64)


@router.get("/health")
async def binance_health(admin_user: User = Depends(require_admin)):
    configured = binance_service.is_configured()
    if not configured:
        return {
            "configured": False,
            "connected": False,
            "base_url": binance_service.base_url,
            "withdrawals_enabled": bool(getattr(settings, "BINANCE_WITHDRAWALS_ENABLED", False)),
            "message": "Add the Binance API key and secret to the backend's private environment settings.",
            "server_time": datetime.now(timezone.utc).isoformat(),
        }

    try:
        # Signed account access verifies the key and its read permission without
        # exposing account data or performing any financial operation.
        await binance_service.get_account()
    except Exception as exc:
        logger.warning("Binance connection check failed (error_type=%s)", type(exc).__name__)
        return {
            "configured": True,
            "connected": False,
            "base_url": binance_service.base_url,
            "withdrawals_enabled": bool(getattr(settings, "BINANCE_WITHDRAWALS_ENABLED", False)),
            "message": "Binance rejected the connection. Check the key, secret, and read permission in the backend settings.",
            "server_time": datetime.now(timezone.utc).isoformat(),
        }

    return {
        "configured": True,
        "connected": True,
        "base_url": binance_service.base_url,
        "withdrawals_enabled": bool(getattr(settings, "BINANCE_WITHDRAWALS_ENABLED", False)),
        "message": "Binance connection verified.",
        "server_time": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/price/{symbol}")
async def get_symbol_price(symbol: str, admin_user: User = Depends(require_admin)):
    try:
        price = await binance_service.get_symbol_price(symbol.upper())
    except BinanceApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    return {"symbol": symbol.upper(), "price": price, "source": "binance", "updated_at": datetime.now(timezone.utc).isoformat()}


@router.get("/balance/{asset}")
async def get_asset_balance(asset: str, admin_user: User = Depends(require_admin)):
    if not binance_service.is_configured():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Binance credentials are not configured. Set BINANCE_API_KEY and BINANCE_SECRET_KEY.",
        )
    try:
        balance = await binance_service.get_asset_balance(asset.upper())
    except BinanceApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    return {
        "asset": str(balance.get("asset") or asset.upper()),
        "free": float(balance.get("free") or 0.0),
        "locked": float(balance.get("locked") or 0.0),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "source": "binance",
    }


@router.get("/deposit-address/{coin}")
async def get_deposit_address(coin: str, network: str | None = None, admin_user: User = Depends(require_admin)):
    if not binance_service.is_configured():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Binance credentials are not configured. Set BINANCE_API_KEY and BINANCE_SECRET_KEY.",
        )
    try:
        payload = await binance_service.get_deposit_address(coin=coin, network=network)
    except BinanceApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    return {
        "coin": coin.upper(),
        "network": payload.get("network"),
        "address": payload.get("address"),
        "tag": payload.get("tag"),
        "url": payload.get("url"),
        "source": "binance",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/deposits/{coin}")
async def list_deposits(coin: str, limit: int = 50, admin_user: User = Depends(require_admin)):
    if not binance_service.is_configured():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Binance credentials are not configured. Set BINANCE_API_KEY and BINANCE_SECRET_KEY.",
        )
    limit = max(1, min(int(limit), 200))
    try:
        rows = await binance_service.get_deposit_history(coin=coin, limit=limit)
    except BinanceApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    return {"coin": coin.upper(), "count": len(rows), "items": rows, "source": "binance"}


@router.post("/withdraw")
async def withdraw_crypto(payload: BinanceWithdrawRequest, admin_user: User = Depends(require_admin)):
    if not bool(getattr(settings, "BINANCE_WITHDRAWALS_ENABLED", False)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Withdrawals are disabled. Set BINANCE_WITHDRAWALS_ENABLED=true only after full security review.",
        )
    if not binance_service.is_configured():
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Binance credentials are not configured. Set BINANCE_API_KEY and BINANCE_SECRET_KEY.",
        )
    try:
        resp = await binance_service.withdraw(
            coin=payload.coin,
            address=payload.address,
            amount=float(payload.amount),
            network=payload.network,
            address_tag=payload.address_tag,
            name=payload.name,
        )
    except BinanceApiError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc))
    return {"status": "submitted", "provider_response": resp, "source": "binance"}


@router.get("/btc/dashboard")
async def get_btc_dashboard(admin_user: User = Depends(require_admin)):
    now = time.time()
    cached_payload = _BTC_DASHBOARD_CACHE.get("payload")
    if cached_payload and (now - float(_BTC_DASHBOARD_CACHE.get("ts", 0.0) or 0.0)) < _BTC_DASHBOARD_TTL_SECONDS:
        return cached_payload

    usd_to_ghs_rate = 12.0
    updated_at = datetime.now(timezone.utc).isoformat()

    try:
        usd_price = await binance_service.get_symbol_price("BTCUSDT")
        price_available = float(usd_price) > 0
    except Exception as exc:
        usd_price = 0.0
        price_available = False
        logger.warning("Binance BTC price lookup failed (error_type=%s)", type(exc).__name__)

    configured = binance_service.is_configured()
    btc_free = 0.0
    btc_locked = 0.0
    deposit_address = None
    deposit_network = None
    deposit_tag = None
    address_status = "not_configured" if not configured else "error"
    address_message = (
        "Add Binance API credentials to the backend's private Render settings."
        if not configured
        else "Unable to load the BTC deposit address. Refresh and try again."
    )
    balance_available = configured

    if configured:
        try:
            balance = await binance_service.get_asset_balance("BTC")
            btc_free = float(balance.get("free") or 0.0)
            btc_locked = float(balance.get("locked") or 0.0)
        except Exception as exc:
            balance_available = False
            logger.warning("Binance BTC balance lookup failed (error_type=%s)", type(exc).__name__)

        try:
            address_payload = await binance_service.get_deposit_address(coin="BTC", network="BTC")
            deposit_address = str(address_payload.get("address") or "").strip() or None
            deposit_network = str(address_payload.get("network") or "").strip() or None
            deposit_tag = address_payload.get("tag")
            if deposit_address:
                address_status = "ready"
                address_message = "BTC deposit address is ready to copy."
            else:
                address_status = "missing"
                address_message = (
                    "Binance did not return a BTC deposit address for this account. "
                    "Check the BTC deposit page in Binance, then refresh."
                )
        except Exception as exc:
            address_status = "error"
            address_message = (
                "Binance could not provide the BTC deposit address. "
                "Check API read permission and BTC deposit access, then refresh."
            )
            logger.warning("Binance BTC deposit address lookup failed (error_type=%s)", type(exc).__name__)

    ghs_value = btc_free * float(usd_price or 0.0) * usd_to_ghs_rate if balance_available and price_available else 0.0
    payload = {
        "configured": configured,
        "asset": "BTC",
        "btc_balance": btc_free,
        "btc_locked": btc_locked,
        "balance_available": balance_available,
        "price_available": price_available,
        "usd_price": float(usd_price or 0.0),
        "usd_to_ghs_rate": usd_to_ghs_rate,
        "ghs_value": float(ghs_value or 0.0),
        "address": deposit_address,
        "network": deposit_network,
        "tag": deposit_tag,
        "address_status": address_status,
        "address_message": address_message,
        "updated_at": updated_at,
        "source": "binance",
    }

    _BTC_DASHBOARD_CACHE["payload"] = payload
    _BTC_DASHBOARD_CACHE["ts"] = now
    return payload
