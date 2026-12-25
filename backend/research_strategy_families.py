"""Compare fixed-rule Donchian and Bollinger families against EMA on 1h data."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from backtesting import run_ema_walk_forward_backtest
from research_multi_timeframe import SYMBOLS, load_hourly
from strategy_family_backtest import run_walk_forward

FEE_BPS = 10.0
SLIPPAGE_BPS = 5.0
SHORT_FINANCING_BPS_PER_DAY = 2.0


def compact(result: dict) -> dict:
    return {
        "trade_count": result["metrics"]["trade_count"],
        "win_rate_pct": result["metrics"]["win_rate_pct"],
        "net_return_pct": result["metrics"]["net_return_pct"],
        "max_single_fold_drawdown_pct": result["metrics"].get(
            "max_single_fold_drawdown_pct", result["metrics"].get("max_drawdown_pct")
        ),
        "profit_factor": result["metrics"]["profit_factor"],
        "minimum_trade_sample_met": result["metrics"].get(
            "minimum_trade_sample_met", result["metrics"]["trade_count"] >= 100
        ),
        "bankrupt_folds": result["metrics"].get("bankrupt_folds", 0),
        "folds": result["folds"],
    }


async def main() -> None:
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_source": "Coinbase Exchange public 1h candles; same two-year window as MTF study",
        "method": {
            "strategies": {
                "ema_20_50": "EMA20/50 regime crossover",
                "donchian_48": "48-bar prior-channel breakout; exit on channel re-entry or 48-bar max hold",
                "bollinger_20_2": "20-bar Bollinger(2 standard deviations) mean reversion; exit at rolling mean or 48-bar max hold",
            },
            "execution": "closed-candle signal; next-candle-open fill",
            "walk_forward": "four disjoint expanding OOS folds; 40% initial training/warm-up; no parameter fitting",
            "fee_bps_per_side": FEE_BPS,
            "slippage_bps_per_side": SLIPPAGE_BPS,
            "short_financing_bps_per_day": SHORT_FINANCING_BPS_PER_DAY,
            "position": "one fixed-notional unleveraged position per asset/fold; additive returns; stop after fold equity reaches zero",
            "limitations": "not portfolio simulation; no historical variable funding, depth/impact, or intrabar path; fixed textbook parameters are not optimized",
            "live_trading": False,
        },
        "symbols": {},
    }
    for symbol in SYMBOLS:
        candles = await load_hourly(symbol)
        if len(candles) < 512:
            report["symbols"][symbol] = {
                "status": "insufficient_history",
                "candle_count": len(candles),
            }
            continue
        ema = run_ema_walk_forward_backtest(
            candles, fast=20, slow=50, fee_bps=FEE_BPS,
            slippage_bps=SLIPPAGE_BPS, max_hold_bars=48,
            folds=4, initial_train_fraction=0.40,
            short_financing_bps_per_bar=SHORT_FINANCING_BPS_PER_DAY / 24.0,
        )
        donchian = run_walk_forward(
            candles, strategy="donchian_breakout", fee_bps=FEE_BPS,
            slippage_bps=SLIPPAGE_BPS,
            short_financing_bps_per_day=SHORT_FINANCING_BPS_PER_DAY,
            folds=4, initial_train_fraction=0.40, max_hold_bars=48,
        )
        bollinger = run_walk_forward(
            candles, strategy="bollinger_mean_reversion", fee_bps=FEE_BPS,
            slippage_bps=SLIPPAGE_BPS,
            short_financing_bps_per_day=SHORT_FINANCING_BPS_PER_DAY,
            folds=4, initial_train_fraction=0.40, max_hold_bars=48,
        )
        report["symbols"][symbol] = {
            "status": "evaluated",
            "hourly_candles": len(candles),
            "first_candle": candles[0]["timestamp"],
            "last_candle": candles[-1]["timestamp"],
            "ema_20_50": compact(ema),
            "donchian_48": compact(donchian),
            "bollinger_20_2": compact(bollinger),
        }
    output = Path("strategy-family-benchmark.json")
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
