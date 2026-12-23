"""Server-side bridge from Render API to a private HAMRAH inference worker."""
from __future__ import annotations

import asyncio
import os
import secrets
import httpx
from fastapi import HTTPException


def worker_config() -> tuple[str, str]:
    return (os.getenv("AI_WORKER_URL", "").rstrip("/"),
            os.getenv("AI_WORKER_TOKEN", ""))


async def worker_health() -> dict:
    base, token = worker_config()
    if not base or not token:
        return {"status": "not_configured", "ollama": "not_connected",
                "kronos": "not_connected", "message": "AI worker URL/token are not configured."}

    last_error: Exception | None = None
    # Cloudflare quick origin wake-ups can briefly return 502/504. Retry once
    # before reporting the worker as unavailable to the dashboard.
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(12.0, connect=8.0)
            ) as client:
                response = await client.get(
                    base + "/health",
                    headers={"Authorization": f"Bearer {token}"}
                )
                if response.status_code in (401, 403):
                    response.raise_for_status()
                if response.status_code >= 500 and attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                response.raise_for_status()
                data = response.json()
            data["status"] = "reachable"
            return data
        except Exception as exc:
            last_error = exc
            if attempt == 0:
                await asyncio.sleep(1.0)

    return {"status": "unreachable", "ollama": "unknown", "kronos": "unknown",
            "message": str(last_error or "Worker health check failed")[:180]}


async def call_worker(path: str, payload: dict) -> dict:
    base, token = worker_config()
    if not base or not token:
        raise HTTPException(503, "AI worker is not configured on the server.")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(150.0, connect=8.0)) as client:
            response = await client.post(base + path, json=payload,
                                         headers={"Authorization": f"Bearer {token}"})
            if response.status_code in (401, 403):
                raise HTTPException(502, "AI worker authentication failed.")
            if response.is_error:
                try:
                    error_payload = response.json()
                except ValueError:
                    error_payload = {}
                worker_detail = (error_payload.get("detail") or error_payload.get("error")
                                 or response.text or "No error detail returned")
                raise HTTPException(
                    response.status_code if response.status_code < 500 else 502,
                    f"AI worker HTTP {response.status_code}: {str(worker_detail)[:360]}"
                )
            return response.json()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(502, f"AI worker request failed: {str(exc)[:180]}")


def authorize_dashboard(supplied: str | None) -> None:
    expected = os.getenv("AI_DASHBOARD_TOKEN", "").strip()
    provided = (supplied or "").strip()
    if not expected:
        raise HTTPException(503, "AI dashboard access token is not configured on the server.")
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(401, "Invalid AI dashboard token.")
