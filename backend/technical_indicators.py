"""Wilder-smoothed technical indicators used by the deterministic strategy."""
from __future__ import annotations

import math


def wilder_rsi(closes: list[float], period: int = 14) -> float:
    if period < 1 or len(closes) < period + 1:
        raise ValueError("RSI requires at least period + 1 closing prices.")
    values = [float(value) for value in closes]
    if not all(math.isfinite(value) and value > 0 for value in values):
        raise ValueError("RSI closing prices must be finite and positive.")
    changes = [right - left for left, right in zip(values, values[1:])]
    gains = [max(change, 0.0) for change in changes]
    losses = [max(-change, 0.0) for change in changes]
    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period
    for gain, loss in zip(gains[period:], losses[period:]):
        average_gain = ((average_gain * (period - 1)) + gain) / period
        average_loss = ((average_loss * (period - 1)) + loss) / period
    if average_loss == 0:
        return 50.0 if average_gain == 0 else 100.0
    if average_gain == 0:
        return 0.0
    relative_strength = average_gain / average_loss
    return 100.0 - (100.0 / (1.0 + relative_strength))


def wilder_atr(highs: list[float], lows: list[float], closes: list[float],
               period: int = 14) -> float:
    if period < 1 or not (len(highs) == len(lows) == len(closes)) or len(closes) < period + 1:
        raise ValueError("ATR requires matching OHLC arrays with at least period + 1 rows.")
    high_values = [float(value) for value in highs]
    low_values = [float(value) for value in lows]
    close_values = [float(value) for value in closes]
    if not all(math.isfinite(value) and value > 0
               for values in (high_values, low_values, close_values) for value in values):
        raise ValueError("ATR OHLC values must be finite and positive.")
    true_ranges = []
    for index in range(1, len(close_values)):
        true_ranges.append(max(
            high_values[index] - low_values[index],
            abs(high_values[index] - close_values[index - 1]),
            abs(low_values[index] - close_values[index - 1]),
        ))
    average = sum(true_ranges[:period]) / period
    for current in true_ranges[period:]:
        average = ((average * (period - 1)) + current) / period
    return average


def ema_series(values: list[float], period: int) -> list[float]:
    if period < 1 or not values:
        raise ValueError("EMA requires a positive period and non-empty values.")
    data = [float(value) for value in values]
    if not all(math.isfinite(value) for value in data):
        raise ValueError("EMA values must be finite.")
    alpha = 2.0 / (period + 1)
    result = [data[0]]
    for value in data[1:]:
        result.append(alpha * value + (1.0 - alpha) * result[-1])
    return result


def macd_histogram(closes: list[float], fast: int = 12,
                   slow: int = 26, signal: int = 9) -> float:
    if fast < 1 or slow <= fast or signal < 1 or len(closes) < slow + signal:
        raise ValueError("MACD requires valid periods and sufficient closing history.")
    prices = [float(value) for value in closes]
    if not all(math.isfinite(value) and value > 0 for value in prices):
        raise ValueError("MACD closing prices must be finite and positive.")
    fast_line = ema_series(prices, fast)
    slow_line = ema_series(prices, slow)
    macd_line = [left - right for left, right in zip(fast_line, slow_line)]
    signal_line = ema_series(macd_line, signal)
    return macd_line[-1] - signal_line[-1]


def market_structure_bias(highs: list[float], lows: list[float],
                          closes: list[float], lookback: int = 20) -> str:
    """Return BOS direction only on a close beyond the preceding lookback range."""
    if lookback < 2 or not (len(highs) == len(lows) == len(closes)) or len(closes) < lookback + 1:
        raise ValueError("Market structure requires matching OHLC arrays and lookback + 1 rows.")
    high_values = [float(value) for value in highs]
    low_values = [float(value) for value in lows]
    close_values = [float(value) for value in closes]
    if not all(math.isfinite(value) and value > 0
               for values in (high_values, low_values, close_values) for value in values):
        raise ValueError("Market structure prices must be finite and positive.")
    if any(high < low for high, low in zip(high_values, low_values)):
        raise ValueError("Market structure high must not be below low.")
    prior_high = max(high_values[-lookback - 1:-1])
    prior_low = min(low_values[-lookback - 1:-1])
    if close_values[-1] > prior_high:
        return "bullish"
    if close_values[-1] < prior_low:
        return "bearish"
    return "neutral"


def volume_ratio(volumes: list[float], period: int = 20,
                 min_coverage: float = 0.8) -> tuple[float, bool]:
    """Compare current volume with positive prior bars; reject sparse volume history."""
    if period < 1 or len(volumes) < period + 1 or not 0 < min_coverage <= 1:
        return 0.0, False
    values = [float(value) for value in volumes]
    if not all(math.isfinite(value) and value >= 0 for value in values):
        return 0.0, False
    prior = values[-period - 1:-1]
    positive = [value for value in prior if value > 0]
    if len(positive) / period < min_coverage:
        return 0.0, False
    average = sum(positive) / len(positive)
    if average <= 0:
        return 0.0, False
    return values[-1] / average, True
