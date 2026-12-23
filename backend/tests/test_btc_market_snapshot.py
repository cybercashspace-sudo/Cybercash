from backend.routes import crypto


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def _clear_market_cache():
    crypto._btc_market_cache.update(payload=None, updated_at=0.0)


def test_btc_market_uses_live_btc_and_usd_ghs_quotes(monkeypatch):
    _clear_market_cache()
    crypto._fx_cache.update(rate=None, updated_at=0.0, source_updated_at=None, source=None)
    responses = iter([
        _Response({
            "lastPrice": "65000",
            "priceChangePercent": "2.5",
            "highPrice": "66000",
            "lowPrice": "63000",
            "volume": "1000",
        }),
        _Response({
            "result": "success",
            "base_code": "USD",
            "rates": {"GHS": 11.5},
            "time_last_update_utc": "Fri, 27 Nov 2026 00:00:00 +0000",
        }),
    ])
    monkeypatch.setattr(crypto.requests, "get", lambda *_args, **_kwargs: next(responses))

    snapshot = crypto.get_btc_market_snapshot()

    assert snapshot["last_price_usdt"] == 65000
    assert snapshot["usd_to_ghs_rate"] == 11.5
    assert snapshot["estimated_ghs_per_btc"] == 747500
    assert snapshot["fx_source"] == "ExchangeRate-API"
    assert snapshot["fx_updated_at"] == "Fri, 27 Nov 2026 00:00:00 +0000"



def test_btc_market_uses_api_ghana_when_public_fx_fallback_is_unavailable(monkeypatch):
    _clear_market_cache()
    crypto._fx_cache.update(rate=None, updated_at=0.0, source_updated_at=None, source=None)
    requested = []

    def fake_get(url, **_kwargs):
        requested.append(url)
        if "binance" in url:
            return _Response({"lastPrice": "65000"})
        if "open.er-api.com" in url:
            raise RuntimeError("public FX unavailable")
        return _Response({
            "data": {
                "latest_value": 12.25,
                "latest_at": "2026-12-23T00:00:00+00:00",
                "stale": False,
            }
        })

    monkeypatch.setattr(crypto.requests, "get", fake_get)
    snapshot = crypto.get_btc_market_snapshot()

    assert snapshot["usd_to_ghs_rate"] == 12.25
    assert snapshot["estimated_ghs_per_btc"] == 796250
    assert snapshot["fx_source"] == "API Ghana"
    assert "open.er-api.com" in requested[1]
    assert "connect.apighana.com" in requested[2]

def test_btc_market_keeps_usd_quote_when_fx_is_unavailable(monkeypatch):
    _clear_market_cache()
    crypto._fx_cache.update(rate=None, updated_at=0.0, source_updated_at=None, source=None)
    responses = iter([
        _Response({
            "lastPrice": "65000",
            "priceChangePercent": "2.5",
            "highPrice": "66000",
            "lowPrice": "63000",
            "volume": "1000",
        }),
        RuntimeError("provider details must not be shown"),
    ])

    def fake_get(*_args, **_kwargs):
        item = next(responses)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(crypto.requests, "get", fake_get)

    snapshot = crypto.get_btc_market_snapshot()

    assert snapshot["last_price_usdt"] == 65000
    assert snapshot["usd_to_ghs_rate"] is None
    assert snapshot["estimated_ghs_per_btc"] is None
    assert snapshot["fx_source"] is None


def test_btc_market_falls_back_to_binance_general_api(monkeypatch):
    _clear_market_cache()
    crypto._fx_cache.update(rate=None, updated_at=0.0, source_updated_at=None, source=None)
    requested = []

    def fake_get(url, **_kwargs):
        requested.append(url)
        if "data-api.binance.vision" in url:
            raise RuntimeError("market-data host unavailable")
        if "api.binance.com" in url:
            return _Response({
                "lastPrice": "65000",
                "priceChangePercent": "2.5",
                "highPrice": "66000",
                "lowPrice": "63000",
                "volume": "1000",
            })
        raise RuntimeError("FX unavailable")

    monkeypatch.setattr(crypto.requests, "get", fake_get)

    snapshot = crypto.get_btc_market_snapshot()

    assert snapshot["last_price_usdt"] == 65000
    assert requested[:2] == list(crypto._BTC_MARKET_ENDPOINTS)


def test_btc_market_reuses_short_lived_snapshot(monkeypatch):
    _clear_market_cache()
    crypto._fx_cache.update(rate=None, updated_at=0.0, source_updated_at=None, source=None)
    market_requests = []

    def fake_get(url, **_kwargs):
        if "binance" in url:
            market_requests.append(url)
            return _Response({"lastPrice": "65000"})
        raise RuntimeError("FX unavailable")

    monkeypatch.setattr(crypto.requests, "get", fake_get)

    first = crypto.get_btc_market_snapshot()
    second = crypto.get_btc_market_snapshot()

    assert first == second
    assert len(market_requests) == 1

