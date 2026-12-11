"""Validate AI market-selection output without allowing it to create or alter trades."""
from __future__ import annotations

from typing import Any


def choose_ai_candidate(candidates: list[dict[str, Any]], ai_result: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    eligible = {
        str(item.get("scan_symbol")): item for item in candidates
        if item.get("tradable") is True
        and item.get("signal") in ("long", "short")
        and float(item.get("size") or 0) > 0
        and isinstance(item.get("multi_agent"), dict)
        and item["multi_agent"].get("approved") is True
        and (item["multi_agent"].get("risk_gate") or {}).get("passed") is True
    }
    selected_symbol = ai_result.get("selected_symbol")
    if selected_symbol in eligible and ai_result.get("mode") == "ollama_ai":
        selected = eligible[selected_symbol]
        metadata = {
            "mode": "ollama_ai", "model": ai_result.get("model", "unknown"),
            "selected_symbol": selected_symbol,
            "ranking": [r for r in ai_result.get("ranking", [])
                        if isinstance(r, dict) and r.get("symbol") in eligible][:4],
            "summary": str(ai_result.get("summary", ""))[:600],
            "eligible_count": len(eligible),
        }
        return selected, metadata
    fallback = sorted(eligible.values(), key=lambda x: (
        float(x.get("confidence") or 0),
        float((x.get("indicators") or {}).get("volume_ratio") or 0)
    ), reverse=True)
    metadata = {
        "mode": "rules_fallback", "model": None,
        "selected_symbol": fallback[0].get("scan_symbol") if fallback else None,
        "ranking": [],
        "summary": "Ollama در دسترس نبود یا انتخاب معتبر نداد؛ رتبه‌بندی شفاف قاعده‌محور استفاده شد.",
        "eligible_count": len(eligible),
    }
    return (fallback[0] if fallback else None), metadata
