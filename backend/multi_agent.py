"""HAMRAH's first multi-agent research layer.
Eight deterministic specialist agents; not eight separate LLMs.
"""
from __future__ import annotations
import math
from typing import Any

AGENT_NAMES = ("trend", "momentum", "macd", "volume", "structure", "volatility", "risk", "reviewer")

def _vote(name: str, decision: str, reason: str, weight: float = 1.0) -> dict[str, Any]:
    return {"agent": name, "decision": decision, "reason": reason, "weight": weight}

def evaluate_agents(result: dict[str, Any], balance: float, max_risk_pct: float) -> dict[str, Any]:
    indicators = result.get("indicators") or {}
    required = ("ema20", "ema50", "rsi14", "atr14", "macd_histogram", "volume_ratio")
    valid = all(key in indicators and isinstance(indicators[key], (int, float))
                and math.isfinite(float(indicators[key])) for key in required)
    if not valid:
        votes = [_vote(n, "wait", "داده شاخص‌ها ناقص یا نامعتبر است.") for n in AGENT_NAMES]
        return {"version":"HAMRAH-MULTI-AGENT-v1","agent_count":8,
                "mode":"deterministic_specialists","decision":"wait","approved":False,
                "votes":votes,"consensus":{"long":0,"short":0,"required":4},
                "risk_gate":{"passed":False,"status":"not_evaluated",
                             "reason":"invalid_or_incomplete_indicators","risk_pct":None,
                             "max_risk_pct":max_risk_pct},
                "reason":"Data quality gate rejected the analysis."}

    ema20, ema50 = float(indicators["ema20"]), float(indicators["ema50"])
    rsi, atr = float(indicators["rsi14"]), float(indicators["atr14"])
    macd, volume = float(indicators["macd_histogram"]), float(indicators["volume_ratio"])
    # Preserve the technical side when the timeframe gate has changed signal to wait.
    side = result.get("side") if result.get("side") in ("long", "short") else (
        result.get("signal") if result.get("signal") in ("long", "short") else None
    )
    entry = float(result.get("entry_reference") or 0)

    trend = "long" if ema20 > ema50 and entry > ema20 else ("short" if ema20 < ema50 and entry < ema20 else "wait")
    momentum = "long" if 50 <= rsi <= 68 else ("short" if 32 <= rsi <= 50 else "wait")
    macd_vote = "long" if macd > 0 else ("short" if macd < 0 else "wait")
    volume_available = indicators.get("volume_available") is not False
    volume_vote = macd_vote if volume_available and volume >= 0.8 else "wait"
    structure_data = result.get("market_structure")
    structure_bias = structure_data.get("bias") if isinstance(structure_data, dict) else None
    structure = "long" if structure_bias == "bullish" else ("short" if structure_bias == "bearish" else "wait")
    structure_reason = (
        f"BOS{int(structure_data.get('lookback', 20))}={structure_bias}؛ شکست ساختار فقط با بسته‌شدن قیمت بیرون از دامنه قبلی ثبت می‌شود."
        if structure_bias in ("bullish", "bearish", "neutral")
        else "داده شکست ساختار معتبر در اختیار نیست؛ عامل ساختار رأی انتظار می‌دهد."
    )
    volatility = side if atr > 0 and side in ("long","short") else "wait"
    volatility_reason = (
        f"ATR14={atr:.8g}؛ برای سنجش فاصله حد ضرر معتبر است."
        if atr > 0 and side in ("long", "short")
        else f"ATR14={atr:.8g}؛ بدون نامزد جهت‌دار، فاصله ریسک قابل تعیین نیست."
    )
    directional = [trend,momentum,macd_vote,volume_vote,structure,volatility]
    long_votes, short_votes = directional.count("long"), directional.count("short")
    candidate = "long" if long_votes > short_votes else ("short" if short_votes > long_votes else "wait")

    stop, target = float(result.get("stop_loss") or 0), float(result.get("take_profit") or 0)
    size, risk_amount = float(result.get("size") or 0), float(result.get("risk_amount") or 0)
    risk_inputs_available = side in ("long", "short") and entry > 0 and size > 0
    risk_pct = (risk_amount / balance * 100
                if risk_inputs_available and balance > 0 and risk_amount > 0 else None)
    stop_ok = (side == "long" and 0 < stop < entry < target) or (side == "short" and 0 < target < entry < stop)
    risk_ok = (risk_inputs_available and risk_pct is not None and balance > 0
               and risk_pct <= max_risk_pct + 1e-8 and stop_ok)
    risk_status = "passed" if risk_ok else ("failed" if risk_inputs_available else "not_evaluated")
    risk_reason = (
        "risk_within_limit" if risk_ok else
        "invalid_wallet_balance" if risk_inputs_available and balance <= 0 else
        "risk_amount_missing" if risk_inputs_available and risk_amount <= 0 else
        "risk_limit_exceeded" if risk_inputs_available and risk_pct is not None and risk_pct > max_risk_pct + 1e-8 else
        "invalid_stop_geometry" if risk_inputs_available and not stop_ok else
        "no_directional_candidate_or_position_size"
    )
    mtf = result.get("multi_timeframe")
    mtf_ok = isinstance(mtf, dict) and mtf.get("confirmed") is True
    quality = result.get("data_quality")
    quality_ok = isinstance(quality, dict) and quality.get("valid") is True
    review_ok = (candidate in ("long","short") and candidate == side
                 and directional.count(candidate) >= 4 and risk_ok and mtf_ok and quality_ok)
    reviewer_vote = candidate if review_ok else "wait"
    votes = [
        _vote("trend",trend,"جهت EMA20/EMA50 و جایگاه قیمت نسبت به EMA20."),
        _vote("momentum",momentum,f"RSI14={rsi:.2f}؛ ناحیه مومنتوم باید غیرحدی باشد."),
        _vote("macd",macd_vote,f"جهت هیستوگرام MACD برابر {macd:.8g} است."),
        _vote("volume",volume_vote,
              f"نسبت حجم={volume:.3f}؛ حداقل 0.8 لازم است." if volume_available
              else "داده حجم کافی برای محاسبه نسبت حجم وجود ندارد؛ این عامل رأی انتظار می‌دهد."),
        _vote("structure",structure,structure_reason),
        _vote("volatility",volatility,volatility_reason),
        _vote("risk",candidate if risk_ok else "wait",
              f"ریسک {risk_pct:.4f}% در برابر سقف {max_risk_pct:.2f}%." if risk_pct is not None
              else "دروازه ریسک هنوز ارزیابی نشده؛ نامزد جهت‌دار و اندازه موقعیت معتبر وجود ندارد.",2.0),
        _vote("reviewer",reviewer_vote,
              "بازبین قاعده‌محور فقط با حداقل ۴ رأی هم‌جهت از ۶ عامل جهت‌دار و عبور از کنترل کیفیت داده، چندبازه‌ای و ریسک تأیید می‌کند.",2.0)
    ]
    approved = bool(result.get("tradable")) and review_ok and candidate == side
    return {"version":"HAMRAH-MULTI-AGENT-v1","agent_count":8,
            "mode":"deterministic_specialists","decision":candidate if approved else "wait",
            "approved":approved,"votes":votes,
            "consensus":{"long":long_votes,"short":short_votes,"required":4},
            "risk_gate":{"passed":risk_ok,"status":risk_status,"reason":risk_reason,
                         "risk_pct":round(risk_pct,6) if risk_pct is not None else None,
                         "max_risk_pct":max_risk_pct},
            "reason":"اجماع عوامل و دروازه ریسک تأیید کردند." if approved else "اجماع کافی یا تأیید دروازه ریسک وجود ندارد؛ ورود پیشنهاد نمی‌شود.",
            "notice":"این عوامل متخصص قاعده‌محورند، نه هشت مدل زبانی مستقل؛ خروجی صرفاً پژوهشی است."}
