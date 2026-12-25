"""Research-only multi-asset portfolio risk report; no orders are created."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

from portfolio_research import simulate_single_slot_portfolio
from research_trend_filter_comparison import SYMBOLS, evaluate, load_history

VARIANTS = ("baseline", "ema_slope", "rsi_50", "adx_20")


async def main() -> None:
    histories = {}
    walk_forward = {}
    for symbol in SYMBOLS:
        candles = await load_history(symbol)
        histories[symbol] = candles
        if len(candles) < 512:
            walk_forward[symbol] = {"status": "insufficient_history", "candle_count": len(candles)}
            continue
        walk_forward[symbol] = {
            variant: evaluate(candles, variant=variant)["trades"]
            for variant in VARIANTS
        }

    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_source": "Coinbase Exchange public daily candles",
        "method": {
            "walk_forward": "four expanding folds; 40% initial training; disjoint OOS windows",
            "selection": "one globally open position; earliest eligible entry; same-time ties sorted by symbol",
            "fees_bps_per_side": 10.0,
            "slippage_bps_per_side": 5.0,
            "short_financing_bps_per_day": 2.0,
            "live_trading": False,
        },
        "variants": {},
    }
    for variant in VARIANTS:
        eligible_histories = {
            symbol: candles for symbol, candles in histories.items()
            if isinstance(walk_forward.get(symbol), dict) and "status" not in walk_forward[symbol]
        }
        trades = {
            symbol: walk_forward[symbol][variant]
            for symbol in eligible_histories
        }
        report["variants"][variant] = simulate_single_slot_portfolio(
            eligible_histories, trades, fee_bps=10.0, slippage_bps=5.0,
            short_financing_bps_per_day=2.0,
        )
    report["history_status"] = {
        symbol: value.get("status", "evaluated") for symbol, value in walk_forward.items()
    }
    output = Path("portfolio-risk-comparison.json")
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
