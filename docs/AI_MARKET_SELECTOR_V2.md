# HAMRAH AI Market Selector v2

## What changes
- The four-market scanner runs the existing technical strategy and eight deterministic specialist checks.
- If the private worker is reachable, it requests a Kronos forecast for each market and asks Ollama/Qwen to rank only candidates already approved by multi-agent consensus and the deterministic risk gate.
- Ollama may choose among eligible candidates or abstain. It cannot invent a symbol, create a signal, change side/entry/stop/target/size, or override risk.
- If Ollama is unavailable or returns invalid output, the API reports an explicit rules-based fallback. It never labels fallback as AI selection.
- The existing one-open-trade rule, cooldown, stop/target/time exits, and paper-only mode remain.

## Roles
- Ollama/Qwen: runtime market comparison and reasoned ranking.
- Kronos: optional candle forecast evidence, never a standalone trade signal.
- HAMRAH eight specialists: technical consensus and risk veto.
- Python Risk Engine: final deterministic authorization.
- Hermes: future scheduler/agent orchestration, not active until installed/configured.
- Manus: future external research adapter, not connected by this change.
- Claude Code and Codex: development/review/testing tools, not runtime market-price agents.

## Connection requirements
Render requires AI_WORKER_URL and AI_WORKER_TOKEN; the Windows worker requires Ollama, the configured model, and a private HTTPS tunnel. Kronos weights must be downloaded and the model must load successfully. Do not expose the worker port publicly or commit tokens.
No API keys are added to source code. No live-trading endpoint is added.
