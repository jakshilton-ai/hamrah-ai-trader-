"""Private HAMRAH inference worker.
Run on the Windows PC that owns the local Ollama and Kronos models.
Expose only through a private tunnel; never port-forward this service openly.
"""
from __future__ import annotations

import os
import asyncio
import secrets
import sys
from pathlib import Path
from typing import Literal

import httpx
import pandas as pd
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from market_watchers import start_watchers, stop_watchers, watcher_status

ROOT = Path(__file__).resolve().parent
KRONOS_REPO = Path(os.getenv("KRONOS_REPO", str(ROOT / "vendor" / "Kronos")))
if not KRONOS_REPO.is_absolute():
    KRONOS_REPO = ROOT / KRONOS_REPO
TOKEN = os.getenv("HAMRAH_WORKER_TOKEN", "")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
KRONOS_TOKENIZER = os.getenv("KRONOS_TOKENIZER", "NeoQuasar/Kronos-Tokenizer-base")
KRONOS_MODEL = os.getenv("KRONOS_MODEL", "NeoQuasar/Kronos-small")
KRONOS_DEVICE = os.getenv("KRONOS_DEVICE", "cpu")
app = FastAPI(title="HAMRAH Private AI Worker", version="0.2.0")


@app.on_event("startup")
async def start_background_watchers():
    start_watchers()


@app.on_event("shutdown")
async def stop_background_watchers():
    await stop_watchers()
_predictor = None
_model_error: str | None = None


def authorize(authorization: str | None) -> None:
    if not TOKEN:
        raise HTTPException(503, "HAMRAH_WORKER_TOKEN is not configured.")
    supplied = authorization.removeprefix("Bearer ").strip() if authorization else ""
    if not secrets.compare_digest(supplied, TOKEN):
        raise HTTPException(401, "Unauthorized")


async def ollama_tags() -> dict:
    async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
        response = await client.get(f"{OLLAMA_URL}/api/tags")
        response.raise_for_status()
        return response.json()


def load_kronos():
    global _predictor, _model_error
    if _predictor is not None:
        return _predictor
    try:
        if not KRONOS_REPO.exists():
            raise RuntimeError(f"Kronos source not found at {KRONOS_REPO}. Run setup_windows.ps1 first.")
        sys.path.insert(0, str(KRONOS_REPO))
        from model import Kronos, KronosPredictor, KronosTokenizer
        tokenizer = KronosTokenizer.from_pretrained(KRONOS_TOKENIZER)
        model = Kronos.from_pretrained(KRONOS_MODEL)
        _predictor = KronosPredictor(model, tokenizer, device=KRONOS_DEVICE, max_context=512)
        _model_error = None
        return _predictor
    except Exception as exc:
        _model_error = str(exc)[:300]
        raise


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    system: str = Field(default="You are HAMRAH AI TRADER's research assistant. Explain uncertainty. Never promise profit or issue trade instructions as certainty.", max_length=2000)


class Candle(BaseModel):
    timestamp: str
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)
    volume: float = Field(default=0, ge=0)


class ForecastRequest(BaseModel):
    candles: list[Candle] = Field(min_length=32, max_length=512)
    pred_len: int = Field(default=12, ge=1, le=48)
    interval_minutes: int = Field(default=60, ge=1, le=1440)
    sample_count: int = Field(default=1, ge=1, le=3)


@app.get("/health")
async def health(authorization: str | None = Header(default=None)):
    authorize(authorization)
    ollama = "unavailable"
    ollama_models = []
    try:
        tags = await ollama_tags()
        ollama = "connected"
        ollama_models = [m.get("name") for m in tags.get("models", [])]
    except Exception:
        pass
    return {
        "status": "ok",
        "worker_token_configured": bool(TOKEN),
        "ollama": ollama,
        "ollama_url": "local",
        "ollama_model": OLLAMA_MODEL,
        "ollama_models": ollama_models,
        "kronos": "loaded" if _predictor is not None else ("error" if _model_error else "not_loaded"),
        "kronos_model": KRONOS_MODEL,
        "kronos_device": KRONOS_DEVICE,
        "kronos_error": _model_error,
        "watchers": watcher_status(),
        "live_trading": False
    }


@app.post("/ollama/chat")
async def chat(payload: ChatRequest, authorization: str | None = Header(default=None)):
    authorize(authorization)
    body = {"model": OLLAMA_MODEL, "stream": False, "messages": [
        {"role": "system", "content": payload.system},
        {"role": "user", "content": payload.message}
    ], "options": {"temperature": 0.2}}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=5.0), trust_env=False) as client:
            response = await client.post(f"{OLLAMA_URL}/api/chat", json=body)
            response.raise_for_status()
            data = response.json()
        return {"model": data.get("model", OLLAMA_MODEL),
                "response": data.get("message", {}).get("content", ""),
                "done": data.get("done", False), "live_trading": False}
    except Exception as exc:
        raise HTTPException(502, f"Ollama unavailable: {str(exc)[:200]}")


