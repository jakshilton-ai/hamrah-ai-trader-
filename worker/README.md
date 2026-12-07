# HAMRAH Local AI Worker

This worker runs on the user's Windows PC. It connects to local Ollama and loads Kronos-small locally. The public Render API calls it over a private HTTPS tunnel using a long random bearer token.

## Hardware and model
- Intended first model: `NeoQuasar/Kronos-small` + `NeoQuasar/Kronos-Tokenizer-base` (24.7M parameters, 512 candle context).
- Initial device is CPU for broad compatibility; set `KRONOS_DEVICE=cuda:0` only after confirming a supported NVIDIA GPU and CUDA PyTorch install.
- Ollama model default: `qwen2.5:3b`. This is configurable and must be pulled locally.
- Kronos weights are downloaded from Hugging Face on first load. First run requires internet; after download, model inference can run locally/offline.

## Setup
1. Install Python 3.10+ and Git for Windows.
2. Run PowerShell: `Set-ExecutionPolicy -Scope Process Bypass; .\setup_windows.ps1`
3. Install Ollama from https://ollama.com/download.
4. Run `ollama pull qwen2.5:3b`.
5. Copy `.env.example` to `.env` and set a unique long `HAMRAH_WORKER_TOKEN`.
6. Start with `Set-ExecutionPolicy -Scope Process Bypass; .\start_windows.ps1`.

Worker listens only on 127.0.0.1:8787. Do not expose port 8787 directly to the internet. To connect a remote Render server, configure a private HTTPS tunnel (for example Cloudflare Tunnel with access restrictions) and set Render `AI_WORKER_URL` and `AI_WORKER_TOKEN` to that tunnel and the same secret.

## Endpoints
- `GET /health`
- `POST /ollama/chat`
- `POST /kronos/forecast` with 32–512 timestamped OHLCV candles.

## Safety
The worker has no trading, wallet, exchange-order or withdrawal endpoints. Kronos output is a research forecast only. It must not bypass deterministic risk controls. Keep the token secret; never commit `.env`.
