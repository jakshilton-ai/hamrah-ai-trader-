"""Outbound authenticated WebSocket relay for the HAMRAH Cloudflare bridge."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
from pathlib import Path
from typing import Any

import httpx
from websockets.asyncio.client import connect

LOG = logging.getLogger("hamrah.cloudflare_relay")


def load_worker_env() -> None:
    """Load worker/.env without printing secrets; process environment wins."""
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if key and key not in os.environ:
            os.environ[key] = value


load_worker_env()
BRIDGE_URL = os.getenv("HAMRAH_BRIDGE_URL", "https://hamrah-worker-bridge.jakshilton.workers.dev").rstrip("/")
LOCAL_TOKEN = os.getenv("HAMRAH_WORKER_TOKEN", "")
BRIDGE_TOKEN = os.getenv("HAMRAH_BRIDGE_AUTH_TOKEN", "")
LOCAL_URL = os.getenv("HAMRAH_LOCAL_WORKER_URL", "http://127.0.0.1:8787").rstrip("/")
ALLOWED = {
    "/health": "GET",
    "/ollama/chat": "POST",
    "/kronos/forecast": "POST",
    "/market/select": "POST",
}


def websocket_url() -> str:
    if BRIDGE_URL.startswith("https://"):
        return "wss://" + BRIDGE_URL[8:] + "/connect"
    if BRIDGE_URL.startswith("http://"):
        return "ws://" + BRIDGE_URL[7:] + "/connect"
    raise ValueError("HAMRAH_BRIDGE_URL must start with https:// or http://")


async def send_packet(ws, send_lock: asyncio.Lock, packet: dict[str, Any]) -> None:
    """Serialize WebSocket writes; concurrent sends can close the relay."""
    message = json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
    async with send_lock:
        await ws.send(message)


async def handle_packet(packet: dict[str, Any], client: httpx.AsyncClient, ws, send_lock: asyncio.Lock) -> None:
    request_id = packet.get("id")
    path = packet.get("path")
    method = packet.get("method")
    if packet.get("type") != "request" or not isinstance(request_id, str):
        return
    if path not in ALLOWED or ALLOWED[path] != method:
        await send_packet(ws, send_lock, {
            "type": "response", "id": request_id, "status": 400,
            "body": {"error": "Relay rejected unsupported operation", "live_trading": False},
        })
        return
    try:
        response = await client.request(
            method, LOCAL_URL + path,
            json=packet.get("payload") if method == "POST" else None,
            headers={"Authorization": f"Bearer {LOCAL_TOKEN}"},
        )
        try:
            body = response.json()
        except ValueError:
            body = {"detail": response.text[:2000]}
        if response.status_code == 422:
            LOG.warning("Local worker validation failed for %s: %s", path, str(body)[:1200])
        result = {"type": "response", "id": request_id, "status": response.status_code, "body": body}
    except Exception as exc:
        LOG.warning("Local worker request failed: %s", type(exc).__name__)
        result = {
            "type": "response", "id": request_id, "status": 502,
            "body": {"error": "Local HAMRAH worker request failed", "live_trading": False},
        }
    await send_packet(ws, send_lock, result)


async def heartbeat_loop(
    ws, send_lock: asyncio.Lock, heartbeat_ack: asyncio.Event
) -> None:
    """Send heartbeats and require an acknowledgement from the Durable Object."""
    while True:
        await asyncio.sleep(15)
        heartbeat_ack.clear()
        try:
            await send_packet(
                ws, send_lock,
                {"type": "heartbeat", "at": int(asyncio.get_running_loop().time())},
            )
            await asyncio.wait_for(heartbeat_ack.wait(), timeout=10)
        except Exception:
            try:
                await ws.close(code=1011, reason="Relay heartbeat acknowledgement failed")
            finally:
                raise


async def run_connection() -> None:
    headers = {"Authorization": f"Bearer {BRIDGE_TOKEN}"}
    timeout = httpx.Timeout(155.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
        async with connect(
            websocket_url(), additional_headers=headers,
            ping_interval=20, ping_timeout=20, close_timeout=5,
            max_size=16 * 1024 * 1024,
        ) as ws:
            LOG.info("Connected to HAMRAH Cloudflare bridge")
            active: set[asyncio.Task] = set()
            send_lock = asyncio.Lock()
            heartbeat_ack = asyncio.Event()
            heartbeat_task = asyncio.create_task(
                heartbeat_loop(ws, send_lock, heartbeat_ack)
            )

            def task_done(task: asyncio.Task) -> None:
                active.discard(task)
                try:
                    task.result()
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    LOG.warning("Relay request task failed: %s", type(exc).__name__)

            try:
                async for raw in ws:
                    try:
                        packet = json.loads(raw)
                        if isinstance(packet, dict):
                            if packet.get("type") == "heartbeat_ack":
                                heartbeat_ack.set()
                            elif packet.get("type") == "request":
                                task = asyncio.create_task(
                                    handle_packet(packet, client, ws, send_lock)
                                )
                                active.add(task)
                                task.add_done_callback(task_done)
                    except (json.JSONDecodeError, TypeError):
                        LOG.warning("Ignored malformed bridge packet")
            finally:
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
                for task in active:
                    task.cancel()
                if active:
                    await asyncio.gather(*active, return_exceptions=True)


async def main() -> None:
    if not LOCAL_TOKEN:
        raise SystemExit("HAMRAH_WORKER_TOKEN is missing from worker/.env")
    if not BRIDGE_TOKEN:
        raise SystemExit("HAMRAH_BRIDGE_AUTH_TOKEN is missing from worker/.env")
    delay = 3
    while True:
        try:
            await run_connection()
            delay = 3
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            detail = ""
            if isinstance(exc, Exception):
                code = getattr(exc, "code", None)
                reason = getattr(exc, "reason", None)
                if code is not None or reason:
                    detail = f" (code={code}, reason={str(reason)[:160]})"
            LOG.warning("Bridge disconnected (%s)%s; retrying in %ss", type(exc).__name__, detail, delay)
            await asyncio.sleep(delay + random.random())
            delay = min(delay * 2, 20)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
