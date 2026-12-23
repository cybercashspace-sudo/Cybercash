from __future__ import annotations

from services.market_service import MarketService


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_public_exchange_fallback_does_not_invent_ghs_rate(monkeypatch):
    service = MarketService()
    monkeypatch.setattr(service, "get_json", lambda *_args, **_kwargs: (_ for _ in ()).throw(TimeoutError()))
    monkeypatch.setattr(
        "services.market_service.requests.get",
        lambda *_args, **_kwargs: _Response({
            "lastPrice": "65000.25",
            "priceChangePercent": "1.2",
            "highPrice": "66000",
            "lowPrice": "64000",
            "volume": "42",
        }),
    )

    snapshot = service.get_btc_snapshot()

    assert snapshot["last_price_usdt"] == 65000.25
    assert snapshot["price_change_percent_24h"] == 1.2
    assert snapshot["source"] == "binance_public"
    assert snapshot["usd_to_ghs_rate"] is None
    assert snapshot["estimated_ghs_per_btc"] is None
    assert snapshot["fx_updated_at"] is None


def test_public_exchange_fallback_rejects_invalid_quote(monkeypatch):
    service = MarketService()
    monkeypatch.setattr(service, "get_json", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        "services.market_service.requests.get",
        lambda *_args, **_kwargs: _Response({"lastPrice": "nan"}),
    )

    snapshot = service.get_btc_snapshot()

    assert "error" in snapshot
    assert "last_price_usdt" not in snapshot
