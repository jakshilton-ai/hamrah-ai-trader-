"""Outbound authenticated WebSocket relay for the local HAMRAH worker."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

import httpx
import websockets

ROOT = Path(__file__).resolve().parent
BASE_URL = os.getenv("HAMRAH_LOCAL_WORKER_URL", "http://127.0.0.1:8787").rstrip("/")
BRIDGE_URL = os.getenv(
    "HAMRAH_BRIDGE_URL",
    "wss://hamrah-worker-bridge.jakshilton.workers.dev/relay",
)
TOKEN = os.getenv("HAMRAH_WORKER_TOKEN", "")
ALLOWED_PATHS = {"/health", "/ollama/chat", "/kronos/forecast", "/market/select"}

logger = logging.getLogger("hamrah-relay")
logger.setLevel(logging.INFO)
_handler = RotatingFileHandler(ROOT / "relay_client.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
logger.addHandler(_handler)


async def handle_request(websocket, message: dict) -> None:
    request_id = message.get("id")
    path = message.get("path")
    method = message.get("method")
    if not isinstance(request_id, str) or path not in ALLOWED_PATHS:
        return
    if method != ("GET" if path == "/health" else "POST"):
        return

    timeout = 8.0 if path == "/health" else 145.0
    try:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        if method == "POST":
            headers["Content-Type"] = "application/json"
        body = message.get("body", "")
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.request(
                method,
                BASE_URL + path,
                content=body.encode("utf-8") if body else None,
                headers=headers,
            )
        payload = {
            "type": "response",
            "id": request_id,
            "status": response.status_code,
            "content_type": response.headers.get("content-type", "application/json; charset=utf-8"),
            "body": response.text,
        }
    except Exception as exc:
        logger.warning("Local request failed for %s: %s", path, str(exc)[:180])
        payload = {
            "type": "response",
            "id": request_id,
            "status": 502,
            "content_type": "application/json; charset=utf-8",
            "body": json.dumps({"detail": "Local HAMRAH worker request failed."}),
        }

    try:
        await websocket.send(json.dumps(payload, separators=(",", ":")))
    except Exception as exc:
        logger.info("Could not return response to bridge: %s", str(exc)[:120])


async def relay_session() -> None:
    if not TOKEN:
        raise RuntimeError("HAMRAH_WORKER_TOKEN is missing from the worker environment.")
    if not BRIDGE_URL.startswith("wss://"):
        raise RuntimeError("HAMRAH_BRIDGE_URL must use wss://.")
    tasks: set[asyncio.Task] = set()

    async with websockets.connect(
        BRIDGE_URL,
        ping_interval=20,
        ping_timeout=20,
        open_timeout=20,
        close_timeout=10,
        max_size=2_000_000,
    ) as websocket:
        await websocket.send(json.dumps({"type": "hello", "protocol": 1}))
        logger.info("Connected to Cloudflare bridge.")
        async for raw in websocket:
            try:
                message = json.loads(raw)
            except (TypeError, ValueError):
                continue

            if message.get("type") == "challenge":
                nonce = message.get("nonce")
                challenge_id = message.get("id")
                if isinstance(nonce, str) and isinstance(challenge_id, str):
                    proof = hmac.new(TOKEN.encode("utf-8"), nonce.encode("utf-8"), hashlib.sha256).hexdigest()
                    await websocket.send(json.dumps({
                        "type": "challenge_response", "id": challenge_id, "proof": proof
                    }))
            elif message.get("type") == "request":
                task = asyncio.create_task(handle_request(websocket, message))
                tasks.add(task)
                task.add_done_callback(tasks.discard)

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def main() -> None:
    while True:
        try:
            await relay_session()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Bridge disconnected; retrying: %s", str(exc)[:180])
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
