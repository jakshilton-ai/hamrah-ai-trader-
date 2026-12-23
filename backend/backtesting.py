"""Cost-aware, next-bar research backtester. Never submits orders."""
from __future__ import annotations
import math

def _ema(values, period):
    alpha = 2.0 / (period + 1)
    value = float(values[0])
    for item in values[1:]:
        value = alpha * float(item) + (1-alpha) * value
    return value

def run_ema_backtest(candles, *, fast=20, slow=50, fee_bps=10.0,
                     slippage_bps=5.0, max_hold_bars=48, evaluation_start_index=None):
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
        o, c = float(row["open"]), float(row["close"])
        if not math.isfinite(o) or not math.isfinite(c) or o <= 0 or c <= 0:
            raise ValueError("Backtest candle prices must be finite and positive")
        opens.append(o); closes.append(c)
    if evaluation_start_index is None:
        evaluation_start_index = slow
    if not isinstance(evaluation_start_index, int) or evaluation_start_index < slow or evaluation_start_index >= len(candles)-1:
        raise ValueError("evaluation_start_index must leave enough warm-up and evaluation candles")
    cost_per_side = (fee_bps + slippage_bps) / 10000.0
    trades, equity, peak, max_drawdown = [], 1.0, 1.0, 0.0
    position = None
    for signal_index in range(evaluation_start_index, len(candles)-1):
        history = closes[:signal_index+1]
        fast_value, slow_value = _ema(history[-max(slow*3, fast):], fast), _ema(history[-slow*3:], slow)
        desired = 1 if fast_value > slow_value else (-1 if fast_value < slow_value else 0)
        next_open = opens[signal_index+1]
        if position and (desired != position["side"] or signal_index-position["signal_index"] >= max_hold_bars):
            exit_price = next_open * (1-cost_per_side if position["side"] == 1 else 1+cost_per_side)
            gross = position["side"] * (exit_price-position["entry_price"]) / position["entry_price"]
            net = gross
            equity = max(0.0, equity + net)
            trades.append({"side":"long" if position["side"] == 1 else "short",
                           "entry_index":position["entry_index"],"exit_index":signal_index+1,
                           "entry_price":round(position["entry_price"],8),
                           "exit_price":round(exit_price,8),"net_return_pct":round(net*100,6),
                           "bars_held":signal_index+1-position["entry_index"]})
            peak=max(peak,equity); max_drawdown=max(max_drawdown,(peak-equity)/peak if peak else 0.0)
            position=None
        if position is None and desired:
            entry_price = next_open * (1+cost_per_side if desired == 1 else 1-cost_per_side)
            position={"side":desired,"entry_price":entry_price,
                      "entry_index":signal_index+1,"signal_index":signal_index}
    if position:
        exit_price=closes[-1]*(1-cost_per_side if position["side"] == 1 else 1+cost_per_side)
        gross=position["side"]*(exit_price-position["entry_price"])/position["entry_price"]
        net=gross
        equity=max(0.0,equity+net)
        trades.append({"side":"long" if position["side"] == 1 else "short",
                       "entry_index":position["entry_index"],"exit_index":len(candles)-1,
                       "entry_price":round(position["entry_price"],8),
                       "exit_price":round(exit_price,8),"net_return_pct":round(net*100,6),
                       "bars_held":len(candles)-1-position["entry_index"]})
        peak=max(peak,equity); max_drawdown=max(max_drawdown,(peak-equity)/peak if peak else 0.0)
    returns=[t["net_return_pct"]/100 for t in trades]
    wins=[x for x in returns if x>0]; losses=[x for x in returns if x<0]
    gross_profit=sum(wins); gross_loss=abs(sum(losses))
    return {"engine":"HAMRAH-EMA-CROSSOVER-RESEARCH-v1","trades":trades,
            "metrics":{"trade_count":len(trades),"win_rate_pct":round(len(wins)/len(trades)*100,2) if trades else 0.0,
                       "net_return_pct":round((equity-1)*100,4),
                       "max_drawdown_pct":round(max_drawdown*100,4),
                       "profit_factor":round(gross_profit/gross_loss,4) if gross_loss else (None if not wins else "infinity"),
                       "expectancy_pct":round(sum(returns)/len(returns)*100,6) if returns else 0.0,
                       "gross_profit_pct":round(gross_profit*100,4),
                       "gross_loss_pct":round(gross_loss*100,4)},
            "assumptions":{"signal":"EMA crossover evaluated on candle close; fill at next candle open",
                           "position":"one unleveraged position, no compounding of position size",
                           "fee_bps_per_side":fee_bps,"slippage_bps_per_side":slippage_bps,
                           "round_trip_cost_bps":2*(fee_bps+slippage_bps),
                           "max_hold_bars":max_hold_bars},
            "notice":"پژوهش تاریخی ساده است؛ تضمین عملکرد آینده نیست. این خروجی سفارش واقعی یا معامله آزمایشی ایجاد نمی‌کند."}


