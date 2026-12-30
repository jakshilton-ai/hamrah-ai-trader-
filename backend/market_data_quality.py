"""Fail-closed quality diagnostics for timestamped OHLCV candles.

Research utility only: this module does not place orders or change trading state.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone


def _timestamp_epoch(value) -> int:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timestamp must be a non-empty ISO-8601 string")
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    if parsed.microsecond:
        raise ValueError("timestamp must not include fractional seconds")
    return int(parsed.astimezone(timezone.utc).timestamp())


def assess_candle_quality(
    candles: list[dict],
    *,
    interval_seconds: int,
    now_epoch: int,
    min_candles: int = 20,
    min_coverage_pct: float = 100.0,
    max_missing_intervals: int = 0,
    max_staleness_intervals: int = 2,
) -> dict:
    """Assess OHLCV integrity, continuity and freshness without repairing data.

    Candle timestamps are expected to identify interval-open times. A candle is
    considered closed only after timestamp + interval_seconds.
    """
    if not isinstance(candles, list):
        raise ValueError("candles must be a list")
    if isinstance(interval_seconds, bool) or not isinstance(interval_seconds, int) or interval_seconds <= 0:
        raise ValueError("interval_seconds must be a positive integer")
    if isinstance(now_epoch, bool) or not isinstance(now_epoch, int) or now_epoch < 0:
        raise ValueError("now_epoch must be a non-negative integer")
    if isinstance(min_candles, bool) or not isinstance(min_candles, int) or min_candles < 1:
        raise ValueError("min_candles must be a positive integer")
    if (
        isinstance(min_coverage_pct, bool)
        or not isinstance(min_coverage_pct, (int, float))
        or not math.isfinite(min_coverage_pct)
        or not 0 <= min_coverage_pct <= 100
    ):
        raise ValueError("min_coverage_pct must be a finite number between 0 and 100")
    if isinstance(max_missing_intervals, bool) or not isinstance(max_missing_intervals, int) or max_missing_intervals < 0:
        raise ValueError("max_missing_intervals must be a non-negative integer")
    if isinstance(max_staleness_intervals, bool) or not isinstance(max_staleness_intervals, int) or max_staleness_intervals < 0:
        raise ValueError("max_staleness_intervals must be a non-negative integer")

    invalid = 0
    duplicate_timestamps = 0
    out_of_order = 0
    valid_rows = []
    seen = set()
    previous_epoch = None

    for row in candles:
        try:
            if not isinstance(row, dict):
                raise ValueError("candle must be an object")
            stamp = _timestamp_epoch(row.get("timestamp"))
            if stamp % interval_seconds:
                raise ValueError("timestamp is not aligned to interval")
            raw_values = [row[key] for key in ("open", "high", "low", "close", "volume")]
            if any(isinstance(value, bool) for value in raw_values):
                raise ValueError("OHLCV values must be numeric, not boolean")
            values = [float(value) for value in raw_values]
            opened, high, low, close, volume = values
            if not all(math.isfinite(value) for value in values):
                raise ValueError("OHLCV values must be finite")
            if min(opened, high, low, close) <= 0 or volume < 0:
                raise ValueError("prices must be positive and volume non-negative")
            if high < max(opened, close) or low > min(opened, close) or high < low:
                raise ValueError("OHLC relationship is inconsistent")
        except (KeyError, TypeError, ValueError, OverflowError):
            invalid += 1
            continue

        if stamp in seen:
            duplicate_timestamps += 1
            continue
        seen.add(stamp)
        if previous_epoch is not None and stamp < previous_epoch:
            out_of_order += 1
        previous_epoch = stamp
        valid_rows.append((stamp, volume))

    missing_intervals = 0
    coverage_pct = 0.0
    latest_closed_at = None
    age_seconds = None
    stale = True
    if valid_rows:
        first_stamp = min(stamp for stamp, _ in valid_rows)
        last_stamp = max(stamp for stamp, _ in valid_rows)
        span_intervals = (last_stamp - first_stamp) // interval_seconds
        expected_count = span_intervals + 1
        missing_intervals = max(0, expected_count - len(valid_rows))
        coverage_pct = min(100.0, round(len(valid_rows) / expected_count * 100, 4))
        close_epoch = last_stamp + interval_seconds
        latest_closed_at = datetime.fromtimestamp(close_epoch, timezone.utc).isoformat()
        age_seconds = max(0, now_epoch - close_epoch)
        stale = now_epoch < close_epoch or age_seconds > max_staleness_intervals * interval_seconds

    reasons = []
    if len(valid_rows) < min_candles:
        reasons.append("insufficient_candles")
    if invalid:
        reasons.append("invalid_ohlcv_rows")
    if duplicate_timestamps:
        reasons.append("duplicate_timestamps")
    if out_of_order:
        reasons.append("out_of_order_timestamps")
    if missing_intervals > max_missing_intervals:
        reasons.append("missing_intervals")
    if coverage_pct < min_coverage_pct:
        reasons.append("coverage_below_threshold")
    if stale:
        reasons.append("latest_candle_stale_or_unclosed")

    return {
        "status": "pass" if not reasons else "blocked",
        "usable": not reasons,
        "interval_seconds": interval_seconds,
        "input_candles": len(candles),
        "valid_candles": len(valid_rows),
        "invalid_candles": invalid,
        "duplicate_timestamps": duplicate_timestamps,
        "out_of_order_timestamps": out_of_order,
        "missing_intervals": missing_intervals,
        "coverage_pct": coverage_pct,
        "latest_closed_at": latest_closed_at,
        "latest_candle_age_seconds": age_seconds,
        "stale": stale,
        "reasons": reasons,
        "policy": "fail_closed_no_silent_sort_or_repair",
    }
