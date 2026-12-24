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
