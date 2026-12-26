"""Regime-aware autonomous EMA research. Research only; never changes active strategy or places orders."""
from __future__ import annotations

import math

from backtesting import run_ema_holdout_backtest, run_ema_walk_forward_backtest


def _atr_pct(candles, period=14):
    if len(candles) < period + 1:
        return None
    ranges = []
    for previous, current in zip(candles[-period-1:-1], candles[-period:]):
        high, low = float(current["high"]), float(current["low"])
        previous_close = float(previous["close"])
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    close = float(candles[-1]["close"])
    return (sum(ranges) / period) / close * 100 if close > 0 else None


def classify_market_regime(candles):
    """Classify the latest closed-candle regime using only trailing OHLCV."""
    if len(candles) < 60:
        raise ValueError("At least 60 closed candles are required for regime analysis")
    closes = [float(row["close"]) for row in candles]
    if any(not math.isfinite(value) or value <= 0 for value in closes):
        raise ValueError("Regime analysis requires finite positive closes")
    current_atr = _atr_pct(candles)
    baseline_values = []
    for end in range(max(15, len(candles) - 100), len(candles) - 14):
        sample = candles[:end + 1]
        value = _atr_pct(sample)
        if value is not None:
            baseline_values.append(value)
    baseline_atr = (sum(baseline_values) / len(baseline_values)) if baseline_values else current_atr
    change_24 = (closes[-1] / closes[-25] - 1) * 100
    high_volatility = bool(current_atr is not None and baseline_atr and current_atr >= baseline_atr * 1.5)
    directional_threshold = max(1.5, (current_atr or 0) * 2.5)
    if high_volatility:
        regime = "high_volatility"
    elif abs(change_24) >= directional_threshold:
        regime = "trending_up" if change_24 > 0 else "trending_down"
    else:
        regime = "ranging"
    volumes = [float(row.get("volume", 0) or 0) for row in candles[-21:]]
    prior_volume = sum(volumes[:-1]) / max(1, len(volumes) - 1)
    volume_ratio = volumes[-1] / prior_volume if prior_volume > 0 else None
    return {
        "regime": regime,
        "change_24_candles_pct": round(change_24, 5),
        "atr_14_pct": round(current_atr, 5) if current_atr is not None else None,
        "baseline_atr_pct": round(baseline_atr, 5) if baseline_atr is not None else None,
        "volume_ratio_20": round(volume_ratio, 5) if volume_ratio is not None else None,
        "uses_only_closed_trailing_candles": True,
    }


def _candidate_grid(regime):
    if regime == "high_volatility":
        return ((8, 30, 12), (8, 50, 24), (12, 50, 24), (20, 50, 24))
    if regime in ("trending_up", "trending_down"):
        return ((8, 30, 24), (12, 40, 24), (12, 50, 48), (20, 50, 48))
    return ((12, 40, 12), (20, 50, 24), (20, 80, 24))


def _profit_factor_gt_one(value):
    if value == "infinity":
        return True
    try:
        return float(value) > 1.0
    except (TypeError, ValueError):
        return False


