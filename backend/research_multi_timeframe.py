"""Research-only 1h execution with a fully closed 4h EMA regime filter.

The 4h series is aggregated from complete contiguous 1h candles. At each 1h
signal close, only 4h candles whose close time is already <= that signal time
may influence the decision. No orders are submitted.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from backtesting import run_ema_walk_forward_backtest
from historical_market_data import aggregate_hourly_to_four_hour, fetch_coinbase_history

SYMBOLS = ("BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD")
SEGMENTS = ((730, 0),)


async def load_hourly(symbol: str) -> list[dict]:
    by_timestamp = {}
    for days, end_days_ago in SEGMENTS:
        rows = await fetch_coinbase_history(
            symbol, "1h", days, end_days_ago=end_days_ago
        )
        for row in rows:
            by_timestamp[row["timestamp"]] = row
    return [by_timestamp[key] for key in sorted(by_timestamp)]


def metrics(result: dict) -> dict:
    return {
        "trade_count": result["metrics"]["trade_count"],
        "win_rate_pct": result["metrics"]["win_rate_pct"],
        "net_return_pct": result["metrics"]["net_return_pct"],
        "max_single_fold_drawdown_pct": result["metrics"]["max_drawdown_pct"],
        "profit_factor": result["metrics"]["profit_factor"],
        "minimum_trade_sample_met": result["metrics"]["minimum_trade_sample_met"],
        "folds": result["folds"],
        "trades": result["trades"],
    }


def compact_metrics(result: dict) -> dict:
    return {
        "trade_count": result["metrics"]["trade_count"],
        "win_rate_pct": result["metrics"]["win_rate_pct"],
        "net_return_pct": result["metrics"]["net_return_pct"],
        "max_single_fold_drawdown_pct": result["metrics"]["max_drawdown_pct"],
        "profit_factor": result["metrics"]["profit_factor"],
        "minimum_trade_sample_met": result["metrics"]["minimum_trade_sample_met"],
        "folds": [
            {
                "fold": fold["fold"],
                "trade_count": fold["trade_count"],
                "net_return_pct": fold["net_return_pct"],
                "max_drawdown_pct": fold["max_drawdown_pct"],
                "profit_factor": fold["profit_factor"],
            }
            for fold in result["folds"]
        ],
    }


async def main() -> None:
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_source": "Coinbase Exchange public 1h candles; 4h aggregated from complete contiguous 1h bars",
        "method": {
            "execution_timeframe": "1h",
            "confirmation_timeframe": "4h",
            "baseline": "EMA20/50 on 1h; next 1h open execution",
            "multi_timeframe": "same 1h EMA20/50 signal, accepted only when latest fully closed 4h EMA20/50 regime agrees",
            "higher_timeframe_close_rule": "4h candle start + 4h duration must be <= 1h signal candle start + 1h duration",
            "folds": 4,
            "initial_train_fraction": 0.40,
            "fee_bps_per_side": 10.0,
            "slippage_bps_per_side": 5.0,
            "max_hold_1h_bars": 48,
            "short_financing_assumption": "2 bps/day flat on short positions, prorated per 1h holding bar; scenario assumption, not historical exchange funding",
            "returns": "fixed-notional additive, unleveraged; not compounded",
            "parameter_fitting": False,
            "live_trading": False,
            "limitations": "single fixed rule, historical sample only; no variable spread, depth/impact, historical funding/borrow, or intrabar execution path",
        },
        "symbols": {},
    }
    for symbol in SYMBOLS:
        hourly = await load_hourly(symbol)
        four_hour = aggregate_hourly_to_four_hour(hourly)
        if len(hourly) < 512 or len(four_hour) < 152:
            report["symbols"][symbol] = {
                "status": "insufficient_history",
                "hourly_candles": len(hourly),
                "four_hour_candles": len(four_hour),
                "minimum_hourly": 512,
                "minimum_four_hour": 152,
            }
            continue
        common = dict(
            fast=20, slow=50, max_hold_bars=48, folds=4,
            initial_train_fraction=0.40,
            short_financing_bps_per_bar=2.0 / 24.0,
        )
        baseline = run_ema_walk_forward_backtest(
            hourly, fee_bps=10.0, slippage_bps=5.0, **common
        )
        mtf = run_ema_walk_forward_backtest(
            hourly, fee_bps=10.0, slippage_bps=5.0,
            higher_timeframe_candles=four_hour,
            higher_timeframe_seconds=14400, base_timeframe_seconds=3600,
            **common,
        )
        cost_sensitivity = {
            "base_10_fee_5_slippage_bps_per_side": {
                "fee_bps_per_side": 10.0, "slippage_bps_per_side": 5.0,
                "baseline_1h": compact_metrics(baseline),
                "confirmed_1h_plus_4h": compact_metrics(mtf),
            }
        }
        for label, fee, slippage in (
            ("moderate_15_fee_10_slippage_bps_per_side", 15.0, 10.0),
            ("stress_25_fee_20_slippage_bps_per_side", 25.0, 20.0),
        ):
            cost_baseline = run_ema_walk_forward_backtest(
                hourly, fee_bps=fee, slippage_bps=slippage, **common
            )
            cost_mtf = run_ema_walk_forward_backtest(
                hourly, fee_bps=fee, slippage_bps=slippage,
                higher_timeframe_candles=four_hour,
                higher_timeframe_seconds=14400, base_timeframe_seconds=3600,
                **common,
            )
            cost_sensitivity[label] = {
                "fee_bps_per_side": fee,
                "slippage_bps_per_side": slippage,
                "baseline_1h": compact_metrics(cost_baseline),
                "confirmed_1h_plus_4h": compact_metrics(cost_mtf),
            }
        report["symbols"][symbol] = {
            "status": "evaluated",
            "hourly_candles": len(hourly),
            "four_hour_candles": len(four_hour),
            "first_hourly_candle": hourly[0]["timestamp"],
            "last_hourly_candle": hourly[-1]["timestamp"],
            "baseline_1h": metrics(baseline),
            "confirmed_1h_plus_4h": metrics(mtf),
            "cost_sensitivity": cost_sensitivity,
            "delta_vs_baseline": {
                "trade_count": mtf["metrics"]["trade_count"] - baseline["metrics"]["trade_count"],
                "net_return_pct_points": round(
                    mtf["metrics"]["net_return_pct"] - baseline["metrics"]["net_return_pct"], 4
                ),
                "max_single_fold_drawdown_pct_points": round(
                    mtf["metrics"]["max_drawdown_pct"] - baseline["metrics"]["max_drawdown_pct"], 4
                ),
            },
            "interpretation": (
                "insufficient_trade_sample"
                if min(baseline["metrics"]["trade_count"], mtf["metrics"]["trade_count"]) < 100
                else "research_sample_only"
            ),
        }
    output = Path("multi-timeframe-research.json")
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
