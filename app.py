"""
LM DARB - bot ديال الإنفونتير فواتساب.

كيستقبل:
  - تصويرة ديال ورقة الإنفونتير  -> يعمّر STOCK PHYSIQUE فـ INV ويرجّع الفيشي + ملخص
  - فيشي xlsx فيه "transfert" فالسمية -> كيتحفظ كـ Suivi transferts
  - أي فيشي xlsx آخر -> كيتحفظ كـ موديل INV جديد
"""
import base64
import io
import json
import os
import re
import threading
import time
import unicodedata
from datetime import datetime

import anthropic
import requests
from flask import Flask, request
from openpyxl import load_workbook

# ---------- الإعدادات (كتحطّهم فـ Environment ديال Render) ----------
WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "")
PHONE_NUMBER_ID = os.environ.get("PHONE_NUMBER_ID", "")
VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
# إلا كان GEMINI_API_KEY، البوت كيخدم بـ Gemini (فابور). إلا ما كانش، كيخدم بـ Claude.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest")
GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v21.0")
# النمر اللي عندهم الحق يستعملو البوت، مفرّقين بفاصلة، بلا + (مثلاً 2126XXXXXXXX)
ALLOWED_NUMBERS = {n.strip().lstrip("+") for n in os.environ.get("ALLOWED_NUMBERS", "").split(",") if n.strip()}

GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}"
DATA_DIR = os.environ.get("DATA_DIR", "/tmp/lm-darb")
os.makedirs(DATA_DIR, exist_ok=True)
INV_PATH = os.path.join(DATA_DIR, "INV.xlsx")
TRANSFERS_PATH = os.path.join(DATA_DIR, "transferts.xlsx")
DEFAULT_INV = os.path.join(os.path.dirname(__file__), "templates", "INV.xlsx")

app = Flask(__name__)
claude = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY or "missing")
_seen_ids = set()
_lock = threading.Lock()


# ---------- واتساب ----------
def wa_headers():
    return {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}


def send_text(to, body):
    for i in range(0, len(body), 4000):  # واتساب كيقبل حتى 4096 حرف
        requests.post(f"{GRAPH}/{PHONE_NUMBER_ID}/messages", headers=wa_headers(), json={
            "messaging_product": "whatsapp", "to": to, "type": "text",
            "text": {"body": body[i:i + 4000]},
        }, timeout=30)


def send_document(to, data, filename):
    up = requests.post(f"{GRAPH}/{PHONE_NUMBER_ID}/media", headers=wa_headers(), data={
        "messaging_product": "whatsapp",
        "type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }, files={"file": (filename, data,
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}, timeout=60)
    up.raise_for_status()
    requests.post(f"{GRAPH}/{PHONE_NUMBER_ID}/messages", headers=wa_headers(), json={
        "messaging_product": "whatsapp", "to": to, "type": "document",
        "document": {"id": up.json()["id"], "filename": filename},
    }, timeout=30).raise_for_status()


def download_media(media_id):
    meta = requests.get(f"{GRAPH}/{media_id}", headers=wa_headers(), timeout=30)
    meta.raise_for_status()
    info = meta.json()
    f = requests.get(info["url"], headers=wa_headers(), timeout=60)
    f.raise_for_status()
    return f.content, info.get("mime_type", "")


# ---------- قراية الإكسيل ----------
def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def find_layout(ws):
    """كيلقى السطر ديال العناوين، عمود السلعة، وعمود STOCK PHYSIQUE (وTHEORIQUE/ECART إلا كانو)."""
    for row in ws.iter_rows(min_row=1, max_row=min(ws.max_row, 30)):
        cols = {}
        for c in row:
            h = norm(c.value)
            if not h:
                continue
            if "physique" in h:
                cols["physique"] = c.column
            elif "theorique" in h:
                cols["theorique"] = c.column
            elif "ecart" in h:
                cols["ecart"] = c.column
            elif any(k in h for k in ("article", "produit", "designation", "libelle", "matiere")):
                cols.setdefault("name", c.column)
        if "physique" in cols:
            cols.setdefault("name", 1)
            cols["header_row"] = row[0].row
            return cols
    return None


