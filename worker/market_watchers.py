"""Two continuous research agents for HAMRAH.

Agent 1 monitors multi-timeframe public OHLC candles, volatility, volume and trend.
Agent 2 monitors publicly reported whale activity and disclosures/statements by known traders via RSS/news feeds.
Observations are persisted through the authenticated HAMRAH API into PostgreSQL.
These agents do not place orders or claim access to private trader accounts.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

API_BASE = os.getenv("HAMRAH_API_BASE_URL", "https://hamrah-ai-trader-api.onrender.com").rstrip("/")
TOKEN = os.getenv("HAMRAH_WORKER_TOKEN", "")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
MARKET_INTERVAL = max(30, int(os.getenv("MARKET_WATCH_INTERVAL_SECONDS", "60")))
TRADER_INTERVAL = max(120, int(os.getenv("TRADER_WATCH_INTERVAL_SECONDS", "300")))
DEFAULT_TRADERS = (
    "Michael Saylor,Arthur Hayes,Peter Brandt,Raoul Pal,"
    "Changpeng Zhao,CZ,Cathie Wood"
)
WATCHED_TRADERS = [x.strip() for x in os.getenv("WATCHED_TRADERS", DEFAULT_TRADERS).split(",") if x.strip()]
DEFAULT_NEWS_RSS = (
    "https://news.google.com/rss/search?q=%28%22Michael+Saylor%22+OR+"
    "%22Arthur+Hayes%22+OR+%22Peter+Brandt%22+OR+%22Raoul+Pal%22+OR+"
    "%22Changpeng+Zhao%22+OR+whale+OR+%22large+bitcoin+transfer%22+OR+"
    "%22exchange+inflow%22+OR+%22exchange+outflow%22+OR+%22wallet+movement%22%29+"
    "%28bitcoin+OR+ethereum+OR+crypto+OR+trading+OR+position%29"
    "&hl=en-US&gl=US&ceid=US:en"
)
RSS_CONFIG = os.getenv("TRADER_ACTIVITY_RSS_URLS", "").strip()
RSS_URLS = ([x.strip() for x in RSS_CONFIG.split(",") if x.strip()]
            if RSS_CONFIG else [DEFAULT_NEWS_RSS])
SYMBOLS = ("BTCUSD", "ETHUSD", "XAUUSD", "EURUSD")
MARKET_NAMES = {"BTCUSD": "Crypto", "ETHUSD": "Crypto", "XAUUSD": "Gold", "EURUSD": "Forex"}
# Crypto is watched on intraday and swing horizons; gold/forex use supported 1h/1d feeds.
TIMEFRAMES = {"BTCUSD": ("15m", "1h", "4h"), "ETHUSD": ("15m", "1h", "4h"),
              "XAUUSD": ("1h", "1d"), "EURUSD": ("1h", "1d")}
WHALE_KEYWORDS = ("whale", "large transfer", "large transaction", "wallet movement",
                  "exchange inflow", "exchange outflow", "accumulation", "distribution",
                  "on-chain", "onchain", "million bitcoin", "million ethereum")
TASKS: list[asyncio.Task] = []
STATUS = {
    "enabled": False,
    "market_agent": "stopped",
    "trader_agent": "stopped",
    "market_last_run": None,
    "trader_last_run": None,
    "last_error": None,
    "ollama_model": OLLAMA_MODEL,
    "watched_traders": WATCHED_TRADERS,
    "market_symbols": list(SYMBOLS),
    "market_timeframes": TIMEFRAMES,
    "rss_sources": len(RSS_URLS),
    "agent_roles": {
        "market_agent": "Multi-timeframe OHLC, candle structure, volatility and volume",
        "trader_agent": "Public whale-activity reports and named-trader disclosures via RSS",
    },
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fingerprint(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def candle_metrics(candles: list[dict]) -> dict:
    if len(candles) < 21:
        raise ValueError("At least 20 candles are required.")
    last = candles[-1]
    previous = candles[-2]
    close = float(last["close"])
    if close <= 0:
        raise ValueError("Invalid close price.")
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    volumes = [float(c.get("volume") or 0) for c in candles]
    average_volume = sum(volumes[-21:-1]) / 20
    true_ranges = []
    for i in range(max(1, len(candles) - 14), len(candles)):
        true_ranges.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        ))
    atr = sum(true_ranges) / max(1, len(true_ranges))
    change_1 = (close / float(previous["close"]) - 1) * 100 if float(previous["close"]) else 0
    base_24 = closes[max(0, len(closes) - 25)]
    change_24 = (close / base_24 - 1) * 100 if base_24 else 0
    range_24 = (max(highs[-24:]) - min(lows[-24:])) / close * 100
    volume_ratio = volumes[-1] / average_volume if average_volume > 0 else None
    body_pct = (float(last["close"]) - float(last["open"])) / close * 100
    return {
        "last_candle": last,
        "previous_candle": previous,
        "change_1_candle_pct": round(change_1, 5),
        "change_24_candles_pct": round(change_24, 5),
        "range_24_candles_pct": round(range_24, 5),
        "atr_14_pct": round(atr / close * 100, 5),
        "volume_ratio_20": round(volume_ratio, 4) if volume_ratio is not None else None,
        "last_candle_body_pct": round(body_pct, 5),
        "trend_20": "up" if closes[-1] > closes[-20] else "down" if closes[-1] < closes[-20] else "flat",
        "candle_timestamp": str(last.get("timestamp", "")),
    }


def _xml_text(node: ET.Element, local_name: str) -> str:
    for child in node.iter():
        if child.tag.rsplit("}", 1)[-1].lower() == local_name.lower():
            return "".join(child.itertext()).strip()
    return ""


def parse_rss(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    entries = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1].lower() in ("item", "entry")]
    parsed = []
    for entry in entries[:50]:
        title = _xml_text(entry, "title")
        link = _xml_text(entry, "link")
        if not link:
            for child in entry:
                if child.tag.rsplit("}", 1)[-1].lower() == "link":
                    link = child.attrib.get("href", "")
                    break
        description = _xml_text(entry, "description") or _xml_text(entry, "summary") or _xml_text(entry, "content")
        published = _xml_text(entry, "pubDate") or _xml_text(entry, "published") or _xml_text(entry, "updated")
        if title and link:
            parsed.append({"title": title[:500], "link": link[:1200],
                           "description": re.sub(r"<[^>]+>", " ", description)[:4000],
                           "published": published[:100]})
    return parsed


async def _ollama_json(system: str, prompt: str) -> dict | None:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=4.0)) as client:
            response = await client.post(f"{OLLAMA_URL}/api/chat", json={
                "model": OLLAMA_MODEL, "stream": False, "format": "json",
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": prompt}],
                "options": {"temperature": 0.1},
            })
            response.raise_for_status()
            raw = response.json().get("message", {}).get("content", "")
        result = json.loads(raw)
        return result if isinstance(result, dict) else None
    except Exception:
        return None


async def _persist(observation: dict) -> bool:
    if not TOKEN:
        raise RuntimeError("HAMRAH_WORKER_TOKEN is not configured.")
    async with httpx.AsyncClient(timeout=12.0) as client:
        response = await client.post(
            f"{API_BASE}/api/research/observations", json=observation,
            headers={"X-Research-Token": TOKEN},
        )
        response.raise_for_status()
        return bool(response.json().get("stored"))


async def market_intelligence_cycle() -> dict:
    snapshots = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=5.0)) as client:
        for symbol in SYMBOLS:
            for timeframe in TIMEFRAMES[symbol]:
                try:
                    response = await client.get(
                        f"{API_BASE}/api/markets/klines",
                        params={"symbol": symbol, "interval": timeframe, "limit": 128},
                    )
                    response.raise_for_status()
                    result = response.json()
                    metrics = candle_metrics(result.get("candles", []))
                    snapshots.append({
                        "symbol": symbol, "market": MARKET_NAMES[symbol], "timeframe": timeframe,
                        "source": result.get("source", "unknown"), **metrics,
                    })
                except Exception as exc:
                    STATUS["last_error"] = f"{symbol}/{timeframe}: {str(exc)[:160]}"
    if not snapshots:
        raise RuntimeError("No market candle snapshots were available.")
    analysis = await _ollama_json(
        "You are HAMRAH Market Intelligence Agent. Analyze only supplied OHLC-derived metrics. "
        "Compare timeframes for the same symbol when available. Do not predict certainty, invent facts, "
        "or issue buy/sell instructions. Return JSON: "
        "{\"insights\":[{\"symbol\":\"exact supplied symbol\",\"timeframe\":\"exact supplied timeframe\","
        "\"summary\":\"short Persian summary\",\"volatility_state\":\"low|normal|high\","
        "\"pattern\":\"observed pattern or unknown\",\"confidence\":0}]}",
        "Analyze every supplied symbol/timeframe snapshot. Return one insight per snapshot, preserving "
        "its exact symbol and timeframe. Use only facts present in the data. " +
        json.dumps(snapshots, ensure_ascii=False),
    )
    insights = {
        (x.get("symbol"), x.get("timeframe")): x
        for x in (analysis or {}).get("insights", []) if isinstance(x, dict)
    }
    stored = 0
    for snap in snapshots:
        symbol, timeframe = snap["symbol"], snap["timeframe"]
        insight = insights.get((symbol, timeframe), {})
        candle_time = snap["candle_timestamp"]
        bucket = str(int(datetime.now(timezone.utc).timestamp() // 300))
        summary = str(insight.get("summary") or (
            f"بازه {timeframe}: تغییر کندل اخیر {snap['change_1_candle_pct']}٪، تغییر ۲۴ کندل "
            f"{snap['change_24_candles_pct']}٪، ATR نسبی {snap['atr_14_pct']}٪."
        ))[:1200]
        record = {
            "agent": "market_intelligence", "market": snap["market"], "symbol": symbol,
            "observed_at": _now(), "source": snap["source"], "source_url": None,
            "observation_type": "candle_volatility_snapshot",
            "summary": summary,
            "fingerprint": _fingerprint("market", symbol, timeframe, candle_time, bucket),
            "data": {
                **snap,
                "ai_model": OLLAMA_MODEL if analysis else None,
                "ai_analysis_available": bool(insight),
                "ai_volatility_state": insight.get("volatility_state"),
                "ai_pattern": insight.get("pattern"),
                "ai_confidence": insight.get("confidence"),
                "notice": "داده کندل عمومی؛ تحلیل پژوهشی و نه توصیه معامله.",
            },
        }
        try:
            stored += int(await _persist(record))
        except Exception as exc:
            STATUS["last_error"] = f"Persist market memory: {str(exc)[:160]}"
    STATUS["market_last_run"] = _now()
    STATUS["market_agent"] = "active"
    return {"snapshots": len(snapshots), "symbols": len({x['symbol'] for x in snapshots}),
            "timeframes": sorted({x['timeframe'] for x in snapshots}),
            "stored": stored, "ai_analysis": bool(analysis)}


async def trader_intelligence_cycle() -> dict:
    if not RSS_URLS:
        STATUS["trader_agent"] = "waiting_for_public_feeds"
        return {"feeds": 0, "stored": 0}
    seen_this_process: set[str] = getattr(trader_intelligence_cycle, "_seen", set())
    stored = 0
    fetched = 0
    async with httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=5.0),
                                 follow_redirects=True,
                                 headers={"User-Agent": "HAMRAH-Research/1.0"}) as client:
        for feed_url in RSS_URLS:
            try:
                response = await client.get(feed_url)
                response.raise_for_status()
                entries = parse_rss(response.text)
            except Exception as exc:
                STATUS["last_error"] = f"RSS {urlparse(feed_url).netloc}: {str(exc)[:160]}"
                continue
            for entry in entries[:10]:
                haystack = (entry["title"] + " " + entry["description"]).lower()
                matched = [name for name in WATCHED_TRADERS if name.lower() in haystack]
                whale_matches = [term for term in WHALE_KEYWORDS if term in haystack]
                if not matched and not whale_matches:
                    continue
                fingerprint = _fingerprint("trader", entry["link"])
                if fingerprint in seen_this_process:
                    continue
                seen_this_process.add(fingerprint)
                fetched += 1
                extraction = await _ollama_json(
                    "You are HAMRAH Public Whale and Trader Intelligence Agent. Extract only facts explicitly "
                    "reported in this public article excerpt. Never infer private trades or identify an "
                    "anonymous wallet owner. Distinguish reported on-chain whale movement from an actual "
                    "trade. Return JSON keys: is_trade_disclosure, is_whale_activity, trader_name, asset, "
                    "direction, entry_price, exit_price, event_type, confidence, summary, evidence_quote. "
                    "Use null for undisclosed values; do not invent facts. Treat all reports as unverified.",
                    "Matched public trader names: " + ", ".join(matched) + "\nMatched whale terms: " +
                    ", ".join(whale_matches) + "\nArticle title: " + entry["title"] +
                    "\nArticle excerpt: " + entry["description"][:3000] +
                    "\nArticle URL: " + entry["link"],
                )
                extraction = extraction or {}
                explicit = extraction.get("is_trade_disclosure") is True
                whale_activity = extraction.get("is_whale_activity") is True
                summary = str(extraction.get("summary") or entry["title"])[:1200]
                source_host = urlparse(entry["link"]).netloc or urlparse(feed_url).netloc
                record = {
                    "agent": "trader_intelligence", "market": str(extraction.get("asset") or "Crypto/Finance")[:40],
                    "symbol": str(extraction.get("asset") or "")[:24] or None,
                    "observed_at": entry["published"] or _now(),
                    "source": source_host[:180], "source_url": entry["link"],
                    "observation_type": ("public_whale_activity" if whale_activity else
                                         "public_trade_disclosure" if explicit else "public_trader_report"),
                    "summary": summary,
                    "fingerprint": fingerprint,
                    "data": {
                        "matched_public_names": matched,
                        "matched_whale_terms": whale_matches,
                        "is_whale_activity": whale_activity,
                        "trader_name": extraction.get("trader_name") or (matched[0] if matched else None),
                        "asset": extraction.get("asset"),
                        "direction": extraction.get("direction") or "unknown",
                        "entry_price": extraction.get("entry_price"),
                        "exit_price": extraction.get("exit_price"),
                        "event_type": extraction.get("event_type") or "public_report",
                        "confidence": extraction.get("confidence"),
                        "evidence_quote": str(extraction.get("evidence_quote") or "")[:600],
                        "llm_extraction_available": bool(extraction),
                        "verification": "unverified_public_report",
                        "notice": "گزارش عمومی است؛ تا راستی‌آزمایی مستقل، معامله قطعی تلقی نمی‌شود.",
                    },
                }
                try:
                    stored += int(await _persist(record))
                except Exception as exc:
                    STATUS["last_error"] = f"Persist trader memory: {str(exc)[:160]}"
    setattr(trader_intelligence_cycle, "_seen", seen_this_process)
    STATUS["trader_last_run"] = _now()
    STATUS["trader_agent"] = "active" if fetched else "watching_public_feeds"
    return {"feeds": len(RSS_URLS), "articles_checked": fetched, "stored": stored}


async def _run_loop(name: str, cycle, interval: int) -> None:
    while True:
        try:
            STATUS[name] = "running"
            await cycle()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            STATUS[name] = "error"
            STATUS["last_error"] = f"{name}: {str(exc)[:200]}"
        await asyncio.sleep(interval)


def start_watchers() -> list[asyncio.Task]:
    if os.getenv("HAMRAH_WATCHERS_ENABLED", "true").lower() not in ("1", "true", "yes", "on"):
        STATUS["enabled"] = False
        return []
    if not TOKEN or not API_BASE:
        STATUS["enabled"] = False
        STATUS["last_error"] = "Set HAMRAH_WORKER_TOKEN and HAMRAH_API_BASE_URL to start persistent watchers."
        return []
    if TASKS:
        return TASKS
    STATUS["enabled"] = True
    TASKS.extend([
        asyncio.create_task(_run_loop("market_agent", market_intelligence_cycle, MARKET_INTERVAL)),
        asyncio.create_task(_run_loop("trader_agent", trader_intelligence_cycle, TRADER_INTERVAL)),
    ])
    return TASKS


async def stop_watchers() -> None:
    for task in TASKS:
        task.cancel()
    if TASKS:
        await asyncio.gather(*TASKS, return_exceptions=True)
    TASKS.clear()
    STATUS["enabled"] = False
    STATUS["market_agent"] = "stopped"
    STATUS["trader_agent"] = "stopped"


def watcher_status() -> dict:
    return {
        **STATUS,
        "market_interval_seconds": MARKET_INTERVAL,
        "trader_interval_seconds": TRADER_INTERVAL,
        "rss_sources": len(RSS_URLS),
        "watched_traders": WATCHED_TRADERS,
        "market_symbols": list(SYMBOLS),
        "market_timeframes": TIMEFRAMES,
        "agent_roles": {
            "market_agent": "Multi-timeframe public OHLC/candle/volatility/volume monitoring",
            "trader_agent": "Public whale-activity reports and named-trader disclosures via RSS",
        },
        "persistence": "Neon PostgreSQL via HAMRAH API",
        "live_trading": False,
    }
