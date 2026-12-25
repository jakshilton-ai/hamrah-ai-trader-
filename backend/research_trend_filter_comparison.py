"""Compare the EMA baseline with its optional slow-slope filter on public history.

Research only: downloads public Coinbase daily candles and never places orders.
No parameter fitting is performed on the evaluation folds.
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


def evaluate(candles: list[dict], *, filtered: bool) -> dict:
    return run_ema_walk_forward_backtest(
        candles,
        fast=20,
        slow=50,
        fee_bps=10.0,
        slippage_bps=5.0,
        max_hold_bars=48,
        folds=4,
        initial_train_fraction=0.40,
        trend_filter=filtered,
        trend_lookback=10,
    )


async def main() -> None:
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_source": "Coinbase Exchange public daily candles",
        "symbols": {},
        "method": {
            "baseline": "EMA 20/50 crossover",
            "candidate": "same EMA 20/50 plus 10-bar slow-EMA slope agreement",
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

        baseline = evaluate(candles, filtered=False)
        candidate = evaluate(candles, filtered=True)
        bm, cm = baseline["metrics"], candidate["metrics"]
        report["symbols"][symbol] = {
            "status": "evaluated",
            "candle_count": len(candles),
            "first_candle": candles[0]["timestamp"],
            "last_candle": candles[-1]["timestamp"],
            "baseline": {
                "trade_count": bm["trade_count"],
                "win_rate_pct": bm["win_rate_pct"],
                "net_return_pct": bm["net_return_pct"],
                "max_drawdown_pct": bm["max_drawdown_pct"],
                "profit_factor": bm["profit_factor"],
                "minimum_trade_sample_met": bm["minimum_trade_sample_met"],
                "folds": baseline["folds"],
            },
            "trend_filter": {
                "trade_count": cm["trade_count"],
                "win_rate_pct": cm["win_rate_pct"],
                "net_return_pct": cm["net_return_pct"],
                "max_drawdown_pct": cm["max_drawdown_pct"],
                "profit_factor": cm["profit_factor"],
                "minimum_trade_sample_met": cm["minimum_trade_sample_met"],
                "folds": candidate["folds"],
            },
            "delta_candidate_minus_baseline": {
                "trade_count": cm["trade_count"] - bm["trade_count"],
                "net_return_pct_points": round(cm["net_return_pct"] - bm["net_return_pct"], 4),
                "max_drawdown_pct_points": round(cm["max_drawdown_pct"] - bm["max_drawdown_pct"], 4),
            },
            "interpretation": (
                "insufficient_trade_sample"
                if cm["trade_count"] < 100 or bm["trade_count"] < 100
                else "research_sample_only"
            ),
        }

    output = Path("trend-filter-comparison.json")
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