def inv_products(ws, lay):
    items = []
    for r in range(lay["header_row"] + 1, ws.max_row + 1):
        name = ws.cell(r, lay["name"]).value
        if name and str(name).strip():
            items.append((r, str(name).strip()))
    return items


def sheet_as_text(path, max_rows=300):
    wb = load_workbook(path, data_only=True)
    out = []
    for ws in wb.worksheets:
        out.append(f"### {ws.title}")
        for row in ws.iter_rows(max_row=min(ws.max_row, max_rows), values_only=True):
            vals = [str(v) for v in row if v not in (None, "")]
            if vals:
                out.append(" | ".join(vals))
    return "\n".join(out)


# ---------- الذكاء الاصطناعي (Gemini ولا Claude) ----------
def ask_claude(content, max_tokens=4000):
    msg = claude.messages.create(model=CLAUDE_MODEL, max_tokens=max_tokens,
                                 messages=[{"role": "user", "content": content}])
    return "".join(b.text for b in msg.content if b.type == "text")


def ask_gemini(content):
    parts = []
    for c in content:
        if c["type"] == "image":
            parts.append({"inlineData": {"mimeType": c["source"]["media_type"], "data": c["source"]["data"]}})
        else:
            parts.append({"text": c["text"]})
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    for attempt in range(3):
        # المفتاح فـ header ماشي فالرابط، باش ما يبانش فرسائل الخطأ
        r = requests.post(url, headers={"x-goog-api-key": GEMINI_API_KEY}, json={
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json"},
        }, timeout=120)
        if r.status_code not in (429, 500, 503) or attempt == 2:
            break
        time.sleep(5 * (attempt + 1))
    if r.status_code == 429:
        raise RuntimeError("سالا الحد الفابور ديال Gemini. تسنى شوية وعاود صيفط التصويرة.")
    if not r.ok:
        try:
            detail = r.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            detail = ""
        raise RuntimeError(f"Gemini {r.status_code}: {detail[:300]}")
    candidates = r.json().get("candidates") or [{}]
    return "".join(p.get("text", "") for p in candidates[0].get("content", {}).get("parts", [])
                   if not p.get("thought"))


def ask_json(content):
    text = ask_gemini(content) if GEMINI_API_KEY else ask_claude(content)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise RuntimeError("ما قدرتش نقرا الجواب. عاود صيفط التصويرة.")
    return json.loads(m.group(0))


def read_count_photo(img_bytes, mime, product_names):
    prompt = (
        "هادي تصويرة ديال ورقة الإنفونتير مكتوبة باليد ديال مطعم LM DARB.\n"
        "هاهي لائحة السلعة كيفما مكتوبة فالفيشي INV (استعمل نفس السميات بالضبط):\n"
        + "\n".join(f"- {n}" for n in product_names) +
        "\n\nقرا كل سطر فالتصويرة وطابقو مع السمية ديالو فاللائحة (السمية يمكن تكون مكتوبة بطريقة أخرى، مختصرة، ولا بالجمع).\n"
        "إلا كان شي رقم ما مقروءش مزيان، حط 0 وزيدو فـ unclear.\n"
        "إلا كانت شي سلعة فالتصويرة وما كايناش فاللائحة، حطها فـ unmatched.\n"
        "جاوب غير بـ JSON بهاد الشكل، بلا حتى كلام آخر:\n"
        '{"counts": {"<السمية من اللائحة>": <رقم>}, "unclear": ["<السمية>"], "unmatched": ["<كيفما مكتوبة فالتصويرة>"]}'
    )
    return ask_json([
        {"type": "image", "source": {"type": "base64", "media_type": mime or "image/jpeg",
                                     "data": base64.b64encode(img_bytes).decode()}},
        {"type": "text", "text": prompt},
    ])


