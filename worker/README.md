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


## دو عامل پایش و حافظه بلندمدت

هنگام روشن‌بودن Worker، دو عامل پس‌زمینه اجرا می‌شوند:
- **Market Intelligence Agent** هر ۶۰ ثانیه داده کندل عمومی BTC و ETH را در بازه‌های ۱۵ دقیقه، ۱ ساعت و ۴ ساعت و طلا و EUR/USD را در بازه‌های ۱ ساعت و روزانه می‌خواند؛ تغییر قیمت، ATR نسبی، دامنه نوسان، حجم و ساختار کندل را تحلیل و در صورت اتصال Ollama خلاصه می‌کند.
- **Public Whale & Trader Intelligence Agent** هر ۵ دقیقه RSS عمومی خبرها را برای گزارش‌های نهنگ‌ها (انتقال‌های بزرگ، ورود/خروج صرافی و جابه‌جایی کیف‌پول) و اظهارات/معاملات اعلام‌شده معامله‌گران شناخته‌شده بررسی می‌کند و با Ollama فقط موارد صریحاً گزارش‌شده را استخراج می‌کند. معامله خصوصی قابل مشاهده نیست؛ خروجی به‌عنوان گزارش عمومیِ تأییدنشده ذخیره می‌شود، مگر اینکه شواهد مستقل اضافه شود.

هر دو عامل رکوردها را از مسیر احراز هویت‌شده به API HAMRAH و جدول `market_observations` در Neon PostgreSQL می‌فرستند. داشبورد می‌تواند وضعیت و حافظه اخیر را بخواند. فهرست RSS و معامله‌گران از متغیرهای محیطی قابل تنظیم است. داده‌های نهنگ از گزارش‌های عمومی رسانه/RSS است، نه دسترسی مستقیم به کیف‌پول‌های خصوصی؛ خبر یا برچسب «نهنگ» به‌تنهایی اثبات معامله نیست.

برای فعال‌سازی:
1. `worker/.env.example` را به `.env` کپی کن و یک راز طولانی برای `HAMRAH_WORKER_TOKEN` بساز و همان مقدار را در Render به‌عنوان `AI_WORKER_TOKEN` قرار بده؛ `AI_DASHBOARD_TOKEN` باید راز جداگانه‌ای باشد. مقدار واقعی را هرگز commit نکن.
2. `HAMRAH_API_BASE_URL` را روی نشانی واقعی Render بگذار.
3. `HAMRAH_WATCHERS_ENABLED=true` را نگه دار و Worker را با `start_windows.ps1` اجرا کن.
4. برای خبرهای اختصاصی، URL فیدهای RSS عمومی و معتبر را در `TRADER_ACTIVITY_RSS_URLS` وارد کن.
5. برای اجرای پایدار، رایانه باید روشن، متصل به اینترنت و Worker فعال بماند؛ Render رایگان و مرورگر موبایل به‌تنهایی اجرای ۲۴/۷ را تضمین نمی‌کنند. برای پایداری مستقل، Worker را روی میزبان همیشه‌روشن اجرا کن.

این دو عامل دسترسی به حساب خصوصی، سفارش‌های صرافی یا معاملات محرمانه افراد ندارند و هیچ معامله‌ای باز نمی‌کنند.
