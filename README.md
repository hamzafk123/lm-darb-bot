# LM DARB bot (واتساب)

بوت كيعمّر فيشي INV LM DARB من تصويرة ديال ورقة الإنفونتير، كيزيد الترانسفيرات، وكيقولّك فين كاين الديكالاج.

## كيفاش كيتستعمل فواتساب
1. صيفط فيشي **INV** (xlsx) مرة وحدة.
2. إلا كان، صيفط فيشي **Suivi transferts** (خاص السمية ديالو يكون فيها `transfert`).
3. صيفط **التصويرة ديال الورقة** ← يرجّع ليك الفيشي معمّر + ملخص.

القواعد: الرقم اللي ما بانش = 0، الترانسفيرات كيتزادو لـ STOCK PHYSIQUE، PLATEAU PIZZA × 12 ← PATON PIZZA، والسلعة اللي ما كايناش فالإنفونتير كتتجاهل.

## Environment (Render)
| المتغير | منين تجيبو |
|---|---|
| `GEMINI_API_KEY` | **فابور**: aistudio.google.com ← Get API key |
| `ANTHROPIC_API_KEY` | بالخلاص، اختياري: console.anthropic.com ← API Keys. كيخدم غير إلا ما كانش `GEMINI_API_KEY` |
| `GEMINI_MODEL` | اختياري، الافتراضي `gemini-flash-latest` |
| `WHATSAPP_TOKEN` | Meta ← WhatsApp ← API Setup (ديرو permanent token من System User) |
| `PHONE_NUMBER_ID` | Meta ← WhatsApp ← API Setup |
| `VERIFY_TOKEN` | كلمة سرية تختارها انت |
| `ALLOWED_NUMBERS` | النمر اللي عندهم الحق، بلا +، مفرّقين بفاصلة (مثلاً `2126XXXXXXXX`) |

## ملاحظة
فـ Render الفابور، الفيشيات اللي كتصيفط كيتمسحو ملي السيرفر كيعاود يبدا. باش يبقى INV ديما، حطّو فـ `templates/INV.xlsx` وسط الريبو.