def read_transfers(product_names):
    if not os.path.exists(TRANSFERS_PATH):
        return []
    prompt = (
        "هادا محتوى فيشي Suivi transferts (السلعة اللي تسلّفات للبوانات الأخرين ديال LM):\n\n"
        + sheet_as_text(TRANSFERS_PATH) +
        "\n\nهاهي لائحة السلعة فالإنفونتير:\n" + "\n".join(f"- {n}" for n in product_names) +
        "\n\nلكل سطر فالترانسفيرات، عطيني السلعة والكمية والسمية المقابلة فالإنفونتير. أمثلة: "
        "Pollo Parmigiana -> POLLO، Poulet Suprême، Fruits de mer. "
        "PLATEAU PIZZA -> PATON PIZZA مع multiplier = 12. الباقي multiplier = 1.\n"
        "إلا ما كاينش مقابل فالإنفونتير، حط inv_name = null (كيتجاهل).\n"
        "ما تجمعش الأرقام، عطيني كل سطر بوحدو. جاوب غير بـ JSON:\n"
        '{"lines": [{"item": "...", "qty": <رقم>, "inv_name": "<من اللائحة ولا null>", "multiplier": 1}]}'
    )
    return ask_json([{"type": "text", "text": prompt}]).get("lines", [])


# ---------- الخدمة الرئيسية ----------
def to_num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fmt(x):
    return str(int(x)) if float(x).is_integer() else f"{x:.2f}"


def process_inventory(img_bytes, mime):
    path = INV_PATH if os.path.exists(INV_PATH) else DEFAULT_INV
    if not os.path.exists(path):
        return None, "ما عنديش فيشي INV. صيفط ليا الفيشي xlsx ديال INV LM DARB عاد صيفط التصويرة."

    wb = load_workbook(path)                      # باش نحافظو على الفورميلات
    wb_vals = load_workbook(path, data_only=True)  # باش نقراو القيم المحسوبة
    ws, wsv, lay = None, None, None
    for s in wb.worksheets:
        lay = find_layout(s)
        if lay:
            ws, wsv = s, wb_vals[s.title]
            break
    if not lay:
        return None, "ما لقيتش عمود STOCK PHYSIQUE فالفيشي INV."

    products = inv_products(ws, lay)
    names = [n for _, n in products]
    row_of = {n: r for r, n in products}

    photo = read_count_photo(img_bytes, mime, names)
    counts = {k: to_num(v) or 0 for k, v in photo.get("counts", {}).items() if k in row_of}

    # الترانسفيرات: الجمع كيتدار هنا فالكود
    added = {}
    for ln in read_transfers(names):
        inv = ln.get("inv_name")
        q = to_num(ln.get("qty"))
        if inv in row_of and q:
            added[inv] = added.get(inv, 0) + q * (to_num(ln.get("multiplier")) or 1)

    filled = 0
    for n, r in row_of.items():
        if n in counts or n in added:
            total = counts.get(n, 0) + added.get(n, 0)
            ws.cell(r, lay["physique"]).value = total
            filled += 1

    # الديكالاج
    ecarts, zero = [], []
    for n, r in row_of.items():
        if n not in counts and n not in added:
            continue
        phys = counts.get(n, 0) + added.get(n, 0)
        if phys == 0:
            zero.append(n)
        if "theorique" in lay:
            theo = to_num(wsv.cell(r, lay["theorique"]).value)
            if theo is not None:
                e = phys - theo
                if abs(e) >= 1 or (theo and abs(e) / abs(theo) > 0.05):
                    ecarts.append((n, e, theo))
                ec = ws.cell(r, lay["ecart"]) if "ecart" in lay else None
                if ec is not None and not (isinstance(ec.value, str) and ec.value.startswith("=")):
                    ec.value = e
    ecarts.sort(key=lambda x: x[1])

    out = io.BytesIO()
    wb.save(out)

    lines = [f"✅ تعمّرو {filled} ديال السلعة فـ STOCK PHYSIQUE."]
    if added:
        lines.append("\n📦 الترانسفيرات اللي تزادو:")
        lines += [f"- {n}: {fmt(counts.get(n, 0))} + {fmt(q)} = {fmt(counts.get(n, 0) + q)}" for n, q in added.items()]
    if "theorique" in lay:
        if ecarts:
            lines.append("\n⚠️ الديكالاج:")
            lines += [f"- {n}: {'نقص' if e < 0 else 'زايد'} {fmt(abs(e))} (ثيوريك {fmt(t)})" for n, e, t in ecarts[:25]]
        else:
            lines.append("\n👌 حتى ديكالاج.")
    else:
        lines.append("\nℹ️ ما لقيتش عمود STOCK THEORIQUE، ما قدرتش نحسب الديكالاج.")
    if zero:
        lines.append("\n🔴 سالات (0): " + "، ".join(zero[:30]))
    if photo.get("unclear"):
        lines.append("\n❓ أرقام ما بانوش (درت 0): " + "، ".join(photo["unclear"]))
    if photo.get("unmatched"):
        lines.append("\n🔎 سلعة ما لقيتهاش فالفيشي: " + "، ".join(photo["unmatched"]))
    return out.getvalue(), "\n".join(lines)


