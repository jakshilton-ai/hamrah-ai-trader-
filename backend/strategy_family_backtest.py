"""Research-only fixed-rule strategy-family benchmark on hourly OHLCV.

Strategies: Donchian channel breakout and Bollinger-band mean reversion.
Signals use closed candles only; fills occur at the next candle open.
No API order, Paper trade, or live trade is created.
"""
from __future__ import annotations

import math
import statistics


def _signal(candles, index, strategy, lookback):
    closes = [float(row["close"]) for row in candles]
    close = closes[index]
    if strategy == "donchian_breakout":
        prior = candles[index - lookback:index]
        upper = max(float(row["high"]) for row in prior)
        lower = min(float(row["low"]) for row in prior)
        if close > upper:
            return 1, upper, lower
        if close < lower:
            return -1, upper, lower
        return 0, upper, lower

    window = closes[index - lookback + 1:index + 1]
    mean = statistics.fmean(window)
    deviation = math.sqrt(statistics.fmean((value - mean) ** 2 for value in window))
    upper, lower = mean + 2.0 * deviation, mean - 2.0 * deviation
    if close < lower:
        return 1, mean, lower
    if close > upper:
        return -1, mean, upper
    return 0, mean, upper


def run_fixed_rule_backtest(
    candles, *, strategy, evaluation_start, evaluation_end,
    fee_bps=10.0, slippage_bps=5.0,
    short_financing_bps_per_day=2.0, max_hold_bars=48,
):
    if strategy not in ("donchian_breakout", "bollinger_mean_reversion"):
        raise ValueError("Unsupported research strategy")
    if not 0 <= fee_bps <= 100 or not 0 <= slippage_bps <= 100:
        raise ValueError("Fees and slippage must be between 0 and 100 bps per side")
    if not 0 <= short_financing_bps_per_day <= 100:
        raise ValueError("Short financing must be between 0 and 100 bps/day")
    if not isinstance(evaluation_start, int) or not isinstance(evaluation_end, int):
        raise ValueError("Evaluation bounds must be integers")
    if evaluation_start < 50 or evaluation_end > len(candles) or evaluation_end - evaluation_start < 30:
        raise ValueError("Invalid or too-short evaluation window")
    if not 1 <= max_hold_bars <= 500:
        raise ValueError("max_hold_bars must be between 1 and 500")

    opens, closes = [], []
    for row in candles:
        try:
            opened, high, low, close = (
                float(row["open"]), float(row["high"]),
                float(row["low"]), float(row["close"])
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Candles require numeric OHLC values") from exc
        if (not all(math.isfinite(x) for x in (opened, high, low, close))
                or min(opened, high, low, close) <= 0
                or high < max(opened, close) or low > min(opened, close) or high < low):
            raise ValueError("Invalid OHLC candle")
        opens.append(opened)
        closes.append(close)

    cost = (fee_bps + slippage_bps) / 10000.0
    financing_per_bar = short_financing_bps_per_day / 24.0 / 10000.0
    lookback = 48 if strategy == "donchian_breakout" else 20
    equity = 1.0
    peak = 1.0
    max_drawdown = 0.0
    position = None
    trades = []
    bankrupt = False

    def marked(mark):
        if position is None:
            return equity
        liquidation = mark * (1 - cost if position["side"] == 1 else 1 + cost)
        unrealized = position["side"] * (liquidation - position["entry_price"]) / position["entry_price"]
        return equity + unrealized

    def update_drawdown(mark):
        nonlocal peak, max_drawdown
        current = marked(mark)
        peak = max(peak, current)
        if peak > 0:
            max_drawdown = max(max_drawdown, (peak - current) / peak)
        if current <= 0:
            max_drawdown = 1.0
        return current

    def close_position(reference_price, exit_index, reason):
        nonlocal equity, position, bankrupt, max_drawdown
        exit_price = reference_price * (1 - cost if position["side"] == 1 else 1 + cost)
        gross = position["side"] * (exit_price - position["entry_price"]) / position["entry_price"]
        bars_held = exit_index - position["entry_index"]
        financing = bars_held * financing_per_bar if position["side"] == -1 else 0.0
        net = gross - financing
        trades.append({
            "side": "long" if position["side"] == 1 else "short",
            "entry_index": position["entry_index"],
            "exit_index": exit_index,
            "bars_held": bars_held,
            "net_return_pct": round(net * 100, 6),
            "short_financing_cost_pct": round(financing * 100, 6),
            "exit_reason": reason,
        })
        equity += net
        position = None
        if equity <= 0:
            equity = 0.0
            bankrupt = True
            max_drawdown = 1.0

    for signal_index in range(max(evaluation_start, lookback), evaluation_end - 1):
        desired, upper, lower = _signal(candles, signal_index, strategy, lookback)
        next_open = opens[signal_index + 1]
        exit_reason = None
        if position is not None:
            held = signal_index + 1 - position["entry_index"]
            if held >= max_hold_bars:
                exit_reason = "max_hold"
            elif strategy == "donchian_breakout":
                if (position["side"] == 1 and closes[signal_index] < upper) or (
                    position["side"] == -1 and closes[signal_index] > lower
                ):
                    exit_reason = "channel_reentry"
            elif (position["side"] == 1 and closes[signal_index] >= upper) or (
                position["side"] == -1 and closes[signal_index] <= upper
            ):
                exit_reason = "mean_reversion_target"

            if exit_reason:
                old_side = position["side"]
                close_position(next_open, signal_index + 1, exit_reason)
                if bankrupt:
                    break
                if desired == old_side:
                    desired = 0

        if position is None and desired and not bankrupt:
            entry_price = next_open * (1 + cost if desired == 1 else 1 - cost)
            position = {"side": desired, "entry_price": entry_price, "entry_index": signal_index + 1}

        update_drawdown(closes[signal_index + 1])
        if bankrupt:
            break

    if position is not None and not bankrupt:
        close_position(closes[evaluation_end - 1], evaluation_end - 1, "end_of_fold")
        update_drawdown(closes[evaluation_end - 1])

    returns = [trade["net_return_pct"] / 100.0 for trade in trades]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value < 0]
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    return {
        "trades": trades,
        "metrics": {
            "trade_count": len(trades),
            "win_rate_pct": round(len(wins) / len(trades) * 100, 2) if trades else 0.0,
            "net_return_pct": round((equity - 1.0) * 100, 4),
            "max_drawdown_pct": round(max_drawdown * 100, 4),
            "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else (None if not wins else "infinity"),
            "bankrupt": bankrupt,
        },
    }


