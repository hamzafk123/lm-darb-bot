# Domain bot (تيليغرام)

بوت كيفحص الدومينات: واش متاح، جودة السمية، العمر، واش تستعمل من قبل (Wayback)، SEO (Open PageRank)، وكيعطي أفكار ديال سميات متاحين.

## كيفاش كيتستعمل
- صيفط دومين ولا بزاف: `monsite.ma example.com`
- صيفط فكرة بلا نقطة: `مطعم إيطالي فكازا` ← سميات متاحين (.com و .ma)

## Render
New ← Web Service ← نفس الريبو `lm-darb-bot`، Branch `telegram`، **Root Directory = `domain-bot`**
- Build: `pip install -r requirements.txt`
- Start: `gunicorn app:app --workers 1 --threads 4 --timeout 120 --bind 0.0.0.0:$PORT`

## Environment
| المتغير | منين |
|---|---|
| `TELEGRAM_TOKEN` | بوت جديد من @BotFather |
| `ALLOWED_TELEGRAM_IDS` | الـ ID ديالك (`1028612318`) |
| `ANTHROPIC_API_KEY` | نفس المفتاح ديال LM DARB bot (للأفكار) |
| `OPR_API_KEY` | اختياري، فابور: domcop.com/openpagerank (للـ SEO) |
| `TLDS` | اختياري، الافتراضي `com,ma,net,io,co` |