def handle_message(msg):
    sender = msg.get("from", "")
    if ALLOWED_NUMBERS and sender not in ALLOWED_NUMBERS:
        return
    try:
        t = msg.get("type")
        if t == "image":
            send_text(sender, "⏳ كنقرا الورقة...")
            data, mime = download_media(msg["image"]["id"])
            file_bytes, summary = process_inventory(data, mime)
            if file_bytes:
                send_document(sender, file_bytes, f"INV LM DARB {datetime.now():%Y-%m-%d}.xlsx")
            send_text(sender, summary)
        elif t == "document":
            doc = msg["document"]
            fname = doc.get("filename", "")
            if not fname.lower().endswith((".xlsx", ".xlsm")):
                send_text(sender, "صيفط فيشي xlsx ولا تصويرة ديال الورقة.")
                return
            data, _ = download_media(doc["id"])
            if "transf" in fname.lower():
                open(TRANSFERS_PATH, "wb").write(data)
                send_text(sender, "✅ تحفظ فيشي Suivi transferts. صيفط دابا التصويرة ديال الإنفونتير.")
            else:
                open(INV_PATH, "wb").write(data)
                send_text(sender, "✅ تحفظ فيشي INV. صيفط دابا التصويرة ديال الإنفونتير.")
        elif t == "text":
            send_text(sender, "سلام 👋 صيفط ليا:\n1) فيشي INV (xlsx)\n2) فيشي Suivi transferts إلا كان\n3) التصويرة ديال ورقة الإنفونتير")
    except Exception as e:  # noqa: BLE001
        app.logger.exception("error")
        send_text(sender, f"❌ وقع مشكل: {e}")


# ---------- Webhook ----------
@app.get("/webhook")
def verify():
    if VERIFY_TOKEN and request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == VERIFY_TOKEN:
        return request.args.get("hub.challenge", ""), 200
    return "forbidden", 403


@app.post("/webhook")
def incoming():
    body = request.get_json(silent=True) or {}
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
                with _lock:
                    if msg["id"] in _seen_ids:
                        continue
                    _seen_ids.add(msg["id"])
                threading.Thread(target=handle_message, args=(msg,), daemon=True).start()
    return "ok", 200  # كنجاوبو Meta بالزربة باش ما تعاودش تصيفط


@app.get("/")
def health():
    missing = [k for k, v in {"WHATSAPP_TOKEN": WHATSAPP_TOKEN, "PHONE_NUMBER_ID": PHONE_NUMBER_ID,
                               "VERIFY_TOKEN": VERIFY_TOKEN,
                               "GEMINI_API_KEY": GEMINI_API_KEY or ANTHROPIC_API_KEY}.items() if not v]
    if missing:
        return "LM DARB bot خدام ✅ ولكن ناقصين: " + ", ".join(missing)
    return "LM DARB bot خدام ✅"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
