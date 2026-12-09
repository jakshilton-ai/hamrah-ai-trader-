"""HAMRAH AI TRADER API — safe market-data and paper-trading foundation.
No exchange order endpoints exist in this version.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Header
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from ai_bridge import worker_health, call_worker, authorize_dashboard

APP_VERSION = "0.2.0"
DB_PATH = os.getenv("DATABASE_PATH", str(Path(__file__).with_name("hamrah.db")))
MAX_RISK_PCT = float(os.getenv("MAX_RISK_PCT", "1.0"))
CORS_ORIGINS = [x.strip() for x in os.getenv(
    "CORS_ORIGINS",
    "https://jakshilton-ai.github.io,http://localhost:8000,http://127.0.0.1:8000"
).split(",") if x.strip()]

app = FastAPI(title="HAMRAH AI TRADER API", version=APP_VERSION,
              description="Market data and simulated paper trading only. No live order execution.")
app.add_middleware(
    CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Content-Type"]
)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                market TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
                entry REAL NOT NULL, stop_loss REAL NOT NULL, size REAL NOT NULL,
                risk_amount REAL NOT NULL, status TEXT NOT NULL DEFAULT 'OPEN',
                exit_price REAL, pnl REAL, created_at TEXT NOT NULL, closed_at TEXT,
                take_profit REAL, auto_manage INTEGER NOT NULL DEFAULT 1,
                exit_reason TEXT, strategy TEXT
            )
        """)
        columns = {row["name"] for row in con.execute("PRAGMA table_info(paper_trades)")}
        for name, definition in (
            ("take_profit", "REAL"),
            ("auto_manage", "INTEGER NOT NULL DEFAULT 1"),
            ("exit_reason", "TEXT"),
            ("strategy", "TEXT"),
        ):
            if name not in columns:
                con.execute(f"ALTER TABLE paper_trades ADD COLUMN {name} {definition}")


@app.on_event("startup")
def startup() -> None:
    init_db()


async def get_json(client: httpx.AsyncClient, url: str) -> dict:
    response = await client.get(url)
    response.raise_for_status()
    return response.json()


KRAKEN_PAIRS = {"BTCUSD": "XBTUSD", "ETHUSD": "ETHUSD"}

async def crypto_price(client: httpx.AsyncClient, symbol: str) -> dict:
    pair = KRAKEN_PAIRS[symbol]
    response = await client.get("https://api.kraken.com/0/public/Ticker", params={"pair": pair})
    response.raise_for_status()
    payload = response.json()
    if payload.get("error"):
        raise ValueError("; ".join(payload["error"]))
    result = payload.get("result", {})
    ticker = next((value for key, value in result.items() if key != "last"), None)
    if not ticker or not ticker.get("c"):
        raise ValueError("Kraken returned no ticker data")
    return {"price": float(ticker["c"][0]), "quote": "USD", "source": "Kraken public market data"}


async def gold_price(client: httpx.AsyncClient) -> dict:
    data = await get_json(client, "https://api.gold-api.com/price/XAU")
    return {"price": float(data["price"]), "quote": "USD/oz", "source": "Gold-API"}


async def forex_price(client: httpx.AsyncClient) -> dict:
    data = await get_json(client, "https://open.er-api.com/v6/latest/USD")
    if data.get("result") != "success" or not data.get("rates", {}).get("EUR"):
        raise ValueError("Forex provider returned no EUR rate")
    return {"price": 1.0 / float(data["rates"]["EUR"]), "quote": "USD per EUR",
            "source": "ExchangeRate-API (derived from USD base)"}


async def market_item(client: httpx.AsyncClient, market: str, symbol: str, getter) -> dict:
    try:
        data = await getter(client)
        return {"market": market, "symbol": symbol, **data,
                "status": "live", "updated_at": now_iso(), "error": None}
    except Exception as exc:
        return {"market": market, "symbol": symbol, "price": None, "quote": None,
                "source": None, "status": "unavailable", "updated_at": now_iso(),
                "error": str(exc)[:180]}


class RiskRequest(BaseModel):
    balance: float = Field(gt=0)
    entry: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    size: float = Field(gt=0)
    max_risk_pct: float = Field(default=MAX_RISK_PCT, gt=0, le=5)


