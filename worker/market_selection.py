"""Pure, fail-closed eligibility checks for the private market selector."""
from __future__ import annotations

from typing import Any


def eligible_market_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    eligible = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        multi_agent = candidate.get("multi_agent")
        risk_gate = multi_agent.get("risk_gate") if isinstance(multi_agent, dict) else None
        mtf = candidate.get("multi_timeframe")
        quality = candidate.get("data_quality")
        if (
            candidate.get("tradable") is True
            and candidate.get("signal") in ("long", "short")
            and bool(candidate.get("scan_symbol"))
            and isinstance(multi_agent, dict)
            and multi_agent.get("approved") is True
            and isinstance(risk_gate, dict)
            and risk_gate.get("passed") is True
            and isinstance(mtf, dict)
            and mtf.get("confirmed") is True
            and isinstance(quality, dict)
            and quality.get("valid") is True
        ):
            eligible.append(candidate)
    return eligible
