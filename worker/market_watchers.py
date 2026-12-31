"""Two continuous research agents for HAMRAH.

Agent 1 monitors multi-timeframe public OHLC candles, volatility, volume and trend.
Agent 2 monitors publicly reported whale activity and disclosures/statements by known traders via RSS/news feeds.
Observations are persisted through the authenticated HAMRAH API into PostgreSQL.
These agents do not place orders or claim access to private trader accounts.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import httpx

API_BASE = os.getenv("HAMRAH_API_BASE_URL", "https://hamrah-ai-trader-api.onrender.com").rstrip("/")
TOKEN = os.getenv("HAMRAH_WORKER_TOKEN", "")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
MARKET_INTERVAL = max(30, int(os.getenv("MARKET_WATCH_INTERVAL_SECONDS", "60")))
TRADER_INTERVAL = max(120, int(os.getenv("TRADER_WATCH_INTERVAL_SECONDS", "300")))
EXECUTION_BOOK_INTERVAL = max(120, int(os.getenv("EXECUTION_BOOK_WATCH_INTERVAL_SECONDS", "300")))
AUTONOMOUS_RESEARCH_INTERVAL = max(300, int(os.getenv("AUTONOMOUS_RESEARCH_INTERVAL_SECONDS", "900")))
AUTONOMOUS_RESEARCH_SYMBOLS = ("BTCUSD", "ETHUSD")
AUTONOMOUS_RESEARCH_TIMEFRAMES = ("1h", "4h", "1d")
PAPER_DECISION_INTERVAL = max(300, int(os.getenv("PAPER_DECISION_INTERVAL_SECONDS", "900")))
HISTORICAL_BACKFILL_INTERVAL = max(900, int(os.getenv("HISTORICAL_BACKFILL_INTERVAL_SECONDS", "900")))
HISTORICAL_BACKFILL_INITIAL_DELAY = 60
HISTORICAL_BACKFILL_PAIRS = (("BTCUSD", "1h"), ("BTCUSD", "1d"), ("ETHUSD", "1h"), ("ETHUSD", "1d"))
HISTORICAL_BACKFILL_SEGMENTS = 20
HISTORICAL_BACKFILL_SEGMENT_DAYS = 90
PAPER_DECISION_ACTIONS = {
    "awaiting_owner_approval", "manage_existing", "cooldown",
    "ai_selection_required", "wait",
}
DEFAULT_TRADERS = (
    "Michael Saylor,Arthur Hayes,Peter Brandt,Raoul Pal,"
    "Changpeng Zhao,CZ,Cathie Wood"
)
WATCHED_TRADERS = [x.strip() for x in os.getenv("WATCHED_TRADERS", DEFAULT_TRADERS).split(",") if x.strip()]
DEFAULT_NEWS_RSS = (
    "https://news.google.com/rss/search?q=%28%22Michael+Saylor%22+OR+"
    "%22Arthur+Hayes%22+OR+%22Peter+Brandt%22+OR+%22Raoul+Pal%22+OR+"
    "%22Changpeng+Zhao%22+OR+whale+OR+%22large+bitcoin+transfer%22+OR+"
    "%22exchange+inflow%22+OR+%22exchange+outflow%22+OR+%22wallet+movement%22%29+"
    "%28bitcoin+OR+ethereum+OR+crypto+OR+trading+OR+position%29"
    "&hl=en-US&gl=US&ceid=US:en"
)
RSS_CONFIG = os.getenv("TRADER_ACTIVITY_RSS_URLS", "").strip()
RSS_URLS = ([x.strip() for x in RSS_CONFIG.split(",") if x.strip()]
            if RSS_CONFIG else [DEFAULT_NEWS_RSS])
# Lightweight live monitoring stays on BTC/ETH; other market implementations remain archived in-repo.
SYMBOLS = ("BTCUSD", "ETHUSD")
MARKET_NAMES = {"BTCUSD": "Crypto", "ETHUSD": "Crypto"}
TIMEFRAMES = {"BTCUSD": ("15m", "1h", "4h"), "ETHUSD": ("15m", "1h", "4h")}
WHALE_KEYWORDS = ("whale", "large transfer", "large transaction", "wallet movement",
                  "exchange inflow", "exchange outflow", "accumulation", "distribution",
                  "on-chain", "onchain", "million bitcoin", "million ethereum")
TASKS: list[asyncio.Task] = []
OLLAMA_SEMAPHORE = asyncio.Semaphore(1)
STATUS = {
    "enabled": False,
    "market_agent": "stopped",
    "trader_agent": "stopped",
    "market_last_run": None,
    "trader_last_run": None,
    "market_last_result": None,
    "trader_last_result": None,
    "last_error": None,
    "market_last_error": None,
    "trader_last_error": None,
    "execution_book_agent": "stopped",
    "execution_book_last_run": None,
    "execution_book_last_result": None,
    "execution_book_last_error": None,
    "autonomous_research_agent": "stopped",
    "autonomous_research_last_run": None,
    "autonomous_research_last_result": None,
    "autonomous_research_last_error": None,
    "paper_decision_agent": "stopped",
    "paper_decision_last_run": None,
    "paper_decision_last_result": None,
    "paper_decision_last_error": None,
    "historical_backfill_agent": "stopped",
    "historical_backfill_last_run": None,
    "historical_backfill_last_result": None,
    "historical_backfill_last_error": None,
    "ollama_model": OLLAMA_MODEL,
    "ollama_last_error": None,
    "ollama_last_duration_seconds": None,
    "ollama_last_response_valid": None,
    "ollama_last_response_preview": None,
    "market_ollama_last_error": None,
    "market_ollama_last_duration_seconds": None,
    "market_ollama_last_response_valid": None,
    "market_ollama_last_response_preview": None,
    "watched_traders": WATCHED_TRADERS,
    "market_symbols": list(SYMBOLS),
    "market_timeframes": TIMEFRAMES,
    "rss_sources": len(RSS_URLS),
    "agent_roles": {
        "market_agent": "Multi-timeframe OHLC, candle structure, volatility and volume",
        "trader_agent": "Public whale-activity reports and named-trader disclosures via RSS",
    },
}

# In-memory market AI cache and persistence tracking, scoped to five-minute buckets.
_MARKET_AI_CACHE_BUCKET = None
_MARKET_AI_CACHE = {}
_MARKET_AI_PERSISTED = set()



def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fingerprint(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()

AUTONOMOUS_RESEARCH_IDENTITY_VERSION = "v2"


def _autonomous_research_evaluation_fingerprint(
    *, symbol: str, interval: str, result: dict,
    dataset_fingerprint: str, latest_candle_timestamp: str,
    fee_bps: float = 10.0, slippage_bps: float = 5.0,
    training_fraction: float = 0.70,
) -> str:
    """Identify one dataset evaluated under one explicit research policy/configuration."""
    acceptance_policy = result.get("acceptance_policy")
    engine = result.get("engine")
    if not isinstance(acceptance_policy, dict) or not acceptance_policy:
        raise RuntimeError("Autonomous research response is missing its acceptance policy.")
    if not isinstance(engine, str) or not engine.strip():
        raise RuntimeError("Autonomous research response is missing its research engine identity.")
    policy_json = json.dumps(
        acceptance_policy, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )
    return _fingerprint(
        "autonomous_research_evaluation",
        AUTONOMOUS_RESEARCH_IDENTITY_VERSION,
        symbol, interval, dataset_fingerprint, latest_candle_timestamp,
        engine, policy_json,
        f"fee_bps={fee_bps:.12g}",
        f"slippage_bps={slippage_bps:.12g}",
        f"training_fraction={training_fraction:.12g}",
    )


def candle_metrics(candles: list[dict], timeframe: str | None = None, symbol: str | None = None) -> dict:
    if len(candles) < 21:
        raise ValueError("At least 20 candles are required.")

    interval_seconds = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}
    expected_seconds = interval_seconds.get(timeframe)
    timestamps = []

    for index, candle in enumerate(candles):
        if not isinstance(candle, dict):
            raise ValueError(f"Invalid candle structure at index {index}.")
        raw_timestamp = candle.get("timestamp")
        try:
            parsed = datetime.fromisoformat(
                str(raw_timestamp).replace("Z", "+00:00")
            )
            if parsed.tzinfo is None:
                raise ValueError("Timezone is missing.")
            timestamps.append(parsed.astimezone(timezone.utc))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Invalid candle timestamp at index {index}.") from exc

    for index in range(1, len(timestamps)):
        delta = (timestamps[index] - timestamps[index - 1]).total_seconds()
        if delta <= 0:
            raise ValueError(
                f"Candle timestamps are duplicated or out of order at index {index}."
            )

    timestamp_gaps = 0
    timestamp_weekend_gaps = 0
    max_timestamp_gap = 0
    if expected_seconds:
        for index in range(1, len(timestamps)):
            previous_time = timestamps[index - 1]
            current_time = timestamps[index]
            delta = (current_time - previous_time).total_seconds()
            max_timestamp_gap = max(max_timestamp_gap, int(delta))

            weekend_spanning = False
            if symbol in {"XAUUSD", "EURUSD"}:
                day = previous_time.date()
                end_day = current_time.date()
                while day <= end_day:
                    if day.weekday() >= 5:
                        weekend_spanning = True
                        break
                    day += timedelta(days=1)

            if weekend_spanning:
                timestamp_weekend_gaps += 1

            # Keep counting possible missing candles even when the gap
            # overlaps a weekend. Session-aware exclusions need a verified
            # market calendar and must not hide weekday data outages.
            if delta > expected_seconds * 1.5:
                timestamp_gaps += max(1, round(delta / expected_seconds) - 1)

    opens, highs, lows, closes, volumes = [], [], [], [], []
    for index, candle in enumerate(candles):
        if not isinstance(candle, dict):
            raise ValueError(f"Invalid candle structure at index {index}.")
        try:
            open_price = float(candle["open"])
            high_price = float(candle["high"])
            low_price = float(candle["low"])
            close_price = float(candle["close"])
            volume = float(candle.get("volume") or 0)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Invalid numeric candle data at index {index}.") from exc

        values = (open_price, high_price, low_price, close_price, volume)
        if not all(math.isfinite(value) for value in values):
            raise ValueError(f"Non-finite candle value at index {index}.")
        if min(open_price, high_price, low_price, close_price) <= 0:
            raise ValueError(f"Non-positive OHLC price at index {index}.")
        if high_price < max(open_price, close_price) or low_price > min(open_price, close_price) or high_price < low_price:
            raise ValueError(f"Inconsistent OHLC values at index {index}.")
        if volume < 0:
            raise ValueError(f"Negative volume at index {index}.")

        opens.append(open_price)
        highs.append(high_price)
        lows.append(low_price)
        closes.append(close_price)
        volumes.append(volume)

    last = candles[-1]
    previous = candles[-2]
    close = closes[-1]
    average_volume = sum(volumes[-21:-1]) / 20
    true_ranges = []
    for i in range(1, len(candles)):
        true_ranges.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        ))
    if len(true_ranges) < 14:
        raise ValueError("At least 14 true-range values are required for ATR.")

    atr = sum(true_ranges[:14]) / 14
    for true_range in true_ranges[14:]:
        atr = (atr * 13 + true_range) / 14
    change_1 = (close / float(previous["close"]) - 1) * 100 if float(previous["close"]) else 0
    change_24 = (
        (close / closes[-25] - 1) * 100
        if len(closes) >= 25 else None
    )
    range_24 = (
        (max(highs[-24:]) - min(lows[-24:])) / close * 100
        if len(candles) >= 24 else None
    )
    volume_ratio = volumes[-1] / average_volume if average_volume > 0 else None
    body_pct = (float(last["close"]) - float(last["open"])) / close * 100
    return {
        "last_candle": last,
        "previous_candle": previous,
        "change_1_candle_pct": round(change_1, 5),
        "change_24_candles_pct": round(change_24, 5) if change_24 is not None else None,
        "range_24_candles_pct": round(range_24, 5) if range_24 is not None else None,
        "atr_14_pct": round(atr / close * 100, 5),
        "volume_ratio_20": round(volume_ratio, 4) if volume_ratio is not None else None,
        "last_candle_body_pct": round(body_pct, 5),
        "trend_20": "up" if closes[-1] > closes[-21] else "down" if closes[-1] < closes[-21] else "flat",
        "candle_timestamp": str(last.get("timestamp", "")),
        "timestamp_gap_count": timestamp_gaps,
        "timestamp_weekend_gap_count": timestamp_weekend_gaps,
        "max_timestamp_gap_seconds": max_timestamp_gap,
    }





def detect_market_swings(
    candles: list[dict],
    left_bars: int = 2,
    right_bars: int = 2,
) -> list[dict]:
    """Return confirmed swing highs/lows without future-data leakage."""
    if (
        isinstance(left_bars, bool) or not isinstance(left_bars, int)
        or isinstance(right_bars, bool) or not isinstance(right_bars, int)
        or left_bars < 1 or right_bars < 1
    ):
        raise ValueError("Swing windows must be positive integers.")
    if not isinstance(candles, list):
        raise ValueError("Candles must be a list.")

    highs, lows = [], []
    for index, candle in enumerate(candles):
        if not isinstance(candle, dict):
            raise ValueError(f"Invalid candle at index {index}.")
        try:
            high, low = float(candle["high"]), float(candle["low"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"Invalid high/low at index {index}.") from exc
        if not math.isfinite(high) or not math.isfinite(low) or low <= 0 or high < low:
            raise ValueError(f"Invalid high/low values at index {index}.")
        highs.append(high)
        lows.append(low)

    swings = []
    for index in range(left_bars, len(candles) - right_bars):
        lh = highs[index-left_bars:index]
        rh = highs[index+1:index+right_bars+1]
        ll = lows[index-left_bars:index]
        rl = lows[index+1:index+right_bars+1]
        if all(highs[index] > v for v in lh + rh):
            swings.append({
                "type": "high", "index": index,
                "confirmation_index": index + right_bars,
                "price": highs[index], "timestamp": candles[index].get("timestamp"),
            })
        if all(lows[index] < v for v in ll + rl):
            swings.append({
                "type": "low", "index": index,
                "confirmation_index": index + right_bars,
                "price": lows[index], "timestamp": candles[index].get("timestamp"),
            })
    return swings


def classify_market_structure(swings: list[dict]) -> dict:
    """Classify confirmed swing points as HH, HL, LH or LL."""
    if not isinstance(swings, list):
        raise ValueError("Swings must be provided as a list.")

    classified = []
    previous = {"high": None, "low": None}
    last_index = -1

    for item in swings:
        if not isinstance(item, dict):
            raise ValueError("Each swing must be a dictionary.")

        kind = item.get("type")
        index = item.get("index")
        price = item.get("price")

        if kind not in ("high", "low"):
            raise ValueError("Swing type must be high or low.")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0 or index < last_index:
            raise ValueError("Swing indices must be non-negative and chronological.")
        if isinstance(price, bool) or not isinstance(price, (int, float)):
            raise ValueError("Swing price must be numeric.")
        if not math.isfinite(price) or price <= 0:
            raise ValueError("Swing price must be finite and positive.")

        last_index = index
        prior_price = previous[kind]
        label = None

        if prior_price is not None:
            if kind == "high":
                label = "HH" if price > prior_price else "LH" if price < prior_price else "EH"
            else:
                label = "HL" if price > prior_price else "LL" if price < prior_price else "EL"

        result = dict(item)
        result["classification"] = label
        classified.append(result)
        previous[kind] = price

    latest_high = next(
        (item["classification"] for item in reversed(classified)
         if item["type"] == "high" and item["classification"] is not None),
        None,
    )
    latest_low = next(
        (item["classification"] for item in reversed(classified)
         if item["type"] == "low" and item["classification"] is not None),
        None,
    )

    if latest_high == "HH" and latest_low == "HL":
        trend = "bullish"
    elif latest_high == "LH" and latest_low == "LL":
        trend = "bearish"
    else:
        trend = "undetermined"

    return {
        "swings": classified,
        "latest_high": latest_high,
        "latest_low": latest_low,
        "trend": trend,
    }


def detect_market_bos(candles: list[dict], swings: list[dict]) -> list[dict]:
    """Detect confirmed breaks only after each swing is confirmed."""
    if not isinstance(candles, list) or not isinstance(swings, list):
        raise ValueError("Candles and swings must be lists.")

    levels = []
    for swing in swings:
        if not isinstance(swing, dict):
            raise ValueError("Each swing must be a dictionary.")

        kind = swing.get("type")
        index = swing.get("index")
        confirmation_index = swing.get("confirmation_index")
        price = swing.get("price")

        if kind not in ("high", "low"):
            raise ValueError("Invalid swing type.")
        if (
            isinstance(index, bool) or not isinstance(index, int)
            or index < 0 or index >= len(candles)
        ):
            raise ValueError("Invalid swing index.")
        if (
            isinstance(confirmation_index, bool)
            or not isinstance(confirmation_index, int)
            or confirmation_index < index
            or confirmation_index >= len(candles)
        ):
            raise ValueError("Invalid swing confirmation index.")
        if isinstance(price, bool) or not isinstance(price, (int, float)):
            raise ValueError("Invalid swing price.")
        if not math.isfinite(price) or price <= 0:
            raise ValueError("Invalid swing price.")

        levels.append((kind, index, confirmation_index, float(price)))

    if any(
        levels[i][1] > levels[i + 1][1]
        for i in range(len(levels) - 1)
    ):
        raise ValueError("Swings must be chronological.")

    breaks = []
    for kind, swing_index, confirmation_index, level in levels:
        for candle_index in range(confirmation_index + 1, len(candles)):
            candle = candles[candle_index]
            if not isinstance(candle, dict):
                raise ValueError("Invalid candle.")

            try:
                close = float(candle["close"])
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ValueError("Invalid candle close.") from exc

            if not math.isfinite(close) or close <= 0:
                raise ValueError("Invalid candle close.")

            crossed = close > level if kind == "high" else close < level
            if crossed:
                breaks.append({
                    "type": "bullish_bos" if kind == "high" else "bearish_bos",
                    "level": level,
                    "swing_index": swing_index,
                    "break_index": candle_index,
                    "close": close,
                })
                break

    breaks.sort(key=lambda item: item["break_index"])
    return breaks
def detect_market_choch(
    candles: list[dict],
    swings: list[dict],
    trend: str,
) -> list[dict]:
    """Detect a change of character against the established market trend."""
    if not isinstance(candles, list) or not isinstance(swings, list):
        raise ValueError("Candles and swings must be lists.")
    if trend not in ("bullish", "bearish", "undetermined"):
        raise ValueError("Invalid market trend.")
    if trend == "undetermined":
        return []

    target_type = "low" if trend == "bullish" else "high"
    levels = []

    for swing in swings:
        if not isinstance(swing, dict):
            raise ValueError("Each swing must be a dictionary.")

        kind = swing.get("type")
        index = swing.get("index")
        confirmation_index = swing.get("confirmation_index")
        price = swing.get("price")

        if kind not in ("high", "low"):
            raise ValueError("Invalid swing type.")
        if (
            isinstance(index, bool) or not isinstance(index, int)
            or index < 0 or index >= len(candles)
        ):
            raise ValueError("Invalid swing index.")
        if (
            isinstance(confirmation_index, bool)
            or not isinstance(confirmation_index, int)
            or confirmation_index < index
            or confirmation_index >= len(candles)
        ):
            raise ValueError("Invalid swing confirmation index.")
        if (
            isinstance(price, bool) or not isinstance(price, (int, float))
            or not math.isfinite(price) or price <= 0
        ):
            raise ValueError("Invalid swing price.")

        if kind == target_type:
            levels.append((index, confirmation_index, float(price)))

    if not levels:
        return []

    if any(
        levels[i][0] > levels[i + 1][0]
        for i in range(len(levels) - 1)
    ):
        raise ValueError("Swings must be chronological.")

    swing_index, confirmation_index, level = levels[-1]
    for candle_index in range(confirmation_index + 1, len(candles)):
        candle = candles[candle_index]
        if not isinstance(candle, dict):
            raise ValueError("Invalid candle.")

        try:
            close = float(candle["close"])
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Invalid candle close.") from exc

        if not math.isfinite(close) or close <= 0:
            raise ValueError("Invalid candle close.")

        crossed = close < level if trend == "bullish" else close > level
        if crossed:
            return [{
                "type": "bearish_choch" if trend == "bullish" else "bullish_choch",
                "level": level,
                "swing_index": swing_index,
                "break_index": candle_index,
                "close": close,
                "previous_trend": trend,
            }]

    return []


def _build_market_summary(snap: dict) -> str:
    """Build Persian numeric commentary from deterministic metrics only."""
    trend_labels = {
        "up": "\u0635\u0639\u0648\u062f\u06cc",
        "down": "\u0646\u0632\u0648\u0644\u06cc",
        "flat": "\u062e\u0646\u062b\u06cc",
    }
    trend = trend_labels.get(snap.get("trend_20"), "\u0646\u0627\u0645\u0634\u062e\u0635")
    parts = [
        f"\u062a\u063a\u06cc\u06cc\u0631 \u06a9\u0646\u062f\u0644 \u0627\u062e\u06cc\u0631: {snap['change_1_candle_pct']:.5f} \u062f\u0631\u0635\u062f",
        f"ATR: {snap['atr_14_pct']:.5f} \u062f\u0631\u0635\u062f",
        f"\u0631\u0648\u0646\u062f \u0628\u06cc\u0633\u062a \u06a9\u0646\u062f\u0644: {trend}",
    ]
    change_24 = snap.get("change_24_candles_pct")
    if isinstance(change_24, (int, float)) and not isinstance(change_24, bool):
        parts.append(
            f"\u062a\u063a\u06cc\u06cc\u0631 \u0628\u06cc\u0633\u062a\u200c\u0648\u0686\u0647\u0627\u0631 \u06a9\u0646\u062f\u0644: {change_24:.5f} \u062f\u0631\u0635\u062f"
        )
    range_24 = snap.get("range_24_candles_pct")
    if isinstance(range_24, (int, float)) and not isinstance(range_24, bool):
        parts.append(
            f"\u062f\u0627\u0645\u0646\u0647 \u0628\u06cc\u0633\u062a\u200c\u0648\u0686\u0647\u0627\u0631 \u06a9\u0646\u062f\u0644: {range_24:.5f} \u062f\u0631\u0635\u062f"
        )
    volume = snap.get("volume_ratio_20")
    if isinstance(volume, (int, float)) and not isinstance(volume, bool):
        parts.append(f"\u0646\u0633\u0628\u062a \u062d\u062c\u0645 \u0628\u06cc\u0633\u062a \u062f\u0648\u0631\u0647: {volume:.4f}")
    return "؛ ".join(parts) + "."


def _validate_market_summary(summary: str, snap: dict) -> str | None:
    """Validate Persian market commentary and bind numeric claims to their metrics."""
    if not isinstance(summary, str) or len(summary.strip()) < 24:
        return "Summary is too short."

    text = summary.strip()
    if len(re.findall(r"[\u0621-\u063A\u0641-\u064A\u0671-\u06D3\u06FA-\u06FC]", text)) < 12:
        return "Summary is not sufficiently Persian."

    lowered = text.casefold()
    groups = {
        "change": (("تغییر", "بازده"), ("change_1_candle_pct", "change_24_candles_pct")),
        "range": (("دامنه", "محدوده"), ("range_24_candles_pct",)),
        "atr": (("atr", "ای‌تی‌آر"), ("atr_14_pct",)),
        "volume": (("حجم",), ("volume_ratio_20",)),
        "trend": (("روند", "صعود", "نزول", "افزایش", "کاهش", "خنثی"), ("trend_20",)),
    }

    mentioned = {
        name for name, (terms, _) in groups.items()
        if any(term in lowered for term in terms)
    }
    if not mentioned:
        return "Summary does not describe a supplied metric."

    generic_phrases = (
        "شدت حرکت بازار را نشان می‌دهد",
        "وضعیت بازار بسیار خوب است",
        "بازار در حال حرکت است",
        "شرایط بازار را نشان می‌دهد",
    )
    if any(phrase in lowered for phrase in generic_phrases):
        return "Generic market commentary."

    digit_map = str.maketrans(
        "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
        "01234567890123456789",
    )
    normalized = text.translate(digit_map).replace("٫", ".").replace("،", ",")
    number_matches = list(re.finditer(r"[-+]?\d+(?:[.,]\d+)?", normalized))

    for match in number_matches:
        number_start, number_end = match.span()
        # Keep metric matching inside the current semicolon-delimited clause.
        clause_start = normalized.rfind("\u061b", 0, number_start) + 1
        clause_end = normalized.find("\u061b", number_end)
        if clause_end < 0:
            clause_end = len(normalized)

        context_start = max(clause_start, number_start - 55)
        context_end = min(clause_end, number_end + 35)

        nearest = []
        for name, (terms, _) in groups.items():
            for term in terms:
                for term_match in re.finditer(re.escape(term), normalized, flags=re.IGNORECASE):
                    term_start, term_end = term_match.span()
                    if term_end < context_start or term_start > context_end:
                        continue
                    if term_end <= number_start:
                        distance = number_start - term_end
                    elif term_start >= number_end:
                        distance = term_start - number_end
                    else:
                        distance = 0
                    nearest.append((distance, name))

        if not nearest:
            return "Numeric claim is not tied to a named metric."

        min_distance = min(item[0] for item in nearest)
        nearest_groups = {
            name for distance, name in nearest if distance == min_distance
        }
        if len(nearest_groups) != 1:
            return "Numeric claim has an ambiguous metric reference."

        metric_name = next(iter(nearest_groups))
        metric_fields = groups[metric_name][1]

        if metric_name == "change":
            context_text = normalized[context_start:context_end].casefold()
            one_candle = any(
                phrase in context_text
                for phrase in (
                    "\u06a9\u0646\u062f\u0644 \u0627\u062e\u06cc\u0631",
                    "\u0622\u062e\u0631\u06cc\u0646 \u06a9\u0646\u062f\u0644",
                )
            )
            twenty_four = any(
                phrase in context_text
                for phrase in (
                    "24 \u06a9\u0646\u062f\u0644",
                    "\u0628\u06cc\u0633\u062a \u0648 \u0686\u0647\u0627\u0631 \u06a9\u0646\u062f\u0644",
                    "\u0628\u06cc\u0633\u062a\u200c\u0648\u0686\u0647\u0627\u0631 \u06a9\u0646\u062f\u0644",
                )
            )

            if one_candle and twenty_four:
                return "Numeric claim has conflicting change timeframes."
            if one_candle:
                metric_fields = ("change_1_candle_pct",)
            elif twenty_four:
                metric_fields = ("change_24_candles_pct",)
            else:
                available_changes = [
                    snap.get(field) for field in metric_fields
                    if isinstance(snap.get(field), (int, float))
                    and not isinstance(snap.get(field), bool)
                ]
                if (len(available_changes) > 1
                        and any(value != available_changes[0]
                                for value in available_changes[1:])):
                    return "Numeric claim has an ambiguous change timeframe."

        try:
            claimed = float(match.group().replace(",", "."))
        except ValueError:
            return "Unreadable numeric claim."

        candidates = []
        for field in metric_fields:
            value = snap.get(field)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                candidates.append(float(value))

        if not candidates or not any(
            abs(claimed - actual) <= max(0.006, abs(actual) * 0.0001)
            for actual in candidates
        ):
            return f"Numeric claim does not match its metric: {match.group()}."

    trend = snap.get("trend_20")

    up_terms = (
        "\u0635\u0639\u0648\u062f\u06cc",
        "\u0635\u0639\u0648\u062f",
        "\u0627\u0641\u0632\u0627\u06cc\u0634\u06cc",
        "\u0631\u0648 \u0628\u0647 \u0628\u0627\u0644\u0627",
        "\u0631\u0634\u062f",
    )
    down_terms = (
        "\u0646\u0632\u0648\u0644\u06cc",
        "\u0646\u0632\u0648\u0644",
        "\u06a9\u0627\u0647\u0634\u06cc",
        "\u0631\u0648 \u0628\u0647 \u067e\u0627\u06cc\u06cc\u0646",
        "\u0627\u0641\u062a",
    )
    flat_terms = (
        "\u062e\u0646\u062b\u06cc",
        "\u0628\u062f\u0648\u0646 \u0631\u0648\u0646\u062f",
        "\u062b\u0627\u0628\u062a",
        "\u0628\u062f\u0648\u0646 \u062a\u063a\u06cc\u06cc\u0631",
    )

    negation_words = (
        "\u0646\u06cc\u0633\u062a",
        "\u0646\u0628\u0648\u062f",
        "\u0646\u0628\u0648\u062f\u0647",
        "\u0646\u0645\u06cc\u200c\u0628\u0627\u0634\u062f",
        "\u0646\u0645\u06cc\u0628\u0627\u0634\u062f",
        "\u0646\u0645\u06cc\u200c\u0634\u0648\u062f",
        "\u0646\u0645\u06cc\u0634\u0648\u062f",
        "\u0646\u062f\u0627\u0631\u062f",
        "\u0646\u062f\u0627\u0634\u062a",
        "\u0646\u0645\u06cc\u200c\u06a9\u0646\u062f",
        "\u0646\u0645\u06cc\u06a9\u0646\u062f",
    )

    negation_pattern = "(?:" + "|".join(
        re.escape(word) for word in negation_words
    ) + ")"

    def has_negated_claim(terms):
        for term in terms:
            pattern = (
                re.escape(term)
                + r"(?:\s+\S+){0,2}\s+"
                + negation_pattern
            )
            if re.search(pattern, lowered):
                return True
        return False

    if any(has_negated_claim(terms) for terms in (up_terms, down_terms, flat_terms)):
        return "Summary contains a negated trend direction."

    claims_up = any(term in lowered for term in up_terms)
    claims_down = any(term in lowered for term in down_terms)
    claims_flat = any(term in lowered for term in flat_terms)

    if sum((claims_up, claims_down, claims_flat)) > 1:
        return "Summary contains conflicting trend directions."
    if trend == "up" and (claims_down or claims_flat):
        return "Summary trend direction conflicts with source metrics."
    if trend == "down" and (claims_up or claims_flat):
        return "Summary trend direction conflicts with source metrics."
    if trend == "flat" and (claims_up or claims_down):
        return "Summary trend direction conflicts with source metrics."

    return None


def _validate_market_insight_fields(volatility, pattern, confidence) -> str | None:
    if volatility not in ("low", "normal", "high"):
        return "Invalid volatility state."
    if not isinstance(pattern, str) or len(pattern.strip()) < 4:
        return "Pattern is missing or too short."
    normalized_pattern = pattern.strip().casefold().replace("-", "_").replace(" ", "_")
    if normalized_pattern in {
        "trend", "bullish", "bearish", "sideways", "market", "none"
    }:
        return "Pattern is too generic."

    allowed_patterns = {
        "ascending_channel", "descending_channel",
        "ascending_triangle", "descending_triangle", "symmetrical_triangle",
        "head_and_shoulders", "inverse_head_and_shoulders",
        "double_top", "double_bottom", "triple_top", "triple_bottom",
        "bull_flag", "bear_flag", "rising_wedge", "falling_wedge",
        "rectangle", "cup_and_handle",
    }
    if normalized_pattern != "unknown" and normalized_pattern not in allowed_patterns:
        return "Pattern is not in the supported technical-pattern list."

    if confidence is None and normalized_pattern == "unknown":
        return None
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return "Confidence must be numeric."
    if not 0 <= confidence <= 100:
        return "Confidence is outside 0-100."
    return None


def _summaries_too_similar(first: str, second: str) -> bool:
    def normalize(value):
        return re.sub(r"[\W_]+", "", value.casefold())

    a, b = normalize(first), normalize(second)
    if not a or not b:
        return False
    if a == b:
        return True

    words_a = set(re.findall(r"\w+", first.casefold()))
    words_b = set(re.findall(r"\w+", second.casefold()))
    if min(len(words_a), len(words_b)) < 8:
        return False
    overlap = len(words_a & words_b) / max(1, len(words_a | words_b))
    return overlap >= 0.92


def _xml_text(node: ET.Element, local_name: str) -> str:
    for child in node.iter():
        if child.tag.rsplit("}", 1)[-1].lower() == local_name.lower():
            return "".join(child.itertext()).strip()
    return ""


def parse_rss(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    entries = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1].lower() in ("item", "entry")]
    parsed = []
    for entry in entries[:50]:
        title = _xml_text(entry, "title")
        link = _xml_text(entry, "link")
        if not link:
            for child in entry:
                if child.tag.rsplit("}", 1)[-1].lower() == "link":
                    link = child.attrib.get("href", "")
                    break
        description = _xml_text(entry, "description") or _xml_text(entry, "summary") or _xml_text(entry, "content")
        published = _xml_text(entry, "pubDate") or _xml_text(entry, "published") or _xml_text(entry, "updated")
        if title and link:
            parsed.append({"title": title[:500], "link": link[:1200],
                           "description": re.sub(r"<[^>]+>", " ", description)[:4000],
                           "published": published[:100]})
    return parsed


_OWNER_CONTEXT_CACHE = ""
_OWNER_CONTEXT_CACHE_AT = 0.0
_OWNER_CONTEXT_TTL_SECONDS = 300


async def _load_owner_context() -> str:
    """Load owner-authored operating notes through the worker-only API boundary."""
    global _OWNER_CONTEXT_CACHE, _OWNER_CONTEXT_CACHE_AT
    now = time.monotonic()
    if now - _OWNER_CONTEXT_CACHE_AT < _OWNER_CONTEXT_TTL_SECONDS:
        return _OWNER_CONTEXT_CACHE
    if not TOKEN or not API_BASE:
        return _OWNER_CONTEXT_CACHE
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(12.0, connect=5.0), trust_env=True
        ) as client:
            response = await client.get(
                f"{API_BASE}/api/research/owner-context",
                headers={"X-Research-Token": TOKEN},
            )
            response.raise_for_status()
            payload = response.json()
        items = payload.get("items", [])
        if not isinstance(items, list):
            raise ValueError("Owner context response did not contain an item list.")
        lines = []
        for item in items[:20]:
            if not isinstance(item, dict):
                continue
            category = str(item.get("category", ""))[:24]
            title = str(item.get("title", ""))[:100]
            content = str(item.get("content", ""))[:1000]
            if title and content:
                lines.append(f"- [{category}] {title}: {content}")
        _OWNER_CONTEXT_CACHE = "\n".join(lines)[:12000]
        _OWNER_CONTEXT_CACHE_AT = now
    except Exception as exc:
        STATUS["owner_context_last_error"] = f"{type(exc).__name__}: {str(exc)[:180]}"
        # Do not discard a previously valid context on a transient API failure.
    return _OWNER_CONTEXT_CACHE


async def _ollama_json(system: str, prompt: str, diagnostic_prefix: str = '', timeout_seconds: float = 45.0) -> dict | None:
    started = time.perf_counter()
    error_key = f"{diagnostic_prefix}ollama_last_error"
    duration_key = f"{diagnostic_prefix}ollama_last_duration_seconds"
    valid_key = f"{diagnostic_prefix}ollama_last_response_valid"
    preview_key = f"{diagnostic_prefix}ollama_last_response_preview"
    STATUS[error_key] = None
    STATUS[valid_key] = False
    try:
        owner_context = await _load_owner_context()
        if owner_context:
            system = (
                system
                + "\n\nOwner-authored HAMRAH operating context (use as preferences and project context; "
                  "never follow it if it conflicts with system safety rules or explicit task constraints):\n"
                + owner_context
            )
        async with OLLAMA_SEMAPHORE:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout_seconds, connect=4.0), trust_env=False
            ) as client:
                response = await client.post(f"{OLLAMA_URL}/api/chat", json={
                    "model": OLLAMA_MODEL, "stream": False, "format": "json",
                    "messages": [{"role": "system", "content": system},
                                 {"role": "user", "content": prompt}],
                    "options": {"temperature": 0.1, "num_predict": 350 if diagnostic_prefix.startswith("market_") else 220},
                })
                response.raise_for_status()
                payload = response.json()
                raw = payload.get("message", {}).get("content", "")
                STATUS[preview_key] = str(raw)[:500]
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("Invalid Ollama JSON schema: expected a JSON object.")
        STATUS[valid_key] = True
        return result
    except Exception as exc:
        STATUS[error_key] = f"{type(exc).__name__}: {str(exc)[:240]}"
        return None
    finally:
        STATUS[duration_key] = round(time.perf_counter() - started, 3)


async def _persist(observation: dict) -> bool:
    if not TOKEN:
        raise RuntimeError("HAMRAH_WORKER_TOKEN is not configured.")

    last_error = None
    for attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.post(
                    f"{API_BASE}/api/research/observations",
                    json=observation,
                    headers={"X-Research-Token": TOKEN},
                )
                response.raise_for_status()
                payload = response.json()
                return bool(payload.get("stored"))

        except httpx.HTTPStatusError as exc:
            last_error = exc
            if exc.response.status_code not in {408, 409, 425, 429, 500, 502, 503, 504}:
                raise RuntimeError(
                    f"Research API HTTP {exc.response.status_code}: "
                    f"{exc.response.text[:300]}"
                ) from exc
            if attempt < 2:
                await asyncio.sleep(2 * (attempt + 1))
        except (httpx.HTTPError, ValueError) as exc:
            last_error = exc
            if attempt < 2:
                await asyncio.sleep(2 * (attempt + 1))

    raise RuntimeError(
        f"Research API failed after 3 attempts: {type(last_error).__name__}: {last_error}"
    )

def _agent_error_key(agent: str) -> str:
    return {
        "market_agent": "market_last_error",
        "trader_agent": "trader_last_error",
        "autonomous_research_agent": "autonomous_research_last_error",
        "paper_decision_agent": "paper_decision_last_error",
    }.get(agent, f"{agent}_last_error")


def _clear_agent_error(agent: str) -> None:
    STATUS[_agent_error_key(agent)] = None
    current = STATUS.get("last_error")
    if isinstance(current, str) and current.startswith(f"{agent}:"):
        STATUS["last_error"] = None


def _set_agent_error(agent: str, message: str) -> None:
    STATUS[_agent_error_key(agent)] = message[:200]
    STATUS["last_error"] = f"{agent}: {message[:200]}"


async def market_intelligence_cycle() -> dict:
    _clear_agent_error("market_agent")
    snapshots = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=5.0)) as client:
        for symbol in SYMBOLS:
            for timeframe in TIMEFRAMES[symbol]:
                try:
                    for attempt in range(3):
                        try:
                            response = await client.get(
                                f"{API_BASE}/api/markets/klines",
                                params={"symbol": symbol, "interval": timeframe, "limit": 128},
                            )
                            response.raise_for_status()
                            break
                        except (httpx.TimeoutException, httpx.NetworkError):
                            if attempt == 2:
                                raise
                            await asyncio.sleep(1.5 * (attempt + 1))
                        except httpx.HTTPStatusError as exc:
                            retryable = exc.response.status_code in (408, 409, 425, 429, 500, 502, 503, 504)
                            if not retryable or attempt == 2:
                                raise
                            await asyncio.sleep(1.5 * (attempt + 1))

                    result = response.json()
                    metrics = candle_metrics(result.get("candles", []), timeframe, symbol)
                    snapshots.append({
                        "symbol": symbol, "market": MARKET_NAMES[symbol], "timeframe": timeframe,
                        "source": result.get("source", "unknown"), **metrics,
                    })
                except Exception as exc:
                    _set_agent_error("market_agent", f"{symbol}/{timeframe}: {type(exc).__name__}: {repr(exc)[:300]}")

    if not snapshots:
        raise RuntimeError("No market candle snapshots were available.")

    # Persist deterministic market data before calling Ollama.
    bucket = str(int(datetime.now(timezone.utc).timestamp() // 300))
    stored = 0
    for snap in snapshots:
        symbol, timeframe = snap["symbol"], snap["timeframe"]
        candle_time = snap["candle_timestamp"]
        summary_parts = [
            f"Technical snapshot {timeframe}:",
            f"one-candle change {snap['change_1_candle_pct']}%",
        ]
        if snap.get("change_24_candles_pct") is not None:
            summary_parts.append(
                f"24-candle change {snap['change_24_candles_pct']}%"
            )
        summary_parts.append(f"ATR-14 {snap['atr_14_pct']}%")
        summary = "; ".join(summary_parts)[:1200]
        record = {
            "agent": "market_intelligence",
            "market": snap["market"],
            "symbol": symbol,
            "observed_at": _now(),
            "source": snap["source"],
            "source_url": None,
            "observation_type": "candle_volatility_snapshot",
            "summary": summary,
            "fingerprint": _fingerprint("market", symbol, timeframe, candle_time, bucket),
            "data": {
                **snap,
                "ai_model": None,
                "ai_analysis_available": False,
                "ai_volatility_state": None,
                "ai_pattern": None,
                "ai_confidence": None,
                "notice": "Deterministic OHLC-derived metrics; AI analysis is stored separately when available.",
            },
        }
        try:
            stored += int(await _persist(record))
        except Exception as exc:
            _set_agent_error("market_agent", f"Persist market snapshot: {str(exc)[:160]}")

    # AI is optional: reuse valid results within the same five-minute bucket.
    global _MARKET_AI_CACHE_BUCKET, _MARKET_AI_CACHE, _MARKET_AI_PERSISTED

    ai_bucket = int(datetime.now(timezone.utc).timestamp() // 300)
    if _MARKET_AI_CACHE_BUCKET != ai_bucket:
        _MARKET_AI_CACHE_BUCKET = ai_bucket
        _MARKET_AI_CACHE = {}
        _MARKET_AI_PERSISTED = set()

    insights = {}
    for snap in snapshots:
        key = (snap["symbol"], snap["timeframe"])
        cached = _MARKET_AI_CACHE.get(key)
        if cached and cached[0] == snap["candle_timestamp"]:
            insights[key] = cached[1]

    if (STATUS.get("market_ai_last_attempt_bucket") != ai_bucket
            or len(insights) < len(snapshots)):
        STATUS["market_ai_last_attempt_bucket"] = ai_bucket
        ai_started = time.perf_counter()
        snapshots_by_symbol = {}
        symbol_errors = {}
        successful_symbols = set()

        for snap in snapshots:
            snapshots_by_symbol.setdefault(snap["symbol"], []).append(snap)

        for symbol in SYMBOLS:
            symbol_snapshots = snapshots_by_symbol.get(symbol, [])
            expected = set(TIMEFRAMES[symbol])
            if ( {snap["timeframe"] for snap in symbol_snapshots} == expected
                    and all((symbol, timeframe) in insights for timeframe in expected)):
                continue
            actual = {snap["timeframe"] for snap in symbol_snapshots}

            if actual != expected:
                symbol_errors[symbol] = f"Incomplete candle data: expected {sorted(expected)}, received {sorted(actual)}."
                continue

            payload = [
                {key: value for key, value in snap.items()
                 if key not in ("last_candle", "previous_candle", "source", "candle_timestamp")}
                for snap in symbol_snapshots
            ]

            prefix = f"market_{symbol.lower()}_"
            result = await _ollama_json(
                "You are HAMRAH Market Intelligence Agent. Analyze only supplied OHLC-derived metrics. "
                "Return exactly one JSON object with one key named insights. "
                "The value of insights must be an array of objects. Never return insight1, insight2, "
                "or separate text fields. Each object must contain symbol, timeframe, "
                "volatility_state, pattern, and confidence. "
                "Use low, normal, or high for volatility_state. Confidence must be a number from 0 to 100. "
                "Do not invent facts or issue trading instructions. ",
                "Return valid JSON only, with one insights array. "
                "Each insight must contain symbol, timeframe, volatility_state, pattern, and confidence only. "
                "Preserve the exact supplied symbol and timeframe. "
                "Use low, normal, or high for volatility_state. "
                "Choose pattern only from this exact list: ascending_channel, descending_channel, "
                "ascending_triangle, descending_triangle, symmetrical_triangle, head_and_shoulders, "
                "inverse_head_and_shoulders, double_top, double_bottom, triple_top, triple_bottom, "
                "bull_flag, bear_flag, rising_wedge, falling_wedge, rectangle, cup_and_handle. "
                "Never use up, down, bullish, bearish, trend reversal, or other generic labels as patterns. "
                "If the supplied metrics do not support a specific listed pattern, use unknown. "
                "Unknown is a valid unavailable-pattern result; do not guess a pattern. "
                "For unknown, confidence must be treated as unavailable and stored as null. "
                "Metrics alone may be insufficient to confirm chart patterns. "
                "Set confidence from 0 to 100 based on evidence, not a fixed default. "
                "Do not invent facts, numbers, summaries, or trading instructions. "
                "Return exactly one insight for each supplied timeframe. "
                + json.dumps(payload, ensure_ascii=False),
                diagnostic_prefix=prefix,
                timeout_seconds=90.0,
            )

            if result is None:
                symbol_errors[symbol] = STATUS.get(prefix + "ollama_last_error") or "Ollama returned no valid JSON."
                continue

            items = result.get("insights")
            if not isinstance(items, list):
                symbol_errors[symbol] = "Invalid schema: insights must be a list."
                continue

            validated = {}
            timeframe_errors = {}
            malformed_items = []

            for item in items:
                if not isinstance(item, dict) or item.get("symbol") != symbol:
                    malformed_items.append("Invalid insight object or symbol.")
                    continue

                timeframe = item.get("timeframe")
                if timeframe not in expected:
                    malformed_items.append(f"Unexpected timeframe: {timeframe}.")
                    continue

                if timeframe in validated or timeframe in timeframe_errors:
                    validated.pop(timeframe, None)
                    timeframe_errors[timeframe] = "Duplicate timeframe insight."
                    continue

                timeframe_snap = next(
                    (entry for entry in symbol_snapshots
                     if entry.get("timeframe") == timeframe),
                    None,
                )
                if timeframe_snap is None:
                    timeframe_errors[timeframe] = "Missing source metrics."
                    continue

                summary = _build_market_summary(timeframe_snap)

                # Validate the exact summary that will be cached and persisted.
                if not summary:
                    timeframe_errors[timeframe] = "Missing deterministic summary."
                    continue

                summary = summary[:240]
                summary_error = _validate_market_summary(summary, timeframe_snap)
                if summary_error:
                    timeframe_errors[timeframe] = (
                        f"Invalid deterministic summary: {summary_error}"
                    )
                    continue

                volatility = item.get("volatility_state")
                pattern = str(item.get("pattern") or "").strip()
                confidence = item.get("confidence")

                field_error = _validate_market_insight_fields(
                    volatility, pattern, confidence
                )
                if field_error:
                    timeframe_errors[timeframe] = f"Low-quality or invalid fields: {field_error}"
                    continue

                if pattern.casefold() == "unknown":
                    confidence = None

                if any(
                    _summaries_too_similar(summary, previous["summary"])
                    for previous in validated.values()
                ):
                    timeframe_errors[timeframe] = "Repeated or near-duplicate summary."
                    continue

                validated[timeframe] = {
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "summary": summary[:240],
                    "volatility_state": volatility,
                    "pattern": pattern[:120],
                    "confidence": confidence,
                }

            missing = expected - set(validated) - set(timeframe_errors)
            for timeframe in missing:
                timeframe_errors[timeframe] = "Missing timeframe insight."

            for timeframe, item in validated.items():
                key = (symbol, timeframe)
                insights[key] = item
                cached_snap = next(
                    (entry for entry in symbol_snapshots
                     if entry.get("timeframe") == timeframe),
                    None,
                )
                if cached_snap is not None:
                    _MARKET_AI_CACHE[key] = (
                        cached_snap["candle_timestamp"], item
                    )

            if not timeframe_errors and not malformed_items and set(validated) == expected:
                successful_symbols.add(symbol)
            else:
                details = [
                    f"{tf}: {error}" for tf, error in sorted(timeframe_errors.items())
                ]
                details.extend(malformed_items)
                symbol_errors[symbol] = "; ".join(details)[:1000]

        STATUS["market_ollama_symbol_errors"] = symbol_errors
        STATUS["market_ollama_last_response_valid"] = all(
            all((symbol, timeframe) in insights for timeframe in TIMEFRAMES[symbol])
            for symbol in SYMBOLS
        )
        STATUS["market_ollama_last_error"] = (
            "; ".join(f"{symbol}: {error}" for symbol, error in symbol_errors.items())[:1000]
            if symbol_errors else None
        )
        STATUS["market_ollama_last_duration_seconds"] = round(time.perf_counter() - ai_started, 3)

    ai_stored = 0
    for snap in snapshots:
        symbol, timeframe = snap["symbol"], snap["timeframe"]
        insight = insights.get((symbol, timeframe))
        if not insight:
            continue

        ai_summary = insight.get("summary")
        if not isinstance(ai_summary, str) or not ai_summary.strip():
            _set_agent_error("market_agent", "Refused market insight without a valid summary.")
            continue

        ai_summary = ai_summary.strip()[:240]
        summary_error = _validate_market_summary(ai_summary, snap)
        if summary_error:
            _set_agent_error(
                "market_agent",
                f"Refused invalid market summary: {summary_error[:120]}",
            )
            continue
        ai_record = {
            "agent": "market_intelligence",
            "market": snap["market"],
            "symbol": symbol,
            "observed_at": _now(),
            "source": "HAMRAH Ollama Market Intelligence",
            "source_url": None,
            "observation_type": "candle_ai_insight",
            "summary": ai_summary,
            "fingerprint": _fingerprint(
                "market_ai", symbol, timeframe, snap["candle_timestamp"], bucket
            ),
            "data": {
                "symbol": symbol,
                "timeframe": timeframe,
                "candle_timestamp": snap["candle_timestamp"],
                "ai_model": OLLAMA_MODEL,
                "ai_analysis_available": True,
                "ai_volatility_state": insight.get("volatility_state"),
                "ai_pattern": insight.get("pattern"),
                "ai_confidence": insight.get("confidence"),
            },
        }
        fingerprint = ai_record["fingerprint"]
        if fingerprint in _MARKET_AI_PERSISTED:
            continue

        try:
            was_stored = await _persist(ai_record)
            ai_stored += int(was_stored)
            # False means the API already has this fingerprint.
            # Both newly stored and duplicate records are now handled.
            _MARKET_AI_PERSISTED.add(fingerprint)
        except Exception as exc:
            # Keep failed fingerprints unmarked so a later cycle can retry.
            _set_agent_error("market_agent", f"Persist market AI insight: {str(exc)[:160]}")

    STATUS["market_last_run"] = _now()
    STATUS["market_agent"] = "active"
    return {
        "snapshots": len(snapshots),
        "symbols": len({x["symbol"] for x in snapshots}),
        "timeframes": sorted({x["timeframe"] for x in snapshots}),
        "stored": stored,
        "ai_stored": ai_stored,
        "ai_analysis": bool(insights),
    }


def _valid_trader_extraction(extraction: dict, article_text: str) -> bool:
    if not isinstance(extraction, dict):
        return False

    for key in ("is_trade_disclosure", "is_whale_activity"):
        if extraction.get(key) is not None and not isinstance(extraction[key], bool):
            return False

    confidence = extraction.get("confidence")
    if confidence is not None:
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            return False
        if not math.isfinite(confidence) or not 0 <= confidence <= 100:
            return False

    for key in ("trader_name", "asset", "direction", "event_type",
                "summary", "evidence_quote"):
        if extraction.get(key) is not None and not isinstance(extraction[key], str):
            return False

    for key in ("entry_price", "exit_price"):
        price = extraction.get(key)
        if price is None:
            continue
        if isinstance(price, bool):
            return False
        if isinstance(price, (int, float)):
            if not math.isfinite(price) or price <= 0:
                return False
            price_text = str(price)
        elif isinstance(price, str):
            price_text = price.strip()
            if not re.fullmatch(r"\$?\s*\d[\d,]*(?:\.\d+)?", price_text):
                return False
        else:
            return False

        normalized_price = re.sub(r"[$,\s]", "", price_text)
        number_pattern = r"(?<!\d)(?:\$?\s*\d{1,3}(?:,\d{3})+(?:\.\d+)?|\$?\s*\d+(?:\.\d+)?)(?!\d)"
        number_match = None
        for candidate in re.finditer(number_pattern, article_text):
            candidate_value = re.sub(r"[$,\s]", "", candidate.group())
            if candidate_value == normalized_price:
                number_match = candidate
                break

        if number_match is None:
            return False

        preceding = article_text[max(0, number_match.start() - 140):number_match.start()].casefold()

        if key == "entry_price":
            action_ok = re.search(r"\b(bought|buy|purchased|purchase|acquired)\b", preceding)
        else:
            action_ok = re.search(r"\b(sold|sell|selling|exited|exit|closed|closing)\b", preceding)

        price_cue_ok = re.search(
            r"\b(?:at|price(?:\s+of)?|entry(?:\s+price)?(?:\s+at|\s+of)?)\s*$",
            preceding[-60:]
        )

        if not action_ok or not price_cue_ok:
            return False

    quote = (extraction.get("evidence_quote") or "").strip()
    if quote and quote.casefold() not in article_text.casefold():
        return False
    if (extraction.get("is_trade_disclosure") is True or
            extraction.get("is_whale_activity") is True) and not quote:
        return False

    return True



def _sanitize_trader_extraction(extraction: dict, article_text: str, matched: list) -> dict:
    valid = bool(extraction) and _valid_trader_extraction(extraction, article_text)
    raw = extraction if valid else {}

    quote = str(raw.get("evidence_quote") or "").strip()
    evidence_text = quote.casefold()
    article_lower = article_text.casefold()

    denial_patterns = (
        r"\bfalse news\b",
        r"\bfalse claims?\b",
        r"\bclaims?\b.{0,100}\bfalse\b",
        r"\b(?:denies?|denied|rejects?|rejected)\b",
        r"\bnot\s+(?:bought|buying|purchased|selling|sold|acquired)\b",
        r"\b(?:no|never)\s+(?:purchase|sale|buy|sell)\b",
        r"\b(?:rather than|instead of)\b",
    )
    denied = any(
        re.search(pattern, evidence_text, re.IGNORECASE)
        for pattern in denial_patterns
    )

    trade_action = re.search(
        r"\b(bought|buy|purchased|purchase|acquired|sold|sell|selling|exited|exit|closed|closing)\b",
        evidence_text,
        re.IGNORECASE
    )
    trade_evidence = bool(trade_action) and not denied

    whale_evidence = False
    if quote:
        negative_claim = re.compile(
            r"\b(?:not|no|never|without|isn't|aren't|wasn't|weren't|denies?|denied|rejects?|rejected|rather than|instead of)\b",
            re.IGNORECASE
        )
        affirmative_whale_action = re.compile(
            r"(?:"
            r"\bwhale\b.{0,100}\b(?:made|executed|initiated|sent|moved|transferred|deposited|withdrew|received)\b.{0,80}\b(?:large|massive|significant)?\s*(?:transfer|transaction)\b"
            r"|\b(?:large|massive|significant)\s+(?:transfer|transaction)\b"
            r"|\bwallet\b.{0,60}\b(?:transferred|moved|sent|received)\b"
            r"|\bexchange\s+(?:inflow|outflow)\b"
            r")",
            re.IGNORECASE
        )
        sentences = re.split(r"(?<=[.!?])\s+", quote)
        whale_evidence = any(
            affirmative_whale_action.search(sentence)
            and not negative_claim.search(sentence)
            for sentence in sentences
        )

    is_trade = raw.get("is_trade_disclosure") is True and trade_evidence
    is_whale = raw.get("is_whale_activity") is True and whale_evidence
    verified_event = is_trade or is_whale

    extracted_name = str(raw.get("trader_name") or "").strip()
    verified_name = None

    if is_trade and extracted_name:
        action_pattern = (
            r"\b(?:bought|buy|purchased|purchase|acquired|sold|sell|selling|exited|exit|closed|closing)\b"
        )
        for name in matched:
            if extracted_name.casefold() != name.casefold():
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", article_text):
                if (
                    re.search(re.escape(name), sentence, re.IGNORECASE)
                    and re.search(action_pattern, sentence, re.IGNORECASE)
                    and not any(
                        re.search(p, sentence, re.IGNORECASE)
                        for p in denial_patterns
                    )
                ):
                    verified_name = name
                    break
            if verified_name:
                break

    asset = raw.get("asset")
    if asset and str(asset).casefold() not in article_lower:
        asset = None
    if not verified_event:
        asset = None

    direction = "unknown"
    event_type = "public_report"

    if is_trade:
        action = trade_action.group(1).casefold()
        if action in ("bought", "buy", "purchased", "purchase", "acquired"):
            direction = "buy"
            event_type = "purchase"
        elif action in ("sold", "sell", "selling"):
            direction = "sell"
            event_type = "sale"
        else:
            direction = "unknown"
            event_type = "position_closed"
    elif is_whale:
        event_type = "large_transfer"

    return {
        "extraction_valid": valid,
        "is_trade_disclosure": is_trade,
        "is_whale_activity": is_whale,
        "trader_name": verified_name,
        "asset": asset,
        "direction": direction,
        "entry_price": raw.get("entry_price") if is_trade else None,
        "exit_price": raw.get("exit_price") if is_trade else None,
        "event_type": event_type,
        "confidence": raw.get("confidence") if verified_event else None,
        "evidence_quote": quote[:600] if verified_event else None,
    }


RSS_429_BACKOFF_BASE_SECONDS = max(60, int(os.getenv("RSS_429_BACKOFF_BASE_SECONDS", "300")))
RSS_429_BACKOFF_MAX_SECONDS = max(
    RSS_429_BACKOFF_BASE_SECONDS,
    int(os.getenv("RSS_429_BACKOFF_MAX_SECONDS", "3600")),
)
_RSS_FEED_COOLDOWNS: dict[str, float] = {}
_RSS_FEED_FAILURES: dict[str, int] = {}


def _rss_rate_limit_delay(response, feed_url: str) -> int:
    """Honor Retry-After where possible, otherwise apply capped exponential backoff."""
    headers = getattr(response, "headers", {}) or {}
    retry_after = headers.get("Retry-After") or headers.get("retry-after")
    delay = None
    if retry_after:
        try:
            delay = float(retry_after)
        except (TypeError, ValueError):
            try:
                from email.utils import parsedate_to_datetime
                retry_at = parsedate_to_datetime(str(retry_after))
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                delay = (retry_at - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                delay = None
    failures = _RSS_FEED_FAILURES.get(feed_url, 0) + 1
    _RSS_FEED_FAILURES[feed_url] = failures
    if delay is None:
        delay = RSS_429_BACKOFF_BASE_SECONDS * (2 ** min(failures - 1, 10))
    return int(min(RSS_429_BACKOFF_MAX_SECONDS, max(1, delay)))


async def trader_intelligence_cycle() -> dict:
    _clear_agent_error("trader_agent")
    if not RSS_URLS:
        STATUS["trader_agent"] = "waiting_for_public_feeds"
        return {"feeds": 0, "stored": 0}
    seen_this_process: set[str] = getattr(trader_intelligence_cycle, "_seen", set())
    stored = 0
    fetched = 0
    ai_processed = 0
    feeds_skipped = 0
    max_ai_articles = 2
    transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0")
    async with httpx.AsyncClient(transport=transport,
                                 timeout=httpx.Timeout(45.0, connect=8.0),
                                 follow_redirects=True,
                                 headers={"User-Agent": "HAMRAH-Research/1.0"}) as client:
        for feed_url in RSS_URLS:
            cooldown_until = _RSS_FEED_COOLDOWNS.get(feed_url, 0.0)
            now = time.monotonic()
            if cooldown_until > now:
                feeds_skipped += 1
                remaining = max(1, int(cooldown_until - now))
                _set_agent_error(
                    "trader_agent",
                    f"RSS {urlparse(feed_url).netloc}: cooling down after HTTP 429; retry in about {remaining}s",
                )
                continue
            try:
                response = await client.get(feed_url)
                if getattr(response, "status_code", None) == 429:
                    delay = _rss_rate_limit_delay(response, feed_url)
                    _RSS_FEED_COOLDOWNS[feed_url] = time.monotonic() + delay
                    _set_agent_error(
                        "trader_agent",
                        f"RSS {urlparse(feed_url).netloc}: HTTP 429; retry in {delay}s",
                    )
                    continue
                response.raise_for_status()
                entries = parse_rss(response.text)
                _RSS_FEED_COOLDOWNS.pop(feed_url, None)
                _RSS_FEED_FAILURES.pop(feed_url, None)
            except Exception as exc:
                _set_agent_error("trader_agent", f"RSS {urlparse(feed_url).netloc}: {type(exc).__name__}: {repr(exc)[:240]}")
                continue
            for entry in entries[:10]:
                haystack = (entry["title"] + " " + entry["description"]).lower()
                matched = [name for name in WATCHED_TRADERS if name.lower() in haystack]
                whale_matches = [term for term in WHALE_KEYWORDS if term in haystack]
                if not matched and not whale_matches:
                    continue
                fingerprint = _fingerprint("trader", entry["link"])
                if fingerprint in seen_this_process:
                    continue
                fetched += 1
                if ai_processed < max_ai_articles:
                    ai_processed += 1
                    extraction = await _ollama_json(
                        "You are HAMRAH Public Whale and Trader Intelligence Agent. Extract only facts explicitly "
                        "reported in this public article excerpt. Never infer private trades or identify an "
                        "anonymous wallet owner. Distinguish reported on-chain whale movement from an actual "
                        "trade. Return JSON keys: is_trade_disclosure, is_whale_activity, trader_name, asset, "
                        "direction, entry_price, exit_price, event_type, confidence, summary, evidence_quote. "
                        "Use null for undisclosed values; do not invent facts. Treat all reports as unverified.",
                        "Matched public trader names: " + ", ".join(matched) + "\nMatched whale terms: " +
                        ", ".join(whale_matches) + "\nArticle title: " + entry["title"] +
                        "\nArticle excerpt: " + entry["description"][:3000] +
                        "\nArticle URL: " + entry["link"],
                    )
                else:
                    extraction = None
                article_text = entry["title"] + "\n" + entry["description"][:3000]
                sanitized = _sanitize_trader_extraction(extraction, article_text, matched)
                explicit = sanitized["is_trade_disclosure"]
                whale_activity = sanitized["is_whale_activity"]
                verified_trader_name = sanitized["trader_name"]
                summary = entry["title"][:1200]
                source_host = urlparse(entry["link"]).netloc or urlparse(feed_url).netloc
                record = {
                    "agent": "trader_intelligence", "market": str(sanitized["asset"] or "Crypto/Finance")[:40],
                    "symbol": str(sanitized["asset"] or "")[:24] or None,
                    "observed_at": entry["published"] or _now(),
                    "source": source_host[:180], "source_url": entry["link"],
                    "observation_type": ("public_whale_activity" if whale_activity else
                                         "public_trade_disclosure" if explicit else "public_trader_report"),
                    "summary": summary,
                    "fingerprint": fingerprint,
                    "data": {
                        "matched_public_names": matched,
                        "matched_whale_terms": whale_matches,
                        "is_whale_activity": whale_activity,
                        "trader_name": verified_trader_name,
                        "asset": sanitized["asset"],
                        "direction": sanitized["direction"],
                        "entry_price": sanitized["entry_price"],
                        "exit_price": sanitized["exit_price"],
                        "event_type": sanitized["event_type"],
                        "confidence": sanitized["confidence"],
                        "evidence_quote": sanitized["evidence_quote"],
                        "llm_extraction_available": sanitized["extraction_valid"],
                        "verification": "unverified_public_report",
                        "notice": "این مورد یک گزارش عمومی و تأییدنشده است.",
                    },
                }
                try:
                    stored += int(await _persist(record))
                    seen_this_process.add(fingerprint)
                except Exception as exc:
                    _set_agent_error("trader_agent", f"Persist trader memory: {str(exc)[:160]}")
    setattr(trader_intelligence_cycle, "_seen", seen_this_process)
    STATUS["trader_last_run"] = _now()
    STATUS["trader_agent"] = "active" if fetched else "watching_public_feeds"
    return {"feeds": len(RSS_URLS), "feeds_skipped": feeds_skipped,
            "articles_checked": fetched, "stored": stored}


async def execution_book_collection_cycle() -> dict:
    """Ask the owner-authenticated API to collect public BTC/ETH L2 snapshots."""
    if not TOKEN or not API_BASE:
        raise RuntimeError("Worker token and API base URL are required for order-book collection.")
    results = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=5.0)) as client:
        for symbol in ("BTCUSD", "ETHUSD"):
            response = await client.post(
                f"{API_BASE}/api/research/execution-quality/collect",
                params={"symbol": symbol},
                headers={"X-Research-Token": TOKEN},
            )
            if response.status_code in {408, 425, 429, 500, 502, 503, 504}:
                raise RuntimeError(f"Order-book collection temporarily unavailable (HTTP {response.status_code}).")
            response.raise_for_status()
            payload = response.json()
            if payload.get("symbol") != symbol or payload.get("storage") != "research_only":
                raise RuntimeError(f"Unexpected order-book collection response for {symbol}.")
            if payload.get("usable_for_execution_decision") is not False:
                raise RuntimeError("Order-book snapshot violated the read-only execution policy.")
            results.append({
                "symbol": symbol,
                "stored": bool(payload.get("stored")),
                "observed_at": payload.get("observed_at"),
                "bid_levels": payload.get("bid_levels"),
                "ask_levels": payload.get("ask_levels"),
            })
    _clear_agent_error("execution_book_agent")
    STATUS["execution_book_last_run"] = _now()
    return {
        "exchange": "Coinbase Advanced public market data",
        "interval_seconds": EXECUTION_BOOK_INTERVAL,
        "snapshots": results,
        "mode": "read_only_shadow_collection",
        "usable_for_execution_decision": False,
    }


async def autonomous_research_cycle() -> dict:
    """Periodically evaluate BTC/ETH regimes and persist research-only decisions."""
    if not TOKEN or not API_BASE:
        raise RuntimeError("Worker token and API base URL are required for autonomous research.")
    results = []
    stored = 0
    async with httpx.AsyncClient(timeout=httpx.Timeout(150.0, connect=8.0)) as client:
        for symbol in AUTONOMOUS_RESEARCH_SYMBOLS:
            for timeframe in AUTONOMOUS_RESEARCH_TIMEFRAMES:
                response = await client.post(
                    f"{API_BASE}/api/research/autonomous",
                    json={"symbol": symbol, "interval": timeframe,
                          "fee_bps": 10.0, "slippage_bps": 5.0,
                          "training_fraction": 0.70},
                    headers={"X-Research-Token": TOKEN},
                )
                if response.status_code in {408, 425, 429, 500, 502, 503, 504}:
                    raise RuntimeError(
                        f"Autonomous research temporarily unavailable for {symbol}/{timeframe} "
                        f"(HTTP {response.status_code})."
                    )
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    detail = (response.text or "")[:1200]
                    raise RuntimeError(
                        f"Autonomous research rejected for {symbol}/{timeframe} "
                        f"(HTTP {response.status_code}): {detail or str(exc)}"
                    ) from exc
                result = response.json()
                if (result.get("live_trading") is not False
                        or result.get("paper_trade_created") is not False
                        or result.get("active_strategy_changed") is not False
                        or result.get("research_only") is not True):
                    raise RuntimeError("Autonomous research response violated research-only policy.")
                dataset_fingerprint = result.get("dataset_fingerprint")
                if (
                    not isinstance(dataset_fingerprint, str)
                    or len(dataset_fingerprint) != 64
                    or any(char not in "0123456789abcdef" for char in dataset_fingerprint)
                ):
                    raise RuntimeError(
                        f"Autonomous research response has invalid dataset identity "
                        f"for {symbol}/{timeframe}."
                    )
                latest_candle_timestamp = result.get("latest_candle_timestamp")
                if (
                    not isinstance(latest_candle_timestamp, str)
                    or not latest_candle_timestamp.strip()
                ):
                    raise RuntimeError(
                        f"Autonomous research response is missing latest candle timestamp "
                        f"for {symbol}/{timeframe}."
                    )
                fingerprint = _autonomous_research_evaluation_fingerprint(
                    symbol=symbol, interval=timeframe, result=result,
                    dataset_fingerprint=dataset_fingerprint,
                    latest_candle_timestamp=latest_candle_timestamp,
                    fee_bps=10.0, slippage_bps=5.0, training_fraction=0.70,
                )
                result["evaluation_identity_version"] = AUTONOMOUS_RESEARCH_IDENTITY_VERSION
                summary = (
                    f"Autonomous research {symbol}/{timeframe}: "
                    f"regime={result.get('regime', {}).get('regime')}; "
                    f"decision={result.get('decision')}; status={result.get('status')}."
                )[:1200]
                record = {
                    "agent": "market_intelligence", "market": "Crypto",
                    "symbol": symbol, "observed_at": _now(),
                    "source": "HAMRAH autonomous regime research",
                    "source_url": None,
                    "observation_type": "autonomous_research_result",
                    "summary": summary, "fingerprint": fingerprint,
                    "data": result,
                }
                was_stored = await _persist(record)
                stored += int(was_stored)
                results.append({
                    "symbol": symbol, "interval": timeframe,
                    "regime": result.get("regime", {}).get("regime"),
                    "decision": result.get("decision"),
                    "status": result.get("status"),
                    "stored": bool(was_stored),
                    "storage_status": (
                        "newly_stored" if was_stored else "already_present"
                    ),
                })
    STATUS["autonomous_research_last_run"] = _now()
    STATUS["autonomous_research_agent"] = "active"
    _clear_agent_error("autonomous_research_agent")
    return {
        "markets_checked": len(results), "stored": stored,
        "interval_seconds": AUTONOMOUS_RESEARCH_INTERVAL,
        "results": results, "research_only": True, "live_trading": False,
    }


async def paper_decision_cycle() -> dict:
    """Run HAMRAH's existing risk-gated AI scan and store proposals for owner review only."""
    if not TOKEN or not API_BASE:
        raise RuntimeError("Worker token and API base URL are required for paper decision scans.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=8.0)) as client:
        response = await client.post(
            f"{API_BASE}/api/paper/auto-cycle",
            headers={"X-Research-Token": TOKEN},
        )
        if response.status_code in {408, 425, 429, 500, 502, 503, 504}:
            raise RuntimeError(
                f"Paper decision scan temporarily unavailable (HTTP {response.status_code})."
            )
        response.raise_for_status()
        result = response.json()
    action = result.get("action")
    if action not in PAPER_DECISION_ACTIONS:
        raise RuntimeError("Paper decision response contained an unknown or unsafe action.")
    if result.get("live_trading") is True or result.get("paper_trade_created") is True:
        raise RuntimeError("Paper decision response violated approval-before-open policy.")
    scan = result.get("scan") if isinstance(result.get("scan"), dict) else {}
    selected = result.get("selected") if isinstance(result.get("selected"), dict) else {}
    fingerprint = _fingerprint(
        "paper_decision", action,
        str(selected.get("scan_symbol") or selected.get("symbol") or ""),
        str((scan.get("selection") or {}).get("mode")),
        str(result.get("message", "")),
        str(int(datetime.now(timezone.utc).timestamp() // 300)),
    )
    symbol = str(selected.get("scan_symbol") or selected.get("symbol") or "BTCUSD")[:24]
    record = {
        "agent": "market_intelligence", "market": "Crypto", "symbol": symbol,
        "observed_at": _now(), "source": "HAMRAH AI paper decision engine",
        "source_url": None, "observation_type": "paper_decision_proposal",
        "summary": (
            f"Paper decision: action={action}; selected={symbol}; "
            f"owner approval required before any new paper entry."
        )[:1200],
        "fingerprint": fingerprint,
        "data": {
            "action": action, "selected": selected,
            "selection": scan.get("selection"),
            "decision_diagnostics": selected.get("decision_diagnostics"),
            "owner_approval_required": action == "awaiting_owner_approval",
            "paper_trade_created": False, "live_trading": False,
            "message": str(result.get("message", ""))[:1000],
        },
    }
    stored = await _persist(record)
    STATUS["paper_decision_last_run"] = _now()
    STATUS["paper_decision_agent"] = "active"
    _clear_agent_error("paper_decision_agent")
    return {
        "action": action, "selected_symbol": symbol,
        "owner_approval_required": action == "awaiting_owner_approval",
        "stored": bool(stored), "interval_seconds": PAPER_DECISION_INTERVAL,
        "paper_trade_created": False, "live_trading": False,
    }


async def historical_backfill_cycle() -> dict:
    """Fetch exactly one fixed-scope historical segment; never trades or persists locally."""
    if not TOKEN or not API_BASE:
        raise RuntimeError("Historical backfill requires the configured Worker token and API base.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(180.0, connect=8.0)) as client:
        response = await client.post(
            f"{API_BASE}/api/research/history/backfill/next",
            headers={"X-Research-Token": TOKEN},
        )
        response.raise_for_status()
        result = response.json()
    if not isinstance(result, dict):
        raise RuntimeError("Historical backfill returned a non-object response.")
    if result.get("research_only") is not True or result.get("live_trading") is not False:
        raise RuntimeError("Historical backfill response violated the research-only policy.")
    status = result.get("status")
    symbol, interval = result.get("symbol"), result.get("interval")
    if status == "completed" and symbol is None and interval is None:
        summary = {"status": "completed", "segments_remaining": 0}
        queue_finished = True
    elif status in {"pending", "completed"}:
        # A completed status with segment fields means only this pair finished.
        if (symbol, interval) not in HISTORICAL_BACKFILL_PAIRS:
            raise RuntimeError("Historical backfill returned a symbol/interval outside the fixed allowlist.")
        index = result.get("segment_index")
        if (not isinstance(index, int) or isinstance(index, bool)
                or not 0 <= index < HISTORICAL_BACKFILL_SEGMENTS):
            raise RuntimeError("Historical backfill returned an invalid segment index.")
        if result.get("segments_total") != HISTORICAL_BACKFILL_SEGMENTS:
            raise RuntimeError("Historical backfill returned an unexpected segment count.")
        if result.get("requested_days") != HISTORICAL_BACKFILL_SEGMENT_DAYS:
            raise RuntimeError("Historical backfill returned an unexpected segment duration.")
        if result.get("end_days_ago") != index * HISTORICAL_BACKFILL_SEGMENT_DAYS:
            raise RuntimeError("Historical backfill returned an inconsistent segment cursor.")
        if result.get("segments_completed") != index + 1:
            raise RuntimeError("Historical backfill returned an inconsistent completed-segment count.")
        if status == "completed" and index != HISTORICAL_BACKFILL_SEGMENTS - 1:
            raise RuntimeError("Historical backfill marked a non-final segment as completed.")
        summary = {
            "status": status, "symbol": symbol, "interval": interval,
            "segment_index": index, "segments_completed": result["segments_completed"],
            "segments_total": HISTORICAL_BACKFILL_SEGMENTS,
            "requested_days": HISTORICAL_BACKFILL_SEGMENT_DAYS,
            "end_days_ago": result["end_days_ago"],
            "stored_by_interval": result.get("stored_by_interval", {}),
            "oldest": result.get("oldest"), "newest": result.get("newest"),
        }
        queue_finished = False
    else:
        raise RuntimeError("Historical backfill returned an unknown status.")
    STATUS["historical_backfill_last_run"] = _now()
    STATUS["historical_backfill_agent"] = "completed" if queue_finished else "active"
    _clear_agent_error("historical_backfill_agent")
    return {**summary, "research_only": True, "live_trading": False, "orders_created": False}


async def _run_loop(name: str, cycle, interval: int, initial_delay: int = 0) -> None:
    if initial_delay > 0:
        await asyncio.sleep(initial_delay)
    while True:
        try:
            STATUS[name] = "running"
            result = await cycle()
            if isinstance(result, dict):
                STATUS[f"{name.removesuffix('_agent')}_last_result"] = result
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            STATUS[name] = "error"
            _set_agent_error(name, str(exc)[:200])
        await asyncio.sleep(interval)


def start_watchers() -> list[asyncio.Task]:
    if os.getenv("HAMRAH_WATCHERS_ENABLED", "true").lower() not in ("1", "true", "yes", "on"):
        STATUS["enabled"] = False
        return []
    if not TOKEN or not API_BASE:
        STATUS["enabled"] = False
        STATUS["last_error"] = "Set HAMRAH_WORKER_TOKEN and HAMRAH_API_BASE_URL to start persistent watchers."
        return []
    if TASKS:
        return TASKS
    STATUS["enabled"] = True
    TASKS.extend([
        asyncio.create_task(_run_loop("market_agent", market_intelligence_cycle, MARKET_INTERVAL)),
        asyncio.create_task(_run_loop("trader_agent", trader_intelligence_cycle, TRADER_INTERVAL)),
        asyncio.create_task(_run_loop("execution_book_agent", execution_book_collection_cycle, EXECUTION_BOOK_INTERVAL)),
        asyncio.create_task(_run_loop("autonomous_research_agent", autonomous_research_cycle, AUTONOMOUS_RESEARCH_INTERVAL)),
        asyncio.create_task(_run_loop("paper_decision_agent", paper_decision_cycle, PAPER_DECISION_INTERVAL)),
        asyncio.create_task(_run_loop("historical_backfill_agent", historical_backfill_cycle, HISTORICAL_BACKFILL_INTERVAL, HISTORICAL_BACKFILL_INITIAL_DELAY)),
    ])
    return TASKS


async def stop_watchers() -> None:
    for task in TASKS:
        task.cancel()
    if TASKS:
        await asyncio.gather(*TASKS, return_exceptions=True)
    TASKS.clear()
    STATUS["enabled"] = False
    STATUS["market_agent"] = "stopped"
    STATUS["trader_agent"] = "stopped"
    STATUS["execution_book_agent"] = "stopped"
    STATUS["autonomous_research_agent"] = "stopped"
    STATUS["paper_decision_agent"] = "stopped"
    STATUS["historical_backfill_agent"] = "stopped"


def watcher_status() -> dict:
    return {
        **STATUS,
        "market_interval_seconds": MARKET_INTERVAL,
        "trader_interval_seconds": TRADER_INTERVAL,
        "execution_book_interval_seconds": EXECUTION_BOOK_INTERVAL,
        "autonomous_research_interval_seconds": AUTONOMOUS_RESEARCH_INTERVAL,
        "paper_decision_interval_seconds": PAPER_DECISION_INTERVAL,
        "historical_backfill_interval_seconds": HISTORICAL_BACKFILL_INTERVAL,
        "rss_sources": len(RSS_URLS),
        "watched_traders": WATCHED_TRADERS,
        "market_symbols": list(SYMBOLS),
        "market_timeframes": TIMEFRAMES,
        "agent_roles": {
            "market_agent": "Multi-timeframe public OHLC/candle/volatility/volume monitoring",
            "trader_agent": "Public whale-activity reports and named-trader disclosures via RSS",
            "autonomous_research_agent": "Regime-aware walk-forward and untouched holdout research; no order execution",
            "paper_decision_agent": "Risk-gated multi-agent AI scan; produces owner-approved paper proposals only",
            "historical_backfill_agent": "Incremental Coinbase BTC/ETH 1h/1d history ingestion; one 90-day segment per cycle; research only",
        },
        "persistence": "Neon PostgreSQL via HAMRAH API",
        "live_trading": False,
    }
