"""Explain deterministic research decisions and surface near-consensus setups.

This module is observational only: it never approves, sizes, or opens trades.
"""
from __future__ import annotations

from typing import Any


def explain_candidate(item: dict[str, Any]) -> dict[str, Any]:
    """Return human-readable blockers and a conservative research-watchlist state."""
    multi = item.get("multi_agent") if isinstance(item.get("multi_agent"), dict) else {}
    quality = item.get("data_quality") if isinstance(item.get("data_quality"), dict) else {}
    mtf = item.get("multi_timeframe") if isinstance(item.get("multi_timeframe"), dict) else {}
    risk = multi.get("risk_gate") if isinstance(multi.get("risk_gate"), dict) else {}
    votes = multi.get("votes") if isinstance(multi.get("votes"), list) else []

    blockers: list[dict[str, str]] = []
    def add(code: str, label: str, detail: str = "") -> None:
        if not any(entry["code"] == code for entry in blockers):
            blockers.append({"code": code, "label": label, "detail": str(detail)[:240]})

    if quality.get("valid") is not True:
        issues = quality.get("issues") if isinstance(quality.get("issues"), list) else []
        add("data_quality", "کیفیت/تازگی داده تأیید نشده",
            "؛ ".join(str(x)[:100] for x in issues[:3]) or "گذر از کنترل کیفیت کندل تأیید نشده است.")
    if mtf.get("confirmed") is not True:
        add("multi_timeframe", "تأیید چندبازه‌ای وجود ندارد",
            mtf.get("reason") or "هم‌جهتی بازه‌های زمانی بالاتر تأیید نشده است.")
    risk_status = risk.get("status")
    # No directional candidate means risk is not yet evaluated, not failed.
    if risk_status == "failed" or (risk_status is None and risk.get("passed") is False):
        add("risk_gate", "دروازه ریسک عبور نکرده",
            f"ریسک محاسبه‌شده: {risk.get('risk_pct', 'نامشخص')}٪؛ سقف: {risk.get('max_risk_pct', 'نامشخص')}٪؛ علت: {risk.get('reason', 'کنترل ریسک تأیید نشد')}.")

    directional = [v for v in votes if isinstance(v, dict) and v.get("agent") in
                   ("trend", "momentum", "macd", "volume", "structure", "volatility")]
    long_votes = sum(1 for v in directional if v.get("decision") == "long")
    short_votes = sum(1 for v in directional if v.get("decision") == "short")
    wait_votes = sum(1 for v in directional if v.get("decision") == "wait")
    direction = "long" if long_votes > short_votes else ("short" if short_votes > long_votes else "wait")
    top_votes = max(long_votes, short_votes)
    if top_votes < 4:
        add("consensus", "اجماع تحلیلی کافی نیست",
            f"رأی صعودی: {long_votes}، نزولی: {short_votes}، انتظار: {wait_votes}؛ حداقل ۴ رأی هم‌جهت از ۶ عامل جهت‌دار لازم است (۸ متخصص در کل؛ ریسک و بازبین رأی جهت‌دار نیستند).")

    side = item.get("signal") if item.get("signal") in ("long", "short") else item.get("side")
    if side in ("long", "short") and direction in ("long", "short") and side != direction:
        add("direction_conflict", "جهت سیگنال با رأی غالب عوامل متفاوت است",
            f"جهت سیگنال: {side}؛ جهت غالب عوامل: {direction}.")

    kronos = item.get("kronos") if isinstance(item.get("kronos"), dict) else {}
    k_direction = kronos.get("direction")
    expected = "up" if direction == "long" else ("down" if direction == "short" else None)
    chronos_alignment = "unavailable"
    if kronos.get("status") == "forecast_ready" and k_direction in ("up", "down", "flat"):
        chronos_alignment = "aligned" if expected and k_direction == expected else (
            "conflict" if expected and k_direction in ("up", "down") else "neutral")
        if chronos_alignment == "conflict":
            add("chronos_conflict", "Chronos-3 با جهت غالب عوامل هم‌جهت نیست",
                f"جهت غالب عوامل: {direction}؛ پیش‌بینی Chronos-3: {k_direction}. پیش‌بینی کمکی است و حق وتوی مستقل ندارد.")

    approved = multi.get("approved") is True and item.get("tradable") is True
    hard_gates_pass = quality.get("valid") is True and mtf.get("confirmed") is True and risk.get("passed") is True
    watch = (not approved and hard_gates_pass and direction in ("long", "short")
             and top_votes >= 3 and not (side in ("long", "short") and side != direction))
    if not approved and item.get("reason") and mtf.get("confirmed") is not False:
        add("strategy_gate", "فیلتر نهایی استراتژی پیشنهاد را متوقف کرده", item.get("reason"))
    if not approved and not blockers:
        add("not_approved", "شرایط نهایی پیشنهاد تأیید نشده",
            "شرایط لازم برای پیشنهاد پژوهشی کامل نیست.")

    directional_names = {"trend", "momentum", "macd", "volume", "structure", "volatility"}
    vote_reasons = [
        {"agent": str(v.get("agent", "")), "decision": str(v.get("decision", "wait")),
         "reason": str(v.get("reason", ""))[:200]}
        for v in votes if isinstance(v, dict) and v.get("agent") in directional_names
        and v.get("decision") == "wait"
    ][:6]
    control_reasons = [
        {"agent": str(v.get("agent", "")), "decision": str(v.get("decision", "wait")),
         "reason": str(v.get("reason", ""))[:200]}
        for v in votes if isinstance(v, dict) and v.get("agent") in {"risk", "reviewer"}
        and v.get("decision") == "wait"
    ]
    if not approved and not watch and not blockers:
        add("insufficient_evidence", "شواهد کافی برای قرارگیری در فهرست پایش وجود ندارد")

    return {
        "status": "approved_candidate" if approved else ("watchlist" if watch else "blocked"),
        "watchlist_eligible": bool(watch),
        "dominant_direction": direction,
        "vote_counts": {"long": long_votes, "short": short_votes, "wait": wait_votes,
                        "directional_agents": len(directional),
                        "total_agents": int(multi.get("agent_count") or len(votes)),
                        "required": 4},
        "chronos_alignment": chronos_alignment,
        "blockers": blockers[:8],
        "waiting_agents": vote_reasons,
        "control_agents": control_reasons,
        "research_only": True,
        "can_open_trade": False,
    }
