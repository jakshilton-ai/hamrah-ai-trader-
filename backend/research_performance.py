"""Historical research and paper-performance summaries.

All metrics are descriptive. Closed paper-trade PnL is not a measure of forecast
accuracy; forecast accuracy remains unavailable until outcomes are independently
matched to subsequent market data.
"""
from __future__ import annotations

from collections import defaultdict
from math import isfinite
from typing import Any


def _group_metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    values = [float(row["pnl"]) for row in trades
              if isinstance(row.get("pnl"), (int, float)) and isfinite(float(row["pnl"]))]
    wins = [value for value in values if value > 0]
    losses = [value for value in values if value < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    equity = peak = drawdown = 0.0
    for value in values:
        equity += value
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    count = len(values)
    return {
        "trades": count,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": count - len(wins) - len(losses),
        "win_rate_pct": round(len(wins) / count * 100, 2) if count else None,
        "net_pnl": round(sum(values), 8),
        "gross_profit": round(gross_profit, 8),
        "gross_loss": round(gross_loss, 8),
        "profit_factor": round(gross_profit / gross_loss, 4) if gross_loss else (
            None if not gross_profit else "infinite"
        ),
        "expectancy_per_trade": round(sum(values) / count, 8) if count else None,
        "max_drawdown": round(drawdown, 8),
        "sample_status": "insufficient_sample" if count < 20 else "descriptive_sample",
    }


def summarize_paper_performance(trades: list[dict[str, Any]]) -> dict[str, Any]:
    normalized = sorted(trades, key=lambda row: (str(row.get("closed_at") or ""), int(row.get("id") or 0)))
    by_symbol: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_strategy: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in normalized:
        by_symbol[str(row.get("symbol") or "UNKNOWN")].append(row)
        by_strategy[str(row.get("strategy") or "unspecified")].append(row)
    return {
        "scope": "closed_paper_trades_only",
        "overall": _group_metrics(normalized),
        "by_symbol": {key: _group_metrics(value) for key, value in sorted(by_symbol.items())},
        "by_strategy": {key: _group_metrics(value) for key, value in sorted(by_strategy.items())},
        "notice": (
            "این آمار فقط معاملات کاغذی بسته‌شده را توصیف می‌کند؛ کارمزد و لغزش لحاظ نشده‌اند. "
            "سودآوری گذشته تضمین‌کننده نتیجه آینده نیست و این ارقام دقت پیش‌بینی هوش مصنوعی نیستند."
        ),
        "live_trading": False,
    }