def run_ema_holdout_backtest(candles, *, fast=20, slow=50, fee_bps=10.0,
                             slippage_bps=5.0, max_hold_bars=48, test_fraction=0.30):
    """Evaluate only the chronological holdout tail; earlier candles warm indicators."""
    if not 0.20 <= test_fraction <= 0.40:
        raise ValueError("test_fraction must be between 0.20 and 0.40")
    split_index = int(len(candles) * (1.0 - test_fraction))
    minimum_test = 30
    if split_index < slow + 1 or len(candles) - split_index < minimum_test:
        raise ValueError("Not enough candles for the requested chronological holdout")
    result = run_ema_backtest(
        candles, fast=fast, slow=slow, fee_bps=fee_bps,
        slippage_bps=slippage_bps, max_hold_bars=max_hold_bars,
        evaluation_start_index=split_index,
    )
    result["evaluation"] = {
        "method": "chronological_holdout",
        "warmup_candles": split_index,
        "out_of_sample_candles": len(candles) - split_index,
        "out_of_sample_fraction_pct": round((len(candles) - split_index) / len(candles) * 100, 2),
        "first_evaluation_index": split_index,
        "parameter_fitting": False,
        "note": "Earlier candles initialize EMA indicators only; trades and performance metrics are calculated exclusively on the later holdout period. Parameters are user-specified, not optimized on this sample.",
    }
    # Buy-and-hold uses the identical holdout window and adverse entry/exit costs.
    cost_per_side = (fee_bps + slippage_bps) / 10000.0
    benchmark_entry_index = split_index + 1
    benchmark_entry = float(candles[benchmark_entry_index]["open"]) * (1.0 + cost_per_side)
    benchmark_exit = float(candles[-1]["close"]) * (1.0 - cost_per_side)
    benchmark_return = (benchmark_exit / benchmark_entry - 1.0) * 100.0
    strategy_return = float(result["metrics"]["net_return_pct"])
    result["benchmark"] = {
        "name": "buy_and_hold",
        "label": "Buy & Hold",
        "net_return_pct": round(benchmark_return, 4),
        "entry_index": benchmark_entry_index,
        "exit_index": len(candles) - 1,
        "round_trip_cost_bps": round(2 * (fee_bps + slippage_bps), 4),
        "same_evaluation_window": True,
        "note": "Long-only buy-and-hold baseline; enters at the first holdout next-bar open and exits at the final close, with the same assumed adverse round-trip costs."
    }
    result["comparison"] = {
        "strategy_minus_buy_hold_pct_points": round(strategy_return - benchmark_return, 4),
        "outperformed_buy_and_hold": strategy_return > benchmark_return,
        "note": "Difference is in percentage points; both results use the same chronological holdout window and assumed fee/slippage inputs."
    }
    result["engine"] = "HAMRAH-EMA-CHRONOLOGICAL-HOLDOUT-v1"
    result["notice"] = "ارزیابی خارج از نمونه زمانی است؛ بخش ابتدایی فقط برای گرم‌کردن EMA استفاده شده و معاملات/معیارها فقط از بخش پایانی محاسبه می‌شوند. پارامترها روی این نمونه بهینه نشده‌اند؛ نتیجه تضمین آینده نیست و سفارش ایجاد نمی‌کند."
    return result
