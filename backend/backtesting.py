"""Cost-aware chronological backtesting. Research only; never submits orders."""
from __future__ import annotations

import math
from bisect import bisect_right
from datetime import datetime, timedelta


def _ema(values, period):
    alpha = 2.0 / (period + 1)
    value = float(values[0])
    for item in values[1:]:
        value = alpha * float(item) + (1 - alpha) * value
    return value


def _rsi(closes, end_index, period=14):
    start = end_index - period
    if start < 0:
        return None
    changes = [closes[i] - closes[i - 1] for i in range(start + 1, end_index + 1)]
    gains = sum(max(change, 0.0) for change in changes) / period
    losses = sum(max(-change, 0.0) for change in changes) / period
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    relative_strength = gains / losses
    return 100.0 - (100.0 / (1.0 + relative_strength))


def _adx(candles, end_index, period=14):
    def directional_index(window_end):
        window_start = window_end - period
        plus_dm = minus_dm = true_ranges = 0.0
        for i in range(window_start + 1, window_end + 1):
            high, low = float(candles[i]["high"]), float(candles[i]["low"])
            prev_high, prev_low = float(candles[i - 1]["high"]), float(candles[i - 1]["low"])
            prev_close = float(candles[i - 1]["close"])
            up_move, down_move = high - prev_high, prev_low - low
            plus_dm += up_move if up_move > down_move and up_move > 0 else 0.0
            minus_dm += down_move if down_move > up_move and down_move > 0 else 0.0
            true_ranges += max(high - low, abs(high - prev_close), abs(low - prev_close))
        if true_ranges <= 0:
            return 0.0
        plus_di, minus_di = 100 * plus_dm / true_ranges, 100 * minus_dm / true_ranges
        denominator = plus_di + minus_di
        return 0.0 if denominator == 0 else 100 * abs(plus_di - minus_di) / denominator

    first_window_end = end_index - period + 1
    if first_window_end < period:
        return None
    dx_values = [
        directional_index(window_end)
        for window_end in range(first_window_end, end_index + 1)
    ]
    return sum(dx_values) / len(dx_values)


def _atr(candles, end_index, period=14):
    """Simple trailing ATR using only candles closed at or before end_index."""
    start = end_index - period + 1
    if start < 1:
        return None
    true_ranges = []
    for i in range(start, end_index + 1):
        high = float(candles[i]["high"])
        low = float(candles[i]["low"])
        previous_close = float(candles[i - 1]["close"])
        true_ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    value = sum(true_ranges) / len(true_ranges)
    return value if math.isfinite(value) and value > 0 else None


