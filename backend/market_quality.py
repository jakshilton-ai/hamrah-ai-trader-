"""Dependency-free OHLCV integrity and freshness checks."""
from __future__ import annotations
import math
from datetime import datetime, timedelta, timezone

INTERVAL_SECONDS = {"1m":60,"5m":300,"15m":900,"30m":1800,"1h":3600,"4h":14400,"1d":86400}

def _parse_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing timestamp")
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def filter_closed_candles(candles, interval, *, now=None):
    """Exclude the currently forming candle; preserve malformed/future rows for the quality gate."""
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
            # Do not hide malformed data: let assess_candle_quality reject it.
            closed.append(candle)
            continue
        if stamp > reference or stamp + timedelta(seconds=seconds) <= reference:
            closed.append(candle)
        # Otherwise this candle has not completed yet and is intentionally omitted.
    return closed


def assess_candle_quality(candles, interval, *, now=None):
    """Fail closed on malformed OHLCV, non-monotonic time, or stale latest candle."""
    seconds = INTERVAL_SECONDS.get(interval)
    if seconds is None:
        return {"valid":False,"score":0,"issues":["unsupported interval"],"warnings":[],"gap_count":0,"count":len(candles)}
    issues, warnings, stamps, volume_flags = [], [], [], []
    if len(candles) < 60:
        issues.append("fewer than 60 candles")
    valid_count = 0
    for index, candle in enumerate(candles):
        try:
            stamp = _parse_timestamp(candle.get("timestamp"))
            o,h,l,c = [float(candle[key]) for key in ("open","high","low","close")]
            volume = float(candle.get("volume",0))
            if not all(math.isfinite(x) and x > 0 for x in (o,h,l,c)):
                raise ValueError("OHLC values must be finite and positive")
            if not math.isfinite(volume) or volume < 0:
                raise ValueError("volume must be finite and non-negative")
            if h < max(o,c,l) or l > min(o,c,h):
                raise ValueError("inconsistent OHLC range")
            stamps.append(stamp)
            volume_flags.append(volume > 0)
            valid_count += 1
        except (KeyError,TypeError,ValueError,OverflowError) as exc:
            issues.append(f"candle {index}: {str(exc)[:100]}")
    gaps = 0
    if len(stamps) == len(candles):
        for previous,current in zip(stamps,stamps[1:]):
            delta = (current-previous).total_seconds()
            if delta <= 0:
                issues.append("timestamps are not strictly increasing")
                break
            if delta > seconds * 1.8:
                gaps += max(1,int(round(delta/seconds))-1)
    else:
        warnings.append("gap analysis incomplete because timestamps are invalid")
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    raw_age = ((reference.astimezone(timezone.utc)-stamps[-1]).total_seconds()
               if stamps else None)
    age = max(0.0, raw_age) if raw_age is not None else None
    if age is None:
        issues.append("latest candle timestamp unavailable")
    elif raw_age < -60:
        issues.append("latest candle timestamp is in the future")
    elif age > seconds * 2.5:
        issues.append("latest candle is stale")
    volume_available_count = sum(volume_flags)
    if volume_available_count == 0:
        warnings.append("volume unavailable across all candles")
    elif volume_available_count < len(candles):
        warnings.append("volume is missing or zero on some candles")
    if gaps:
        warnings.append(f"{gaps} missing candle interval(s) detected")
    if valid_count != len(candles):
        warnings.append(f"{len(candles)-valid_count} invalid candle(s) detected")
    penalty = min(40,gaps*5) + min(30,max(0,len(candles)-valid_count)*10)
    score = max(0,100-penalty-(20 if any("stale" in x for x in issues) else 0))
    return {"valid":not issues,"score":score,"count":len(candles),"valid_count":valid_count,
            "gap_count":gaps,"volume_available_count":volume_available_count,
            "volume_coverage_pct":round(volume_available_count / len(candles) * 100, 2) if candles else 0.0,
            "latest_age_seconds":round(age,2) if age is not None else None,
            "source_interval_seconds":seconds,"issues":issues,"warnings":warnings,
            "policy":"fail_closed_on_invalid_ohlc_or_stale_feed"}
