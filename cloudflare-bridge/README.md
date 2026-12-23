# HAMRAH Cloudflare Bridge (isolated deployment)

This directory deploys only the existing `hamrah-worker-bridge` Worker. It does not change the Render API, trading logic, or the existing Cloudflare Tunnel.

## Architecture

Render calls the public Worker over HTTPS using the existing `AI_WORKER_TOKEN` as a Bearer token. The Worker validates that token and forwards only four allowlisted operations through a SQLite-backed Durable Object. The Windows laptop initiates an outbound WSS connection to `/connect`; the relay then calls the local FastAPI worker at `127.0.0.1:8787`. No inbound laptop port or router port-forward is required.

Use two separate credentials:
- `HAMRAH_BRIDGE_AUTH_TOKEN`: must match the existing Render `AI_WORKER_TOKEN`. Store it as a Cloudflare Worker secret with the same name, and in the laptop's `worker/.env`.
- `HAMRAH_WORKER_TOKEN`: keep the existing local Windows worker token unchanged. The relay uses it only when calling `127.0.0.1:8787`.

Do not assume these two values are the same. Never put either secret in source code, a commit, a URL, or a chat message.

Never put the secret in source code, a commit, a URL, or a chat message.

## Safety

- Only `GET /health` and the three existing POST worker endpoints are forwarded.
- Every public request and the laptop relay connection require Bearer authentication.
- The bridge returns 503 while the laptop relay is offline.
- No trading endpoint is exposed by this bridge. Responses preserve `live_trading: false` from the local worker.
- The current Render `AI_WORKER_URL` must not be changed until the relay is deployed, configured, and verified end-to-end.
- The existing Cloudflare Tunnel service must not be removed until the replacement is proven.

## Deployment

GitHub Actions workflow `.github/workflows/cloudflare-bridge.yml` deploys this directory only when manually started. Repository secret `CLOUDFLARE_API_TOKEN` is required. The account ID is a non-secret value in `wrangler.jsonc`.

The Cloudflare API token should be scoped to this existing Worker with the Workers **Editor** role (or the Cloudflare-provided **Edit Cloudflare Workers** template, restricted to the correct account). No zone route permission is needed because this deployment uses the existing workers.dev hostname.

After first deployment, set the Cloudflare Worker runtime secret `HAMRAH_BRIDGE_AUTH_TOKEN` to the same value already configured as Render `AI_WORKER_TOKEN`. This is separate from the Windows `HAMRAH_WORKER_TOKEN`. Do not paste either value into GitHub issues, commits, or chat.

## Windows relay

The relay client is in `worker/cloudflare_relay.py`. It uses the existing `worker/.env` values `HAMRAH_WORKER_TOKEN` and `HAMRAH_BRIDGE_URL`, and calls only localhost. Install its pinned dependency with:

```powershell
.\worker\.venv\Scripts\python.exe -m pip install websockets==14.2
```

Run the relay separately only after the Cloudflare Worker has been deployed and its runtime secret has been set:

```powershell
.\worker\.venv\Scripts\python.exe .\worker\cloudflare_relay.py
```

Keep the existing FastAPI worker running. The relay reconnects automatically after transient network failures.
