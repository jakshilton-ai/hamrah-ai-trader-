# HAMRAH Multi-Agent Research v1

## Scope
The first release adds eight transparent, deterministic specialist agents to the existing research strategy. They are not eight separate LLM instances. Each agent evaluates a different part of the same technical snapshot; a risk gate and reviewer can veto the result.

Agents: trend, momentum, MACD, volume, structure, volatility, risk, reviewer.

## API behavior
POST /api/strategy/analyze now includes a multi_agent object with each vote, consensus, risk-gate result and final decision. If consensus or the risk gate fails, tradable is forced to false. Existing paper-trading endpoints remain unchanged.

## Safety
- Paper trading only. No exchange order, wallet, withdrawal or live execution endpoints are added.
- The deterministic risk engine remains authoritative; agent votes cannot increase the configured risk cap.
- Eight agents are deterministic Python rules, not separate Claude/Ollama sessions.
- Kronos and Ollama remain optional research components and are not represented as connected unless their worker is configured and reachable.
- This is a research filter, not evidence of profitability. Run backtests and paper-trading validation before relying on it.

## Tests
Run from backend/: python -m unittest discover -s tests -v
