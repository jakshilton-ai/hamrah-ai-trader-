"""Conservative higher-timeframe confirmation for primary strategy signals."""
from __future__ import annotations

import math


def _ema(values: list[float], period: int) -> float:
    alpha = 2.0 / (period + 1)
    value = values[0]
    for item in values[1:]:
        value = alpha * item + (1 - alpha) * value
    return value


def timeframe_bias(candles: list[dict]) -> str:
    """Return bullish/bearish only when close, EMA20 and EMA50 agree."""
    if len(candles) < 60:
        raise ValueError("at least 60 candles are required for timeframe confirmation")
    closes = [float(row["close"]) for row in candles]
    if not all(math.isfinite(value) and value > 0 for value in closes):
        raise ValueError("timeframe closes must be finite and positive")
    ema20 = _ema(closes[-80:], 20)
    ema50 = _ema(closes[-100:], 50)
    last = closes[-1]
    if ema20 > ema50 and last > ema20:
        return "bullish"
    if ema20 < ema50 and last < ema20:
        return "bearish"
    return "neutral"


def assess_multi_timeframe(signal: str, higher_timeframes: dict[str, list[dict] | None]) -> dict:
    """Fail closed if a requested higher timeframe is missing, neutral, or opposed."""
    if not higher_timeframes:
        return {
            "status": "not_applicable",
            "confirmed": True,
            "timeframes": {},
            "reason": "No higher timeframe is configured for this primary interval.",
        }
    if signal not in ("long", "short"):
        return {
            "status": "not_evaluated",
            "confirmed": False,
            "timeframes": {},
            "reason": "Primary strategy did not produce a directional signal.",
        }

    expected = "bullish" if signal == "long" else "bearish"
    results = {}
    for interval, candles in higher_timeframes.items():
        if not candles:
            results[interval] = {"bias": "unavailable", "aligned": False}
            continue
        try:
            bias = timeframe_bias(candles)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            results[interval] = {"bias": "invalid", "aligned": False, "reason": str(exc)[:120]}
            continue
        results[interval] = {"bias": bias, "aligned": bias == expected}

    aligned = all(item["aligned"] for item in results.values())
    unavailable = any(item["bias"] in ("unavailable", "invalid") for item in results.values())
    if aligned:
        status, reason = "confirmed", "All configured higher timeframes agree with the primary signal."
    elif unavailable:
        status, reason = "blocked_data_unavailable", "Higher-timeframe data is missing or invalid; signal is blocked."
    else:
        status, reason = "blocked_conflict", "One or more higher timeframes are neutral or oppose the primary signal."
    return {
        "status": status,
        "confirmed": aligned,
        "expected_bias": expected,
        "timeframes": results,
        "reason": reason,
        "policy": "fail_closed_on_missing_or_conflicting_higher_timeframe",
    }