class PaperTradeRequest(RiskRequest):
    market: Literal["Crypto", "Gold", "Forex"]
    symbol: str = Field(min_length=2, max_length=20)
    side: Literal["long", "short"]
    take_profit: float | None = Field(default=None, gt=0)
    auto_manage: bool = True
    strategy: str | None = Field(default=None, max_length=80)


class CloseTradeRequest(BaseModel):
    exit_price: float = Field(gt=0)
    reason: str = Field(default="manual", max_length=80)


class StrategyRequest(BaseModel):
    symbol: Literal["BTCUSD", "ETHUSD"] = "BTCUSD"
    interval: Literal["15m", "1h", "4h", "1d"] = "1h"
    balance: float = Field(default=10000, gt=0)
    max_risk_pct: float = Field(default=1.0, gt=0, le=1)


def assess_risk(data: RiskRequest) -> dict:
    if data.entry == data.stop_loss:
        raise HTTPException(422, "قیمت ورود و حد ضرر نباید برابر باشند.")
    risk_per_unit = abs(data.entry - data.stop_loss)
    risk_amount = risk_per_unit * data.size
    risk_pct = risk_amount / data.balance * 100
    max_amount = data.balance * data.max_risk_pct / 100
    allowed_size = max_amount / risk_per_unit
    return {
        "approved": risk_pct <= data.max_risk_pct,
        "risk_amount": round(risk_amount, 8),
        "risk_pct": round(risk_pct, 4),
        "max_risk_amount": round(max_amount, 8),
        "max_allowed_size": round(allowed_size, 8),
        "limit_pct": data.max_risk_pct,
        "message": "ریسک در محدوده مجاز است." if risk_pct <= data.max_risk_pct
                   else "حجم معامله از سقف ریسک مجاز بیشتر است."
    }


@app.get("/")
def root():
    return {"name": "HAMRAH AI TRADER", "version": APP_VERSION,
            "mode": "paper-trading-only", "live_execution": False}


@app.get("/api/health")
def health():
    return {"status": "ok", "version": APP_VERSION, "timestamp": now_iso(),
            "live_trading": False, "database": "sqlite"}


@app.get("/api/markets")
async def markets():
    timeout = httpx.Timeout(8.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        jobs = [
            market_item(client, "Crypto", "BTC/USD", lambda c: crypto_price(c, "BTCUSD")),
            market_item(client, "Crypto", "ETH/USD", lambda c: crypto_price(c, "ETHUSD")),
            market_item(client, "Gold", "XAU/USD", gold_price),
            market_item(client, "Forex", "EUR/USD", forex_price),
        ]
        items = await asyncio.gather(*jobs)
    return {"items": items, "as_of": now_iso(),
            "notice": "قیمت‌ها از سرویس‌های عمومی دریافت می‌شوند؛ برای معامله به‌تنهایی کافی نیستند."}


@app.get("/api/markets/klines")
async def market_klines(symbol: str = "BTCUSDT", interval: str = "1h", limit: int = 128):
    allowed_symbols = {"BTCUSD": "XBTUSD", "ETHUSD": "ETHUSD"}
    kraken_intervals = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
    if symbol not in allowed_symbols or interval not in kraken_intervals or not 32 <= limit <= 512:
        raise HTTPException(422, "Unsupported symbol/interval or candle count (32–512).")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                "https://api.kraken.com/0/public/OHLC",
                params={"pair": allowed_symbols[symbol], "interval": kraken_intervals[interval]})
            response.raise_for_status()
            payload = response.json()
        if payload.get("error"):
            raise ValueError("; ".join(payload["error"]))
        result = payload.get("result", {})
        raw = next((value for key, value in result.items() if key != "last"), [])
        raw = raw[-limit:]
        candles = [{"timestamp": datetime.fromtimestamp(float(row[0]), timezone.utc).isoformat(),
                    "open": float(row[1]), "high": float(row[2]), "low": float(row[3]),
                    "close": float(row[4]), "volume": float(row[6])} for row in raw]
        if len(candles) < 32:
            raise ValueError(f"Kraken returned only {len(candles)} candles")
        return {"symbol": symbol, "interval": interval, "candles": candles,
                "source": "Kraken public OHLC", "count": len(candles)}
    except Exception as exc:
        raise HTTPException(502, f"Could not retrieve historical candles: {str(exc)[:160]}")


