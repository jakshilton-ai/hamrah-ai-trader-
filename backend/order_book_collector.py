"""Public, read-only Coinbase L2 snapshot collector for BTC/USD and ETH/USD."""
from __future__ import annotations

import math
from datetime import datetime, timezone

import httpx

PRODUCTS = {"BTCUSD": "BTC-USD", "ETHUSD": "ETH-USD"}
BOOK_URL = "https://api.coinbase.com/api/v3/brokerage/market/product_book"
MAX_LEVELS = 50


def _normalize_levels(raw, side: str) -> list[list[float]]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_LEVELS:
        raise ValueError(f"Coinbase {side} must contain 1..{MAX_LEVELS} levels")
    result = []
    for level in raw:
        if not isinstance(level, dict):
            raise ValueError(f"Invalid Coinbase {side} level")
        try:
            price = float(level["price"])
            size = float(level["size"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Invalid Coinbase {side} price/size") from exc
        if not math.isfinite(price) or not math.isfinite(size) or price <= 0 or size <= 0:
            raise ValueError(f"Coinbase {side} price/size must be finite and positive")
        if result:
            previous = result[-1][0]
            if (side == "bids" and price >= previous) or (side == "asks" and price <= previous):
                raise ValueError(f"Coinbase {side} are not strictly price sorted")
        result.append([price, size])
    return result


async def collect_public_order_book(
    client: httpx.AsyncClient, symbol: str, *, observed_at: str | None = None
) -> dict:
    """Fetch one public snapshot. observed_at is client receipt time, not exchange time."""
    normalized = symbol.strip().upper() if isinstance(symbol, str) else ""
    if normalized not in PRODUCTS:
        raise ValueError("Only BTCUSD and ETHUSD public order books are enabled")
    product_id = PRODUCTS[normalized]
    response = await client.get(BOOK_URL, params={"product_id": product_id, "limit": MAX_LEVELS})
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get("pricebook"), dict):
        raise ValueError("Coinbase returned an invalid product-book payload")
    book = payload["pricebook"]
    if book.get("product_id") != product_id:
        raise ValueError("Coinbase product_id does not match the requested symbol")
    bids = _normalize_levels(book.get("bids"), "bids")
    asks = _normalize_levels(book.get("asks"), "asks")
    if bids[0][0] >= asks[0][0]:
        raise ValueError("Coinbase returned a crossed or locked order book")
    timestamp = observed_at or datetime.now(timezone.utc).isoformat()
    try:
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone required")
        timestamp = parsed.astimezone(timezone.utc).isoformat()
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("observed_at must be a timezone-aware ISO-8601 timestamp") from exc
    return {
        "symbol": normalized,
        "product_id": product_id,
        "exchange": "Coinbase Advanced public market data",
        "source_url": BOOK_URL,
        "observed_at": timestamp,
        "timestamp_basis": "client_received_utc",
        "book_level": 2,
        "bids": bids,
        "asks": asks,
        "bid_levels": len(bids),
        "ask_levels": len(asks),
        "sequence": payload.get("sequence"),
        "notice": "Public L2 snapshot only; not an executable quote or fill guarantee.",
    }