@app.post("/kronos/forecast")
async def forecast(payload: ForecastRequest, authorization: str | None = Header(default=None)):
    authorize(authorization)
    try:
        predictor = load_kronos()
        rows = [c.model_dump() for c in payload.candles]
        df = pd.DataFrame(rows)
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True).dt.tz_localize(None)
        if (df["high"] < df[["open", "close", "low"]].max(axis=1)).any():
            raise HTTPException(422, "Invalid OHLC: high is below another candle field.")
        if (df["low"] > df[["open", "close", "high"]].min(axis=1)).any():
            raise HTTPException(422, "Invalid OHLC: low is above another candle field.")
        df = df.rename(columns={"timestamp": "timestamps"})
        df = df.sort_values("timestamps").drop_duplicates("timestamps").reset_index(drop=True)
        if len(df) < 32:
            raise HTTPException(422, "At least 32 unique candles are required.")
        x_df = df[["open", "high", "low", "close", "volume"]].tail(512).reset_index(drop=True)
        x_timestamp = df["timestamps"].tail(512).reset_index(drop=True)
        last_time = x_timestamp.iloc[-1]
        delta = pd.Timedelta(minutes=payload.interval_minutes)
        y_timestamp = pd.Series([last_time + delta * (i + 1) for i in range(payload.pred_len)])
        pred = predictor.predict(df=x_df, x_timestamp=x_timestamp, y_timestamp=y_timestamp,
                                 pred_len=payload.pred_len, T=1.0, top_p=0.9,
                                 sample_count=payload.sample_count)
        result = []
        for stamp, row in pred.iterrows():
            result.append({"timestamp": str(stamp), **{k: float(v) for k, v in row.items()
                                                       if k in ["open", "high", "low", "close", "volume"]}})
        return {"model": KRONOS_MODEL, "device": KRONOS_DEVICE,
                "forecast": result, "notice": "مدل پیش‌بینی قطعی قیمت نمی‌دهد؛ خروجی صرفاً پژوهشی است.",
                "live_trading": False}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, f"Kronos forecast unavailable: {str(exc)[:240]}")


class MarketSelectRequest(BaseModel):
    candidates: list[dict] = Field(min_length=1, max_length=4)


@app.post("/market/select")
async def market_select(payload: MarketSelectRequest, authorization: str | None = Header(default=None)):
    """Use Ollama to rank only server-approved, risk-gated paper candidates."""
    authorize(authorization)
    eligible = [c for c in payload.candidates if c.get("tradable") is True
                and c.get("signal") in ("long", "short")
                and c.get("scan_symbol")]
    if not eligible:
        return {"mode": "ollama_ai", "selected_symbol": None, "ranking": [],
                "summary": "هیچ گزینه‌ای از دروازه ریسک عبور نکرده است.",
                "live_trading": False}
    compact = []
    for c in eligible:
        compact.append({
            "symbol": c.get("scan_symbol"), "market": c.get("market"),
            "side": c.get("side"), "confidence": c.get("confidence"),
            "risk_reward": c.get("risk_reward"),
            "consensus": c.get("multi_agent", {}).get("consensus"),
            "risk_gate": c.get("multi_agent", {}).get("risk_gate"),
            "indicators": c.get("indicators"), "kronos": c.get("kronos"),
        })
    system = (
        "You are HAMRAH's cautious market-selection analyst. Compare only supplied eligible candidates. "
        "Do not invent symbols, prices, signals, indicators, forecasts, or setups. Do not change side, "
        "stop loss, take profit, size, or risk. Prefer agreement between technical evidence, specialist "
        "consensus, and Kronos when a real Kronos forecast is present. Penalize uncertainty, weak volume, "
        "extreme RSI, and disagreement. If none is convincingly better, return selected_symbol null. "
        "Return ONLY valid JSON with keys selected_symbol, ranking, summary. ranking is an array of "
        "{symbol, score, reason}; score is 0..100. Use only supplied symbols."
    )
    prompt = "Rank these risk-gated candidates for research/paper trading. Candidates:\\n" + __import__("json").dumps(compact, ensure_ascii=False)
    body = {"model": OLLAMA_MODEL, "stream": False, "format": "json",
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": prompt}],
            "options": {"temperature": 0.1}}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(90.0, connect=5.0), trust_env=False) as client:
            response = await client.post(f"{OLLAMA_URL}/api/chat", json=body)
            response.raise_for_status()
            raw = response.json().get("message", {}).get("content", "")
        import json
        parsed = json.loads(raw)
        allowed = {c["scan_symbol"] for c in eligible}
        selected = parsed.get("selected_symbol")
        if selected not in allowed:
            selected = None
        ranking = []
        for item in parsed.get("ranking", []):
            symbol = item.get("symbol")
            if symbol not in allowed:
                continue
            try:
                score = max(0, min(100, float(item.get("score", 0))))
            except (TypeError, ValueError):
                score = 0
            ranking.append({"symbol": symbol, "score": score,
                            "reason": str(item.get("reason", ""))[:400]})
        if selected and not any(x["symbol"] == selected for x in ranking):
            ranking.insert(0, {"symbol": selected, "score": 50,
                               "reason": "انتخاب مدل؛ توضیح رتبه‌بندی موجود نیست."})
        return {"mode": "ollama_ai", "model": OLLAMA_MODEL,
                "selected_symbol": selected, "ranking": ranking[:4],
                "summary": str(parsed.get("summary", ""))[:600],
                "eligible_count": len(eligible), "live_trading": False}
    except Exception as exc:
        raise HTTPException(503, f"Ollama market selector unavailable: {str(exc)[:200]}")
