"""Research-only multi-asset portfolio risk and tie-break sensitivity report."""
from __future__ import annotations

import asyncio
import itertools
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path

from portfolio_research import simulate_single_slot_portfolio
from research_trend_filter_comparison import SYMBOLS, evaluate, load_history

VARIANTS = ("baseline", "ema_slope", "rsi_50", "adx_20")


def summarize_permutations(results):
    by_return = sorted(results, key=lambda item: item["net_return_pct"])
    drawdowns = [item["max_drawdown_pct"] for item in results]
    returns = [item["net_return_pct"] for item in results]
    counts = [item["trade_count"] for item in results]
    median_return = statistics.median(returns)
    median_dd = statistics.median(drawdowns)
    return {
        "permutation_count": len(results),
        "median_net_return_pct": round(median_return, 4),
        "best_net_return_pct": by_return[-1]["net_return_pct"],
        "best_return_order": by_return[-1]["tie_break_order"],
        "worst_net_return_pct": by_return[0]["net_return_pct"],
        "worst_return_order": by_return[0]["tie_break_order"],
        "return_range_pct_points": round(by_return[-1]["net_return_pct"] - by_return[0]["net_return_pct"], 4),
        "median_max_drawdown_pct": round(median_dd, 4),
        "worst_max_drawdown_pct": round(max(drawdowns), 4),
        "best_drawdown_pct": round(min(drawdowns), 4),
        "median_trade_count": statistics.median(counts),
        "trade_count_range": [min(counts), max(counts)],
        "bankrupt_permutations": sum(1 for item in results if item["bankrupt"]),
        "alphabetical_order_result": next(
            item for item in results if item["tie_break_order"] == sorted(results[0]["tie_break_order"])
        ),
        "all_permutations": results,
    }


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

    eligible_histories = {
        symbol: candles for symbol, candles in histories.items()
        if isinstance(walk_forward.get(symbol), dict) and "status" not in walk_forward[symbol]
    }
    symbols = sorted(eligible_histories)
    orders = list(itertools.permutations(symbols))
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_source": "Coinbase Exchange public daily candles",
        "method": {
            "walk_forward": "four expanding folds; 40% initial training; disjoint OOS windows",
            "selection": "one globally open position; earliest eligible entry; all symbol tie-break permutations tested",
            "tie_break_permutations": len(orders),
            "fees_bps_per_side": 10.0,
            "slippage_bps_per_side": 5.0,
            "short_financing_bps_per_day": 2.0,
            "live_trading": False,
            "limitations": "Permutation analysis measures deterministic tie-break sensitivity, not statistical confidence. Daily OHLC path, liquidity, variable spreads, historical funding and actual borrow availability are not modeled.",
        },
        "variants": {},
    }
    for variant in VARIANTS:
        results = []
        trades = {symbol: walk_forward[symbol][variant] for symbol in symbols}
        for order in orders:
            results.append(simulate_single_slot_portfolio(
                eligible_histories, trades, fee_bps=10.0, slippage_bps=5.0,
                short_financing_bps_per_day=2.0, tie_break_order=list(order),
            ))
        signal_strength_result = simulate_single_slot_portfolio(
            eligible_histories, trades, fee_bps=10.0, slippage_bps=5.0,
            short_financing_bps_per_day=2.0,
            tie_break_order=symbols,
            selection_policy="signal_strength",
        )
        report["variants"][variant] = {
            "all_symbol_priority_permutations": summarize_permutations(results),
            "causal_signal_strength_policy": signal_strength_result,
        }
    report["history_status"] = {
        symbol: value.get("status", "evaluated") for symbol, value in walk_forward.items()
    }
    output = Path("portfolio-risk-comparison.json")
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
