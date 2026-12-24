# HAMRAH market scope

## Active release: cryptocurrency only

The current release exposes only cryptocurrency markets:
- Live quotes and multi-chart cards: BTC, ETH, SOL, XRP, DOGE, LTC (Kraken).
- Primary strategy scan and background OHLC watcher: BTC and ETH, to keep the local worker lightweight.
- Strategy, backtest, candle, and paper-trade API schemas reject Gold/Forex instruments.
- Paper trading remains simulated, owner-authenticated, approval-gated, limited to one open trade, and capped by the existing risk configuration. Live trading remains disabled.

## Parked for later reactivation

Gold, silver, and Forex provider functions, historical candle adapters, and prior market-specific logic remain in the repository. They are intentionally not exposed by the current market quote endpoint, candle API, strategy/backtest request schemas, paper-trade schema, worker watcher, or dashboard controls.

Reactivation should be done through a reviewed change that restores API allowlists, market-specific sizing/precision, verified data quality, tests, and dashboard controls together. Do not simply re-enable a UI selector.
