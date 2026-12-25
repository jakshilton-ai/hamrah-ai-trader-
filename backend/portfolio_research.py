"""Daily marked-to-market, single-slot portfolio research aggregation."""
from __future__ import annotations

from datetime import datetime


def _parse(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def simulate_single_slot_portfolio(candles_by_symbol, trades_by_symbol, *,
                                   fee_bps=10.0, slippage_bps=5.0,
                                   short_financing_bps_per_day=2.0,
                                   tie_break_order=None,
                                   selection_policy="symbol_priority"):
    """Combine OOS trades chronologically; one position globally, fixed-notional additive equity."""
    if not 0 <= fee_bps <= 100 or not 0 <= slippage_bps <= 100:
        raise ValueError("fee_bps and slippage_bps must be between 0 and 100")
    if not 0 <= short_financing_bps_per_day <= 100:
        raise ValueError("short financing must be between 0 and 100 bps/day")
    if not candles_by_symbol or set(trades_by_symbol) - set(candles_by_symbol):
        raise ValueError("Trade symbols must have matching candle histories")
    symbols = sorted(candles_by_symbol)
    if tie_break_order is None:
        tie_break_order = symbols
    if len(tie_break_order) != len(symbols) or set(tie_break_order) != set(symbols):
        raise ValueError("tie_break_order must contain every portfolio symbol exactly once")
    if selection_policy not in ("symbol_priority", "signal_strength"):
        raise ValueError("selection_policy must be symbol_priority or signal_strength")
    priority = {symbol: index for index, symbol in enumerate(tie_break_order)}

    closes = {}
    entries = {}
    timeline = set()
    for symbol, candles in candles_by_symbol.items():
        series = {}
        for candle in candles:
            stamp = _parse(candle["timestamp"])
            series[stamp] = float(candle["close"])
            timeline.add(stamp)
        closes[symbol] = series
        for trade in trades_by_symbol.get(symbol, []):
            entry_i, exit_i = int(trade["entry_index"]), int(trade["exit_index"])
            if entry_i < 0 or exit_i <= entry_i or exit_i >= len(candles):
                raise ValueError("Trade indices must identify a positive-duration candle interval")
            entry_time = _parse(candles[entry_i]["timestamp"])
            exit_time = _parse(candles[exit_i]["timestamp"])
            entries.setdefault(entry_time, []).append((symbol, trade, entry_time, exit_time))
            timeline.add(entry_time)
            timeline.add(exit_time)

    cost = (fee_bps + slippage_bps) / 10000.0
    financing_rate = short_financing_bps_per_day / 10000.0
    realized = 0.0
    peak = 1.0
    max_dd = 0.0
    active = None
    accepted = []
    skipped_overlap = 0
    last_close = {}
    financing_paid = 0.0
    bankrupt = False
    bankruptcy_time = None

    for stamp in sorted(timeline):
        for symbol, series in closes.items():
            if stamp in series:
                last_close[symbol] = series[stamp]

        if active is not None and stamp >= active["exit_time"]:
            trade = active["trade"]
            net = float(trade["net_return_pct"]) / 100.0
            financing = (active["exit_time"] - active["entry_time"]).total_seconds() / 86400.0
            if trade["side"] == "short":
                charge = financing * financing_rate
                net -= charge
                financing_paid += charge
            realized += net
            active = None
            if 1.0 + realized <= 0:
                realized = -1.0
                bankrupt = True
                bankruptcy_time = stamp.isoformat()
                max_dd = 1.0
                break

        if selection_policy == "signal_strength":
            def signal_rank(item):
                raw_score = item[1].get("signal_strength_atr")
                try:
                    score = float(raw_score)
                except (TypeError, ValueError):
                    score = float("-inf")
                if score != score or score == float("inf") or score == float("-inf"):
                    score = float("-inf")
                return (-score, priority[item[0]], item[0])
            todays = sorted(entries.get(stamp, []), key=signal_rank)
        else:
            todays = sorted(entries.get(stamp, []), key=lambda item: (priority[item[0]], item[0]))
        if active is None and todays:
            symbol, trade, entry_time, exit_time = todays[0]
            active = {"symbol": symbol, "trade": trade,
                      "entry_time": entry_time, "exit_time": exit_time}
            accepted.append({"symbol": symbol, "side": trade["side"],
                             "entry_time": entry_time.isoformat(),
                             "exit_time": exit_time.isoformat()})
            skipped_overlap += max(0, len(todays) - 1)
        elif active is not None:
            skipped_overlap += len(todays)

        marked = realized
        if active is not None:
            symbol = active["symbol"]
            mark = last_close.get(symbol)
            if mark is not None:
                trade = active["trade"]
                side = 1.0 if trade["side"] == "long" else -1.0
                entry = float(trade["entry_price"])
                liquidation = mark * (1 - cost if side > 0 else 1 + cost)
                unrealized = side * (liquidation - entry) / entry
                if trade["side"] == "short":
                    elapsed = max(0.0, (stamp - active["entry_time"]).total_seconds() / 86400.0)
                    unrealized -= elapsed * financing_rate
                marked += unrealized

        equity = 1.0 + marked
        peak = max(peak, equity)
        if equity <= 0:
            realized = -1.0
            bankrupt = True
            bankruptcy_time = stamp.isoformat()
            active = None
            max_dd = 1.0
            break
        if peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak)

    if active is not None and not bankrupt:
        trade = active["trade"]
        net = float(trade["net_return_pct"]) / 100.0
        if trade["side"] == "short":
            charge = (active["exit_time"] - active["entry_time"]).total_seconds() / 86400.0 * financing_rate
            net -= charge
            financing_paid += charge
        realized += net
        equity = 1.0 + realized
        peak = max(peak, equity)
        if equity <= 0:
            realized = -1.0
            bankrupt = True
            bankruptcy_time = active["exit_time"].isoformat()
            max_dd = 1.0
        elif peak > 0:
            max_dd = max(max_dd, (peak - equity) / peak)

    return {
        "trade_count": len(accepted),
        "accepted_trades": accepted,
        "overlap_skipped_trades": skipped_overlap,
        "net_return_pct": round(realized * 100, 4),
        "max_drawdown_pct": round(max_dd * 100, 4),
        "short_financing_cost_pct_points": round(financing_paid * 100, 4),
        "bankrupt": bankrupt,
        "bankruptcy_time": bankruptcy_time,
        "tie_break_order": list(tie_break_order),
        "assumptions": {
            "position_limit": 1,
            "selection": (
                "earliest eligible entry; same-time ties resolved by descending causal ATR-normalized EMA separation, then supplied permutation"
                if selection_policy == "signal_strength"
                else "earliest eligible entry; same-time ties resolved by supplied symbol-priority permutation"
            ),
            "selection_policy": selection_policy,
            "signal_strength_definition": "absolute EMA fast/slow separation divided by trailing 14-bar simple ATR, computed at signal close using past/current closed candles only" if selection_policy == "signal_strength" else None,
            "sizing": "one fixed-notional unleveraged position; additive, not compounded",
            "fee_bps_per_side": fee_bps,
            "slippage_bps_per_side": slippage_bps,
            "short_financing_bps_per_day": short_financing_bps_per_day,
            "mark_to_market": "daily close with estimated adverse liquidation cost",
            "limitations": "Stops at 100% equity loss; no intraday path, liquidity, spread variation, funding-rate history, or exchange-specific borrow availability.",
        },
    }
