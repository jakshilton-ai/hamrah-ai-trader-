"""Single fail-closed OHLCV integrity and freshness gate used by HAMRAH."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

INTERVAL_SECONDS = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400, "1d": 86400,
}


def _parse_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing timestamp")
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def filter_closed_candles(candles, interval, *, now=None):
    """Exclude the forming candle; retain malformed and future rows for rejection."""
    seconds = INTERVAL_SECONDS.get(interval)
    if seconds is None:
        return list(candles)
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    reference = reference.astimezone(timezone.utc)
    closed = []
    for candle in candles:
        try:
            stamp = _parse_timestamp(candle.get("timestamp"))
        except (AttributeError, TypeError, ValueError, OverflowError):
            closed.append(candle)
            continue
        if stamp > reference or stamp + timedelta(seconds=seconds) <= reference:
            closed.append(candle)
    return closed


def historical_validation_time(candles, interval, *, now=None):
    """Choose a freshness reference for historical segments without trusting row order.

    Older backfill is evaluated relative to its newest parseable candle, while
    genuinely future-dated data is evaluated against wall-clock time. Malformed
    rows are left for assess_candle_quality to reject.
    """
    seconds = INTERVAL_SECONDS.get(interval)
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    reference = reference.astimezone(timezone.utc)
    if seconds is None:
        return reference

    stamps = []
    for candle in candles:
        try:
            stamps.append(_parse_timestamp(candle.get("timestamp")))
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
    if not stamps:
        return reference

    latest = max(stamps)
    if latest > reference + timedelta(seconds=60):
        return reference
    return latest + timedelta(seconds=seconds)


def assess_candle_quality(candles, interval, *, now=None, min_candles=60,
                          max_missing_intervals=0, strict=True):
    """Assess OHLCV integrity without sorting, repairing, or silently dropping rows.

    strict=True blocks any missing interval. Set strict=False only for diagnostic
    callers that intentionally tolerate gaps; malformed, duplicate, out-of-order,
    and stale data remain blocking in either mode.
    """
    seconds = INTERVAL_SECONDS.get(interval)
    if seconds is None:
        return {
            "valid": False, "score": 0, "issues": ["unsupported interval"],
            "warnings": [], "gap_count": 0, "count": len(candles),
        }
    if isinstance(min_candles, bool) or not isinstance(min_candles, int) or min_candles < 1:
        raise ValueError("min_candles must be a positive integer")
    if (isinstance(max_missing_intervals, bool)
            or not isinstance(max_missing_intervals, int)
            or max_missing_intervals < 0):
        raise ValueError("max_missing_intervals must be a non-negative integer")
    if not isinstance(strict, bool):
        raise ValueError("strict must be a boolean")

    issues, warnings, stamps, volume_flags = [], [], [], []
    if len(candles) < min_candles:
        issues.append(f"fewer than {min_candles} candles")

    valid_count = 0
    duplicate_count = 0
    out_of_order_count = 0
    seen = set()
    previous_stamp = None

    for index, candle in enumerate(candles):
        try:
            if not isinstance(candle, dict):
                raise ValueError("candle must be an object")
            stamp = _parse_timestamp(candle.get("timestamp"))
            raw_ohlc = [candle[key] for key in ("open", "high", "low", "close")]
            if any(isinstance(value, bool) for value in raw_ohlc):
                raise ValueError("OHLC values must be numeric, not boolean")
            o, h, l, c = [float(value) for value in raw_ohlc]
            raw_volume = candle.get("volume", 0)
            if isinstance(raw_volume, bool):
                raise ValueError("volume must be numeric, not boolean")
            volume = float(raw_volume)
            if not all(math.isfinite(x) and x > 0 for x in (o, h, l, c)):
                raise ValueError("OHLC values must be finite and positive")
            if not math.isfinite(volume) or volume < 0:
                raise ValueError("volume must be finite and non-negative")
            if h < max(o, c, l) or l > min(o, c, h):
                raise ValueError("inconsistent OHLC range")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            issues.append(f"candle {index}: {str(exc)[:100]}")
            continue

        epoch = int(stamp.timestamp())
        if stamp.microsecond or epoch % seconds:
            issues.append(f"candle {index}: timestamp is not aligned to interval")
        if stamp in seen:
            duplicate_count += 1
            continue
        seen.add(stamp)
        if previous_stamp is not None and stamp < previous_stamp:
            out_of_order_count += 1
        previous_stamp = stamp
        stamps.append(stamp)
        volume_flags.append(volume > 0)
        valid_count += 1

    if duplicate_count:
        issues.append(f"{duplicate_count} duplicate candle timestamp(s) detected")
    if out_of_order_count:
        issues.append(f"{out_of_order_count} out-of-order candle timestamp(s) detected")

    gaps = 0
    if stamps:
        first_stamp = min(stamps)
        latest_stamp = max(stamps)
        span_intervals = int((latest_stamp - first_stamp).total_seconds() // seconds)
        expected_count = span_intervals + 1
        gaps = max(0, expected_count - len(stamps))
        coverage_pct = min(100.0, round(len(stamps) / expected_count * 100, 4))
    else:
        latest_stamp = None
        coverage_pct = 0.0

    if gaps:
        warnings.append(f"{gaps} missing candle interval(s) detected")
        if strict and gaps > max_missing_intervals:
            issues.append(f"{gaps} missing candle interval(s) exceed allowed maximum")

    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    reference = reference.astimezone(timezone.utc)
    if latest_stamp is None:
        raw_age = None
        age = None
        issues.append("latest candle timestamp unavailable")
        latest_closed_at = None
    else:
        close_time = latest_stamp + timedelta(seconds=seconds)
        raw_age = (reference - latest_stamp).total_seconds()
        age = max(0.0, raw_age)
        latest_closed_at = close_time.isoformat()
        if raw_age < -60:
            issues.append("latest candle timestamp is in the future")
        elif age > seconds * 2.5:
            issues.append("latest candle is stale")

    volume_available_count = sum(volume_flags)
    if volume_available_count == 0:
        warnings.append("volume unavailable across all candles")
    elif volume_available_count < len(candles):
        warnings.append("volume is missing or zero on some candles")
    if valid_count != len(candles):
        warnings.append(f"{len(candles) - valid_count} invalid candle(s) detected")

    penalty = min(40, gaps * 5) + min(30, max(0, len(candles) - valid_count) * 10)
    score = max(0, 100 - penalty - (20 if any("stale" in x for x in issues) else 0))
    return {
        "valid": not issues,
        "score": score,
        "count": len(candles),
        "valid_count": valid_count,
        "gap_count": gaps,
        "missing_intervals": gaps,
        "coverage_pct": coverage_pct,
        "duplicate_timestamps": duplicate_count,
        "out_of_order_timestamps": out_of_order_count,
        "volume_available_count": volume_available_count,
        "volume_coverage_pct": round(volume_available_count / len(candles) * 100, 2) if candles else 0.0,
        "latest_closed_at": latest_closed_at,
        "latest_age_seconds": round(age, 2) if age is not None else None,
        "source_interval_seconds": seconds,
        "issues": issues,
        "warnings": warnings,
        "policy": "fail_closed_on_invalid_duplicate_out_of_order_gap_or_stale_feed",
    }
