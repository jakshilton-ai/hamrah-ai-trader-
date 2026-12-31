"""HAMRAH AI TRADER API — safe market-data and paper-trading foundation.
No exchange order endpoints exist in this version.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import sqlite3
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import httpx
# psycopg is needed only when DATABASE_URL selects PostgreSQL.
# Keep SQLite mode importable even if a stale Render build omitted this optional driver.
try:
    import psycopg
    from psycopg.rows import dict_row
except ModuleNotFoundError:
    psycopg = None
    dict_row = None
from fastapi import FastAPI, HTTPException, Header, Request
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, Field
from ai_bridge import worker_health, call_worker, authorize_dashboard
from multi_agent import evaluate_agents
from backtesting import run_ema_holdout_backtest, run_ema_walk_forward_backtest
from autonomous_research import run_autonomous_ema_research
from historical_market_data import fetch_coinbase_history, aggregate_hourly_to_four_hour
from multi_timeframe import assess_multi_timeframe
from market_selector import choose_ai_candidate
from agency_runtime import run_agency_review
from candidate_diagnostics import explain_candidate
from technical_indicators import wilder_atr, wilder_rsi, macd_histogram, market_structure_bias, volume_ratio
from order_book_collector import collect_public_order_book, PRODUCTS as EXECUTION_BOOK_PRODUCTS
from execution_quality import summarize_order_book_snapshots

APP_VERSION = "0.2.0"
REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DB_PATH = os.getenv("DATABASE_PATH", str(Path(__file__).with_name("hamrah.db")))
USE_POSTGRES = bool(DATABASE_URL)
if USE_POSTGRES and psycopg is None:
    raise RuntimeError("DATABASE_URL is configured but psycopg is missing. Rebuild with backend/requirements.txt.");
MAX_RISK_PCT = float(os.getenv("MAX_RISK_PCT", "1.0"))
if not math.isfinite(MAX_RISK_PCT) or not 0 < MAX_RISK_PCT <= 1.0:
    raise RuntimeError("MAX_RISK_PCT must be greater than 0 and no more than 1.0.")
CORS_ORIGINS = [x.strip() for x in os.getenv(
    "CORS_ORIGINS",
    "https://jakshilton-ai.github.io,http://localhost:8000,http://127.0.0.1:8000"
).split(",") if x.strip()]

app = FastAPI(title="HAMRAH AI TRADER API", version=APP_VERSION,
              description="Market data and simulated paper trading only. No live order execution.")
app.add_middleware(
    CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=True, allow_methods=["GET", "POST", "DELETE", "OPTIONS"], allow_headers=["Content-Type", "X-Hamrah-Token", "X-Hamrah-Session", "X-Research-Token"]
)

OWNER_SESSION_COOKIE = "__Host-hamrah_owner_session"
OWNER_SESSION_HOURS = 8


def _session_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _valid_owner_session(token: str | None) -> bool:
    if not token:
        return False
    try:
        with db() as con:
            row = con.execute(
                "SELECT expires_at, revoked_at FROM owner_sessions WHERE token_hash=?",
                (_session_digest(token),)
            ).fetchone()
        if not row or row["revoked_at"] is not None:
            return False
        expires = datetime.fromisoformat(row["expires_at"])
        return expires > datetime.now(timezone.utc)
    except Exception:
        return False


def _origin_allowed(request: Request) -> bool:
    origin = (request.headers.get("origin") or "").rstrip("/")
    return bool(origin and origin in {item.rstrip("/") for item in CORS_ORIGINS})


@app.middleware("http")
async def owner_only_api(request, call_next):
    """Protect APIs with the owner key or a revocable, short-lived HttpOnly session."""
    path = request.url.path
    public_market_data_get = path == "/api/markets/klines" and request.method == "GET"
    worker_research_paths = {
        ("/api/research/execution-quality/collect", "POST"),
        ("/api/research/autonomous", "POST"),
        ("/api/paper/monitor", "POST"),
        ("/api/strategy/analyze", "POST"),
        ("/api/strategy/scan", "POST"),
        ("/api/paper/auto-cycle", "POST"),
        ("/api/research/history/backfill/next", "POST"),
    }
    worker_token = os.getenv("AI_WORKER_TOKEN", "").strip()
    research_token = (request.headers.get("X-Research-Token") or "").strip()
    trusted_worker_request = bool(
        (path, request.method) in worker_research_paths
        and worker_token and research_token
        and secrets.compare_digest(research_token, worker_token)
    )
    if path.startswith("/api/") and not trusted_worker_request and path not in (
        "/api/health", "/api/research/observations", "/api/research/owner-context", "/api/auth/session"
    ) and not public_market_data_get and request.method != "OPTIONS":
        expected = os.getenv("AI_DASHBOARD_TOKEN", "").strip()
        supplied = (request.headers.get("X-Hamrah-Token") or "").strip()
        cookie_session = request.cookies.get(OWNER_SESSION_COOKIE)
        header_session = (request.headers.get("X-Hamrah-Session") or "").strip()
        header_ok = bool(expected and supplied and secrets.compare_digest(supplied, expected))
        session_ok = _valid_owner_session(cookie_session) or _valid_owner_session(header_session)
        if not expected:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=503, content={"detail": "HAMRAH owner access is not configured on the server."})
        if not header_ok and not session_ok:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=401, content={"detail": "HAMRAH PRIME is locked. Owner authentication is required."})
        if session_ok and not header_ok:
            if request.method in ("POST", "DELETE", "PUT", "PATCH") and not _origin_allowed(request):
                from fastapi.responses import JSONResponse
                return JSONResponse(status_code=403, content={"detail": "Cross-site owner request rejected."})
            # Existing route-level checks consume X-Hamrah-Token; inject it only
            # after the opaque cookie has been validated server-side.
            clean_headers = [
                (name, value) for name, value in request.scope["headers"]
                if name.lower() != b"x-hamrah-token"
            ]
            request.scope["headers"] = clean_headers + [
                (b"x-hamrah-token", expected.encode("utf-8"))
            ]
    return await call_next(request)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class PostgresCompatConnection:
    """Small adapter so existing SQLite-style '?' placeholders work with psycopg."""
    def __init__(self, connection):
        self._connection = connection

    def execute(self, query, params=()):
        return self._connection.execute(query.replace("?", "%s"), params)

    def executemany(self, query, params):
        with self._connection.cursor() as cursor:
            return cursor.executemany(query.replace("?", "%s"), params)

    def commit(self):
        return self._connection.commit()

    def rollback(self):
        return self._connection.rollback()

    def close(self):
        return self._connection.close()


@contextmanager
def db():
    """Use Neon PostgreSQL when DATABASE_URL is configured; retain SQLite fallback."""
    if USE_POSTGRES:
        url = DATABASE_URL
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"): ]
        if "sslmode=" not in url:
            url += ("&" if "?" in url else "?") + "sslmode=require"
        con = PostgresCompatConnection(psycopg.connect(url, row_factory=dict_row, connect_timeout=10))
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()
    else:
        con = sqlite3.connect(DB_PATH)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


def init_db() -> None:
    with db() as con:
        if USE_POSTGRES:
            con.execute("""CREATE TABLE IF NOT EXISTS owner_sessions (
                token_hash TEXT PRIMARY KEY, created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL, revoked_at TEXT
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS owner_memory (
                id BIGSERIAL PRIMARY KEY, category TEXT NOT NULL, title TEXT NOT NULL,
                content TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS market_observations (
                id BIGSERIAL PRIMARY KEY, agent TEXT NOT NULL, market TEXT NOT NULL,
                symbol TEXT, observed_at TEXT NOT NULL, source TEXT NOT NULL,
                source_url TEXT, observation_type TEXT NOT NULL, summary TEXT NOT NULL,
                data_json TEXT NOT NULL, fingerprint TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS paper_trades (
                id BIGSERIAL PRIMARY KEY, market TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
                entry DOUBLE PRECISION NOT NULL, stop_loss DOUBLE PRECISION NOT NULL, size DOUBLE PRECISION NOT NULL,
                risk_amount DOUBLE PRECISION NOT NULL, status TEXT NOT NULL DEFAULT 'OPEN',
                exit_price DOUBLE PRECISION, pnl DOUBLE PRECISION, created_at TEXT NOT NULL, closed_at TEXT,
                take_profit DOUBLE PRECISION, auto_manage INTEGER NOT NULL DEFAULT 1,
                exit_reason TEXT, strategy TEXT, max_hold_minutes INTEGER NOT NULL DEFAULT 1440
            )""")
            columns = {row["column_name"] for row in con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='paper_trades'").fetchall()}
        else:
            con.execute("""CREATE TABLE IF NOT EXISTS owner_sessions (
                token_hash TEXT PRIMARY KEY, created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL, revoked_at TEXT
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS owner_memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, title TEXT NOT NULL,
                content TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS market_observations (
                id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT NOT NULL, market TEXT NOT NULL,
                symbol TEXT, observed_at TEXT NOT NULL, source TEXT NOT NULL,
                source_url TEXT, observation_type TEXT NOT NULL, summary TEXT NOT NULL,
                data_json TEXT NOT NULL, fingerprint TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )""")
            con.execute("""CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT, market TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT NOT NULL,
                entry REAL NOT NULL, stop_loss REAL NOT NULL, size REAL NOT NULL, risk_amount REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN', exit_price REAL, pnl REAL, created_at TEXT NOT NULL, closed_at TEXT,
                take_profit REAL, auto_manage INTEGER NOT NULL DEFAULT 1, exit_reason TEXT, strategy TEXT,
                max_hold_minutes INTEGER NOT NULL DEFAULT 1440
            )""")
            columns = {row["name"] for row in con.execute("PRAGMA table_info(paper_trades)")}
        snapshot_id_type = "BIGSERIAL PRIMARY KEY" if USE_POSTGRES else "INTEGER PRIMARY KEY AUTOINCREMENT"
        con.execute(f"""CREATE TABLE IF NOT EXISTS research_signal_snapshots (
            id {snapshot_id_type}, snapshot_key TEXT NOT NULL UNIQUE,
            symbol TEXT NOT NULL, market TEXT NOT NULL, interval TEXT NOT NULL,
            observed_at TEXT NOT NULL, signal TEXT NOT NULL, confidence DOUBLE PRECISION,
            direction TEXT, predicted_change_pct DOUBLE PRECISION,
            diagnostics_json TEXT NOT NULL, candidate_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS historical_market_candles (
            symbol TEXT NOT NULL, interval TEXT NOT NULL, candle_time TEXT NOT NULL,
            open DOUBLE PRECISION NOT NULL, high DOUBLE PRECISION NOT NULL,
            low DOUBLE PRECISION NOT NULL, close DOUBLE PRECISION NOT NULL,
            volume DOUBLE PRECISION NOT NULL, source TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (symbol, interval, candle_time)
        )""")
        con.execute(f"""CREATE TABLE IF NOT EXISTS execution_order_book_snapshots (
            id {snapshot_id_type}, snapshot_key TEXT NOT NULL UNIQUE,
            symbol TEXT NOT NULL, exchange TEXT NOT NULL, product_id TEXT NOT NULL,
            observed_at TEXT NOT NULL, timestamp_basis TEXT NOT NULL,
            snapshot_json TEXT NOT NULL, created_at TEXT NOT NULL
        )""")
        con.execute("CREATE INDEX IF NOT EXISTS historical_candles_lookup ON historical_market_candles (symbol, interval, candle_time)")
        con.execute("""CREATE TABLE IF NOT EXISTS research_history_backfill_progress (
            symbol TEXT NOT NULL, interval TEXT NOT NULL,
            next_segment_index INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            last_segment_oldest TEXT, last_segment_newest TEXT,
            last_error TEXT, updated_at TEXT NOT NULL,
            PRIMARY KEY (symbol, interval)
        )""")
        additions = (("take_profit", "DOUBLE PRECISION" if USE_POSTGRES else "REAL"),
                     ("auto_manage", "INTEGER NOT NULL DEFAULT 1"), ("exit_reason", "TEXT"),
                     ("strategy", "TEXT"), ("max_hold_minutes", "INTEGER NOT NULL DEFAULT 1440"))
        for name, definition in additions:
            if name not in columns:
                con.execute("ALTER TABLE paper_trades ADD COLUMN " + name + " " + definition)
        open_count_row = con.execute(
            "SELECT COUNT(*) AS open_count FROM paper_trades WHERE status = 'OPEN'"
        ).fetchone()
        open_count = open_count_row["open_count"]
        if open_count > 1:
            raise RuntimeError(
                f"Cannot enforce one-open-paper-trade rule: found {open_count} "
                "existing OPEN paper trades. Review legacy trades manually "
                "before retrying database initialization."
            )
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_open_paper_trade ON paper_trades ((1)) WHERE status = 'OPEN'")

        # One persistent virtual wallet. There are no real deposits, withdrawals,
        # exchange credentials, or live order endpoints in this implementation.
        con.execute("""CREATE TABLE IF NOT EXISTS paper_wallet_accounts (
            id INTEGER PRIMARY KEY, initial_balance DOUBLE PRECISION NOT NULL,
            currency TEXT NOT NULL, created_at TEXT NOT NULL
        )""")
        ledger_id_type = "BIGSERIAL PRIMARY KEY" if USE_POSTGRES else "INTEGER PRIMARY KEY AUTOINCREMENT"
        con.execute(f"""CREATE TABLE IF NOT EXISTS paper_wallet_ledger (
            id {ledger_id_type}, trade_id INTEGER UNIQUE, entry_type TEXT NOT NULL,
            amount DOUBLE PRECISION NOT NULL, description TEXT NOT NULL,
            created_at TEXT NOT NULL
        )""")
        con.execute(
            "INSERT INTO paper_wallet_accounts (id,initial_balance,currency,created_at) "
            "VALUES (1,?,?,?) ON CONFLICT (id) DO NOTHING",
            (10000.0, "VUNIT", now_iso())
        )
        if "pnl" in columns and "closed_at" in columns:
            con.execute(
                """INSERT INTO paper_wallet_ledger
                   (trade_id,entry_type,amount,description,created_at)
                   SELECT id,'realized_pnl',pnl,'سود/زیان معامله آزمایشی',closed_at
                   FROM paper_trades
                   WHERE status='CLOSED' AND pnl IS NOT NULL
                   ON CONFLICT (trade_id) DO NOTHING"""
            )

@app.on_event("startup")
def startup() -> None:
    init_db()


async def get_json(client: httpx.AsyncClient, url: str) -> dict:
    response = await client.get(url)
    response.raise_for_status()
    return response.json()


KRAKEN_PAIRS = {"BTCUSD": "XBTUSD", "ETHUSD": "ETHUSD", "SOLUSD": "SOLUSD", "XRPUSD": "XRPUSD", "DOGEUSD": "DOGEUSD", "LTCUSD": "LTCUSD"}
# DOGE/LTC remain archived in the provider map; this focused release exposes only four liquid swing-trading markets.
ACTIVE_CRYPTO_PAIRS = {symbol: KRAKEN_PAIRS[symbol] for symbol in ("BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD")}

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


async def forex_pair_price(client: httpx.AsyncClient, currency: str, inverse: bool = True) -> dict:
    data = await get_json(client, "https://open.er-api.com/v6/latest/USD")
    rate = data.get("rates", {}).get(currency)
    if data.get("result") != "success" or not rate:
        raise ValueError("Forex provider returned no " + currency + " rate")
    value = float(rate)
    if inverse:
        value = 1.0 / value
    return {"price": value, "quote": "USD per " + currency if inverse else currency + " per USD",
            "source": "ExchangeRate-API (derived from USD base)"}

async def forex_price(client: httpx.AsyncClient) -> dict:
    return await forex_pair_price(client, "EUR")

async def get_metal_price(client: httpx.AsyncClient, metal: str) -> dict:
    data = await get_json(client, f"https://api.gold-api.com/price/{metal}")
    return {"price": float(data["price"]), "quote": "USD/oz", "source": "Gold-API"}


async def market_item(client: httpx.AsyncClient, market: str, symbol: str, getter) -> dict:
    try:
        data = await getter(client)
        return {"market": market, "symbol": symbol, **data,
                "status": "live", "updated_at": now_iso(), "error": None}
    except Exception as exc:
        return {"market": market, "symbol": symbol, "price": None, "quote": None,
                "source": None, "status": "unavailable", "updated_at": now_iso(),
                "error": str(exc)[:180]}


class APIInputModel(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)


class RiskRequest(APIInputModel):
    balance: float = Field(gt=0)
    entry: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    size: float = Field(gt=0)
    max_risk_pct: float = Field(default=MAX_RISK_PCT, gt=0, le=MAX_RISK_PCT)


class PaperTradeRequest(RiskRequest):
    # Non-crypto markets remain in the repository but are disabled in this release.
    market: Literal["Crypto"]
    symbol: Literal["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD",
                    "BTC/USD", "ETH/USD", "SOL/USD", "XRP/USD"]
    side: Literal["long", "short"]
    take_profit: float | None = Field(default=None, gt=0)
    auto_manage: bool = True
    strategy: str | None = Field(default=None, max_length=80)
    max_hold_minutes: int = Field(default=1440, ge=1, le=10080)


class CloseTradeRequest(APIInputModel):
    exit_price: float = Field(gt=0)
    reason: str = Field(default="manual", max_length=80)


class StrategyRequest(APIInputModel):
    symbol: Literal["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD"] = "BTCUSD"
    interval: Literal["15m", "1h", "4h", "1d"] = "1h"
    balance: float = Field(default=1, gt=0)
    max_risk_pct: float = Field(default=MAX_RISK_PCT, gt=0, le=MAX_RISK_PCT)

class BacktestRequest(APIInputModel):
    symbol: Literal["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD"] = "BTCUSD"
    interval: Literal["1h", "4h", "1d"] = "1h"
    fast_ema: int = Field(default=20, ge=5, le=50)
    slow_ema: int = Field(default=50, ge=20, le=200)
    fee_bps: float = Field(default=10.0, ge=0, le=100)
    slippage_bps: float = Field(default=5.0, ge=0, le=100)
    max_hold_bars: int = Field(default=48, ge=1, le=500)


class AutonomousResearchRequest(APIInputModel):
    symbol: Literal["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD"] = "BTCUSD"
    interval: Literal["1h", "4h", "1d"] = "1h"
    fee_bps: float = Field(default=10.0, ge=0, le=100)
    slippage_bps: float = Field(default=5.0, ge=0, le=100)
    training_fraction: float = Field(default=0.70, ge=0.60, le=0.80)


class HistorySyncRequest(APIInputModel):
    symbol: Literal["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD"] = "BTCUSD"
    interval: Literal["1h", "4h", "1d"] = "1h"
    days: int = Field(default=365, ge=60, le=730)
    end_days_ago: int = Field(default=0, ge=0, le=1460)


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


@app.post("/api/auth/session")
def create_owner_session(x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    token = secrets.token_urlsafe(48)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(hours=OWNER_SESSION_HOURS)
    with db() as con:
        con.execute(
            "INSERT INTO owner_sessions (token_hash, created_at, expires_at, revoked_at) VALUES (?,?,?,NULL)",
            (_session_digest(token), now.isoformat(), expires.isoformat())
        )
    from fastapi.responses import JSONResponse
    response = JSONResponse({
        "authenticated": True, "expires_at": expires.isoformat(),
        # Opaque short-lived bearer for same-tab reloads if cross-site cookies
        # are unavailable. The dashboard stores it in tab-scoped sessionStorage.
        "session_token": token,
    })
    response.set_cookie(
        OWNER_SESSION_COOKIE, token, max_age=OWNER_SESSION_HOURS * 3600,
        httponly=True, secure=True, samesite="none", path="/"
    )
    # Partitioned cookies (CHIPS) allow the dashboard's cross-site API cookie
    # to remain isolated to the GitHub Pages top-level site in modern browsers.
    response.headers["set-cookie"] = response.headers["set-cookie"] + "; Partitioned"
    return response


@app.get("/api/auth/session")
def read_owner_session(
    request: Request,
    x_hamrah_session: str | None = Header(default=None),
):
    cookie_token = request.cookies.get(OWNER_SESSION_COOKIE)
    token = cookie_token if _valid_owner_session(cookie_token) else x_hamrah_session
    if not _valid_owner_session(token):
        raise HTTPException(401, "Owner session is missing, expired, or revoked.")
    return {"authenticated": True, "expires_in_hours": OWNER_SESSION_HOURS}


@app.delete("/api/auth/session")
def revoke_owner_session(
    request: Request,
    x_hamrah_session: str | None = Header(default=None),
):
    cookie_token = request.cookies.get(OWNER_SESSION_COOKIE)
    token = cookie_token if _valid_owner_session(cookie_token) else x_hamrah_session
    if token and not _origin_allowed(request):
        raise HTTPException(403, "Cross-site owner logout rejected.")
    if token:
        with db() as con:
            con.execute(
                "UPDATE owner_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                (now_iso(), _session_digest(token))
            )
    from fastapi.responses import JSONResponse
    response = JSONResponse({"authenticated": False})
    response.delete_cookie(OWNER_SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="none")
    response.headers["set-cookie"] = response.headers["set-cookie"] + "; Partitioned"
    return response


@app.get("/")
def root():
    """Serve the owner dashboard on the API origin so its HttpOnly session is first-party."""
    dashboard = REPOSITORY_ROOT / "index.html"
    if not dashboard.is_file():
        raise HTTPException(503, "Owner dashboard assets are not present in this deployment.")
    return FileResponse(dashboard, media_type="text/html",
                        headers={"Cache-Control": "no-store"})


@app.get("/manifest.webmanifest")
def dashboard_manifest():
    manifest = REPOSITORY_ROOT / "manifest.webmanifest"
    if not manifest.is_file():
        raise HTTPException(404, "Dashboard manifest not found.")
    return FileResponse(manifest, media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


@app.get("/api/health")
def health():
    return {"status": "ok", "version": APP_VERSION, "timestamp": now_iso(),
            "live_trading": False, "market_mode": "crypto_only",
            "active_markets": ["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD"],
            "disabled_archived_markets": ["Gold", "Forex", "Metals"],
            "database": "postgresql" if USE_POSTGRES else "sqlite"}


class OwnerMemoryRequest(APIInputModel):
    category: Literal["instruction", "decision", "preference", "project", "note"]
    title: str = Field(min_length=1, max_length=100)
    content: str = Field(min_length=1, max_length=10000)


class ResearchObservationRequest(APIInputModel):
    agent: Literal["market_intelligence", "trader_intelligence"]
    market: str = Field(default="Unknown", max_length=40)
    symbol: str | None = Field(default=None, max_length=24)
    observed_at: str = Field(min_length=10, max_length=80)
    source: str = Field(min_length=1, max_length=180)
    source_url: str | None = Field(default=None, max_length=1200)
    observation_type: str = Field(min_length=1, max_length=60)
    summary: str = Field(min_length=1, max_length=1200)
    fingerprint: str = Field(min_length=16, max_length=128)
    data: dict = Field(default_factory=dict)


def authorize_research_worker(supplied: str | None) -> None:
    expected = os.getenv("AI_WORKER_TOKEN", "")
    if not expected or not supplied or not secrets.compare_digest(supplied, expected):
        raise HTTPException(401, "Research worker authentication failed.")


@app.get("/api/owner/memory")
def list_owner_memory(limit: int = 50, category: str | None = None,
                      x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    limit = max(1, min(int(limit), 100))
    allowed = {"instruction", "decision", "preference", "project", "note"}
    if category is not None and category not in allowed:
        raise HTTPException(422, "Invalid owner memory category.")
    with db() as con:
        if category:
            rows = con.execute(
                "SELECT id,category,title,content,created_at,updated_at FROM owner_memory WHERE category=? ORDER BY id DESC LIMIT ?",
                (category, limit)
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id,category,title,content,created_at,updated_at FROM owner_memory ORDER BY id DESC LIMIT ?",
                (limit,)
            ).fetchall()
        count = con.execute("SELECT COUNT(*) AS total FROM owner_memory").fetchone()["total"]
    return {"items": [dict(row) for row in rows], "total": count, "as_of": now_iso()}


@app.post("/api/owner/memory")
def create_owner_memory(payload: OwnerMemoryRequest,
                        x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    title, content = payload.title.strip(), payload.content.strip()
    if not title or not content:
        raise HTTPException(422, "Title and content must not be blank.")
    timestamp = now_iso()
    with db() as con:
        cur = con.execute(
            "INSERT INTO owner_memory (category,title,content,created_at,updated_at) VALUES (?,?,?,?,?)",
            (payload.category, title, content, timestamp, timestamp)
        )
        memory_id = cur.lastrowid
        if memory_id is None:
            row = con.execute(
                "SELECT id FROM owner_memory WHERE category=? AND title=? AND created_at=? ORDER BY id DESC LIMIT 1",
                (payload.category, title, timestamp)
            ).fetchone()
            memory_id = row["id"] if row else None
    return {"stored": True, "id": memory_id, "category": payload.category,
            "title": title, "created_at": timestamp}


@app.delete("/api/owner/memory/{memory_id}")
def delete_owner_memory(memory_id: int,
                        x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    with db() as con:
        cur = con.execute("DELETE FROM owner_memory WHERE id=?", (memory_id,))
        deleted = cur.rowcount > 0
    if not deleted:
        raise HTTPException(404, "Owner memory entry not found.")
    return {"deleted": True, "id": memory_id}


@app.get("/api/research/owner-context")
def research_owner_context(x_research_token: str | None = Header(default=None)):
    """Expose a bounded set of owner-authored operating context to the private worker only."""
    authorize_research_worker(x_research_token)
    with db() as con:
        rows = con.execute(
            """SELECT category,title,content,updated_at FROM owner_memory
               WHERE category IN ('instruction','decision','preference','project')
               ORDER BY CASE category
                   WHEN 'instruction' THEN 0 WHEN 'decision' THEN 1
                   WHEN 'preference' THEN 2 ELSE 3 END, id DESC
               LIMIT 20"""
        ).fetchall()
    items = [{
        "category": row["category"],
        "title": row["title"][:100],
        "content": row["content"][:1000],
        "updated_at": row["updated_at"],
    } for row in rows]
    return {"items": items, "total": len(items), "as_of": now_iso()}


@app.post("/api/research/observations")
def save_research_observation(payload: ResearchObservationRequest,
                              x_research_token: str | None = Header(default=None)):
    authorize_research_worker(x_research_token)
    encoded = json.dumps(payload.data, ensure_ascii=False, separators=(",", ":"))
    if len(encoded) > 30000:
        raise HTTPException(413, "Research observation payload is too large.")
    with db() as con:
        cur = con.execute(
            """INSERT INTO market_observations
            (agent,market,symbol,observed_at,source,source_url,observation_type,
             summary,data_json,fingerprint,created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(fingerprint) DO NOTHING""",
            (payload.agent, payload.market, payload.symbol, payload.observed_at,
             payload.source, payload.source_url, payload.observation_type,
             payload.summary, encoded, payload.fingerprint, now_iso())
        )
        created = cur.rowcount > 0
    return {"stored": created, "agent": payload.agent, "fingerprint": payload.fingerprint}


@app.get("/api/research/signals")
def research_signal_history(limit: int = 50, symbol: str | None = None,
                            x_hamrah_token: str | None = Header(default=None)):
    """Return immutable historical scan snapshots; outcomes remain pending until independently evaluated."""
    authorize_dashboard(x_hamrah_token)
    limit = max(1, min(int(limit), 100))
    with db() as con:
        if symbol:
            rows = con.execute(
                """SELECT id,symbol,market,interval,observed_at,signal,confidence,direction,
                          predicted_change_pct,diagnostics_json,created_at
                   FROM research_signal_snapshots WHERE symbol=? ORDER BY id DESC LIMIT ?""",
                (symbol.upper(), limit)
            ).fetchall()
        else:
            rows = con.execute(
                """SELECT id,symbol,market,interval,observed_at,signal,confidence,direction,
                          predicted_change_pct,diagnostics_json,created_at
                   FROM research_signal_snapshots ORDER BY id DESC LIMIT ?""",
                (limit,)
            ).fetchall()
        totals = con.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN signal IN ('long','short') THEN 1 ELSE 0 END) AS directional
               FROM research_signal_snapshots"""
        ).fetchone()
    items = []
    for row in rows:
        item = dict(row)
        try:
            item["diagnostics"] = json.loads(item.pop("diagnostics_json"))
        except Exception:
            item["diagnostics"] = {}
            item.pop("diagnostics_json", None)
        item["outcome_status"] = "pending"
        items.append(item)
    return {
        "items": items, "total_snapshots": int(totals["total"] or 0),
        "directional_snapshots": int(totals["directional"] or 0),
        "evaluated_snapshots": 0, "pending_outcomes": int(totals["total"] or 0),
        "notice": "ثبت تاریخی تصمیم‌ها فعال است؛ دقت پیش‌بینی تا زمان اتصال داده آینده و ارزیابی مستقل محاسبه نمی‌شود.",
        "as_of": now_iso()
    }


@app.get("/api/research/memory")
def research_memory(limit: int = 30, agent: str | None = None,
                    x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    limit = max(1, min(int(limit), 100))
    with db() as con:
        if agent in ("market_intelligence", "trader_intelligence"):
            rows = con.execute(
                "SELECT * FROM market_observations WHERE agent=? ORDER BY id DESC LIMIT ?",
                (agent, limit)
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM market_observations ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        counts = con.execute(
            "SELECT agent, COUNT(*) AS total FROM market_observations GROUP BY agent"
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        try:
            item["data"] = json.loads(item.pop("data_json"))
        except Exception:
            item["data"] = {}
            item.pop("data_json", None)
        items.append(item)
    return {"items": items, "counts": {r["agent"]: r["total"] for r in counts},
            "database": "postgresql" if USE_POSTGRES else "sqlite",
            "as_of": now_iso()}


@app.get("/api/markets")
async def markets():
    """Crypto-only live quote feed. Gold/forex provider code is retained but not exposed."""
    timeout = httpx.Timeout(8.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
        jobs = [
            market_item(client, "Crypto", label, lambda c, sym=sym: crypto_price(c, sym))
            for sym, label in (("BTCUSD","BTC/USD"),("ETHUSD","ETH/USD"),("SOLUSD","SOL/USD"),
                               ("XRPUSD","XRP/USD"))
        ]
        items = await asyncio.gather(*jobs)
    return {"items": items, "as_of": now_iso(),
            "notice": "فقط بازار رمزارزها فعال است؛ داده‌ها از Kraken دریافت می‌شوند و برای معامله به‌تنهایی کافی نیستند."}


@app.post("/api/research/execution-quality/collect")
async def collect_execution_order_book(
    symbol: str = "BTCUSD",
    x_hamrah_token: str | None = Header(default=None),
    x_research_token: str | None = Header(default=None),
):
    """Owner/worker-triggered public L2 collection; research storage only, never trading."""
    if not (x_research_token and os.getenv("AI_WORKER_TOKEN", "").strip() and secrets.compare_digest(x_research_token, os.getenv("AI_WORKER_TOKEN", "").strip())):
        authorize_dashboard(x_hamrah_token)
    normalized = symbol.strip().upper()
    if normalized not in EXECUTION_BOOK_PRODUCTS:
        raise HTTPException(422, "Only BTCUSD and ETHUSD order books are enabled.")
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(8.0, connect=4.0),
            follow_redirects=False,
            headers={"User-Agent": "HAMRAHResearch/1.0"},
        ) as client:
            snapshot = await collect_public_order_book(client, normalized)
    except ValueError as exc:
        raise HTTPException(502, "Invalid public order-book response: " + str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Public Coinbase order-book feed unavailable.") from exc

    encoded = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    snapshot_key = hashlib.sha256(
        (normalized + "|" + snapshot["observed_at"] + "|" + encoded).encode("utf-8")
    ).hexdigest()
    created_at = now_iso()
    with db() as con:
        result = con.execute(
            """INSERT INTO execution_order_book_snapshots
               (snapshot_key,symbol,exchange,product_id,observed_at,timestamp_basis,
                snapshot_json,created_at)
               VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(snapshot_key) DO NOTHING""",
            (snapshot_key, normalized, snapshot["exchange"], snapshot["product_id"],
             snapshot["observed_at"], snapshot["timestamp_basis"], encoded, created_at)
        )
    return {
        **snapshot,
        "stored": result.rowcount == 1,
        "snapshot_key": snapshot_key,
        "storage": "research_only",
        "usable_for_execution_decision": False,
    }


@app.get("/api/research/execution-quality/snapshots")
def execution_order_book_history(
    symbol: str | None = None,
    limit: int = 20,
    x_hamrah_token: str | None = Header(default=None),
):
    """Read recent owner-only shadow snapshots; no strategy or trading integration."""
    authorize_dashboard(x_hamrah_token)
    limit = max(1, min(int(limit), 100))
    normalized = symbol.strip().upper() if symbol else None
    if normalized is not None and normalized not in EXECUTION_BOOK_PRODUCTS:
        raise HTTPException(422, "Only BTCUSD and ETHUSD snapshots are available.")
    with db() as con:
        if normalized:
            rows = con.execute(
                """SELECT id,symbol,exchange,product_id,observed_at,timestamp_basis,
                          snapshot_json,created_at
                   FROM execution_order_book_snapshots
                   WHERE symbol=? ORDER BY id DESC LIMIT ?""",
                (normalized, limit)
            ).fetchall()
        else:
            rows = con.execute(
                """SELECT id,symbol,exchange,product_id,observed_at,timestamp_basis,
                          snapshot_json,created_at
                   FROM execution_order_book_snapshots ORDER BY id DESC LIMIT ?""",
                (limit,)
            ).fetchall()
        total = con.execute("SELECT COUNT(*) AS total FROM execution_order_book_snapshots").fetchone()
    items = []
    for row in rows:
        item = dict(row)
        try:
            item["snapshot"] = json.loads(item.pop("snapshot_json"))
        except (TypeError, ValueError):
            item["snapshot"] = None
            item.pop("snapshot_json", None)
        items.append(item)
    return {
        "items": items,
        "returned": len(items),
        "total_snapshots": int(total["total"] or 0),
        "storage": "research_only",
        "usable_for_execution_decision": False,
        "as_of": now_iso(),
    }


@app.get("/api/research/execution-quality/summary")
def execution_order_book_summary(
    symbol: str = "BTCUSD",
    limit: int = 100,
    x_hamrah_token: str | None = Header(default=None),
):
    """Owner-only descriptive trend of stored public snapshots; never trade advice."""
    authorize_dashboard(x_hamrah_token)
    normalized = symbol.strip().upper()
    if normalized not in EXECUTION_BOOK_PRODUCTS:
        raise HTTPException(422, "Only BTCUSD and ETHUSD summaries are available.")
    limit = max(2, min(int(limit), 100))
    with db() as con:
        rows = con.execute(
            """SELECT snapshot_json FROM execution_order_book_snapshots
               WHERE symbol=? ORDER BY id DESC LIMIT ?""",
            (normalized, limit)
        ).fetchall()
    snapshots = []
    for row in rows:
        try:
            snapshots.append(json.loads(row["snapshot_json"]))
        except (TypeError, ValueError):
            continue
    summary = summarize_order_book_snapshots(snapshots)
    return {
        "symbol": normalized,
        **summary,
        "storage": "research_only",
        "as_of": now_iso(),
    }


@app.get("/api/markets/klines")
async def market_klines(symbol: str = "BTCUSD", interval: str = "1h", limit: int = 128):
    # Hard runtime gate: only Kraken crypto symbols are available to any caller.
    allowed_symbols = ACTIVE_CRYPTO_PAIRS
    yahoo_symbols = {"GBPUSD": "GBPUSD=X", "USDJPY": "JPY=X", "AUDUSD": "AUDUSD=X"}
    biquote_symbols = {"XAUUSD", "XAGUSD", "EURUSD"}
    kraken_intervals = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}

    if symbol not in allowed_symbols:
        raise HTTPException(422, "Only cryptocurrency markets are enabled in this release.")
    if interval not in kraken_intervals or not 32 <= limit <= 512:
        raise HTTPException(422, "Unsupported interval or candle count (32?512).")

    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0 HAMRAHResearch/1.0"}) as client:
            if symbol in allowed_symbols:
                response = await client.get(
                    "https://api.kraken.com/0/public/OHLC",
                    params={"pair": allowed_symbols[symbol], "interval": kraken_intervals[interval]})
                response.raise_for_status()
                payload = response.json()
                if payload.get("error"):
                    raise ValueError("; ".join(payload["error"]))
                result = payload.get("result", {})
                raw = next((value for key, value in result.items() if key != "last"), [])[-limit:]
                candles = [{"timestamp": datetime.fromtimestamp(float(row[0]), timezone.utc).isoformat(),
                            "open": float(row[1]), "high": float(row[2]), "low": float(row[3]),
                            "close": float(row[4]), "volume": float(row[6])} for row in raw]
                source = "Kraken public OHLC"
                volume_type = "exchange_volume"

            elif symbol in biquote_symbols:
                if interval not in ("1h", "1d"):
                    raise HTTPException(422, "Biquote metals/forex candles support 1h and 1d only.")

                response = await client.get(
                    f"https://biquote.io/api/{symbol}/ohlc",
                    params={"interval": interval, "limit": min(limit, 168)})
                response.raise_for_status()
                payload = response.json()

                if payload.get("symbol") != symbol or not isinstance(payload.get("bars"), list):
                    raise ValueError("Biquote returned an invalid candle response.")

                candles = []
                for bar in payload["bars"]:
                    if bar.get("isOpen", False):
                        continue
                    values = [bar.get(key) for key in ("open", "high", "low", "close")]
                    if not bar.get("openTime") or any(value is None for value in values):
                        continue
                    candles.append({
                        "timestamp": bar["openTime"],
                        "open": float(bar["open"]),
                        "high": float(bar["high"]),
                        "low": float(bar["low"]),
                        "close": float(bar["close"]),
                        "volume": float(bar.get("tickVolume") or 0)
                    })

                candles.sort(key=lambda candle: candle["timestamp"])
                candles = candles[-limit:]
                source = "Biquote MT5 feed"
                volume_type = "tick_volume"

            else:
                if interval not in ("1h", "1d"):
                    raise HTTPException(422, "Metals/Forex candles support 1h and 1d only.")
                ticker = yahoo_symbols[symbol]
                period = "1mo" if interval == "1h" else "6mo"
                response = await client.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
                    params={"range": period, "interval": interval})
                response.raise_for_status()
                chart = response.json().get("chart", {})
                if chart.get("error") or not chart.get("result"):
                    raise ValueError("Yahoo Finance returned no candle data.")
                result = chart["result"][0]
                quote = result["indicators"]["quote"][0]
                stamps = result.get("timestamp", [])
                candles = []
                for i, stamp in enumerate(stamps):
                    vals = [quote.get(k, [None] * len(stamps))[i] for k in ("open", "high", "low", "close")]
                    if any(v is None for v in vals):
                        continue
                    volumes = quote.get("volume") or [0] * len(stamps)
                    candles.append({"timestamp": datetime.fromtimestamp(float(stamp), timezone.utc).isoformat(),
                                    "open": float(vals[0]), "high": float(vals[1]), "low": float(vals[2]),
                                    "close": float(vals[3]), "volume": float(volumes[i] or 0)})
                candles = candles[-limit:]
                source = "Yahoo Finance chart data"
                volume_type = "reported_volume"

        # Provider timestamps are candle-open times. Remove any still-forming bar
        # before calculating indicators; malformed/future rows remain for quality rejection.
        from market_quality import assess_candle_quality, filter_closed_candles
        provider_candle_count = len(candles)
        candles = filter_closed_candles(candles, interval)
        excluded_open_candles = provider_candle_count - len(candles)
        if len(candles) < 60:
            raise ValueError(f"Only {len(candles)} closed candles remain after excluding open bars; at least 60 are required.")

        quality = assess_candle_quality(candles, interval)
        if not quality["valid"]:
            raise ValueError("Market data quality gate rejected feed: " + "; ".join(quality["issues"]))

        return {"symbol": symbol, "interval": interval, "candles": candles,
                "source": source, "volume_type": volume_type, "count": len(candles),
                "provider_candle_count": provider_candle_count,
                "excluded_open_candles": excluded_open_candles,
                "quality": quality}
    except HTTPException:
        raise
    except httpx.HTTPStatusError as exc:
        # httpx.HTTPStatusError.__str__ is often empty; preserve provider status
        # and a short response body so market-data outages are diagnosable.
        body = (exc.response.text or "").strip().replace("\\n", " ")[:160]
        detail = body or "empty provider response"
        raise HTTPException(
            502,
            f"Could not retrieve historical candles: provider HTTP {exc.response.status_code}: {detail}",
        )
    except httpx.RequestError as exc:
        detail = str(exc).strip()[:120] or "no additional detail"
        raise HTTPException(
            502,
            f"Could not retrieve historical candles: network {type(exc).__name__}: {detail}",
        )
    except Exception as exc:
        detail = str(exc).strip()[:160] or "no additional detail"
        raise HTTPException(
            502,
            f"Could not retrieve historical candles: {type(exc).__name__}: {detail}",
        )
@app.get("/api/risk/config")
def risk_config(x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    return {"max_risk_pct": MAX_RISK_PCT, "live_trading": False,
            "rules": ["حداکثر ریسک پیش‌فرض هر معامله ۱٪", "حد ضرر الزامی",
                      "معاملات فقط شبیه‌سازی می‌شوند"]}


@app.post("/api/risk/check")
def risk_check(payload: RiskRequest, x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    return assess_risk(payload)


@app.get("/api/paper/wallet")
def get_paper_wallet(x_hamrah_token: str | None = Header(default=None)):
    """Return the owner's persistent virtual wallet and immutable PnL ledger."""
    authorize_dashboard(x_hamrah_token)
    with db() as con:
        account = con.execute(
            "SELECT initial_balance,currency,created_at FROM paper_wallet_accounts WHERE id=1"
        ).fetchone()
        totals = con.execute(
            """SELECT COALESCE(SUM(amount),0) AS realized_pnl,
                      COUNT(*) AS ledger_entries
               FROM paper_wallet_ledger"""
        ).fetchone()
        reserved = con.execute(
            "SELECT COALESCE(SUM(risk_amount),0) AS reserved_risk "
            "FROM paper_trades WHERE status='OPEN'"
        ).fetchone()
        entries = con.execute(
            "SELECT id,trade_id,entry_type,amount,description,created_at "
            "FROM paper_wallet_ledger ORDER BY id DESC LIMIT 50"
        ).fetchall()
    initial = float(account["initial_balance"])
    realized = float(totals["realized_pnl"])
    balance = initial + realized
    locked = float(reserved["reserved_risk"])
    return {
        "wallet_type": "paper", "currency": account["currency"],
        "initial_balance": round(initial, 8), "realized_pnl": round(realized, 8),
        "balance": round(balance, 8), "reserved_risk": round(locked, 8),
        "available_balance": round(balance - locked, 8),
        "ledger_entries": int(totals["ledger_entries"]),
        "entries": [dict(row) for row in entries],
        "live_trading": False, "deposits_enabled": False, "withdrawals_enabled": False
    }


@app.get("/api/paper/trades")
def list_paper_trades(x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    with db() as con:
        rows = con.execute("SELECT * FROM paper_trades ORDER BY id DESC LIMIT 200").fetchall()
    return {"items": [dict(row) for row in rows]}


@app.get("/api/paper/performance")
def paper_performance(x_hamrah_token: str | None = Header(default=None)):
    """Summarize realized paper results only; no forecast accuracy is inferred from PnL."""
    authorize_dashboard(x_hamrah_token)
    from research_performance import summarize_paper_performance
    with db() as con:
        rows = con.execute(
            """SELECT id,market,symbol,side,pnl,created_at,closed_at,strategy,exit_reason
               FROM paper_trades WHERE status='CLOSED' AND pnl IS NOT NULL
               ORDER BY closed_at ASC,id ASC"""
        ).fetchall()
    return summarize_paper_performance([dict(row) for row in rows])


@app.post("/api/paper/trades")
def create_paper_trade(payload: PaperTradeRequest, x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    with db() as con:
        account = con.execute(
            "SELECT initial_balance FROM paper_wallet_accounts WHERE id=1"
        ).fetchone()
        realized = con.execute(
            "SELECT COALESCE(SUM(amount),0) AS total FROM paper_wallet_ledger"
        ).fetchone()["total"]
        reserved = con.execute(
            "SELECT COALESCE(SUM(risk_amount),0) AS total FROM paper_trades WHERE status='OPEN'"
        ).fetchone()["total"]
    wallet_balance = float(account["initial_balance"]) + float(realized)
    available_balance = wallet_balance - float(reserved)
    risk = assess_risk(payload.model_copy(update={"balance": wallet_balance}))
    if risk["risk_amount"] > available_balance:
        raise HTTPException(400, detail={
            "message": "موجودی آزاد کیف پول آزمایشی برای این ریسک کافی نیست.",
            "available_balance": round(available_balance, 8),
            "required_risk": risk["risk_amount"]
        })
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
    try:
        with db() as con:
            opened = con.execute(
                "SELECT id FROM paper_trades WHERE status='OPEN' LIMIT 1"
            ).fetchone()
            if opened:
                raise HTTPException(409, detail={
                    "message": "An open paper trade already exists. Close it before opening another.",
                    "open_trade_id": opened["id"]
                })
            values = (payload.market, payload.symbol.upper(), payload.side, payload.entry,
                      payload.stop_loss, payload.size, risk["risk_amount"], now_iso(),
                      payload.take_profit, int(payload.auto_manage), payload.strategy, payload.max_hold_minutes)
            if USE_POSTGRES:
                row = con.execute(
                    """INSERT INTO paper_trades
                    (market,symbol,side,entry,stop_loss,size,risk_amount,created_at,
                     take_profit,auto_manage,strategy,max_hold_minutes)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""", values
                ).fetchone()
                trade_id = row["id"]
            else:
                cur = con.execute(
                    """INSERT INTO paper_trades
                    (market,symbol,side,entry,stop_loss,size,risk_amount,created_at,
                     take_profit,auto_manage,strategy,max_hold_minutes)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""", values
                )
                trade_id = cur.lastrowid
    except Exception as exc:
        if isinstance(exc, sqlite3.IntegrityError) or getattr(exc, "sqlstate", None) == "23505":
            raise HTTPException(409, detail={
                "message": "An open paper trade already exists. Close it before opening another."
            }) from exc
        raise
    return {"id": trade_id, "status": "OPEN", "risk": risk,
            "message": "معامله آزمایشی ثبت شد؛ هیچ سفارشی به صرافی یا بروکر ارسال نشد."}


@app.post("/api/paper/trades/{trade_id}/cancel")
def cancel_paper_trade(trade_id: int, x_hamrah_token: str | None = Header(default=None)):
    """Cancel an open paper trade without fabricating an exit price or PnL."""
    authorize_dashboard(x_hamrah_token)
    with db() as con:
        row = con.execute("SELECT * FROM paper_trades WHERE id=?", (trade_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "معامله پیدا نشد.")
        if row["status"] != "OPEN":
            raise HTTPException(409, "این معامله قبلاً تعیین تکلیف شده است.")
        updated = con.execute(
            "UPDATE paper_trades SET status='CANCELLED', auto_manage=0, closed_at=?, exit_reason=? WHERE id=? AND status='OPEN'",
            (now_iso(), "manual_cancel", trade_id)
        )
        if updated.rowcount != 1:
            raise HTTPException(409, "Trade status changed concurrently; refresh and try again.")
    return {"id": trade_id, "status": "CANCELLED",
            "message": "معامله آزمایشی لغو شد؛ قیمت خروج و سود/زیان ساختگی ثبت نشد."}


@app.post("/api/paper/trades/{trade_id}/close")
def close_paper_trade(trade_id: int, payload: CloseTradeRequest, x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    with db() as con:
        row = con.execute("SELECT * FROM paper_trades WHERE id=?", (trade_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "معامله پیدا نشد.")
        if row["status"] != "OPEN":
            raise HTTPException(409, "این معامله قبلاً بسته شده است.")
        direction = 1 if row["side"] == "long" else -1
        pnl = (payload.exit_price - row["entry"]) * row["size"] * direction
        updated = con.execute(
            "UPDATE paper_trades SET status='CLOSED', exit_price=?, pnl=?, closed_at=?, exit_reason=? WHERE id=? AND status='OPEN'",
            (payload.exit_price, pnl, now_iso(), payload.reason, trade_id)
        )
        if updated.rowcount != 1:
            raise HTTPException(409, "Trade status changed concurrently; refresh and try again.")
        con.execute(
            """INSERT INTO paper_wallet_ledger
               (trade_id,entry_type,amount,description,created_at)
               VALUES (?,?,?,?,?) ON CONFLICT (trade_id) DO NOTHING""",
            (trade_id, "realized_pnl", pnl, "سود/زیان معامله آزمایشی", now_iso())
        )
    return {"id": trade_id, "status": "CLOSED", "pnl": round(pnl, 8),
            "message": "نتیجه شبیه‌سازی ثبت شد؛ کارمزد و لغزش هنوز در این نسخه لحاظ نشده‌اند."}



def _ema(values: list[float], period: int) -> float:
    alpha = 2.0 / (period + 1)
    value = values[0]
    for item in values[1:]:
        value = alpha * item + (1 - alpha) * value
    return value


def _technical_signal(candles: list[dict], balance: float, max_risk_pct: float) -> dict:
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    volumes = [float(c.get("volume", 0)) for c in candles]
    if len(closes) < 60:
        raise HTTPException(422, "برای تحلیل معتبر حداقل ۶۰ کندل لازم است.")
    ema20, ema50 = _ema(closes[-80:], 20), _ema(closes[-100:], 50)
    # Use Wilder smoothing for standard RSI(14) and ATR(14), seeded from history.
    rsi = wilder_rsi(closes, 14)
    atr = wilder_atr(highs, lows, closes, 14)
    # Calculate MACD line and signal line from the same full close series.
    macd_hist = macd_histogram(closes, 12, 26, 9)
    structure_bias = market_structure_bias(highs, lows, closes, 20)
    # Require at least 80% non-zero coverage in the prior 20 bars; sparse
    # provider volume must not inflate the ratio by depressing its baseline.
    volume_ratio_value, volume_available = volume_ratio(volumes, period=20, min_coverage=0.8)
    volume_ratio_value = max(0.0, volume_ratio_value) if volume_available else 0.0
    last = closes[-1]
    long_points = sum([ema20 > ema50, last > ema20, macd_hist > 0, 50 <= rsi <= 68, volume_ratio_value >= 0.8])
    short_points = sum([ema20 < ema50, last < ema20, macd_hist < 0, 32 <= rsi <= 50, volume_ratio_value >= 0.8])
    side = "long" if long_points >= 4 and 50 <= rsi <= 68 and long_points > short_points else "short" if short_points >= 4 and 32 <= rsi <= 50 and short_points > long_points else None
    points = long_points if side == "long" else short_points if side == "short" else max(long_points, short_points)
    common = {
        "signal": side or "wait", "confidence": round(points * 20, 1),
        "indicators": {"ema20": round(ema20, 8), "ema50": round(ema50, 8),
            "rsi14": round(rsi, 2), "atr14": round(atr, 8),
            "macd_histogram": round(macd_hist, 8), "volume_ratio": round(volume_ratio_value, 3),
            "volume_available": volume_available},
        "score": {"long": long_points, "short": short_points},
        "market_structure": {"bias": structure_bias, "lookback": 20},
        "entry_reference": last,
        "notice": "تحلیل تکنیکال قاعده‌محور است؛ پیش‌بینی قطعی یا توصیه سرمایه‌گذاری نیست. پیشنهاد باید توسط کاربر تأیید شود."
    }
    if side is None or atr <= 0:
        return {**common, "tradable": False, "reason": "هم‌جهتی کافی شاخص‌ها وجود ندارد؛ سیستم از ورود صرف‌نظر می‌کند."}
    distance = atr * 1.5
    risk_cash = balance * max_risk_pct / 100
    return {**common, "tradable": True, "side": side,
        "stop_loss": round(last-distance if side == "long" else last+distance, 8),
        "take_profit": round(last+2*distance if side == "long" else last-2*distance, 8),
        "size": round(risk_cash/distance, 8), "risk_amount": round(risk_cash, 8),
        "risk_reward": 2.0, "strategy": "HAMRAH-TECH-v1"}


@app.post("/api/strategy/analyze")
async def analyze_strategy(
    payload: StrategyRequest,
    x_hamrah_token: str | None = Header(default=None),
    x_research_token: str | None = Header(default=None),
):
    if isinstance(x_research_token, str) and x_research_token:
        authorize_research_worker(x_research_token)
    else:
        authorize_dashboard(x_hamrah_token)
    # Strategy sizing must use the server-owned paper wallet, never a client-supplied balance.
    with db() as con:
        wallet_account = con.execute(
            "SELECT initial_balance FROM paper_wallet_accounts WHERE id=1"
        ).fetchone()
        wallet_pnl = con.execute(
            "SELECT COALESCE(SUM(amount),0) AS total FROM paper_wallet_ledger"
        ).fetchone()["total"]
    wallet_balance = float(wallet_account["initial_balance"]) + float(wallet_pnl)
    candles_result = await market_klines(payload.symbol, payload.interval, 128)
    result = _technical_signal(candles_result["candles"], wallet_balance, payload.max_risk_pct)
    result["paper_wallet_balance"] = round(wallet_balance, 8)
    result["data_quality"] = candles_result.get("quality", {})
    result["data_source"] = candles_result.get("source")
    result["provider_candle_count"] = candles_result.get("provider_candle_count", candles_result.get("count"))
    result["excluded_open_candles"] = candles_result.get("excluded_open_candles", 0)

    # A directional candidate must agree with every configured higher timeframe.
    if result.get("signal") in ("long", "short"):
        if payload.interval == "15m":
            higher_intervals = ("1h", "4h")
        elif payload.interval == "1h":
            higher_intervals = ("4h", "1d") if payload.symbol in ("BTCUSD", "ETHUSD") else ("1d",)
        elif payload.interval == "4h":
            higher_intervals = ("1d",) if payload.symbol in ("BTCUSD", "ETHUSD") else ()
        else:
            higher_intervals = ()
        if higher_intervals:
            fetched = await asyncio.gather(
                *(market_klines(payload.symbol, frame, 128) for frame in higher_intervals),
                return_exceptions=True,
            )
            higher_candles = {
                frame: (item["candles"] if isinstance(item, dict) else None)
                for frame, item in zip(higher_intervals, fetched)
            }
        else:
            higher_candles = {}
        mtf = assess_multi_timeframe(result["signal"], higher_candles)
    else:
        mtf = {
            "status": "not_evaluated",
            "confirmed": False,
            "timeframes": {},
            "reason": "Primary strategy did not produce a directional candidate.",
        }
    result["multi_timeframe"] = mtf
    if result.get("tradable") and not mtf["confirmed"]:
        result["tradable"] = False
        result["signal"] = "wait"
        result["reason"] = "تأیید چندبازه‌ای دریافت نشد: " + mtf["reason"]

    async with httpx.AsyncClient(timeout=8.0) as client:
        quote = await crypto_price(client, payload.symbol)
    entry = float(quote["price"])
    result["symbol"] = {"BTCUSD":"BTC/USD","ETHUSD":"ETH/USD","SOLUSD":"SOL/USD",
                        "XRPUSD":"XRP/USD"}[payload.symbol]
    result["interval"] = payload.interval
    result["max_hold_minutes"] = {"15m": 240, "1h": 1440, "4h": 2880, "1d": 10080}[payload.interval]
    result["entry_reference"] = entry
    # Rebase every directional candidate's stop, target and size to the same
    # live reference price, even when MTF later blocks it. This keeps the
    # diagnostic risk geometry internally consistent without making it tradable.
    side = result.get("side")
    atr = float((result.get("indicators") or {}).get("atr14") or 0)
    if side in ("long", "short") and atr > 0 and entry > 0:
        distance = atr * 1.5
        result["stop_loss"] = round(entry-distance if side == "long" else entry+distance, 8)
        result["take_profit"] = round(entry+2*distance if side == "long" else entry-2*distance, 8)
        actual_risk_per_unit = abs(entry - result["stop_loss"])
        raw_size = (wallet_balance*payload.max_risk_pct/100) / actual_risk_per_unit
        # Conservative paper-only sizing: never exceed 1x notional versus virtual balance.
        raw_size = min(raw_size, wallet_balance / entry)
        result["size"] = math.floor(raw_size * 100000000) / 100000000
        result["risk_amount"] = round(actual_risk_per_unit * result["size"], 8)
        result["risk_reward"] = 2.0
        if result["size"] <= 0 and result.get("tradable"):
            result["tradable"] = False
            result["reason"] = "Position size is too small for the virtual wallet balance."
    # Eight deterministic specialist agents review every candidate. A failed
    # consensus or risk gate can veto a signal, never increase its risk.
    multi_agent = evaluate_agents(result, wallet_balance, payload.max_risk_pct)
    result["multi_agent"] = multi_agent
    if not multi_agent["approved"]:
        result["tradable"] = False
        result["signal"] = "wait"
        result["reason"] = result.get("reason") or multi_agent["reason"]
    return result


@app.post("/api/research/backtest")
async def research_backtest(
    payload: BacktestRequest,
    x_hamrah_token: str | None = Header(default=None)
):
    """Owner-only historical simulation; does not create paper or live orders."""
    authorize_dashboard(x_hamrah_token)
    if payload.fast_ema >= payload.slow_ema:
        raise HTTPException(422, "fast_ema must be lower than slow_ema.")
    candles_result = await market_klines(payload.symbol, payload.interval, 512)
    quality = candles_result.get("quality") or {}
    if not quality.get("valid"):
        raise HTTPException(422, "Backtest blocked by market data quality gate.")
    try:
        result = run_ema_holdout_backtest(
            candles_result["candles"], fast=payload.fast_ema, slow=payload.slow_ema,
            fee_bps=payload.fee_bps, slippage_bps=payload.slippage_bps,
            max_hold_bars=payload.max_hold_bars
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    result.update({"symbol": payload.symbol, "interval": payload.interval,
                   "data_source": candles_result["source"],
                   "data_quality": quality})
    return result


@app.post("/api/research/history/sync")
async def sync_research_history(
    payload: HistorySyncRequest,
    x_hamrah_token: str | None = Header(default=None)
):
    """Owner-only paginated read-only candle backfill; no order or wallet operations."""
    authorize_dashboard(x_hamrah_token)
    if payload.days + payload.end_days_ago > 1825:
        raise HTTPException(422, "Historical segment must end within five years.")
    try:
        candles = await fetch_coinbase_history(
            payload.symbol, payload.interval, payload.days,
            end_days_ago=payload.end_days_ago
        )
    except (ValueError, httpx.HTTPError) as exc:
        raise HTTPException(502, f"Historical data provider failed: {str(exc)[:240]}") from exc

    from market_quality import assess_candle_quality, historical_validation_time
    # Historical segments may be out of order or contain malformed timestamps.
    # Pick the newest parseable timestamp without masking rows the quality gate rejects.
    segment_validation_time = historical_validation_time(candles, payload.interval)
    quality = assess_candle_quality(candles, payload.interval, now=segment_validation_time)
    if len(candles) < 60 or not quality["valid"]:
        raise HTTPException(422, {
            "message": "Historical data failed the quality gate.",
            "count": len(candles), "quality": quality,
        })

    source = "Coinbase Exchange public historical candles"
    updated_at = now_iso()
    rows_by_interval = {payload.interval: candles}
    # A single 1h import also creates aligned 4h bars, avoiding a second provider backfill.
    if payload.interval == "1h":
        four_hour = aggregate_hourly_to_four_hour(candles)
        if len(four_hour) >= 60:
            four_hour_validation_time = historical_validation_time(four_hour, "4h")
            four_hour_quality = assess_candle_quality(
                four_hour, "4h", now=four_hour_validation_time
            )
            if four_hour_quality["valid"]:
                rows_by_interval["4h"] = four_hour

    values = []
    for interval_name, rows in rows_by_interval.items():
        values.extend(
            (payload.symbol, interval_name, candle["timestamp"],
             candle["open"], candle["high"], candle["low"], candle["close"],
             candle.get("volume", 0.0), source, updated_at)
            for candle in rows
        )
    with db() as con:
        con.executemany(
            """INSERT INTO historical_market_candles
               (symbol,interval,candle_time,open,high,low,close,volume,source,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT (symbol,interval,candle_time) DO UPDATE SET
                 open=excluded.open, high=excluded.high, low=excluded.low,
                 close=excluded.close, volume=excluded.volume,
                 source=excluded.source, updated_at=excluded.updated_at""",
            values
        )
        totals = {}
        for interval_name in rows_by_interval:
            totals[interval_name] = con.execute(
                "SELECT COUNT(*) AS count FROM historical_market_candles WHERE symbol=? AND interval=?",
                (payload.symbol, interval_name)
            ).fetchone()["count"]
    return {
        "stored_by_interval": {name: len(rows) for name, rows in rows_by_interval.items()},
        "total_stored_by_interval": totals,
        "symbol": payload.symbol, "interval": payload.interval,
        "requested_days": payload.days, "end_days_ago": payload.end_days_ago,
        "oldest": candles[0]["timestamp"], "newest": candles[-1]["timestamp"],
        "source": source, "quality": quality, "live_trading": False,
        "notice": "Historical candles are stored for research only; no orders are created."
    }


@app.get("/api/research/history/diagnostics")
def research_history_diagnostics(
    symbol: Literal["BTCUSD", "ETHUSD"] = "BTCUSD",
    interval: Literal["1h", "1d"] = "1h",
    x_hamrah_token: str | None = Header(default=None),
):
    """Owner-only, read-only integrity report for persisted research candles."""
    authorize_dashboard(x_hamrah_token)
    with db() as con:
        rows = con.execute(
            """SELECT candle_time, open, high, low, close, volume, source, updated_at
               FROM historical_market_candles
               WHERE symbol=? AND interval=?
               ORDER BY candle_time ASC""",
            (symbol, interval),
        ).fetchall()

    candles = [{
        "timestamp": row["candle_time"],
        "open": float(row["open"]),
        "high": float(row["high"]),
        "low": float(row["low"]),
        "close": float(row["close"]),
        "volume": float(row["volume"]),
    } for row in rows]
    from market_quality import assess_candle_quality
    quality = assess_candle_quality(candles, interval)
    source_counts = {}
    updated_values = []
    for row in rows:
        source_name = str(row["source"] or "unknown")
        source_counts[source_name] = source_counts.get(source_name, 0) + 1
        if row["updated_at"]:
            updated_values.append(str(row["updated_at"]))

    return {
        "symbol": symbol,
        "interval": interval,
        "read_only": True,
        "research_only": True,
        "live_trading": False,
        "candle_count": len(candles),
        "oldest_candle_at": candles[0]["timestamp"] if candles else None,
        "latest_candle_at": candles[-1]["timestamp"] if candles else None,
        "last_updated_at": max(updated_values) if updated_values else None,
        "first_updated_at": min(updated_values) if updated_values else None,
        "source_counts": source_counts,
        "quality": quality,
        "notice": "Diagnostics only. No candles are inserted, updated, or deleted.",
    }


@app.post("/api/research/history/backfill/next")
async def backfill_next_research_history(
    x_research_token: str | None = Header(default=None)
):
    """Worker-only, one-segment-at-a-time historical research backfill."""
    authorize_research_worker(x_research_token)

    symbols = ("BTCUSD", "ETHUSD")
    intervals = ("1h", "1d")
    segment_days = 90
    segment_count = 20
    source = "Coinbase Exchange public historical candles"
    stamp = now_iso()

    # Seed only the four explicitly approved queues.
    with db() as con:
        for symbol in symbols:
            for interval_name in intervals:
                con.execute(
                    """INSERT INTO research_history_backfill_progress
                       (symbol, interval, next_segment_index, status, updated_at)
                       VALUES (?, ?, 0, 'pending', ?)
                       ON CONFLICT (symbol, interval) DO NOTHING""",
                    (symbol, interval_name, stamp),
                )
        progress = con.execute(
            """SELECT symbol, interval, next_segment_index, status
               FROM research_history_backfill_progress
               WHERE status IN ('pending', 'error')
                 AND symbol IN (?, ?)
                 AND interval IN (?, ?)
               ORDER BY updated_at ASC, symbol ASC, interval ASC
               LIMIT 1""",
            (*symbols, *intervals),
        ).fetchone()

    if progress is None:
        return {
            "status": "completed",
            "message": "No pending historical backfill segments remain.",
            "live_trading": False,
            "research_only": True,
        }

    symbol = progress["symbol"]
    interval_name = progress["interval"]
    segment_index = int(progress["next_segment_index"])

    # Fail closed if persisted progress is outside the fixed queue definition.
    if (
        symbol not in symbols
        or interval_name not in intervals
        or not 0 <= segment_index < segment_count
    ):
        raise HTTPException(500, "Invalid historical backfill queue state.")

    end_days_ago = segment_index * segment_days

    def mark_segment_error(message: str) -> None:
        with db() as con:
            con.execute(
                """UPDATE research_history_backfill_progress
                   SET status='error', last_error=?, updated_at=?
                   WHERE symbol=? AND interval=? AND next_segment_index=?
                     AND status IN ('pending', 'error')""",
                (message[:500], now_iso(), symbol, interval_name, segment_index),
            )

    try:
        candles = await fetch_coinbase_history(
            symbol, interval_name, segment_days,
            end_days_ago=end_days_ago,
        )
    except (ValueError, httpx.HTTPError) as exc:
        mark_segment_error(f"Coinbase provider error: {str(exc)[:400]}")
        raise HTTPException(
            502, f"Historical data provider failed: {str(exc)[:240]}"
        ) from exc
    except Exception as exc:
        mark_segment_error(
            f"Unexpected historical backfill error: {type(exc).__name__}: {str(exc)[:350]}"
        )
        raise HTTPException(
            500,
            "Historical backfill failed unexpectedly; progress was not advanced.",
        ) from exc

    # Empty or short provider responses are NOT treated as proof of exhaustion.
    if len(candles) < 60:
        message = f"Insufficient candles for segment: received {len(candles)}; minimum is 60."
        mark_segment_error(message)
        raise HTTPException(422, {
            "message": "Historical segment is incomplete; progress was not advanced.",
            "count": len(candles),
        })

    from market_quality import assess_candle_quality, historical_validation_time

    segment_validation_time = historical_validation_time(candles, interval_name)
    quality = assess_candle_quality(
        candles, interval_name, now=segment_validation_time
    )
    if not quality["valid"]:
        mark_segment_error("Historical segment failed candle quality validation.")
        raise HTTPException(422, {
            "message": "Historical segment failed the quality gate; progress was not advanced.",
            "count": len(candles),
            "quality": quality,
        })

    rows_by_interval = {interval_name: candles}
    if interval_name == "1h":
        four_hour = aggregate_hourly_to_four_hour(candles)
        if len(four_hour) >= 60:
            four_hour_validation_time = historical_validation_time(four_hour, "4h")
            quality4 = assess_candle_quality(
                four_hour, "4h", now=four_hour_validation_time
            )
            if quality4["valid"]:
                rows_by_interval["4h"] = four_hour

    updated_at = now_iso()
    values = []
    for interval_key, rows in rows_by_interval.items():
        values.extend(
            (
                symbol, interval_key, candle["timestamp"],
                candle["open"], candle["high"], candle["low"],
                candle["close"], candle.get("volume", 0.0),
                source, updated_at,
            )
            for candle in rows
        )

    next_index = segment_index + 1
    next_status = "completed" if next_index >= segment_count else "pending"

    # Compare-and-swap plus candle writes share one transaction.
    # Concurrent requests may fetch the same segment, but only one can commit it.
    with db() as con:
        claimed = con.execute(
            """UPDATE research_history_backfill_progress
               SET next_segment_index=?, status=?,
                   last_segment_oldest=?, last_segment_newest=?,
                   last_error=NULL, updated_at=?
               WHERE symbol=? AND interval=? AND next_segment_index=?
                 AND status IN ('pending', 'error')""",
            (
                next_index, next_status,
                candles[0]["timestamp"], candles[-1]["timestamp"],
                updated_at, symbol, interval_name, segment_index,
            ),
        )
        if claimed.rowcount != 1:
            raise HTTPException(
                409, "This backfill segment was already claimed or changed."
            )

        con.executemany(
            """INSERT INTO historical_market_candles
               (symbol,interval,candle_time,open,high,low,close,volume,source,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT (symbol,interval,candle_time) DO UPDATE SET
                 open=excluded.open, high=excluded.high, low=excluded.low,
                 close=excluded.close, volume=excluded.volume,
                 source=excluded.source, updated_at=excluded.updated_at""",
            values,
        )

    return {
        "status": next_status,
        "symbol": symbol,
        "interval": interval_name,
        "segment_index": segment_index,
        "segments_completed": next_index,
        "segments_total": segment_count,
        "requested_days": segment_days,
        "end_days_ago": end_days_ago,
        "stored_by_interval": {
            name: len(rows) for name, rows in rows_by_interval.items()
        },
        "oldest": candles[0]["timestamp"],
        "newest": candles[-1]["timestamp"],
        "quality": quality,
        "research_only": True,
        "live_trading": False,
        "notice": "Historical candles are stored for research only; no orders are created.",
    }


@app.post("/api/research/walk-forward")
async def research_walk_forward(
    payload: BacktestRequest,
    x_hamrah_token: str | None = Header(default=None)
):
    """Owner-only expanding-window research; prefers persisted long history."""
    authorize_dashboard(x_hamrah_token)
    if payload.fast_ema >= payload.slow_ema:
        raise HTTPException(422, "fast_ema must be lower than slow_ema.")

    with db() as con:
        stored_rows = con.execute(
            """SELECT candle_time,open,high,low,close,volume
               FROM historical_market_candles
               WHERE symbol=? AND interval=? ORDER BY candle_time ASC""",
            (payload.symbol, payload.interval)
        ).fetchall()

    if len(stored_rows) >= 512:
        candles = [{
            "timestamp": row["candle_time"], "open": float(row["open"]),
            "high": float(row["high"]), "low": float(row["low"]),
            "close": float(row["close"]), "volume": float(row["volume"])
        } for row in stored_rows]
        from market_quality import assess_candle_quality
        quality = assess_candle_quality(candles, payload.interval)
        data_source = "Coinbase Exchange public historical candles (persistent store)"
        history_mode = "persistent"
    else:
        candles_result = await market_klines(payload.symbol, payload.interval, 512)
        candles = candles_result["candles"]
        quality = candles_result.get("quality") or {}
        data_source = candles_result["source"]
        history_mode = "recent_provider_fallback"

    if not quality.get("valid"):
        raise HTTPException(422, "Walk-forward blocked by market data quality gate.")
    try:
        result = run_ema_walk_forward_backtest(
            candles, fast=payload.fast_ema, slow=payload.slow_ema,
            fee_bps=payload.fee_bps, slippage_bps=payload.slippage_bps,
            max_hold_bars=payload.max_hold_bars, folds=4, initial_train_fraction=0.40,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    result.update({
        "symbol": payload.symbol, "interval": payload.interval,
        "data_source": data_source, "data_quality": quality,
        "history_mode": history_mode, "historical_candle_count": len(candles),
    })
    return result


@app.post("/api/research/autonomous")
async def autonomous_market_research(
    payload: AutonomousResearchRequest,
    x_hamrah_token: str | None = Header(default=None),
    x_research_token: str | None = Header(default=None),
):
    """Owner/worker-authenticated research; never changes strategy or creates orders."""
    if isinstance(x_research_token, str) and x_research_token:
        authorize_research_worker(x_research_token)
    else:
        authorize_dashboard(x_hamrah_token)
    with db() as con:
        stored_rows = con.execute(
            """SELECT candle_time,open,high,low,close,volume
               FROM historical_market_candles
               WHERE symbol=? AND interval=? ORDER BY candle_time ASC""",
            (payload.symbol, payload.interval)
        ).fetchall()

    if len(stored_rows) >= 300:
        candles = [{
            "timestamp": row["candle_time"], "open": float(row["open"]),
            "high": float(row["high"]), "low": float(row["low"]),
            "close": float(row["close"]), "volume": float(row["volume"])
        } for row in stored_rows]
        from market_quality import assess_candle_quality
        quality = assess_candle_quality(candles, payload.interval)
        data_source = "HAMRAH persistent historical candle store"
        history_mode = "persistent"

        # Refresh only when staleness is the sole quality issue.
        if not quality.get("valid") and quality.get("issues") == ["latest candle is stale"]:
            candles_result = await market_klines(payload.symbol, payload.interval, 512)
            candles = candles_result["candles"]
            quality = candles_result.get("quality") or {}
            data_source = candles_result["source"]
            history_mode = "recent_provider_fallback"
    else:
        candles_result = await market_klines(payload.symbol, payload.interval, 512)
        candles = candles_result["candles"]
        quality = candles_result.get("quality") or {}
        data_source = candles_result["source"]
        history_mode = "recent_provider_fallback"

    if not quality.get("valid"):
        raise HTTPException(422, "Autonomous research blocked by market data quality gate.")
    dataset_rows = [
        {
            "timestamp": str(candle["timestamp"]),
            "open": float(candle["open"]),
            "high": float(candle["high"]),
            "low": float(candle["low"]),
            "close": float(candle["close"]),
            "volume": float(candle.get("volume", 0) or 0),
        }
        for candle in candles
    ]
    dataset_encoded = json.dumps(
        {"symbol": payload.symbol, "interval": payload.interval, "candles": dataset_rows},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    dataset_fingerprint = hashlib.sha256(dataset_encoded.encode("utf-8")).hexdigest()
    try:
        result = run_autonomous_ema_research(
            candles, symbol=payload.symbol, interval=payload.interval,
            fee_bps=payload.fee_bps, slippage_bps=payload.slippage_bps,
            training_fraction=payload.training_fraction,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    result.update({
        "data_source": data_source, "data_quality": quality,
        "history_mode": history_mode, "historical_candle_count": len(candles),
        "dataset_fingerprint": dataset_fingerprint,
        "latest_candle_timestamp": dataset_rows[-1]["timestamp"],
        "research_only": True,
    })
    return result


@app.post("/api/paper/monitor")
async def monitor_paper_trades(
    x_hamrah_token: str | None = Header(default=None),
    x_research_token: str | None = Header(default=None),
):
    """Monitor owner-approved paper trades and report per-trade failures."""
    if isinstance(x_research_token, str) and x_research_token:
        authorize_research_worker(x_research_token)
    else:
        authorize_dashboard(x_hamrah_token)
    with db() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT * FROM paper_trades WHERE status='OPEN' AND auto_manage=1"
        ).fetchall()]
    if not rows:
        return {
            "checked": 0, "closed": [], "failed": [], "skipped": [],
            "healthy": True,
            "message": "هیچ معامله خودمدیریتی بازی وجود ندارد."
        }

    closed = []
    failed = []
    skipped = []
    async with httpx.AsyncClient(timeout=8.0) as client:
        for row in rows:
            trade_id = row["id"]
            try:
                symbol = row["symbol"].replace("/", "").upper()
                # Runtime kill-switch: legacy non-crypto paper positions stay in
                # history but are never refreshed or auto-managed in crypto-only mode.
                if row["market"] != "Crypto" or symbol not in ACTIVE_CRYPTO_PAIRS:
                    skipped.append({
                        "id": trade_id, "reason": "market_disabled_crypto_only"
                    })
                    continue
                quote = await crypto_price(client, symbol)

                price = float(quote["price"])
                if not math.isfinite(price) or price <= 0:
                    raise ValueError("Market data returned a non-positive or non-finite price.")

                hit_stop = price <= row["stop_loss"] if row["side"] == "long" else price >= row["stop_loss"]
                target = row.get("take_profit")
                hit_target = target is not None and (
                    price >= target if row["side"] == "long" else price <= target
                )
                age_minutes = None
                try:
                    opened = datetime.fromisoformat(row["created_at"])
                    if opened.tzinfo is None:
                        opened = opened.replace(tzinfo=timezone.utc)
                    age_minutes = (datetime.now(timezone.utc) - opened).total_seconds() / 60
                except (TypeError, ValueError):
                    failed.append({
                        "id": trade_id, "stage": "trade_age",
                        "error": "Invalid created_at timestamp; time-based exit was not evaluated."
                    })

                hit_time = (
                    age_minutes is not None
                    and age_minutes >= int(row.get("max_hold_minutes") or 1440)
                )
                if not (hit_stop or hit_target or hit_time):
                    continue

                reason = "stop_loss" if hit_stop else "take_profit" if hit_target else "time_exit"
                direction = 1 if row["side"] == "long" else -1
                pnl = (price - row["entry"]) * row["size"] * direction
                closed_at = now_iso()
                with db() as con:
                    updated = con.execute(
                        "UPDATE paper_trades SET status='CLOSED',exit_price=?,pnl=?,closed_at=?,exit_reason=? WHERE id=? AND status='OPEN'",
                        (price, pnl, closed_at, reason, trade_id)
                    )
                    if updated.rowcount == 1:
                        con.execute(
                            """INSERT INTO paper_wallet_ledger
                               (trade_id,entry_type,amount,description,created_at)
                               VALUES (?,?,?,?,?) ON CONFLICT (trade_id) DO NOTHING""",
                            (trade_id, "realized_pnl", pnl,
                             "سود/زیان خروج خودکار آزمایشی", closed_at)
                        )
                if updated.rowcount == 1:
                    closed.append({
                        "id": trade_id, "reason": reason,
                        "exit_price": price, "pnl": round(pnl, 8)
                    })
            except Exception as exc:
                failed.append({
                    "id": trade_id, "stage": "market_check_or_persist",
                    "error": f"{type(exc).__name__}: {str(exc)[:240]}"
                })

    return {
        "checked": len(rows), "closed": closed, "failed": failed,
        "skipped": skipped, "healthy": not failed,
        "message": "پایش قیمت انجام شد؛ این پایش فقط معاملات مجازی را مدیریت می‌کند."
    }


@app.post("/api/strategy/scan")
async def scan_strategies(
    x_hamrah_token: str | None = Header(default=None),
    x_research_token: str | None = Header(default=None),
):
    """Compare BTC and ETH; optional Chronos-3 + Ollama rank only risk-approved setups."""
    if isinstance(x_research_token, str) and x_research_token:
        authorize_research_worker(x_research_token)
    else:
        authorize_dashboard(x_hamrah_token)
    candidates = []
    failures = []
    chronos_failures = []
    # Keep the automatic research scan focused on the two deepest core crypto markets.
    symbols = (("BTCUSD", "Crypto"), ("ETHUSD", "Crypto"))
    for symbol, market in symbols:
        try:
            item = await analyze_strategy(StrategyRequest(symbol=symbol, interval="1h",
                                                           balance=1.0, max_risk_pct=MAX_RISK_PCT),
                                          x_hamrah_token=x_hamrah_token,
                                          x_research_token=x_research_token)
            item["market"] = market
            item["scan_symbol"] = symbol
            item["kronos"] = {"status": "not_configured"}
            candidates.append(item)
        except Exception as exc:
            failures.append({"symbol": symbol, "error": str(exc.detail if isinstance(exc, HTTPException) else exc)[:180]})

    worker = await worker_health()
    if worker.get("status") == "reachable" and worker.get("kronos") not in ("error", "unavailable"):
        for item in candidates:
            try:
                candles_result = await market_klines(item["scan_symbol"], "1h", 128)
                forecast = await call_worker("/kronos/forecast", {
                    "candles": candles_result["candles"], "pred_len": 12,
                    "interval_minutes": 60, "sample_count": 1
                })
                rows = forecast.get("forecast") or []
                last_close = float(candles_result["candles"][-1]["close"])
                predicted_close = float(rows[-1]["close"]) if rows else None
                change_pct = ((predicted_close / last_close) - 1) * 100 if predicted_close and last_close else None
                item["kronos"] = {
                    "status": "forecast_ready", "model": forecast.get("model"),
                    "predicted_change_pct": round(change_pct, 4) if change_pct is not None else None,
                    "direction": "up" if change_pct is not None and change_pct > 0 else
                                 "down" if change_pct is not None and change_pct < 0 else "flat",
                    "engine": "Chronos-3", "notice": "پیش‌بینی احتمالی قیمت بسته‌شدن؛ به‌تنهایی سیگنال ورود نیست."
                }
            except Exception as exc:
                error_text = str(exc.detail if isinstance(exc, HTTPException) else exc)[:200]
                item["kronos"] = {"status": "unavailable", "message": error_text}
                chronos_failures.append({"symbol": item["scan_symbol"], "error": error_text})

    # Explain every outcome and retain near-consensus setups for observation only.
    for item in candidates:
        item["decision_diagnostics"] = explain_candidate(item)
    watchlist = [
        {
            "symbol": item.get("scan_symbol"),
            "market": item.get("market"),
            "diagnostics": item["decision_diagnostics"],
            "confidence": item.get("confidence"),
            "signal": item.get("signal", "wait"),
        }
        for item in candidates if item["decision_diagnostics"]["watchlist_eligible"]
    ]

    # Persist each scan decision for later, independent outcome evaluation.
    # Snapshotting is observational only and cannot authorize a paper/live order.
    snapshot_time = now_iso()
    with db() as con:
        for item in candidates:
            symbol = str(item.get("scan_symbol") or item.get("symbol") or "UNKNOWN").upper()
            chronos = item.get("kronos") if isinstance(item.get("kronos"), dict) else {}
            predicted = chronos.get("predicted_change_pct")
            signal = item.get("signal", "wait")
            diagnostics = item.get("decision_diagnostics") or {}
            snapshot_payload = {
                "multi_agent": item.get("multi_agent"),
                "multi_timeframe": item.get("multi_timeframe"),
                "data_quality": item.get("data_quality"),
                "kronos": chronos,
                "decision_diagnostics": diagnostics,
                "selection_context": {"tradable": bool(item.get("tradable"))}
            }
            snapshot_key = hashlib.sha256(
                (symbol + "|" + snapshot_time).encode("utf-8")
            ).hexdigest()
            con.execute(
                """INSERT INTO research_signal_snapshots
                   (snapshot_key,symbol,market,interval,observed_at,signal,confidence,
                    direction,predicted_change_pct,diagnostics_json,candidate_json,created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(snapshot_key) DO NOTHING""",
                (snapshot_key, symbol, str(item.get("market") or "Unknown"), "1h",
                 snapshot_time, str(signal), item.get("confidence"),
                 chronos.get("direction"),
                 float(predicted) if isinstance(predicted, (int, float)) and math.isfinite(float(predicted)) else None,
                 json.dumps(diagnostics, ensure_ascii=False, separators=(",", ":")),
                 json.dumps(snapshot_payload, ensure_ascii=False, separators=(",", ":")),
                 snapshot_time)
            )

    eligible = [x for x in candidates if x.get("tradable") and x.get("size", 0) > 0
                and (x.get("multi_agent") or {}).get("approved") is True]
    ai_result = {}
    ollama_error = None
    if eligible and worker.get("status") == "reachable" and worker.get("ollama") == "connected":
        try:
            ai_result = await call_worker("/market/select", {"candidates": candidates})
        except Exception as exc:
            ollama_error = str(exc.detail if isinstance(exc, HTTPException) else exc)[:220]
            ai_result = {"mode": "unavailable", "message": ollama_error}
    elif eligible:
        ollama_error = str(worker.get("message") or ("worker=" + str(worker.get("status")) + ", ollama=" + str(worker.get("ollama"))))[:220]
    best, selection = choose_ai_candidate(candidates, ai_result)
    if ollama_error:
        selection["diagnostic"] = ollama_error
    elif ai_result.get("mode") == "ollama_ai":
        selection["diagnostic"] = "Ollama responded; selection validated against approved candidates."
    if not eligible:
        selection["mode"] = "no_eligible_candidate"
        selection["summary"] = "هیچ بازاری از حداقل ۴ رأی هم‌جهت از ۶ عامل جهت‌دار (در میان ۸ متخصص) و کنترل‌های لازم عبور نکرد."

    # The Agency-inspired prompt specialists add a research-only review to the
    # selected, already risk-approved candidate. Their output never authorizes
    # an entry, changes sizing, or overrides the deterministic risk engine.
    agency_review = {"status": "not_run", "recommendation": "wait",
                     "reason": "no_risk_approved_candidate"}
    if not eligible:
        agency_review["reason"] = "no_risk_approved_candidate"
    elif not best:
        agency_review["reason"] = (
            "market_selector_abstained" if ai_result.get("mode") == "ollama_abstained"
            else "market_selector_unavailable" if ollama_error
            else "no_candidate_selected"
        )
    elif worker.get("status") != "reachable":
        agency_review["reason"] = "worker_unavailable"
    elif worker.get("ollama") != "connected":
        agency_review["reason"] = "ollama_unavailable"
    if best and worker.get("status") == "reachable" and worker.get("ollama") == "connected":
        try:
            agency_review = await run_agency_review({
                "market": best.get("market", "unknown"),
                "symbol": best.get("symbol", "unknown"),
                "timeframe": best.get("interval", "1h"),
                "observed_at": now_iso(),
                "source": "HAMRAH public market-data and deterministic research pipeline",
                "observations": {
                    "candidate": best,
                    "selection": selection,
                    "kronos": best.get("kronos"),
                    "specialist_consensus": best.get("multi_agent"),
                },
            })
        except Exception as exc:
            agency_review = {"status": "unavailable", "recommendation": "wait",
                             "reason": str(exc)[:180]}
    return {
        "as_of": now_iso(), "interval": "1h", "candidates": candidates,
        "watchlist": watchlist,
        "best": best, "selection": selection, "agency_review": agency_review,
        "ai_status": worker, "failures": failures,
        "diagnostics": {"ollama_error": ollama_error, "chronos_failures": chronos_failures},
        "notice": "Ollama ranks only risk-approved setups; Agency prompt specialists provide research-only review; Chronos-3 is supporting research only. Paper trading only."
    }


@app.post("/api/paper/auto-cycle")
async def paper_auto_cycle(
    x_hamrah_token: str | None = Header(default=None),
    x_research_token: str | None = Header(default=None),
):
    """Monitor paper trades and return a proposal; never open a trade automatically."""
    if isinstance(x_research_token, str) and x_research_token:
        authorize_research_worker(x_research_token)
    else:
        authorize_dashboard(x_hamrah_token)
    monitor = await monitor_paper_trades(
        x_hamrah_token=x_hamrah_token, x_research_token=x_research_token
    )
    with db() as con:
        opened = con.execute("SELECT id,market,symbol,side,entry,stop_loss,take_profit FROM paper_trades WHERE status='OPEN'").fetchone()
    if opened:
        return {"action": "manage_existing", "trade": dict(opened),
                "monitor": monitor, "message": "An open paper trade is being managed; no overlapping trade opened."}
    with db() as con:
        last_trade = con.execute("SELECT created_at FROM paper_trades ORDER BY id DESC LIMIT 1").fetchone()
    if last_trade:
        try:
            last_opened = datetime.fromisoformat(last_trade["created_at"])
            if last_opened.tzinfo is None:
                last_opened = last_opened.replace(tzinfo=timezone.utc)
            elapsed = (datetime.now(timezone.utc) - last_opened).total_seconds() / 60
            if elapsed < 60:
                return {"action": "cooldown", "remaining_minutes": round(60 - elapsed, 1),
                        "monitor": monitor,
                        "message": "برای جلوگیری از معامله‌گری بیش‌ازحد، پس از هر ورود یک ساعت مکث اعمال می‌شود."}
        except Exception:
            pass
    scan = await scan_strategies(
        x_hamrah_token=x_hamrah_token, x_research_token=x_research_token
    )
    selection = scan.get("selection") or {}
    if selection.get("mode") != "ollama_ai":
        return {"action": "ai_selection_required", "scan": scan, "monitor": monitor,
                "message": "No automatic paper entry: connected Ollama must select a risk-approved market; AI abstention or fallback never opens a trade."}
    best = scan.get("best")
    if not best:
        return {"action": "wait", "scan": scan, "monitor": monitor,
                "message": "No risk-approved proposal is available."}
    return {"action": "awaiting_owner_approval", "scan": scan,
            "selected": best, "monitor": monitor,
            "message": "Proposal only. An owner must explicitly approve before a paper trade is opened."}

# Optional local AI engines. The inference worker stays on the user's own PC.
class AIChatRequest(APIInputModel):
    message: str = Field(min_length=1, max_length=4000)


class AICandle(APIInputModel):
    timestamp: str
    open: float = Field(gt=0)
    high: float = Field(gt=0)
    low: float = Field(gt=0)
    close: float = Field(gt=0)
    volume: float = Field(default=0, ge=0)


class KronosForecastRequest(APIInputModel):
    candles: list[AICandle] = Field(min_length=32, max_length=512)
    pred_len: int = Field(default=12, ge=1, le=48)
    interval_minutes: int = Field(default=60, ge=1, le=1440)
    sample_count: int = Field(default=1, ge=1, le=3)


@app.get("/api/ai/status")
async def ai_status(x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    return await worker_health()


@app.post("/api/ai/ollama/chat")
async def ai_ollama_chat(payload: AIChatRequest, x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    return await call_worker("/ollama/chat", {"message": payload.message})


@app.post("/api/ai/kronos/forecast")
async def ai_kronos_forecast(payload: KronosForecastRequest, x_hamrah_token: str | None = Header(default=None)):
    authorize_dashboard(x_hamrah_token)
    return await call_worker("/kronos/forecast", payload.model_dump())


class AgencyReviewRequest(APIInputModel):
    market: str = Field(default="unknown", max_length=40)
    symbol: str = Field(default="unknown", max_length=24)
    timeframe: str = Field(default="unknown", max_length=20)
    observed_at: str = Field(default="", max_length=80)
    source: str = Field(default="", max_length=180)
    observations: dict = Field(default_factory=dict)


@app.post("/api/ai/agency/review")
async def ai_agency_review(payload: AgencyReviewRequest,
                           x_hamrah_token: str | None = Header(default=None)):
    """Run three prompt-specialists through the private Ollama worker; research only."""
    authorize_dashboard(x_hamrah_token)
    return await run_agency_review(payload.model_dump())
