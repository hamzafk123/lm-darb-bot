# LM DARB bot (تيليغرام + واتساب)

بوت كيعمّر فيشي INV LM DARB من تصويرة ديال ورقة الإنفونتير، كيزيد الترانسفيرات، وكيقولّك فين كاين الديكالاج.

## تيليغرام (الأسهل)
1. فتيليغرام، حل **@BotFather** ← `/newbot` ← عطيه سمية (مثلاً `LM DARB Stock`) ← ياخدك **token**.
2. فـ Render ← Environment، زيد `TELEGRAM_TOKEN` = التوكن، و `ANTHROPIC_API_KEY`. دير Save (كيعاود يدير deploy).
3. حل البوت ديالك فتيليغرام وكتب `/start` ← غادي يقولّك **الـ ID ديالك**.
4. زيد `ALLOWED_TELEGRAM_IDS` = داك الرقم (ولا بزاف مفرّقين بفاصلة). Save.
5. سالينا ✅ — الويبهوك كيتربط بوحدو. إلا ما خدمش، حل `https://<السيرفر>.onrender.com/telegram/setup`.

نصيحة: صيفط التصويرة كـ **Fichier** (ماشي Photo) باش ما تتضغطش وتتقرا مزيان.

## كيفاش كيتستعمل (تيليغرام ولا واتساب)
1. صيفط فيشي **INV** (xlsx) مرة وحدة.
2. إلا كان، صيفط فيشي **Suivi transferts** (خاص السمية ديالو يكون فيها `transfert`).
3. صيفط **التصويرة ديال الورقة** ← يرجّع ليك الفيشي معمّر + ملخص.

القواعد: الرقم اللي ما بانش = 0، الترانسفيرات كيتزادو لـ STOCK PHYSIQUE، PLATEAU PIZZA × 12 ← PATON PIZZA، والسلعة اللي ما كايناش فالإنفونتير كتتجاهل.

## Environment (Render)
واتساب اختياري: إلا خدمتي غير بتيليغرام، خلي متغيرات واتساب خاويين.

| المتغير | منين تجيبو |
|---|---|
| `ANTHROPIC_API_KEY` | console.anthropic.com ← API Keys |
| `NVIDIA_API_KEY` | build.nvidia.com ← Get API Key. إلا زدتيه، الهضرة العادية كيجاوب عليها **Nemotron 3 Ultra** (أرخص)، والصور والـ PDF كيبقاو بـ Claude. باش ترجع لـ Claude: `CHAT_ENGINE=claude` |
| `TELEGRAM_TOKEN` | @BotFather فتيليغرام |
| `ALLOWED_TELEGRAM_IDS` | الـ ID اللي كيعطيك البوت ملي تكتب `/start` |
| `WHATSAPP_TOKEN` | Meta ← WhatsApp ← API Setup (ديرو permanent token من System User) |
| `PHONE_NUMBER_ID` | Meta ← WhatsApp ← API Setup |
| `VERIFY_TOKEN` | كلمة سرية تختارها انت |
| `ALLOWED_NUMBERS` | النمر اللي عندهم الحق، بلا +، مفرّقين بفاصلة (مثلاً `2126XXXXXXXX`) |

## ملاحظة
فـ Render الفابور، الفيشيات اللي كتصيفط كيتمسحو ملي السيرفر كيعاود يبدا. باش يبقى INV ديما، حطّو فـ `templates/INV.xlsx` وسط الريبو.

## الذاكرة الدايمة (DATABASE_URL)
بلا داتا بيز، Render الفابور كيمسح الفيشيات ملي كيعاود يبدا. مع داتا بيز Postgres فابور، البوت كيحفظ:
الفيشيات (INV، Suivi، Entrées، آخر إنفونتير)، كل إنفونتير بالتاريخ ديالو، المحلات، والهضرة.

1. صايب حساب فابور فـ **neon.tech** ← Create project (Region: Europe).
2. كوبي الـ **Connection string** (كتبدا بـ `postgresql://...`).
3. فـ Render ← Environment ← `DATABASE_URL` = داك الرابط ← Save.

`/reset_tarikh` كيمسح تاريخ الإنفونتيرات.

## 🛟 BM Recovery (للكليان اللي شراو The BM Recovery Blueprint)
مساعد كيعاون الكليان يسترجعو حسابات Meta (Business Manager، الحسابات الإعلانية، البروفيل، الصفحات) بالطرق الرسمية:
كيشخص الحالة، كيقرا السكرين ديال Business Support Home، كيكتب طلب المراجعة بالإنجليزية، كيعقل على الملف ديال كل كليان (IDs، التواريخ، أجل 180 يوم)، وكيصيفط الـ PDF ديال الميطود.
الكود فـ `bm_skill.py`، والـ PDF فـ `bm_pack/`.

**الكليان معزولين:** ما كيوصلو لحتى أداة ولا داتا ديال الستوك، وما كيحتاجوش يتزادو فـ `ALLOWED_TELEGRAM_IDS`.

كيفاش كيتفعل الكليان:
1. نتا (أدمين) كتب للبوت `/bm_code` (ولا `/bm_code 10`) ← كتاخد كودات بحال `BM-7K2Q-9XWD`، كل واحد كيتستعمل مرة وحدة.
2. عطي الكود للكليان مع الـ PDF، وهو يكتب للبوت: `/bm BM-7K2Q-9XWD`.

كوموندات الأدمين: `/bm` (جرب المساعد)، `/bm off` (رجع للستوك)، `/bm_code [عدد]`، `/bm_clients`، `/bm_revoke ID`، `/bm_help`.
كوموندات الكليان: `/pack` (الـ PDF)، `/case` (الملف ديالو)، `/reset` (هضرة جديدة). يقدر يصيفط سكرين، PDF ولا أوديو.

متغيرات اختيارية فـ Render:

| المتغير | شنو كيدير |
|---|---|
| `BM_CODES` | كودات كيتعاودو (مثلا كود واحد كتحطو فـ Gumroad)، مفرّقين بفاصلة |
| `BM_CLIENT_IDS` | IDs ديال تيليغرام ولا نمر واتساب مفعلين ديما |
| `GUMROAD_PRODUCT_ID` | إلا شعلتي License keys فالمنتوج فـ Gumroad: الكليان يفعل بالـ license key ديالو بوحدو |
| `BM_MAX_USES` | شحال من حساب يقدر يفعل نفس الـ license (افتراضيا 2) |
| `BM_DAILY_LIMIT` | الميساجات فالنهار لكل كليان (افتراضيا 40، باش تتحكم فالمصاريف ديال Claude) |
| `BM_MODEL` | الموديل (افتراضيا نفس `CLAUDE_MODEL`) |
| `BM_ENABLED` | `0` باش توقف هاد الخدمة |

⚠️ فواتساب: خاص `ALLOWED_NUMBERS` يكون معمّر. إلا كان خاوي، البوت كيعتبر كلشي أدمين.
مزيان يكون `DATABASE_URL` باش الكليان والكودات ما يتمسحوش ملي السيرفر كيعاود يبدا.

التيستات: `pip install pytest && python -m pytest -q tests`
