# Execution-quality research diagnostics

## Scope

`backend/execution_quality.py` is a dependency-free, read-only calculator for a
single timestamped level-2 order-book snapshot. It does not connect to an
exchange, collect history, submit orders, create paper trades, or influence
signals. The result deliberately sets `usable_for_execution_decision=false`.

## Measurements

- Best bid/ask, midpoint and quoted spread in quote currency and basis points.
- Visible bid/ask depth inside a configurable band around the midpoint.
- Depth imbalance: (bid depth - ask depth) / total depth.
- Hypothetical buy/sell VWAP and price slippage for quote-currency notionals.
- Explicit one-way fee estimate when a fee rate is supplied.
- Snapshot age and an optional funding-rate field. Funding is not folded into
  immediate execution cost because holding time and position direction are not
  known.

## Interpretation and limitations

A snapshot is not historical evidence and does not guarantee a fill. Visible
liquidity can disappear, hidden liquidity is omitted, and market impact beyond
the displayed levels is unknown. If requested notional exceeds visible depth,
that side's estimate is null and the report is blocked. Stale, future-dated,
crossed, malformed or incorrectly sorted books are rejected or blocked.

Fees must be supplied from the applicable venue/account tier. Funding must be
supplied from a timestamped venue observation. Neither is guessed or fetched
by this module. A complete execution study still needs repeated timestamped
snapshots, venue-specific fee schedules, funding history, and observed paper
fill-vs-mid comparisons. No current market values are embedded in tests.

## Validation

Run from the repository root:

```powershell
Push-Location .\backend
..\worker\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_execution_quality.py" -v
Pop-Location
```

This research module is intentionally separate from the signal, paper-trading,
and live-trading paths.
