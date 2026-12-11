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
- `GET /api/paper/trades`
- `POST /api/paper/trades`
- `POST /api/paper/trades/{id}/close`

## Safety and limitations
- There are deliberately no exchange order, withdrawal, deposit or credential endpoints.
- Paper trades require a stop-loss and are rejected if calculated risk exceeds the configured cap.
- Default risk cap is 1% of the supplied simulated balance.
- Public data providers can rate-limit, block requests or change their APIs. Every quote includes source, status and timestamp; unavailable data is not replaced with invented prices.
- This is not a 24/7 guarantee. Hosting, persistent storage, network access and uptime monitoring must be configured separately. On hosts without a persistent disk, SQLite data may be lost on redeploy/restart.
- Fees, spread, slippage, funding, taxes and exchange-specific contract rules are not yet modeled.
- Live trading remains disabled.


## Multi-agent research layer
- `POST /api/strategy/analyze` includes an eight-agent deterministic consensus report.
- Agents are rule-based specialist evaluators, not separate LLMs.
- A failed consensus or risk gate changes the signal to `wait` and disables tradability.
- Run tests with `python -m unittest discover -s tests -v` from this directory.