def run_walk_forward(candles, *, strategy, fee_bps=10.0, slippage_bps=5.0,
                     short_financing_bps_per_day=2.0, folds=4,
                     initial_train_fraction=0.40, max_hold_bars=48):
    if not isinstance(folds, int) or not 2 <= folds <= 8:
        raise ValueError("folds must be between 2 and 8")
    if not 0.30 <= initial_train_fraction <= 0.70:
        raise ValueError("initial_train_fraction must be between 0.30 and 0.70")
    first_test = int(len(candles) * initial_train_fraction)
    if first_test < 60 or (len(candles) - first_test) // folds < 30:
        raise ValueError("Insufficient history for walk-forward folds")

    fold_results, all_trades = [], []
    for fold in range(folds):
        start = first_test + (len(candles) - first_test) * fold // folds
        end = first_test + (len(candles) - first_test) * (fold + 1) // folds
        result = run_fixed_rule_backtest(
            candles, strategy=strategy, evaluation_start=start, evaluation_end=end,
            fee_bps=fee_bps, slippage_bps=slippage_bps,
            short_financing_bps_per_day=short_financing_bps_per_day,
            max_hold_bars=max_hold_bars,
        )
        trades = [{**trade, "fold": fold + 1} for trade in result["trades"]]
        all_trades.extend(trades)
        fold_results.append({
            "fold": fold + 1,
            "training_candles": start,
            "out_of_sample_candles": end - start,
            "trade_count": result["metrics"]["trade_count"],
            "win_rate_pct": result["metrics"]["win_rate_pct"],
            "net_return_pct": result["metrics"]["net_return_pct"],
            "max_drawdown_pct": result["metrics"]["max_drawdown_pct"],
            "profit_factor": result["metrics"]["profit_factor"],
            "bankrupt": result["metrics"]["bankrupt"],
        })

    returns = [trade["net_return_pct"] / 100.0 for trade in all_trades]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value < 0]
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    count = len(all_trades)
    return {
        "strategy": strategy,
        "trades": all_trades,
        "folds": fold_results,
        "metrics": {
            "trade_count": count,
            "win_rate_pct": round(len(wins) / count * 100, 2) if count else 0.0,
            "net_return_pct": round(sum(fold["net_return_pct"] for fold in fold_results), 4),
            "max_single_fold_drawdown_pct": round(max((fold["max_drawdown_pct"] for fold in fold_results), default=0.0), 4),
            "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else (None if not wins else "infinity"),
            "minimum_trade_sample_met": count >= 100,
            "bankrupt_folds": sum(1 for fold in fold_results if fold["bankrupt"]),
        },
        "assumptions": {
            "signal": "closed-candle signal; next-candle-open execution",
            "fee_bps_per_side": fee_bps,
            "slippage_bps_per_side": slippage_bps,
            "short_financing_bps_per_day": short_financing_bps_per_day,
            "position": "one fixed-notional unleveraged position per fold; additive returns, no compounding",
            "bankruptcy": "stop opening trades when additive equity reaches zero",
            "parameter_fitting": False,
        },
    }