@app.get("/api/risk/config")
def risk_config():
    return {"max_risk_pct": MAX_RISK_PCT, "live_trading": False,
            "rules": ["حداکثر ریسک پیش‌فرض هر معامله ۱٪", "حد ضرر الزامی",
                      "معاملات فقط شبیه‌سازی می‌شوند"]}


@app.post("/api/risk/check")
def risk_check(payload: RiskRequest):
    return assess_risk(payload)


@app.get("/api/paper/trades")
def list_paper_trades():
    with db() as con:
        rows = con.execute("SELECT * FROM paper_trades ORDER BY id DESC LIMIT 200").fetchall()
    return {"items": [dict(row) for row in rows]}


@app.post("/api/paper/trades")
def create_paper_trade(payload: PaperTradeRequest):
    risk = assess_risk(payload)
    if not risk["approved"]:
        raise HTTPException(400, detail={"message": risk["message"], "risk": risk})
    if payload.side == "long" and payload.stop_loss >= payload.entry:
        raise HTTPException(422, "برای Long، حد ضرر باید پایین‌تر از ورود باشد.")
    if payload.side == "short" and payload.stop_loss <= payload.entry:
        raise HTTPException(422, "برای Short، حد ضرر باید بالاتر از ورود باشد.")
    if payload.take_profit is not None:
        if payload.side == "long" and payload.take_profit <= payload.entry:
            raise HTTPException(422, "هدف سود برای Long باید بالاتر از ورود باشد.")
        if payload.side == "short" and payload.take_profit >= payload.entry:
            raise HTTPException(422, "هدف سود برای Short باید پایین‌تر از ورود باشد.")
    with db() as con:
        cur = con.execute(
            """INSERT INTO paper_trades
            (market,symbol,side,entry,stop_loss,size,risk_amount,created_at,
             take_profit,auto_manage,strategy)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (payload.market, payload.symbol.upper(), payload.side, payload.entry,
             payload.stop_loss, payload.size, risk["risk_amount"], now_iso(),
             payload.take_profit, int(payload.auto_manage), payload.strategy)
        )
        trade_id = cur.lastrowid
    return {"id": trade_id, "status": "OPEN", "risk": risk,
            "message": "معامله آزمایشی ثبت شد؛ هیچ سفارشی به صرافی یا بروکر ارسال نشد."}


@app.post("/api/paper/trades/{trade_id}/close")
def close_paper_trade(trade_id: int, payload: CloseTradeRequest):
    with db() as con:
        row = con.execute("SELECT * FROM paper_trades WHERE id=?", (trade_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "معامله پیدا نشد.")
        if row["status"] != "OPEN":
            raise HTTPException(409, "این معامله قبلاً بسته شده است.")
        direction = 1 if row["side"] == "long" else -1
        pnl = (payload.exit_price - row["entry"]) * row["size"] * direction
        con.execute(
            "UPDATE paper_trades SET status='CLOSED', exit_price=?, pnl=?, closed_at=?, exit_reason=? WHERE id=?",
            (payload.exit_price, pnl, now_iso(), payload.reason, trade_id)
        )
    return {"id": trade_id, "status": "CLOSED", "pnl": round(pnl, 8),
            "message": "نتیجه شبیه‌سازی ثبت شد؛ کارمزد و لغزش هنوز در این نسخه لحاظ نشده‌اند."}


# Optional local AI engines. The inference worker stays on the user's own PC.
class AIChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


class AICandle(BaseModel):
    timestamp: str
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)
    volume: float = Field(default=0, ge=0)


class KronosForecastRequest(BaseModel):
    candles: list[AICandle] = Field(min_length=32, max_length=512)
    pred_len: int = Field(default=12, ge=1, le=48)
    interval_minutes: int = Field(default=60, ge=1, le=1440)
    sample_count: int = Field(default=1, ge=1, le=3)


@app.get("/api/ai/status")
async def ai_status():
    return await worker_health()


@app.post("/api/ai/ollama/chat")
async def ai_ollama_chat(payload: AIChatRequest, x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    return await call_worker("/ollama/chat", {"message": payload.message})


@app.post("/api/ai/kronos/forecast")
async def ai_kronos_forecast(payload: KronosForecastRequest, x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    return await call_worker("/kronos/forecast", payload.model_dump())
