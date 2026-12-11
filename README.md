# HAMRAH AI TRADER — MVP 0.1

این بسته یک نمونه اولیه PWA فارسی و موبایل‌محور است.

## امکانات فعلی
- داشبورد سه بازار Crypto / Gold / Forex
- ثبت معاملات کاغذی با قیمت ورود و خروج فرضی
- محاسبه سود/زیان ساده برای Long و Short
- ذخیره تاریخچه در حافظه محلی مرورگر
- خروجی CSV
- پوسته قابل نصب PWA و کش آفلاین پس از اولین بارگذاری

## محدودیت‌های مهم
- این نسخه به بازار زنده، صرافی، بروکر، Ollama، Kronos، Manus، Hermes، Claude Code یا Codex متصل نیست.
- اعداد سرمایه نمایشی‌اند و پول واقعی نیستند.
- معامله واقعی، کلید API و برداشت وجه عمداً پیاده‌سازی نشده‌اند.
- محاسبه سود/زیان فعلاً کارمزد، اسپرد، لغزش قیمت، فاندینگ و مالیات را لحاظ نمی‌کند؛ برای ارزیابی استراتژی کافی نیست.
- PWA آفلاین به HTTPS و یک بار بارگذاری اولیه نیاز دارد؛ بازشدن مستقیم فایل HTML از حافظه گوشی، نصب PWA و Service Worker را فعال نمی‌کند.

## اجرا
برای آزمایش سریع، `index.html` را در مرورگر باز کنید. برای نصب PWA:
1. فایل‌ها را در یک مخزن GitHub قرار دهید.
2. از Settings > Pages، انتشار از شاخه `main` و پوشه `/root` را فعال کنید.
3. آدرس HTTPS سایت را در Chrome اندروید باز کنید.
4. از منوی Chrome گزینه Install app یا Add to Home screen را بزنید.

## گام فنی بعدی
1. افزودن لایه دریافت داده بازار با منبع عمومی و ثبت زمان/منبع داده.
2. ساخت موتور بک‌تست با کارمزد، اسپرد و لغزش قیمت.
3. افزودن قوانین مدیریت ریسک و گزارش عملکرد.
4. سپس Paper Trading زنده و اتصال اختیاری به مدل‌های تحلیل.


## توسعه زیرساخت API (نسخه 0.2)

یک زیرساخت FastAPI در پوشه `backend/` اضافه شده است:
- دریافت قیمت عمومی BTC، ETH، طلا و EUR/USD با درج منبع و زمان داده
- موتور قطعی کنترل ریسک با سقف پیش‌فرض ۱٪
- ثبت و بستن معاملات کاغذی در SQLite
- اتصال اختیاری داشبورد به نشانی API از داخل صفحه
- فایل `render.yaml` برای استقرار اولیه API و آزمون خودکار موتور ریسک

**توجه:** این تغییرات هنوز به معنی اتصال سرور یا فعال‌شدن قیمت زنده در سایت نیست. ابتدا باید API روی میزبان اجرا شود و نشانی HTTPS آن در داشبورد وارد شود. اجرای ۲۴/۷، دیسک پایدار و اتصال مدل‌های محلی/ابری مراحل جداگانه‌اند. معامله واقعی در این نسخه وجود ندارد.


## اتصال Ollama و Kronos (نسخه توسعه)

پوشه `worker/` یک سرویس خصوصی برای اجرای مدل‌ها روی رایانه Windows کاربر دارد:
- Ollama با مدل پیش‌فرض `qwen2.5:3b`
- Kronos-small و Tokenizer-base از مخزن رسمی Kronos
- API واسط سرور برای وضعیت موتور، چت Ollama و پیش‌بینی پژوهشی Kronos

**اتصال واقعی هنوز نیازمند نصب روی رایانه و پیکربندی امن میزبان است.** سرور Render نمی‌تواند به آدرس localhost رایانه کاربر دسترسی داشته باشد. برای اتصال بیرونی باید یک تونل خصوصی HTTPS با کنترل دسترسی راه‌اندازی شود و مقادیر `AI_WORKER_URL` و `AI_WORKER_TOKEN` در Render تنظیم شوند. همچنین `AI_DASHBOARD_TOKEN` باید یک راز جداگانه باشد. فایل واقعی `.env` هرگز نباید وارد GitHub شود.

راهنمای نصب ویندوز: `worker/README.md`. اجرای اولیه فقط CPU و paper/research است؛ در صورت وجود GPU سازگار، CUDA جداگانه پیکربندی می‌شود. هیچ مسیر سفارش واقعی وجود ندارد.


## اجرای محلی روی گوشی اندروید

برای گوشی‌های اندرویدی با حافظه محدود، مسیر آزمایشی Termux + llama.cpp اضافه شده است:
- اجرای مدل زبانی Qwen2.5-0.5B-Instruct با فرمت GGUF و کوانتایز Q4_K_M روی خود گوشی
- API محلی روی 127.0.0.1:8080
- ارائه داشبورد HAMRAH از localhost:8081 برای کاهش محدودیت‌های ارتباط مرورگر با localhost
- نصب و راه‌اندازی از `mobile/README.fa.md`

این مسیر Ollama رسمی روی اندروید نیست؛ جایگزین سبک مبتنی بر llama.cpp است. Kronos هنوز نسخه اندرویدی تبدیل‌شده و آزموده‌شده ندارد و در داشبورد به‌عنوان آماده‌نشده اعلام می‌شود. هیچ معامله واقعی فعال نیست.


## Multi-agent research layer (v1)

The `backend/` strategy analysis now includes eight deterministic specialist reviewers (trend, momentum, MACD, volume, structure, volatility, risk and reviewer). They are transparent rule-based agents, not eight independent LLM instances. Consensus can veto a candidate; it cannot bypass the deterministic risk engine. The mobile dashboard displays the individual votes. This remains research and paper-trading only. See `docs/MULTI_AGENT_RESEARCH.md` and run backend unit tests before deployment.
