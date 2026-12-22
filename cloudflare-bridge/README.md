# HAMRAH Cloudflare bridge

This Worker replaces the temporary Hello World handler at `hamrah-worker-bridge`.
It forwards only the local inference endpoints used by `backend/ai_bridge.py`.

## Architecture

- Render calls the public Worker over HTTPS using the existing `AI_WORKER_TOKEN` bearer header.
- The Worker routes the request through one SQLite-backed Durable Object.
- The Windows relay client initiates an outbound WSS connection to `/relay`; no inbound laptop port is opened.
- For every Render request, the Durable Object sends a fresh nonce to connected relays. The laptop proves possession of the same `HAMRAH_WORKER_TOKEN` using HMAC-SHA256. The token itself is never sent over the WebSocket.
- Only after the proof succeeds does the relay call the local FastAPI worker on `127.0.0.1:8787`. The local worker independently validates its bearer token.
- The Durable Object returns the original HTTP status and response body to Render.

The HMAC challenge avoids adding another shared secret to GitHub or Cloudflare. It relies on the existing secret already shared between Render and the local worker. A client that does not know that token cannot impersonate the relay.

## Routes

- `GET /health`
- `POST /ollama/chat`
- `POST /kronos/forecast`
- `POST /market/select`
- `GET /relay` (WebSocket upgrade only)

Unknown routes and methods are rejected. Request bodies are capped at 1 MB. No exchange, wallet, order-placement, or live-trading route exists.

## Deployment

The isolated workflow `.github/workflows/cloudflare-bridge.yml` deploys this directory only when the `infra/cloudflare-bridge` branch changes. It uses the repository secret `CLOUDFLARE_API_TOKEN` and the non-secret Cloudflare account ID in the workflow.

The Durable Object SQLite migration is declared in `wrangler.jsonc`.

## Local Windows client

`worker/relay_client.py` connects outbound to:

`wss://hamrah-worker-bridge.jakshilton.workers.dev/relay`

It reads the existing `HAMRAH_WORKER_TOKEN` from the worker process environment, which is already loaded from the private `worker/.env` file by `start_windows.ps1`. The startup script launches the relay hidden alongside Uvicorn and stops it when Uvicorn exits.

The laptop must remain powered on, connected to the internet, and running the worker for inference requests to succeed. If it is offline, the bridge returns HTTP 503; it does not fall back to live trading or another execution path.

## Safety

The bridge is inference-only. HAMRAH's Render API remains paper-trading-only and `live_trading` stays false. The bridge does not create or execute trades.
