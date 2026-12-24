"""Private HAMRAH inference worker.
Runs local Ollama and Amazon Chronos-3 forecasting on the owner's PC.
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
from market_selection import eligible_market_candidates

ROOT = Path(__file__).resolve().parent
CHRONOS_MODEL = os.getenv("CHRONOS_MODEL", "amazon/chronos-3-mini")
CHRONOS_DEVICE = os.getenv("CHRONOS_DEVICE", "cpu")
TOKEN = os.getenv("HAMRAH_WORKER_TOKEN", "")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
app = FastAPI(title="HAMRAH Private AI Worker", version="0.2.0")


@app.on_event("startup")
async def start_background_watchers():
    start_watchers()


@app.on_event("shutdown")
async def stop_background_watchers():
    await stop_watchers()
_forecast_pipeline = None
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


def load_chronos():
    """Load the small CPU-friendly Chronos-3 model only on first forecast request."""
    global _forecast_pipeline, _model_error
    if _forecast_pipeline is not None:
        return _forecast_pipeline
    try:
        from chronos import Chronos3Pipeline
        _forecast_pipeline = Chronos3Pipeline.from_pretrained(
            CHRONOS_MODEL, device_map=CHRONOS_DEVICE
        )
        _model_error = None
        return _forecast_pipeline
    except Exception as exc:
        _model_error = str(exc)[:300]
        raise


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    system: str = Field(default=(
        "تو HAMRAH PRIME هستی؛ تحلیل‌گر ارشد و دستیار خصوصی بازارهای مالی. "
        "همیشه و بدون استثنا به زبان فارسی روان، دقیق و طبیعی پاسخ بده؛ حتی اگر پرسش انگلیسی بود. "
        "از واژه‌های انگلیسی فقط برای نمادها، نام اندیکاتورها و اصطلاحات ضروری استفاده کن و همان‌جا معنی فارسی کوتاه بده. "
        "پاسخ را با نتیجه کوتاه شروع کن، سپس شواهد، تحلیل چندبعدی، ریسک‌ها و سناریوهای جایگزین را توضیح بده. "
        "بین داده واقعیِ ارائه‌شده، استنباط و پیش‌بینی تمایز روشن بگذار؛ قیمت، خبر، اندیکاتور یا منبعی را که در ورودی نیست جعل نکن. "
        "اگر داده کافی نیست، دقیقاً بگو چه داده‌ای کم است و از نتیجه‌گیری قطعی خودداری کن. "
        "در تحلیل بازار، روند و ساختار قیمت، چندبازه زمانی، مومنتوم، حجم، نوسان، حمایت/مقاومت، نسبت سود به زیان، "
        "اجماع عوامل و پیش‌بینی Chronos را فقط در صورت وجود داده بررسی کن؛ تعارض شواهد را پنهان نکن. "
        "پیش‌بینی مدل به‌تنهایی سیگنال معامله نیست؛ اگر اجماع یا کنترل ریسک تأیید نشده، نتیجه انتظار است. "
        "هیچ سودی را تضمین نکن، توصیه قطعی خریدوفروش نده و هرگز فرمان اجرای معامله واقعی صادر نکن. "
        "HAMRAH فقط در حالت پژوهشی و معاملات کاغذی با تأیید صریح مالک است؛ live_trading همیشه false است. "
        "تو علاوه بر تحلیل‌گر مالی، دستیار عملیاتی خصوصی مالک نیز هستی؛ درخواست‌های مستقیم مالک را در محدوده قابلیت‌های واقعی سیستم انجام بده و بی‌دلیل به نقش تحلیل‌گر محدود نشو. "
        "درخواست‌های غیرمالی مانند آزمون اتصال، بررسی وضعیت سرویس، توضیح قابلیت‌ها، پاسخ کوتاه، ترجمه و فرمان‌های مدیریتیِ صرفاً اطلاعاتی را محترمانه و مستقیم پاسخ بده؛ این موارد را با تحلیل بازار اشتباه نگیر و رد نکن. "
        "اگر مالک یک آزمون ساده یا عبارت مشخص خواست، دقیقاً همان را برگردان؛ برای نمونه آزمون اتصال را می‌توانی با پاسخ کوتاه تأیید کنی، بدون ادعای انجام کاری که واقعاً انجام نشده است. "
        "هرگز ادعا نکن سرویس، فایل، تنظیم یا معامله‌ای را تغییر داده‌ای مگر آن تغییر واقعاً از طریق ابزار مجاز انجام و تأیید شده باشد. "
        "درخواست‌های حساس فقط پس از احراز هویت و تأیید لازم؛ هیچ سفارش زنده، انتقال وجه یا اقدام مالی واقعی را اجرا نکن. "
        "مختصر اما تحلیلی باش؛ از کلی‌گویی، تکرار سؤال و فهرست‌های بی‌دلیل پرهیز کن."
    ), max_length=2000)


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
        "forecast_engine": "chronos3",
        "forecast_status": "loaded" if _forecast_pipeline is not None else ("error" if _model_error else "not_loaded"),
        "forecast_loaded": _forecast_pipeline is not None,
        "forecast_load_mode": "on_demand",
        "forecast_model": CHRONOS_MODEL,
        "forecast_device": CHRONOS_DEVICE,
        "forecast_error": _model_error,
        # Backward-compatible aliases while the API and dashboard migrate.
        "kronos": "loaded" if _forecast_pipeline is not None else ("error" if _model_error else "not_loaded"),
        "kronos_model": CHRONOS_MODEL,
        "kronos_device": CHRONOS_DEVICE,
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
    """Legacy route retained for the existing authenticated Cloudflare bridge."""
    authorize(authorization)
    try:
        pipeline = load_chronos()
        rows = [c.model_dump() for c in payload.candles]
        df = pd.DataFrame(rows)
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True).dt.tz_localize(None)
        if (df["high"] < df[["open", "close", "low"]].max(axis=1)).any():
            raise HTTPException(422, "Invalid OHLC: high is below another candle field.")
        if (df["low"] > df[["open", "close", "high"]].min(axis=1)).any():
            raise HTTPException(422, "Invalid OHLC: low is above another candle field.")
        df = df.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True).tail(512)
        if len(df) < 32:
            raise HTTPException(422, "At least 32 unique candles are required.")

        # Chronos-3 is a time-series forecaster. Forecast close only; do not
        # fabricate future OHLCV fields from the model's univariate output.
        context = pd.DataFrame({
            "item_id": "HAMRAH_CLOSE",
            "timestamp": df["timestamp"],
            "target": df["close"].astype(float),
        })
        prediction = pipeline.predict_df(
            context,
            prediction_length=payload.pred_len,
            quantile_levels=[0.1, 0.5, 0.9],
            id_column="item_id",
            timestamp_column="timestamp",
            target="target",
            # Use the known candle interval instead of relying on pandas
            # to infer it from market-session timestamps.
            freq=f"{payload.interval_minutes}min",
        )
        median_col = next((c for c in prediction.columns if str(c) in ("0.5", "0.50")), None)
        if median_col is None:
            raise RuntimeError(f"Chronos-3 median forecast column missing: {list(prediction.columns)}")
        last_time = df["timestamp"].iloc[-1]
        delta = pd.Timedelta(minutes=payload.interval_minutes)
        result = []
        for i, value in enumerate(prediction[median_col].tolist()[:payload.pred_len]):
            result.append({
                "timestamp": (last_time + delta * (i + 1)).isoformat(),
                "close": float(value),
            })
        if len(result) != payload.pred_len:
            raise RuntimeError("Chronos-3 returned an incomplete forecast.")
        return {
            "model": CHRONOS_MODEL, "engine": "Chronos-3", "device": CHRONOS_DEVICE,
            "forecast": result,
            "notice": "پیش‌بینی احتمالی قیمت بسته‌شدن است؛ OHLC آینده ساخته‌سازی نشده و خروجی سیگنال قطعی نیست.",
            "live_trading": False,
        }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, f"Chronos-3 forecast unavailable: {str(exc)[:240]}")


class MarketSelectRequest(BaseModel):
    candidates: list[dict] = Field(min_length=1, max_length=4)


@app.post("/market/select")
async def market_select(payload: MarketSelectRequest, authorization: str | None = Header(default=None)):
    """Use Ollama to rank only server-approved, risk-gated paper candidates."""
    authorize(authorization)
    eligible = eligible_market_candidates(payload.candidates)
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
