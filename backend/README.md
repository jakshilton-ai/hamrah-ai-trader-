# HAMRAH AI TRADER API — foundation 0.2

This API adds public market snapshots, deterministic risk checks and simulated paper trades.

## Run locally
```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload
```

Open `/docs` for the API schema and `/api/health` for the health check.

## Endpoints
- `GET /api/health`
- `GET /api/markets` — BTC, ETH, XAU/USD and EUR/USD public snapshots
- `GET /api/risk/config`
- `POST /api/risk/check`
- `POST /api/research/backtest` — owner-authenticated EMA crossover research backtest; requires valid, fresh candle data and reports modeled fees/slippage, return, win rate, profit factor, expectancy and drawdown.
- `GET /api/paper/trades`
- `POST /api/paper/trades`
- `POST /api/paper/trades/{id}/close`

## Safety and limitations
- There are deliberately no exchange order, withdrawal, deposit or credential endpoints.
- Paper trades require a stop-loss and are rejected if calculated risk exceeds the configured cap.
- Default risk cap is 1% of the supplied simulated balance.
- Public data providers can rate-limit, block requests or change their APIs. Every quote includes source, status and timestamp; unavailable data is not replaced with invented prices.
- This is not a 24/7 guarantee. Hosting, persistent storage, network access and uptime monitoring must be configured separately. On hosts without a persistent disk, SQLite data may be lost on redeploy/restart.
- Historical EMA research backtests model configurable per-side fees and slippage, but do not yet model spread, funding, taxes, latency or exchange-specific contract rules. Paper-trade PnL still does not deduct fees or slippage.
- Live trading remains disabled.


## Multi-agent research layer
- `POST /api/strategy/analyze` includes an eight-agent deterministic consensus report.
- Agents are rule-based specialist evaluators, not separate LLMs.
- A failed consensus or risk gate changes the signal to `wait` and disables tradability.
- Run tests with `python -m unittest discover -s tests -v` from this directory.


## Historical research backtest
- The backtest evaluates EMA direction at candle close and enters at the next candle open to avoid same-bar look-ahead fills.
- One unleveraged position is simulated at a time. Per-side fee and slippage assumptions are applied adversely to entry and exit prices.
- Backtest requests are owner-authenticated and never create paper trades or exchange orders.
- The default endpoint is research-only and is not the same as the live strategy signal engine; validate it out-of-sample before using its results to inform decisions.