def run_autonomous_ema_research(
    candles, *, symbol, interval, fee_bps=10.0, slippage_bps=5.0,
    training_fraction=0.70, minimum_training_trades=100,
    minimum_holdout_trades=10, max_acceptable_drawdown_pct=25.0,
):
    """Select candidates on a walk-forward training segment, then test once on untouched tail."""
    if not 0.60 <= training_fraction <= 0.80:
        raise ValueError("training_fraction must be between 0.60 and 0.80")
    if len(candles) < 300:
        raise ValueError("At least 300 candles are required for autonomous research")
    if not isinstance(minimum_training_trades, int) or minimum_training_trades < 1:
        raise ValueError("minimum_training_trades must be a positive integer")
    if not isinstance(minimum_holdout_trades, int) or minimum_holdout_trades < 1:
        raise ValueError("minimum_holdout_trades must be a positive integer")
    regime = classify_market_regime(candles)
    split = int(len(candles) * training_fraction)
    if split < 240 or len(candles) - split < 60:
        raise ValueError("Insufficient candles for training and untouched holdout")
    grid = _candidate_grid(regime["regime"])
    evaluated = []
    for fast, slow, max_hold in grid:
        try:
            result = run_ema_walk_forward_backtest(
                candles[:split], fast=fast, slow=slow, fee_bps=fee_bps,
                slippage_bps=slippage_bps, max_hold_bars=max_hold,
                folds=3, initial_train_fraction=0.40,
            )
            metrics = result["metrics"]
            trades = int(metrics["trade_count"])
            net = float(metrics["net_return_pct"])
            drawdown = float(metrics["max_drawdown_pct"])
            pf = metrics["profit_factor"]
            eligible = (
                trades >= minimum_training_trades and net > 0
                and _profit_factor_gt_one(pf)
                and drawdown <= max_acceptable_drawdown_pct
            )
            score = net - 0.75 * drawdown if eligible else None
            evaluated.append({
                "fast_ema": fast, "slow_ema": slow, "max_hold_bars": max_hold,
                "training_trade_count": trades, "training_net_return_pct": net,
                "training_max_drawdown_pct": drawdown, "training_profit_factor": pf,
                "eligible": eligible, "selection_score": round(score, 5) if score is not None else None,
            })
        except (ValueError, KeyError, TypeError) as exc:
            evaluated.append({
                "fast_ema": fast, "slow_ema": slow, "max_hold_bars": max_hold,
                "eligible": False, "rejection_reason": str(exc)[:180],
            })

    eligible_candidates = [item for item in evaluated if item["eligible"]]
    eligible_candidates.sort(key=lambda item: item["selection_score"], reverse=True)
    base = {
        "engine": "HAMRAH-AUTONOMOUS-REGIME-RESEARCH-v1",
        "symbol": symbol, "interval": interval, "regime": regime,
        "training": {
            "candles": split, "fraction_pct": round(training_fraction * 100, 2),
            "selection_method": "three-fold expanding walk-forward on training segment only",
            "parameter_selection_uses_holdout": False,
        },
        "holdout": {
            "candles": len(candles) - split,
            "fraction_pct": round((len(candles) - split) / len(candles) * 100, 2),
            "untouched_until_candidate_selection": True,
        },
        "acceptance_policy": {
            "minimum_training_trades": minimum_training_trades,
            "minimum_holdout_trades": minimum_holdout_trades,
            "requires_positive_net_return": True,
            "requires_profit_factor_gt_one": True,
            "requires_drawdown_at_or_below_pct": max_acceptable_drawdown_pct,
            "requires_outperformance_vs_buy_and_hold": True,
        },
        "candidate_count": len(evaluated), "candidates": evaluated,
        "selected_candidate": None, "holdout_result": None,
        "active_strategy_changed": False, "paper_trade_created": False,
        "live_trading": False,
    }
    if not eligible_candidates:
        base.update({
            "status": "no_training_candidate_passed",
            "decision": "wait",
            "reason": "No candidate met minimum training sample, positive expectancy, profit-factor and drawdown gates.",
        })
        return base

    selected = eligible_candidates[0]
    fast, slow, max_hold = selected["fast_ema"], selected["slow_ema"], selected["max_hold_bars"]
    base["selected_candidate"] = dict(selected)
    # The final 30% is evaluated exactly once and cannot influence candidate selection.
    holdout_result = run_ema_holdout_backtest(
        candles, fast=fast, slow=slow, fee_bps=fee_bps,
        slippage_bps=slippage_bps, max_hold_bars=max_hold,
        test_fraction=1.0 - training_fraction,
    )
    metrics = holdout_result["metrics"]
    holdout_trades = int(metrics["trade_count"])
    comparison = holdout_result.get("comparison") or {}
    holdout_gates = {
        "minimum_trade_count_met": holdout_trades >= minimum_holdout_trades,
        "positive_net_return": float(metrics["net_return_pct"]) > 0,
        "profit_factor_gt_one": _profit_factor_gt_one(metrics["profit_factor"]),
        "drawdown_within_limit": float(metrics["max_drawdown_pct"]) <= max_acceptable_drawdown_pct,
        "outperformed_buy_and_hold": comparison.get("outperformed_buy_and_hold") is True,
    }
    holdout_passed = all(holdout_gates.values())
    base["holdout_result"] = {
        "metrics": metrics,
        "benchmark": holdout_result.get("benchmark"),
        "comparison": holdout_result.get("comparison"),
        "evaluation": holdout_result.get("evaluation"),
        "gates": holdout_gates,
        "passed": holdout_passed,
    }
    base["status"] = "research_candidate_passed" if holdout_passed else "rejected_on_untouched_holdout"
    base["decision"] = "research_candidate" if holdout_passed else "wait"
    base["reason"] = (
        "Candidate passed the untouched chronological holdout; owner review is still required before any strategy change."
        if holdout_passed else
        "The selected training candidate failed one or more holdout gates, including minimum sample and Buy & Hold outperformance; no strategy change is permitted."
    )
    return base
