"""Compare the EMA baseline with its optional slow-slope filter on public history.

Research only: downloads public Coinbase daily candles and never places orders.
No parameter fitting is performed on the evaluation folds. Indicator calculations are causal.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from backtesting import run_ema_walk_forward_backtest
from historical_market_data import fetch_coinbase_history

SYMBOLS = ("BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD")
SEGMENTS = ((730, 0), (730, 730), (365, 1460))


async def load_history(symbol: str) -> list[dict]:
    by_timestamp = {}
    for days, end_days_ago in SEGMENTS:
        rows = await fetch_coinbase_history(
            symbol, "1d", days, end_days_ago=end_days_ago
        )
        for row in rows:
            by_timestamp[row["timestamp"]] = row
    return [by_timestamp[key] for key in sorted(by_timestamp)]


def evaluate(candles: list[dict], *, variant: str) -> dict:
    options = {
        "baseline": {},
        "ema_slope": {"trend_filter": True, "trend_lookback": 10},
        "rsi_50": {"rsi_filter": True, "rsi_period": 14},
        "adx_20": {"adx_filter": True, "adx_period": 14, "adx_min": 20.0},
    }[variant]
    return run_ema_walk_forward_backtest(
        candles, fast=20, slow=50, fee_bps=10.0, slippage_bps=5.0,
        max_hold_bars=48, folds=4, initial_train_fraction=0.40, **options,
    )


async def main() -> None:
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_source": "Coinbase Exchange public daily candles",
        "symbols": {},
        "method": {
            "baseline": "EMA 20/50 crossover",
            "variants": {
                "baseline": "EMA 20/50 crossover only",
                "ema_slope": "EMA 20/50 plus 10-bar slow-EMA slope agreement",
                "rsi_50": "EMA 20/50 plus RSI(14) above 50 for long / below 50 for short",
                "adx_20": "EMA 20/50 plus ADX(14) >= 20",
            },
            "folds": 4,
            "initial_train_fraction": 0.40,
            "fee_bps_per_side": 10.0,
            "slippage_bps_per_side": 5.0,
            "position": "fixed-notional, unleveraged, additive returns",
            "parameter_fitting": False,
            "live_trading": False,
        },
    }

    for symbol in SYMBOLS:
        candles = await load_history(symbol)
        if len(candles) < 512:
            report["symbols"][symbol] = {
                "status": "insufficient_history",
                "candle_count": len(candles),
                "minimum_required": 512,
            }
            continue

        variants = {}
        baseline = evaluate(candles, variant="baseline")
        bm = baseline["metrics"]
        for variant in ("baseline", "ema_slope", "rsi_50", "adx_20"):
            result = baseline if variant == "baseline" else evaluate(candles, variant=variant)
            metrics = result["metrics"]
            variants[variant] = {
                "trade_count": metrics["trade_count"],
                "win_rate_pct": metrics["win_rate_pct"],
                "net_return_pct": metrics["net_return_pct"],
                "max_drawdown_pct": metrics["max_drawdown_pct"],
                "profit_factor": metrics["profit_factor"],
                "minimum_trade_sample_met": metrics["minimum_trade_sample_met"],
                "folds": result["folds"],
                "delta_vs_baseline": {
                    "trade_count": metrics["trade_count"] - bm["trade_count"],
                    "net_return_pct_points": round(metrics["net_return_pct"] - bm["net_return_pct"], 4),
                    "max_drawdown_pct_points": round(metrics["max_drawdown_pct"] - bm["max_drawdown_pct"], 4),
                },
            }
        report["symbols"][symbol] = {
            "status": "evaluated",
            "candle_count": len(candles),
            "first_candle": candles[0]["timestamp"],
            "last_candle": candles[-1]["timestamp"],
            "variants": variants,
            "interpretation": (
                "insufficient_trade_sample"
                if any(v["trade_count"] < 100 for v in variants.values())
                else "research_sample_only"
            ),
        }

    output = Path("trend-filter-comparison.json")
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