def _prepare_higher_timeframe(candles, interval_seconds):
    if not isinstance(interval_seconds, int) or interval_seconds <= 0:
        raise ValueError("higher_timeframe_seconds must be a positive integer")
    closes, close_times = [], []
    previous_time = None
    for row in candles:
        try:
            stamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
            close = float(row["close"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Higher-timeframe candles require ISO timestamps and numeric closes") from exc
        if not math.isfinite(close) or close <= 0:
            raise ValueError("Higher-timeframe closes must be finite and positive")
        close_time = stamp + timedelta(seconds=interval_seconds)
        if previous_time is not None and close_time <= previous_time:
            raise ValueError("Higher-timeframe candles must be strictly chronological")
        closes.append(close)
        close_times.append(close_time)
        previous_time = close_time
    return closes, close_times


def _validate(candles, fast, slow, fee_bps, slippage_bps, max_hold_bars):
    if not 5 <= fast < slow <= 200:
        raise ValueError("EMA periods must satisfy 5 <= fast < slow <= 200")
    if not 0 <= fee_bps <= 100 or not 0 <= slippage_bps <= 100:
        raise ValueError("fees and slippage must be between 0 and 100 bps per side")
    if not 1 <= max_hold_bars <= 500:
        raise ValueError("max_hold_bars must be between 1 and 500")
    if len(candles) < max(60, slow + 2):
        raise ValueError("At least max(60, slow + 2) candles are required")
    opens, closes = [], []
    for row in candles:
        try:
            o, c = float(row["open"]), float(row["close"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Each candle must contain numeric open and close prices") from exc
        if not math.isfinite(o) or not math.isfinite(c) or o <= 0 or c <= 0:
            raise ValueError("Backtest candle prices must be finite and positive")
        opens.append(o)
        closes.append(c)
    return opens, closes


def run_ema_backtest(candles, *, fast=20, slow=50, fee_bps=10.0,
                     slippage_bps=5.0, max_hold_bars=48,
                     evaluation_start_index=None, trend_filter=False,
                     trend_lookback=10, rsi_filter=False, adx_filter=False,
                     rsi_period=14, adx_period=14, adx_min=20.0,
                     higher_timeframe_candles=None, higher_timeframe_seconds=14400,
                     base_timeframe_seconds=3600, short_financing_bps_per_bar=0.0):
    opens, closes = _validate(candles, fast, slow, fee_bps, slippage_bps, max_hold_bars)
    if evaluation_start_index is None:
        evaluation_start_index = slow
    if (not isinstance(evaluation_start_index, int)
            or evaluation_start_index < slow
            or evaluation_start_index >= len(candles) - 1):
        raise ValueError("evaluation_start_index must leave warm-up and evaluation candles")

    if not isinstance(trend_filter, bool):
        raise ValueError("trend_filter must be a boolean")
    if not isinstance(trend_lookback, int) or not 2 <= trend_lookback <= 50:
        raise ValueError("trend_lookback must be an integer between 2 and 50")

    if not isinstance(rsi_filter, bool) or not isinstance(adx_filter, bool):
        raise ValueError("rsi_filter and adx_filter must be booleans")
    if not isinstance(rsi_period, int) or not 5 <= rsi_period <= 50:
        raise ValueError("rsi_period must be an integer between 5 and 50")
    if not isinstance(adx_period, int) or not 5 <= adx_period <= 50:
        raise ValueError("adx_period must be an integer between 5 and 50")
    if not isinstance(adx_min, (int, float)) or not 5 <= adx_min <= 50:
        raise ValueError("adx_min must be between 5 and 50")
    if rsi_filter or adx_filter:
        for row in candles:
            try:
                high, low = float(row["high"]), float(row["low"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("RSI/ADX filters require numeric high and low") from exc
            if not math.isfinite(high) or not math.isfinite(low) or high < low:
                raise ValueError("Candle high/low must be finite and high >= low")

    htf_closes = htf_close_times = None
    if higher_timeframe_candles is not None:
        htf_closes, htf_close_times = _prepare_higher_timeframe(
            higher_timeframe_candles, higher_timeframe_seconds
        )
        if not isinstance(base_timeframe_seconds, int) or base_timeframe_seconds <= 0:
            raise ValueError("base_timeframe_seconds must be a positive integer")

    if not isinstance(short_financing_bps_per_bar, (int, float)) or not 0 <= short_financing_bps_per_bar <= 100:
        raise ValueError("short_financing_bps_per_bar must be between 0 and 100")
    cost = (fee_bps + slippage_bps) / 10000.0
    realized_equity = 1.0
    peak_equity = 1.0
    max_drawdown = 0.0
    trades = []
    position = None
    blocked_side = 0
    previous_desired = 0

    def mark_to_market(mark_price):
        if position is None:
            return realized_equity
        liquidation = mark_price * (1 - cost if position["side"] == 1 else 1 + cost)
        unrealized = position["side"] * (liquidation - position["entry_price"]) / position["entry_price"]
        return realized_equity + unrealized

    def record_drawdown(mark_price):
        nonlocal peak_equity, max_drawdown
        marked_equity = mark_to_market(mark_price)
        peak_equity = max(peak_equity, marked_equity)
        if peak_equity > 0:
            max_drawdown = max(max_drawdown, (peak_equity - marked_equity) / peak_equity)
        return marked_equity

    def close_position(exit_reference, exit_index, reason):
        nonlocal realized_equity, position
        exit_price = exit_reference * (1 - cost if position["side"] == 1 else 1 + cost)
        net_return = position["side"] * (exit_price - position["entry_price"]) / position["entry_price"]
        financing_cost = (
            (exit_index - position["entry_index"]) * short_financing_bps_per_bar / 10000.0
            if position["side"] == -1 else 0.0
        )
        net_return -= financing_cost
        realized_equity += net_return
        trades.append({
            "side": "long" if position["side"] == 1 else "short",
            "signal_strength_atr": round(position["signal_strength_atr"], 8),
            "entry_index": position["entry_index"],
            "exit_index": exit_index,
            "entry_price": round(position["entry_price"], 8),
            "exit_price": round(exit_price, 8),
            "net_return_pct": round(net_return * 100, 6),
            "short_financing_cost_pct": round(financing_cost * 100, 6),
            "bars_held": exit_index - position["entry_index"],
            "exit_reason": reason,
        })
        position = None

    # The next-open fill must have at least one later candle close for
    # valuation/exit. Exclude the penultimate signal bar so a position
    # cannot be opened on the final candle and immediately closed at its close.
    for signal_index in range(evaluation_start_index, len(candles) - 2):
        history = closes[:signal_index + 1]
        fast_value = _ema(history[-max(slow * 3, fast):], fast)
        slow_value = _ema(history[-slow * 3:], slow)
        regime = 1 if fast_value > slow_value else (-1 if fast_value < slow_value else 0)
        desired = regime
        if trend_filter:
            # Compare the slow EMA with its value trend_lookback bars earlier.
            # Both values use candles available at or before signal_index only.
            prior_end = signal_index - trend_lookback + 1
            if prior_end <= 0:
                desired = 0
            else:
                prior_history = closes[:prior_end]
                prior_slow = _ema(prior_history[-slow * 3:], slow)
                slope_direction = 1 if slow_value > prior_slow else (
                    -1 if slow_value < prior_slow else 0
                )
                if regime == 0 or slope_direction != regime:
                    desired = 0

        if desired and htf_closes is not None:
            try:
                signal_close_time = datetime.fromisoformat(
                    candles[signal_index]["timestamp"].replace("Z", "+00:00")
                ) + timedelta(seconds=base_timeframe_seconds)
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("Base candles require ISO timestamps for higher-timeframe filtering") from exc
            closed_count = bisect_right(htf_close_times, signal_close_time)
            if closed_count < max(60, 50 + 2):
                desired = 0
            else:
                htf_history = htf_closes[:closed_count]
                htf_fast = _ema(htf_history[-150:], 20)
                htf_slow = _ema(htf_history[-150:], 50)
                htf_regime = 1 if htf_fast > htf_slow else (-1 if htf_fast < htf_slow else 0)
                if htf_regime != desired:
                    desired = 0

        if desired and rsi_filter:
            rsi_value = _rsi(closes, signal_index, rsi_period)
            if rsi_value is None or (desired == 1 and rsi_value <= 50) or (desired == -1 and rsi_value >= 50):
                desired = 0
        if desired and adx_filter:
            adx_value = _adx(candles, signal_index, adx_period)
            if adx_value is None or adx_value < adx_min:
                desired = 0

        # A timed-out direction stays blocked until the EMA regime actually changes.
        if blocked_side and desired != blocked_side:
            blocked_side = 0

        next_open = opens[signal_index + 1]
        atr_value = _atr(candles, signal_index, 14)
        signal_strength_atr = (
            abs(fast_value - slow_value) / atr_value
            if atr_value is not None else 0.0
        )
        exit_reason = None
        if position is not None:
            if desired != position["side"]:
                exit_reason = "signal_reversal"
            elif signal_index - position["entry_signal_index"] >= max_hold_bars:
                exit_reason = "max_hold"
            if exit_reason:
                closed_side = position["side"]
                close_position(next_open, signal_index + 1, exit_reason)
                # Capture adverse opening gaps before the next bar can recover.
                record_drawdown(next_open)
                if exit_reason == "max_hold" and desired == closed_side:
                    blocked_side = closed_side

        if position is None and desired and desired != blocked_side:
            # Initial entry or a genuine transition into the opposite regime.
            if desired != previous_desired or not trades:
                entry_price = next_open * (1 + cost if desired == 1 else 1 - cost)
                position = {
                    "side": desired,
                    "entry_price": entry_price,
                    "entry_index": signal_index + 1,
                    "entry_signal_index": signal_index,
                    "signal_strength_atr": signal_strength_atr,
                }

        # Mark the portfolio after next-bar execution, using that bar's close.
        record_drawdown(closes[signal_index + 1])
        previous_desired = desired

    if position is not None:
        close_position(closes[-1], len(candles) - 1, "end_of_data")
        record_drawdown(closes[-1])

    returns = [trade["net_return_pct"] / 100 for trade in trades]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value < 0]
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    return {
        "engine": "HAMRAH-EMA-CROSSOVER-RESEARCH-v2",
        "trades": trades,
        "metrics": {
            "trade_count": len(trades),
            "win_rate_pct": round(len(wins) / len(trades) * 100, 2) if trades else 0.0,
            "net_return_pct": round((realized_equity - 1) * 100, 4),
            "max_drawdown_pct": round(max_drawdown * 100, 4),
            "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else (None if not wins else "infinity"),
            "expectancy_pct": round(sum(returns) / len(returns) * 100, 6) if returns else 0.0,
            "gross_profit_pct": round(gross_profit * 100, 4),
            "gross_loss_pct": round(gross_loss * 100, 4),
        },
        "assumptions": {
            "signal": "EMA regime evaluated at candle close; fills at next candle open",
            "trend_filter": trend_filter,
            "higher_timeframe_filter": htf_closes is not None,
            "higher_timeframe_rule": "require EMA20/50 regime alignment on the most recent fully closed higher-timeframe candle; no partial candle or future data" if htf_closes is not None else "disabled",
            "higher_timeframe_seconds": higher_timeframe_seconds if htf_closes is not None else None,
            "trend_lookback_bars": trend_lookback if trend_filter else None,
            "trend_filter_rule": "EMA slow slope must agree with EMA fast/slow regime; past candles only" if trend_filter else "disabled",
            "rsi_filter": rsi_filter, "rsi_period": rsi_period if rsi_filter else None,
            "rsi_rule": "long only when RSI > 50; short only when RSI < 50" if rsi_filter else "disabled",
            "adx_filter": adx_filter, "adx_period": adx_period if adx_filter else None,
            "adx_min": adx_min if adx_filter else None,
            "adx_rule": "require ADX >= threshold; mean of trailing directional-index values" if adx_filter else "disabled",
            "position": "one fixed-notional, unleveraged position; returns are additive, not compounded",
            "fee_bps_per_side": fee_bps,
            "slippage_bps_per_side": slippage_bps,
            "round_trip_cost_bps": 2 * (fee_bps + slippage_bps),
            "max_hold_bars": max_hold_bars,
            "drawdown": "marked each evaluation bar using close and estimated adverse liquidation cost",
            "timeout_reentry": "same direction remains blocked until the EMA regime changes",
            "short_costs_included": short_financing_bps_per_bar > 0,
            "short_financing_bps_per_bar": short_financing_bps_per_bar,
            "short_costs_note": "A flat assumed short financing charge per bar is applied to short trades only; it is not historical exchange funding or borrow data." if short_financing_bps_per_bar > 0 else "Borrow, funding, and perpetual-swap financing costs are not modeled; short-side results are indicative only.",
        },
        "notice": "پژوهش تاریخی ساده است؛ تضمین عملکرد آینده نیست و سفارش واقعی یا Paper ایجاد نمی‌کند.",
    }


def run_ema_holdout_backtest(candles, *, fast=20, slow=50, fee_bps=10.0,
                             slippage_bps=5.0, max_hold_bars=48, test_fraction=0.30,
                             trend_filter=False, trend_lookback=10,
                             rsi_filter=False, adx_filter=False,
                             rsi_period=14, adx_period=14, adx_min=20.0):
    """Evaluate only the chronological holdout tail; earlier candles warm indicators."""
    if not 0.20 <= test_fraction <= 0.40:
        raise ValueError("test_fraction must be between 0.20 and 0.40")
    split_index = int(len(candles) * (1.0 - test_fraction))
    if split_index < slow + 1 or len(candles) - split_index < 30:
        raise ValueError("Not enough candles for the requested chronological holdout")

    result = run_ema_backtest(
        candles, fast=fast, slow=slow, fee_bps=fee_bps,
        slippage_bps=slippage_bps, max_hold_bars=max_hold_bars,
        evaluation_start_index=split_index, trend_filter=trend_filter,
        trend_lookback=trend_lookback, rsi_filter=rsi_filter,
        adx_filter=adx_filter, rsi_period=rsi_period,
        adx_period=adx_period, adx_min=adx_min,
    )
    result["evaluation"] = {
        "method": "chronological_holdout",
        "warmup_candles": split_index,
        "out_of_sample_candles": len(candles) - split_index,
        "out_of_sample_fraction_pct": round((len(candles) - split_index) / len(candles) * 100, 2),
        "first_evaluation_index": split_index,
        "parameter_fitting": False,
        "note": "Earlier candles initialize EMA indicators only; all trades and metrics are calculated on the later holdout period.",
    }

    cost = (fee_bps + slippage_bps) / 10000.0
    entry_index = split_index + 1
    benchmark_entry = float(candles[entry_index]["open"]) * (1 + cost)
    benchmark_exit = float(candles[-1]["close"]) * (1 - cost)
    benchmark_return = (benchmark_exit / benchmark_entry - 1) * 100
    strategy_return = float(result["metrics"]["net_return_pct"])
    result["benchmark"] = {
        "name": "buy_and_hold",
        "label": "Buy & Hold",
        "net_return_pct": round(benchmark_return, 4),
        "entry_index": entry_index,
        "exit_index": len(candles) - 1,
        "round_trip_cost_bps": round(2 * (fee_bps + slippage_bps), 4),
        "same_evaluation_window": True,
        "note": "Long-only benchmark over the identical holdout window with the same assumed adverse round-trip costs.",
    }
    result["comparison"] = {
        "strategy_minus_buy_hold_pct_points": round(strategy_return - benchmark_return, 4),
        "outperformed_buy_and_hold": strategy_return > benchmark_return,
        "note": "Difference is in percentage points; both results use the same holdout window and cost assumptions.",
    }
    result["engine"] = ("HAMRAH-EMA-TREND-FILTER-HOLDOUT-v1"
                        if trend_filter else "HAMRAH-EMA-CHRONOLOGICAL-HOLDOUT-v2")
    result["notice"] = "ارزیابی خارج از نمونه زمانی است؛ معیارها فقط از بخش پایانی محاسبه می‌شوند. پارامترها روی این نمونه بهینه نشده‌اند؛ نتیجه تضمین آینده نیست و سفارش ایجاد نمی‌کند."
    return result


def run_ema_walk_forward_backtest(candles, *, fast=20, slow=50, fee_bps=10.0,
                                  slippage_bps=5.0, max_hold_bars=48,
                                  folds=4, initial_train_fraction=0.40,
                                  trend_filter=False, trend_lookback=10,
                                  rsi_filter=False, adx_filter=False,
                                  rsi_period=14, adx_period=14, adx_min=20.0,
                                  higher_timeframe_candles=None, higher_timeframe_seconds=14400,
                                  base_timeframe_seconds=3600, short_financing_bps_per_bar=0.0):
    """Expanding-window walk-forward evaluation; each OOS candle belongs to one fold."""
    if not isinstance(folds, int) or not 2 <= folds <= 8:
        raise ValueError("folds must be an integer between 2 and 8")
    if not 0.30 <= initial_train_fraction <= 0.70:
        raise ValueError("initial_train_fraction must be between 0.30 and 0.70")
    _validate(candles, fast, slow, fee_bps, slippage_bps, max_hold_bars)
    count = len(candles)
    first_test = int(count * initial_train_fraction)
    if first_test < max(60, slow + 2):
        raise ValueError("Initial training window is too short for the selected slow EMA")
    if (count - first_test) // folds < 30:
        raise ValueError("Each walk-forward test fold must contain at least 30 candles")

    cost = (fee_bps + slippage_bps) / 10000.0
    fold_results, all_trades = [], []
    strategy_return = benchmark_return = worst_fold_drawdown = 0.0

    for fold_index in range(folds):
        start = first_test + ((count - first_test) * fold_index // folds)
        end = first_test + ((count - first_test) * (fold_index + 1) // folds)
        result = run_ema_backtest(
            candles[:end], fast=fast, slow=slow, fee_bps=fee_bps,
            slippage_bps=slippage_bps, max_hold_bars=max_hold_bars,
            evaluation_start_index=start, trend_filter=trend_filter,
            trend_lookback=trend_lookback, rsi_filter=rsi_filter,
            adx_filter=adx_filter, rsi_period=rsi_period,
            adx_period=adx_period, adx_min=adx_min,
            higher_timeframe_candles=higher_timeframe_candles,
            higher_timeframe_seconds=higher_timeframe_seconds,
            base_timeframe_seconds=base_timeframe_seconds,
            short_financing_bps_per_bar=short_financing_bps_per_bar,
        )
        all_trades.extend([{**trade, "fold": fold_index + 1} for trade in result["trades"]])
        fold_strategy = float(result["metrics"]["net_return_pct"])
        entry_index = start + 1
        benchmark_entry = float(candles[entry_index]["open"]) * (1 + cost)
        benchmark_exit = float(candles[end - 1]["close"]) * (1 - cost)
        fold_benchmark = (benchmark_exit / benchmark_entry - 1) * 100
        strategy_return += fold_strategy
        benchmark_return += fold_benchmark
        worst_fold_drawdown = max(worst_fold_drawdown, float(result["metrics"]["max_drawdown_pct"]))
        fold_results.append({
            "fold": fold_index + 1, "training_candles": start,
            "out_of_sample_candles": end - start,
            "first_test_index": start, "last_test_index": end - 1,
            "trade_count": result["metrics"]["trade_count"],
            "win_rate_pct": result["metrics"]["win_rate_pct"],
            "net_return_pct": round(fold_strategy, 4),
            "max_drawdown_pct": result["metrics"]["max_drawdown_pct"],
            "profit_factor": result["metrics"]["profit_factor"],
            "buy_hold_return_pct": round(fold_benchmark, 4),
        })

    returns = [trade["net_return_pct"] / 100 for trade in all_trades]
    wins, losses = [x for x in returns if x > 0], [x for x in returns if x < 0]
    gross_profit, gross_loss = sum(wins), abs(sum(losses))
    trade_count = len(all_trades)
    return {
        "engine": ("HAMRAH-EMA-TREND-FILTER-WALK-FORWARD-v1"
                   if trend_filter else "HAMRAH-EMA-EXPANDING-WALK-FORWARD-v1"),
        "trades": all_trades, "folds": fold_results,
        "metrics": {
            "trade_count": trade_count,
            "win_rate_pct": round(len(wins) / trade_count * 100, 2) if trade_count else 0.0,
            "net_return_pct": round(strategy_return, 4),
            "max_drawdown_pct": round(worst_fold_drawdown, 4),
            "drawdown_aggregation": "maximum_single_fold_drawdown; folds are evaluated independently",
            "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else (None if not wins else "infinity"),
            "expectancy_pct": round(sum(returns) / trade_count * 100, 6) if trade_count else 0.0,
            "gross_profit_pct": round(gross_profit * 100, 4),
            "gross_loss_pct": round(gross_loss * 100, 4),
            "minimum_trade_sample_met": trade_count >= 100,
        },
        "benchmark": {
            "name": "buy_and_hold_per_fold", "net_return_pct": round(benchmark_return, 4),
            "same_fold_windows": True, "round_trip_cost_bps": round(2 * (fee_bps + slippage_bps), 4),
        },
        "comparison": {
            "strategy_minus_buy_hold_pct_points": round(strategy_return - benchmark_return, 4),
            "outperformed_buy_and_hold": strategy_return > benchmark_return,
        },
        "evaluation": {
            "method": "expanding_window_walk_forward", "fold_count": folds,
            "initial_training_candles": first_test, "out_of_sample_candles": count - first_test,
            "out_of_sample_fraction_pct": round((count - first_test) / count * 100, 2),
            "parameter_fitting": False, "folds_are_disjoint": True,
            "minimum_trade_target": 100, "minimum_trade_target_met": trade_count >= 100,
            "note": "Each fold uses only preceding history for EMA warm-up; OOS windows are disjoint. Returns are fixed-notional additive, not compounded. Drawdown is the worst independent fold, not a continuous portfolio drawdown.",
        },
        "assumptions": {
            "signal": "EMA regime evaluated at candle close; fills at next candle open",
            "trend_filter": trend_filter,
            "higher_timeframe_filter": higher_timeframe_candles is not None,
            "higher_timeframe_seconds": higher_timeframe_seconds if higher_timeframe_candles is not None else None,
            "trend_lookback_bars": trend_lookback if trend_filter else None,
            "trend_filter_rule": "EMA slow slope must agree with EMA fast/slow regime; past candles only" if trend_filter else "disabled",
            "rsi_filter": rsi_filter, "rsi_period": rsi_period if rsi_filter else None,
            "rsi_rule": "long only when RSI > 50; short only when RSI < 50" if rsi_filter else "disabled",
            "adx_filter": adx_filter, "adx_period": adx_period if adx_filter else None,
            "adx_min": adx_min if adx_filter else None,
            "adx_rule": "require ADX >= threshold; rolling directional-strength estimate" if adx_filter else "disabled",
            "position": "one fixed-notional, unleveraged position per fold; no compounding",
            "fee_bps_per_side": fee_bps, "slippage_bps_per_side": slippage_bps,
            "max_hold_bars": max_hold_bars,
            "timeout_reentry": "same direction remains blocked until the EMA regime changes",
            "short_costs_included": short_financing_bps_per_bar > 0,
            "short_financing_bps_per_bar": short_financing_bps_per_bar,
            "short_costs_note": "A flat assumed short financing charge per bar is applied to short trades only; it is not historical exchange funding or borrow data." if short_financing_bps_per_bar > 0 else "Borrow, funding, and perpetual-swap financing costs are not modeled; short-side results are indicative only.",
        },
        "notice": "Walk-forward research only; no paper/live orders. Short borrow, funding, and perpetual-swap financing costs are excluded; short-side results are indicative only. No future profitability is implied.",
    }
