"""Paginated, read-only Coinbase historical OHLCV ingestion for research."""
from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone

import httpx

COINBASE_PRODUCTS = {
    "BTCUSD": "BTC-USD",
    "ETHUSD": "ETH-USD",
    "SOLUSD": "SOL-USD",
    "XRPUSD": "XRP-USD",
}
INTERVAL_SECONDS = {"1h": 3600, "4h": 14400, "1d": 86400}
MAX_CANDLES_PER_REQUEST = 299
BASE_URL = "https://api.exchange.coinbase.com"


def build_time_windows(start: int, end: int, granularity: int, chunk_size: int = MAX_CANDLES_PER_REQUEST):
    """Return contiguous half-open windows, each requesting fewer than 300 buckets."""
    if start < 0 or end <= start or granularity <= 0 or chunk_size < 1 or chunk_size > 299:
        raise ValueError("Invalid historical time range.")
    windows = []
    cursor = start
    width = granularity * chunk_size
    while cursor < end:
        next_cursor = min(cursor + width, end)
        windows.append((cursor, next_cursor))
        cursor = next_cursor
    return windows


def normalize_coinbase_rows(rows, start: int, end: int, granularity: int):
    """Normalize Coinbase [time, low, high, open, close, volume] rows."""
    normalized = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, (list, tuple)) or len(row) < 6:
            continue
        try:
            stamp = int(row[0])
            low, high, opened, close, volume = map(float, row[1:6])
            values = (low, high, opened, close, volume)
            if not start <= stamp < end or stamp % granularity:
                continue
            if not all(math.isfinite(value) for value in values):
                continue
            if (min(low, opened, close) <= 0 or volume < 0
                    or low > min(opened, close) or high < max(opened, close) or high < low):
                continue
            normalized[stamp] = {
                "timestamp": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
                "open": opened, "high": high, "low": low,
                "close": close, "volume": volume,
            }
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    return [normalized[key] for key in sorted(normalized)]


def history_bounds(now_epoch: int, days: int, end_days_ago: int, granularity: int):
    """Calculate an aligned historical segment; multiple calls can safely backfill older segments."""
    if (not isinstance(days, int) or isinstance(days, bool) or not 60 <= days <= 730
            or not isinstance(end_days_ago, int) or isinstance(end_days_ago, bool)
            or end_days_ago < 0 or days + end_days_ago > 1825):
        raise ValueError("History segments must be 60-730 days and end within five years.")
    end_epoch = now_epoch - end_days_ago * 86400
    end = (end_epoch // granularity) * granularity
    start = ((end_epoch - days * 86400) // granularity) * granularity
    return start, end


def aggregate_hourly_to_four_hour(hourly):
    """Aggregate only complete, contiguous UTC-aligned groups of four 1h candles."""
    groups = {}
    for candle in hourly:
        try:
            stamp = int(datetime.fromisoformat(candle["timestamp"].replace("Z", "+00:00")).timestamp())
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        bucket = stamp - stamp % 14400
        groups.setdefault(bucket, {})[stamp] = candle

    result = []
    for bucket in sorted(groups):
        group = groups[bucket]
        expected = [bucket + offset * 3600 for offset in range(4)]
        if any(stamp not in group for stamp in expected):
            continue
        bars = [group[stamp] for stamp in expected]
        result.append({
            "timestamp": datetime.fromtimestamp(bucket, timezone.utc).isoformat(),
            "open": float(bars[0]["open"]),
            "high": max(float(bar["high"]) for bar in bars),
            "low": min(float(bar["low"]) for bar in bars),
            "close": float(bars[-1]["close"]),
            "volume": sum(float(bar.get("volume", 0)) for bar in bars),
        })
    return result


async def fetch_coinbase_history(
    symbol: str, interval: str, days: int, *, end_days_ago: int = 0,
    now: datetime | None = None
):
    """Fetch up to five years of closed history in paginated public API requests."""
    if symbol not in COINBASE_PRODUCTS:
        raise ValueError("Unsupported historical market.")
    if interval not in INTERVAL_SECONDS:
        raise ValueError("Unsupported historical interval.")
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    now_epoch = int(reference.timestamp())
    base_granularity = 86400 if interval == "1d" else 3600
    start, end = history_bounds(now_epoch, days, end_days_ago, base_granularity)
    windows = build_time_windows(start, end, base_granularity)

    headers = {
        "Accept": "application/json",
        "User-Agent": "HAMRAH-PRIME-Research/1.0",
    }
    semaphore = asyncio.Semaphore(3)

    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, headers=headers) as client:
        async def fetch_window(window):
            window_start, window_end = window
            async with semaphore:
                for attempt in range(3):
                    response = await client.get(
                        f"{BASE_URL}/products/{COINBASE_PRODUCTS[symbol]}/candles",
                        params={
                            "granularity": base_granularity,
                            "start": datetime.fromtimestamp(window_start, timezone.utc).isoformat(),
                            "end": datetime.fromtimestamp(window_end, timezone.utc).isoformat(),
                        },
                    )
                    if response.status_code == 429 and attempt < 2:
                        await asyncio.sleep(1.0 + attempt)
                        continue
                    response.raise_for_status()
                    return normalize_coinbase_rows(
                        response.json(), window_start, window_end, base_granularity
                    )
                return []

        pages = await asyncio.gather(*(fetch_window(window) for window in windows))
    by_timestamp = {}
    for page in pages:
        for candle in page:
            by_timestamp[candle["timestamp"]] = candle
    candles = [by_timestamp[key] for key in sorted(by_timestamp)]
    candles = [c for c in candles if
               int(datetime.fromisoformat(c["timestamp"]).timestamp()) + base_granularity <= now_epoch]

    if interval == "4h":
        candles = aggregate_hourly_to_four_hour(candles)
    return candles
