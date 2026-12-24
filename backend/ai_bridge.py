"""Server-side bridge from Render API to a private HAMRAH inference worker."""
from __future__ import annotations

import os
import secrets

import httpx
from fastapi import HTTPException


def worker_config() -> tuple[str, str]:
    return (
        os.getenv("AI_WORKER_URL", "").strip().rstrip("/"),
        os.getenv("AI_WORKER_TOKEN", "").strip(),
    )


async def worker_health() -> dict:
    base, token = worker_config()
    if not base or not token:
        return {
            "status": "not_configured",
            "ollama": "not_connected",
            "kronos": "not_connected",
            "message": "AI worker URL/token are not configured.",
        }

    # Cloudflare's Durable Object allows 22s for the laptop relay.
    # Keep this probe longer than that, but bounded below Render's request
    # deadline. The dashboard handles manual retries to avoid stacked waits.
    try:
        timeout = httpx.Timeout(26.0, connect=8.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.get(
                base + "/health",
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code in (401, 403):
                return {
                    "status": "auth_error",
                    "ollama": "unknown",
                    "kronos": "unknown",
                    "message": "Worker bridge authentication failed; verify server-side secrets.",
                }
            response.raise_for_status()
            data = response.json()
        data["status"] = "reachable"
        return data
    except httpx.TimeoutException:
        return {
            "status": "unreachable",
            "ollama": "unknown",
            "kronos": "unknown",
            "message": "Worker health check timed out. Confirm the laptop relay is online.",
        }
    except httpx.HTTPStatusError as exc:
        return {
            "status": "unreachable",
            "ollama": "unknown",
            "kronos": "unknown",
            "message": f"Worker bridge returned HTTP {exc.response.status_code}.",
        }
    except (httpx.HTTPError, ValueError):
        return {
            "status": "unreachable",
            "ollama": "unknown",
            "kronos": "unknown",
            "message": "Worker bridge could not be reached or returned invalid health data.",
        }


async def call_worker(path: str, payload: dict) -> dict:
    base, token = worker_config()
    if not base or not token:
        raise HTTPException(503, "AI worker is not configured on the server.")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(150.0, connect=8.0)) as client:
            response = await client.post(
                base + path, json=payload,
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code in (401, 403):
                raise HTTPException(502, "AI worker authentication failed.")
            if response.is_error:
                try:
                    error_payload = response.json()
                except ValueError:
                    error_payload = {}
                worker_detail = (
                    error_payload.get("detail") or error_payload.get("error")
                    or response.text or "No error detail returned"
                )
                raise HTTPException(
                    response.status_code if response.status_code < 500 else 502,
                    f"AI worker HTTP {response.status_code}: {str(worker_detail)[:360]}",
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
