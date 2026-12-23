from __future__ import annotations

from datetime import datetime, timezone
import math

import requests

from core.message_sanitizer import sanitize_backend_message
from services.api import FAST_TIMEOUT
from services.base_service import BaseApiService


class MarketService(BaseApiService):
    def get_btc_snapshot(self) -> dict:
        try:
            payload = self.get_json("/crypto/market/btc", timeout=FAST_TIMEOUT)
            if isinstance(payload, dict) and payload.get("last_price_usdt") is not None:
                return payload
        except Exception:
            pass

        try:
            response = requests.get("https://data-api.binance.vision/api/v3/ticker/24hr?symbol=BTCUSDT", timeout=5)
            response.raise_for_status()
            market = response.json()
            last_price = float(market.get("lastPrice") or market.get("price") or 0.0)
            if not math.isfinite(last_price) or last_price <= 0:
                raise ValueError("Invalid BTC market quote")
            return {
                "symbol": "BTCUSDT",
                "network": "Bitcoin",
                "min_deposit_btc": 0.0001,
                "withdrawal_fee_btc": 0.00005,
                "last_price_usdt": last_price,
                "price_change_percent_24h": float(market.get("priceChangePercent") or 0.0),
                "high_price_usdt": float(market.get("highPrice") or 0.0),
                "low_price_usdt": float(market.get("lowPrice") or 0.0),
                "volume_btc": float(market.get("volume") or 0.0),
                # This public exchange fallback only has a USD quote. Never
                # invent a fiat conversion when the backend FX feed is down.
                "usd_to_ghs_rate": None,
                "estimated_ghs_per_btc": None,
                "fx_updated_at": None,
                "fx_source": None,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "source": "binance_public",
            }
        except Exception as exc:
            return {"error": sanitize_backend_message(exc, fallback="Unable to load BTC market data.")}
