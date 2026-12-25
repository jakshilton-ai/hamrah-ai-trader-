"""Read-only order-book execution-quality diagnostics for research.

This module never submits orders. It estimates visible-book spread, depth,
imbalance, VWAP and slippage for a hypothetical quote-notional market order.
It does not claim that a snapshot is historical or executable beyond its depth.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone


def _number(value, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _levels(raw, *, side: str) -> list[tuple[float, float]]:
    if not isinstance(raw, (list, tuple)) or not raw:
        raise ValueError(f"{side} must contain at least one level")
    result = []
    for item in raw:
        if isinstance(item, dict):
            price, quantity = item.get("price"), item.get("quantity", item.get("size"))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            price, quantity = item[0], item[1]
        else:
            raise ValueError(f"invalid {side} level")
        price = _number(price, f"{side} price")
        quantity = _number(quantity, f"{side} quantity")
        if price <= 0 or quantity <= 0:
            raise ValueError(f"{side} prices and quantities must be positive")
        if result:
            previous = result[-1][0]
            if (side == "bids" and price >= previous) or (side == "asks" and price <= previous):
                raise ValueError(f"{side} must be strictly price sorted")
        result.append((price, quantity))
    return result


def _consume_quote(levels, quote_notional: float):
    remaining = quote_notional
    base_filled = 0.0
    quote_filled = 0.0
    for price, available_base in levels:
        take_base = min(available_base, remaining / price)
        if take_base <= 0:
            continue
        spent = take_base * price
        base_filled += take_base
        quote_filled += spent
        remaining -= spent
        if remaining <= max(1e-10, quote_notional * 1e-12):
            remaining = 0.0
            break
    if remaining > max(1e-8, quote_notional * 1e-9):
        return None
    return {"base_filled": base_filled, "quote_filled": quote_filled,
            "vwap": quote_filled / base_filled if base_filled else None}


def assess_execution_quality(
    *,
    symbol: str,
    observed_at: str,
    bids,
    asks,
    now_epoch: int,
    notionals: list[float],
    fee_bps_per_side: float,
    max_age_seconds: int = 10,
    depth_band_bps: float = 10.0,
    funding_bps_per_8h: float | None = None,
) -> dict:
    """Validate one public L2 snapshot and estimate hypothetical market-order costs.

    notionals are quote-currency amounts (e.g. USD), not base-asset quantities.
    Funding is reported only when explicitly supplied; it is not included in
    immediate execution cost because holding duration/direction are unknown.
    """
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("symbol is required")
    if isinstance(now_epoch, bool) or not isinstance(now_epoch, int) or now_epoch < 0:
        raise ValueError("now_epoch must be a non-negative integer")
    if isinstance(max_age_seconds, bool) or not isinstance(max_age_seconds, int) or max_age_seconds < 0:
        raise ValueError("max_age_seconds must be a non-negative integer")
    fee = _number(fee_bps_per_side, "fee_bps_per_side")
    band = _number(depth_band_bps, "depth_band_bps")
    if fee < 0 or band < 0:
        raise ValueError("fees and depth band must be non-negative")
    if not isinstance(notionals, list) or not notionals:
        raise ValueError("notionals must be a non-empty list")

    try:
        parsed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("observed_at must include a timezone")
        observed_epoch = parsed.astimezone(timezone.utc).timestamp()
    except (AttributeError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("observed_at must be a timezone-aware ISO-8601 timestamp") from exc

    age = now_epoch - observed_epoch
    if age < -1:
        raise ValueError("order-book timestamp is in the future")
    stale = age > max_age_seconds

    bid_levels = _levels(bids, side="bids")
    ask_levels = _levels(asks, side="asks")
    best_bid, best_ask = bid_levels[0][0], ask_levels[0][0]
    if best_bid >= best_ask:
        raise ValueError("crossed or locked order book")
    mid = (best_bid + best_ask) / 2.0
    spread = best_ask - best_bid
    spread_bps = spread / mid * 10000.0

    bid_depth = sum(p * q for p, q in bid_levels if p >= mid * (1 - band / 10000.0))
    ask_depth = sum(p * q for p, q in ask_levels if p <= mid * (1 + band / 10000.0))
    total_depth = bid_depth + ask_depth
    imbalance = (bid_depth - ask_depth) / total_depth if total_depth else None

    estimates = []
    for raw_notional in notionals:
        notional = _number(raw_notional, "notional")
        if notional <= 0:
            raise ValueError("notionals must be positive")
        buy = _consume_quote(ask_levels, notional)
        sell = _consume_quote(bid_levels, notional)
        row = {"quote_notional": notional, "buy": None, "sell": None}
        if buy is not None:
            buy_slippage = (buy["vwap"] - mid) / mid * 10000.0
            row["buy"] = {
                **buy, "slippage_bps": buy_slippage,
                "estimated_fee_quote": notional * fee / 10000.0,
                "estimated_one_way_cost_bps": buy_slippage + fee,
            }
        if sell is not None:
            sell_slippage = (mid - sell["vwap"]) / mid * 10000.0
            row["sell"] = {
                **sell, "slippage_bps": sell_slippage,
                "estimated_fee_quote": notional * fee / 10000.0,
                "estimated_one_way_cost_bps": sell_slippage + fee,
            }
        estimates.append(row)

    funding = None if funding_bps_per_8h is None else _number(
        funding_bps_per_8h, "funding_bps_per_8h"
    )
    reasons = []
    if stale:
        reasons.append("stale_order_book_snapshot")
    if any(item["buy"] is None or item["sell"] is None for item in estimates):
        reasons.append("insufficient_visible_depth_for_requested_notional")

    return {
        "status": "blocked" if reasons else "measured",
        "usable_for_execution_decision": False,
        "symbol": symbol.strip().upper(),
        "observed_at": parsed.astimezone(timezone.utc).isoformat(),
        "age_seconds": max(0.0, age),
        "stale": stale,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "mid_price": mid,
        "spread_quote": spread,
        "spread_bps": spread_bps,
        "depth_band_bps": band,
        "bid_depth_quote": bid_depth,
        "ask_depth_quote": ask_depth,
        "depth_imbalance": imbalance,
        "fee_bps_per_side": fee,
        "funding_bps_per_8h": funding,
        "funding_included_in_execution_cost": False,
        "estimates": estimates,
        "reasons": reasons,
        "policy": "read_only_snapshot_estimate_not_an_order_or_fill_guarantee",
    }


def summarize_order_book_snapshots(snapshots: list[dict]) -> dict:
    """Summarize observed public L2 snapshots over time; never emits trade advice."""
    if not isinstance(snapshots, list):
        raise ValueError("snapshots must be a list")
    rows = []
    for snapshot in snapshots:
        if not isinstance(snapshot, dict):
            continue
        bids = _levels(snapshot.get("bids"), side="bids")
        asks = _levels(snapshot.get("asks"), side="asks")
        best_bid, best_ask = bids[0][0], asks[0][0]
        if best_bid >= best_ask:
            continue
        mid = (best_bid + best_ask) / 2.0
        bid_depth = sum(price * qty for price, qty in bids)
        ask_depth = sum(price * qty for price, qty in asks)
        total_depth = bid_depth + ask_depth
        parsed = datetime.fromisoformat(
            str(snapshot.get("observed_at", "")).replace("Z", "+00:00")
        )
        if parsed.tzinfo is None:
            raise ValueError("snapshot observed_at must include a timezone")
        rows.append({
            "symbol": str(snapshot.get("symbol", "")).upper(),
            "observed_at": parsed.astimezone(timezone.utc).isoformat(),
            "best_bid": best_bid,
            "best_ask": best_ask,
            "mid_price": mid,
            "spread_quote": best_ask - best_bid,
            "spread_bps": (best_ask - best_bid) / mid * 10000.0,
            "bid_depth_quote": bid_depth,
            "ask_depth_quote": ask_depth,
            "depth_imbalance": (bid_depth - ask_depth) / total_depth if total_depth else None,
            "bid_levels": len(bids),
            "ask_levels": len(asks),
        })
    rows.sort(key=lambda item: item["observed_at"])
    if not rows:
        return {
            "sample_count": 0, "samples": [], "trend": None,
            "usable_for_execution_decision": False,
            "notice": "Insufficient valid snapshots; no execution conclusion.",
        }
    first, latest = rows[0], rows[-1]
    def pct_change(old, new):
        return ((new / old) - 1.0) * 100.0 if old else None
    return {
        "sample_count": len(rows),
        "first_observed_at": first["observed_at"],
        "latest_observed_at": latest["observed_at"],
        "samples": rows,
        "trend": {
            "spread_bps_change_pct": pct_change(first["spread_bps"], latest["spread_bps"]),
            "bid_depth_change_pct": pct_change(first["bid_depth_quote"], latest["bid_depth_quote"]),
            "ask_depth_change_pct": pct_change(first["ask_depth_quote"], latest["ask_depth_quote"]),
            "depth_imbalance_change": (
                latest["depth_imbalance"] - first["depth_imbalance"]
                if first["depth_imbalance"] is not None and latest["depth_imbalance"] is not None
                else None
            ),
        },
        "usable_for_execution_decision": False,
        "notice": "Observed public snapshots only; sparse samples do not represent continuous market depth or guarantee fills.",
    }
