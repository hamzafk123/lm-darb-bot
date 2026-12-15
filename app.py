"""
LM DARB - bot ديال الإنفونتير فواتساب وتيليغرام.

كيستقبل:
  - تصويرة ديال ورقة الإنفونتير  -> يعمّر STOCK PHYSIQUE فـ INV ويرجّع الفيشي + ملخص
  - فيشي xlsx فيه "transfert" فالسمية -> كيتحفظ كـ Suivi transferts
  - أي فيشي xlsx آخر -> كيتحفظ كـ موديل INV جديد
"""
import base64
import hashlib
import hmac
import io
import json
import netrc  # noqa: F401  مهم: requests كيستوردها وسط الثريدات وكتسد (import lock) على Python 3.14
import os
import re
import sys
import threading
import time
import traceback
import unicodedata
from datetime import datetime

import anthropic
import requests

import bm_skill
import db
import shop
from flask import Flask, request
from openpyxl import load_workbook

# ---------- الإعدادات (كتحطّهم فـ Environment ديال Render) ----------
WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "")
PHONE_NUMBER_ID = os.environ.get("PHONE_NUMBER_ID", "")
VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")  # قراية الصور والـ PDF (دقة)
CHAT_MODEL = os.environ.get("CHAT_MODEL", "claude-haiku-5-5")       # الهضرة (سرعة)
# Nemotron (NVIDIA): إلا كان NVIDIA_API_KEY، الهضرة العادية كيجاوب عليها Nemotron، والصور والـ PDF كيبقاو بـ Claude.
# CHAT_ENGINE=claude كيرجّع الهضرة لـ Claude بلا ما تمسح الـ key.
NVIDIA_API_KEY = os.environ.get("NVIDIA_API_KEY", "").strip()
NEMOTRON_MODEL = os.environ.get("NEMOTRON_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
NVIDIA_URL = os.environ.get("NVIDIA_URL", "https://integrate.api.nvidia.com/v1/chat/completions")
NEMOTRON_TIMEOUT = int(os.environ.get("NEMOTRON_TIMEOUT", "40"))  # من بعدها Claude كيجاوب بلاصتو
CHAT_ENGINE = os.environ.get("CHAT_ENGINE", "nemotron" if NVIDIA_API_KEY else "claude").strip().lower()
GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v21.0")
# Bird (واتساب بلا Meta Developer): BIRD_API_KEY (bk_eu1_...) و BIRD_FROM (النمرة اللي مكونيكطية فـ Bird، بحال +2126...)
BIRD_API_KEY = os.environ.get("BIRD_API_KEY", "").strip()
BIRD_FROM = os.environ.get("BIRD_FROM", "").strip()
_bird_region = (re.match(r"b[km]_([a-z]+\d)_", BIRD_API_KEY) or [None, "us1"])[1]
BIRD_API = f"https://{_bird_region}.platform.bird.com/v1"
# النمر اللي عندهم الحق يستعملو البوت، مفرّقين بفاصلة، بلا + (مثلاً 2126XXXXXXXX)
def norm_phone(n):
    """+212 6-28 / 00212... / 0628... -> 212628..."""
    n = str(n).strip()
    if re.fullmatch(r"[A-Z]{2}\.\d+", n):  # BSUID
        return n
    d = re.sub(r"\D", "", n)
    if d.startswith("00"):
        d = d[2:]
    if len(d) == 10 and d.startswith("0"):
        d = "212" + d[1:]
    return d


ALLOWED_NUMBERS = {norm_phone(n) for n in re.split(r"[,;]+", os.environ.get("ALLOWED_NUMBERS", "")) if n.strip()}

# تيليغرام: التوكن كتاخدو من @BotFather
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
# الـ ID ديال الناس اللي عندهم الحق (كيبان ليك ملي تكتب /start للبوت)، مفرّقين بفاصلة
ALLOWED_TELEGRAM_IDS = {i.strip() for i in os.environ.get("ALLOWED_TELEGRAM_IDS", "").split(",") if i.strip()}
TELEGRAM_SECRET = os.environ.get("TELEGRAM_SECRET") or (
    hashlib.sha256(TELEGRAM_TOKEN.encode()).hexdigest()[:40] if TELEGRAM_TOKEN else "")
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL", "")).rstrip("/")
TG_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
TG_FILES = f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}"

GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}"
DATA_DIR = os.environ.get("DATA_DIR", "/tmp/lm-darb")
os.makedirs(DATA_DIR, exist_ok=True)
INV_PATH = os.path.join(DATA_DIR, "INV.xlsx")
LAST_PATH = os.path.join(DATA_DIR, "INV_dernier.xlsx")  # آخر فيشي تعمّر
LAST_DATE = None
TRANSFERS_PATH = os.path.join(DATA_DIR, "transferts.xlsx")
ENTREES_PATH = os.path.join(DATA_DIR, "entrees.xlsx")  # سجل السلعة اللي دخلات (من PDF)
DEFAULT_INV = os.path.join(os.path.dirname(__file__), "templates", "INV.xlsx")

app = Flask(__name__)
claude = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY or "missing")
_seen_ids = set()
_started = datetime.now().strftime("%H:%M:%S")
_events = []  # آخر الأحداث ديال تيليغرام (باش نعرفو فين كيحبس)


def log_event(txt):
    _events.append(f"{datetime.now():%H:%M:%S} {txt}")
    del _events[:-30]
_lock = threading.Lock()


# ---------- واتساب ----------
def wa_headers():
    return {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}


def send_text(to, body):
    for i in range(0, len(body), 4000):  # واتساب كيقبل حتى 4096 حرف
        r = requests.post(f"{GRAPH}/{PHONE_NUMBER_ID}/messages", headers=wa_headers(), json={
            "messaging_product": "whatsapp", **wa_to(to), "type": "text",
            "text": {"body": body[i:i + 4000]},
        }, timeout=30)
        log_event(f"wa send {r.status_code} {'' if r.ok else r.text[:200]}")


def wa_to(to):
    """رقم التيليفون كيمشي فـ "to"، و BSUID (بحال MA.1234...) كيمشي فـ "recipient"."""
    to = str(to)
    return {"to": to} if re.fullmatch(r"\+?\d{6,}", to) else {"recipient": to}


XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def file_mime(filename):
    """الـ PDF كيتصيفط كـ PDF، والـ xlsx بحال ديما، والباقي حسب الامتداد."""
    import mimetypes
    name = str(filename).lower()
    if name.endswith(".pdf"):
        return "application/pdf"
    if name.endswith((".xlsx", ".xlsm")) or "." not in name:
        return XLSX_MIME
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def send_document(to, data, filename):
    up = requests.post(f"{GRAPH}/{PHONE_NUMBER_ID}/media", headers=wa_headers(), data={
        "messaging_product": "whatsapp",
        "type": file_mime(filename),
    }, files={"file": (filename, data, file_mime(filename))}, timeout=60)
    up.raise_for_status()
    requests.post(f"{GRAPH}/{PHONE_NUMBER_ID}/messages", headers=wa_headers(), json={
        "messaging_product": "whatsapp", **wa_to(to), "type": "document",
        "document": {"id": up.json()["id"], "filename": filename},
    }, timeout=30).raise_for_status()


def download_media(media_id):
    meta = requests.get(f"{GRAPH}/{media_id}", headers=wa_headers(), timeout=30)
    meta.raise_for_status()
    info = meta.json()
    f = requests.get(info["url"], headers=wa_headers(), timeout=60)
    f.raise_for_status()
    return f.content, info.get("mime_type", "")


class WhatsAppChat:
    def __init__(self, to):
        self.to = to
        self.key = f"wa{to}"

    def typing(self):
        pass

    def text(self, body):
        send_text(self.to, body)

    def document(self, data, filename):
        send_document(self.to, data, filename)
        return None

    def button(self, body, label, url):
        self.text(f"{body}\n\n{label}:\n{url}")

    def photo(self, data, caption=""):
        up = requests.post(f"{GRAPH}/{PHONE_NUMBER_ID}/media", headers=wa_headers(),
                           data={"messaging_product": "whatsapp", "type": img_kind(data)[1]},
                           files={"file": (img_kind(data)[0], data, img_kind(data)[1])}, timeout=60)
        up.raise_for_status()
        requests.post(f"{GRAPH}/{PHONE_NUMBER_ID}/messages", headers=wa_headers(), json={
            "messaging_product": "whatsapp", **wa_to(self.to), "type": "image",
            "image": {"id": up.json()["id"], "caption": caption[:1000]}}, timeout=30).raise_for_status()


# ---------- واتساب عبر Bird ----------
_bird_files = {}  # token -> (bytes, filename, expires) : Bird كياخد الفيشيات من رابط عمومي


def bird_headers():
    return {"Authorization": f"Bearer {BIRD_API_KEY}"}


def bird_send(to, content):
    r = requests.post(f"{BIRD_API}/whatsapp/messages", headers=bird_headers(),
                      json={"to": to, "from": BIRD_FROM, **content}, timeout=30)
    log_event(f"bird send {r.status_code} {'' if r.ok else r.text[:200]}")
    return r


def bird_media(message_id, media_id):
    import time
    for attempt in range(6):  # الملف كيتعطل شوية باش يتخزن فـ Bird: 404 فالأول
        r = requests.get(f"{BIRD_API}/whatsapp/messages/{message_id}/media/{media_id}",
                         headers=bird_headers(), allow_redirects=False, timeout=30)
        if r.status_code != 404 or attempt == 5:
            break
        time.sleep(2 + attempt)
    if r.status_code in (301, 302, 303, 307, 308):  # رابط موقّع: ما نصيفطوش الـ token معاه
        r = requests.get(r.headers["Location"], timeout=60)
    r.raise_for_status()
    return r.content, r.headers.get("Content-Type", "").split(";")[0]


def bird_read(mid):
    """الصح الزرق + «كيكتب...» دغيا (ما كيتخلصش)."""
    if not mid:
        return
    try:
        requests.post(f"{BIRD_API}/whatsapp/messages/{mid}/read", headers=bird_headers(),
                      json={"typing_indicator": True}, timeout=10)
    except Exception:  # noqa: BLE001
        pass


class BirdChat:
    def __init__(self, to, mid=""):
        self.to = to
        self.mid = mid
        self.key = f"wa{str(to).lstrip('+')}"

    def typing(self):
        bird_read(self.mid)

    def text(self, body):
        for i in range(0, len(body), 4000):
            bird_send(self.to, {"text": {"body": body[i:i + 4000]}})

    def document(self, data, filename):
        tok = base64.urlsafe_b64encode(os.urandom(18)).decode().rstrip("=")
        now = datetime.now().timestamp()
        for k in [k for k, v in _bird_files.items() if v[2] < now]:
            _bird_files.pop(k, None)
        _bird_files[tok] = (data, filename, now + 3600)
        r = bird_send(self.to, {"document": {"url": f"{PUBLIC_URL}/f/{tok}/{filename}", "filename": filename}})
        if not r.ok:
            self.text(f"❌ ما قدرتش نصيفط {filename}")
        return None

    def photo(self, data, caption=""):
        tok = base64.urlsafe_b64encode(os.urandom(18)).decode().rstrip("=")
        name = img_kind(data)[0]
        _bird_files[tok] = (data, name, datetime.now().timestamp() + 3600)
        r = bird_send(self.to, {"image": {"url": f"{PUBLIC_URL}/f/{tok}/{name}", "caption": caption[:1000]}})
        if not r.ok:
            self.text("❌ ما قدرتش نصيفط التصويرة")

    def button(self, body, label, url):
        r = bird_send(self.to, {"interactive": {"type": "cta_url", "body_text": body[:1024],
                                                "cta_url": {"text": label[:20], "url": url}}})
        if not r.ok:
            self.text(f"{body}\n\n{label}:\n{url}")


# ---------- تيليغرام ----------
class TelegramChat:
    def __init__(self, chat_id):
        self.chat_id = chat_id
        self.key = f"tg{chat_id}"

    def text(self, body):
        for i in range(0, len(body), 4000):  # تيليغرام كيقبل حتى 4096 حرف
            r = requests.post(f"{TG_API}/sendMessage", json={
                "chat_id": self.chat_id, "text": body[i:i + 4000]}, timeout=30)
            log_event(f"send {r.status_code} {body[i:i + 60]!r} {'' if r.ok else r.text[:150]}")
            if not r.ok:
                app.logger.error("telegram sendMessage %s: %s", r.status_code, r.text)

    def document(self, data, filename):
        r = requests.post(f"{TG_API}/sendDocument", data={"chat_id": self.chat_id}, files={
            "document": (filename, data, file_mime(filename))},
            timeout=60)
        r.raise_for_status()
        return ((r.json().get("result") or {}).get("document") or {}).get("file_id")


def _tg_button(self, body, label, url):
    r = requests.post(f"{TG_API}/sendMessage", json={
        "chat_id": self.chat_id, "text": body,
        "reply_markup": {"inline_keyboard": [[{"text": label, "url": url}]]}}, timeout=30)
    log_event(f"send {r.status_code} {body[:60]!r}")


TelegramChat.button = _tg_button


def img_kind(data):
    return ("image.jpg", "image/jpeg") if data[:3] == b"\xff\xd8\xff" else ("image.png", "image/png")


def _tg_photo(self, data, caption=""):
    r = requests.post(f"{TG_API}/sendPhoto", data={"chat_id": self.chat_id, "caption": caption[:1000]},
                      files={"photo": (*img_kind(data)[:1], data, img_kind(data)[1])}, timeout=60)
    log_event(f"send photo {r.status_code} {'' if r.ok else r.text[:150]}")
    r.raise_for_status()


TelegramChat.photo = _tg_photo


def _tg_typing(self):
    """كيبين "كيكتب..." فتيليغرام دغيا باش تعرف البوت خدام."""
    try:
        requests.post(f"{TG_API}/sendChatAction", json={"chat_id": self.chat_id, "action": "typing"}, timeout=5)
    except Exception:  # noqa: BLE001
        pass


TelegramChat.typing = _tg_typing


def tg_download(file_id):
    r = requests.get(f"{TG_API}/getFile", params={"file_id": file_id}, timeout=30)
    r.raise_for_status()
    path = r.json()["result"]["file_path"]
    f = requests.get(f"{TG_FILES}/{path}", timeout=60)
    f.raise_for_status()
    return f.content


# ---- الذاكرة: Render الفابور كيمسح الفيشيات ملي كيعاود يبدا، ولكن تيليغرام كيحتافظ بيهم.
# كنحفظو الـ file_id ديال INV و Suivi transferts فميساج مثبّت (📌) فالشات، ومنو كنرجعوهم.
STATE_TAG = "#state "
_state_lock = threading.Lock()  # جوج فيشيات مصيفطين مع بعض ما يمسحوش بعضياتهم


def tg_get_state(chat_id):
    r = requests.get(f"{TG_API}/getChat", params={"chat_id": chat_id}, timeout=30).json()
    text = (r.get("result", {}).get("pinned_message") or {}).get("text", "")
    for line in text.splitlines():
        if line.startswith(STATE_TAG):
            try:
                return json.loads(line[len(STATE_TAG):])
            except ValueError:
                pass
    return {}


def tg_save_state(chat_id, kind, file_id, fname):
    if db.enabled():  # الداتا بيز كتعقل، ما محتاجينش الميساج المثبّت
        return
    with _state_lock:
        state = tg_get_state(chat_id)
        state[kind] = {"id": file_id, "name": fname}
        tg_write_state(chat_id, state)


def tg_write_state(chat_id, state):
    """كيكتب الذاكرة كاملة فميساج جديد وكيثبّتو (📌)."""
    labels = {"inv": "INV", "transferts": "Suivi transferts", "entrees": "Entrées (السلعة اللي دخلات)"}
    lines = ["📌 الذاكرة ديال البوت:"]
    lines += [f"- {labels[k]}: {v['name']}" for k, v in state.items() if k in labels]
    if state.get("stores"):
        lines.append("🏪 المحلات:")
        lines += [f"- {n}: {ph}" for n, ph in state["stores"].items()]
    lines += ["(ما تمسحش هاد الميساج)", STATE_TAG + json.dumps(state, ensure_ascii=False)]
    requests.post(f"{TG_API}/unpinAllChatMessages", json={"chat_id": chat_id}, timeout=30)
    if len(lines) <= 3:  # ما بقى والو
        return
    m = requests.post(f"{TG_API}/sendMessage", json={"chat_id": chat_id, "text": "\n".join(lines)},
                      timeout=30).json()
    requests.post(f"{TG_API}/pinChatMessage", json={
        "chat_id": chat_id, "message_id": m["result"]["message_id"], "disable_notification": True}, timeout=30)


KIND_PATHS = {"inv": INV_PATH, "transferts": TRANSFERS_PATH, "entrees": ENTREES_PATH, "dernier": LAST_PATH}


_db_queue = None


def db_later(fn, *args):
    """الكتابة فالداتا بيز كتدار فالخلف، باش الجواب ما يتسناش."""
    global _db_queue
    if _db_queue is None:
        import queue
        _db_queue = queue.Queue()

        def worker():
            while True:
                f, a = _db_queue.get()
                try:
                    f(*a)
                except Exception:  # noqa: BLE001
                    app.logger.exception("db write")
        threading.Thread(target=worker, daemon=True).start()
    _db_queue.put((fn, args))


def persist_file(kind, name, data):
    """كيحفظ الفيشي فالسيرفر، وفالداتا بيز إلا كانت."""
    open(KIND_PATHS[kind], "wb").write(data)
    if db.enabled():
        try:
            db.put_file(kind, name, data)
        except Exception:  # noqa: BLE001
            app.logger.exception("db put_file")


_restore_tried = set()


def restore_files(ch):
    """إلا تمسحو الفيشيات من السيرفر، كنرجعوهم من الداتا بيز (ولا من الميساج المثبّت 📌)."""
    if all(os.path.exists(p) for p in KIND_PATHS.values()):
        return
    if db.enabled():
        for kind, path in KIND_PATHS.items():
            if not os.path.exists(path) and kind not in _restore_tried:
                _restore_tried.add(kind)  # كنسولو الداتا بيز مرة وحدة برك
                try:
                    _, data = db.get_file(kind)
                    if data:
                        open(path, "wb").write(data)
                        log_event(f"restored {kind} (db)")
                except Exception:  # noqa: BLE001
                    app.logger.exception("db get_file")
        return
    chat_id = getattr(ch, "chat_id", None)
    if not chat_id:
        return
    state = tg_get_state(chat_id)
    for kind, path in KIND_PATHS.items():
        if kind in state and not os.path.exists(path):
            open(path, "wb").write(tg_download(state[kind]["id"]))
            log_event(f"restored {kind}")


def tg_restore_files(chat_id):
    restore_files(TelegramChat(chat_id))


def tg_set_webhook():
    if not (TELEGRAM_TOKEN and PUBLIC_URL):
        return "ناقص TELEGRAM_TOKEN ولا PUBLIC_URL"
    r = requests.post(f"{TG_API}/setWebhook", json={
        "url": f"{PUBLIC_URL}/telegram", "secret_token": TELEGRAM_SECRET,
        "allowed_updates": ["message"]}, timeout=30)
    return r.text


def tg_webhook_info():
    """حالة الويبهوك (بلا التوكن): واش مربوط، شحال من ميساج كيتسنى، وآخر غلطة."""
    if not TELEGRAM_TOKEN:
        return {"error": "ناقص TELEGRAM_TOKEN"}
    info = requests.get(f"{TG_API}/getWebhookInfo", timeout=30).json().get("result", {})
    return {k: info.get(k) for k in ("url", "pending_update_count", "last_error_date",
                                     "last_error_message", "ip_address")}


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
            if any(k in norm(name) for k in ("visa", "signature", "total", "chef cuisinier", "chef de cuisin")):
                continue  # سطور ديال التحت، ماشي سلعة
            items.append((r, str(name).strip()))
    return items


_sheet_cache = {}


def sheet_as_text(path, max_rows=300):
    """كنقراو الفيشي مرة وحدة حتى يتبدل (كاش بالـ mtime)."""
    key = (path, os.path.getmtime(path), max_rows)
    if key not in _sheet_cache:
        _sheet_cache.clear() if len(_sheet_cache) > 20 else None
        _sheet_cache[key] = _sheet_as_text(path, max_rows)
    return _sheet_cache[key]


def _sheet_as_text(path, max_rows=300):
    wb = load_workbook(path, data_only=True)
    out = []
    for ws in wb.worksheets:
        out.append(f"### {ws.title}")
        for row in ws.iter_rows(max_row=min(ws.max_row, max_rows), values_only=True):
            vals = [str(v) for v in row if v not in (None, "")]
            if vals:
                out.append(" | ".join(vals))
    return "\n".join(out)


# ---------- Claude ----------
def ask_json(content, max_tokens=4000):
    msg = claude.messages.create(model=CLAUDE_MODEL, max_tokens=max_tokens,
                                 messages=[{"role": "user", "content": content}])
    text = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0))


def read_count_photo(img_bytes, mime, product_names, prev=None):
    hint = ""
    if prev:
        hint = ("\nللمقارنة برك (ما تنقلش هاد الأرقام): هادو الأرقام ديال آخر إنفونتير:\n"
                + "، ".join(f"{n}={fmt(v)}" for n, v in prev.items() if v is not None) +
                "\nإلا شي رقم قريتيه فالورقة بعيد بزاف على اللي فات ولا الكتابة فيها شك (بحال 1/7، 4/9، 0/6)، "
                "حط القراية ديالك فـ counts، وزيد السمية فـ check مع سبب قصير.\n")
    prompt = (
        "هادي تصويرة ديال ورقة الإنفونتير مكتوبة باليد ديال مطعم LM DARB.\n"
        "هاهي لائحة السلعة كيفما مكتوبة فالفيشي INV (استعمل نفس السميات بالضبط):\n"
        + "\n".join(f"- {n}" for n in product_names) +
        "\n\nقرا كل سطر فالتصويرة وطابقو مع السمية ديالو فاللائحة (السمية يمكن تكون مكتوبة بطريقة أخرى، مختصرة، ولا بالجمع).\n"
        "إلا كان شي رقم ما مقروءش مزيان، حط 0 وزيدو فـ unclear. خط (—) ولا خانة خاوية فالورقة = 0.\n"
        "ما تحطش فـ counts السلعة اللي ما كايناش أصلا فالتصويرة.\n"
        "إلا كانت شي سلعة فالتصويرة مكتوب حداها رقم وما كايناش فاللائحة، حطها فـ unmatched (الخاوية لا).\n"
        "جاوب غير بـ JSON بهاد الشكل، بلا حتى كلام آخر:\n"
        "إلا كان مكتوب التاريخ فالورقة، عطيه فـ date بشكل DD/MM/YYYY (إلا ما كانش، null).\n"
        '{"counts": {"<السمية من اللائحة>": <رقم>}, "unclear": ["<السمية>"], "unmatched": ["<كيفما مكتوبة فالتصويرة>"], '
        '"date": "<DD/MM/YYYY ولا null>", "check": {"<السمية>": "<علاش>"}}'
    ) + hint + rules_block()
    return ask_json([
        {"type": "image", "source": {"type": "base64", "media_type": mime or "image/jpeg",
                                     "data": base64.b64encode(img_bytes).decode()}},
        {"type": "text", "text": prompt},
    ])


def recheck_rows(img_bytes, mime, names):
    """قراية مركزة على سطور معينة اللي طاحو فالقراية الأولى."""
    prompt = ("هادي ورقة الإنفونتير مكتوبة باليد. فالقراية الأولى طاحو هاد السطور. "
              "قلب على كل واحد فيهم فالتصويرة سطر بسطر (السمية مطبوعة على اليسار، الرقم مكتوب باليد حداها)، "
              "وقرا الرقم المكتوب، حتى إلا كان صغير ولا خفيف. إلا كانت الخانة خاوية ولا فيها خط، حط 0. "
              "إلا ما لقيتيش السطر أصلا، ما تحطوش.\n"
              + "\n".join(f"- {n}" for n in names)
              + '\nجاوب غير بـ JSON: {"counts": {"<السمية بالضبط>": <رقم>}}') + rules_block()
    return ask_json([
        {"type": "image", "source": {"type": "base64", "media_type": mime or "image/jpeg",
                                     "data": base64.b64encode(img_bytes).decode()}},
        {"type": "text", "text": prompt}], max_tokens=2000)


def read_transfers(product_names, store_names=()):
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
        "store = المحل (البوان) اللي خدا السلعة كيفما مكتوب فالفيشي (عمود ولا سطر)"
        + (". إلا كان كيشبه لشي وحدة من هاد السميات استعملها بالضبط: " + "، ".join(store_names) if store_names else "")
        + ". إلا ما كانش، حط null.\n"
        "ما تجمعش الأرقام، عطيني كل سطر بوحدو. جاوب غير بـ JSON:\n"
        '{"lines": [{"item": "...", "qty": <رقم>, "inv_name": "<من اللائحة ولا null>", "multiplier": 1, "store": "<ولا null>"}]}'
    ) + rules_block()
    return ask_json([{"type": "text", "text": prompt}]).get("lines", [])


# ---------- الخدمة الرئيسية ----------
def to_num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def fmt(x):
    return str(int(x)) if float(x).is_integer() else f"{x:.2f}".rstrip("0").rstrip(".")


DATE_RE = re.compile(r"(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{2,4})")


def parse_date(txt):
    m = DATE_RE.search(str(txt or ""))
    if not m:
        return None
    d, mo, y = (int(x) for x in m.groups())
    y = y + 2000 if y < 100 else y
    try:
        return datetime(y, mo, d)
    except ValueError:
        return None


def find_date_cell(ws, header_row):
    """كيلقى الخانة ديال التاريخ فوق العناوين: تاريخ، نص بحال 06/12/26، ولا حدا كلمة DATE."""
    for row in ws.iter_rows(min_row=1, max_row=max(header_row, 1)):
        for c in row:
            if isinstance(c.value, datetime) or (isinstance(c.value, str) and DATE_RE.search(c.value)):
                return c
    for row in ws.iter_rows(min_row=1, max_row=max(header_row, 1)):
        for c in row:
            if isinstance(c.value, str) and norm(c.value).startswith("date"):
                return ws.cell(c.row, c.column + 1)
    return None


def set_date(cell, when):
    old = cell.value
    if isinstance(old, str) and DATE_RE.search(old):
        y = f"{when:%y}" if len(DATE_RE.search(old).group(3)) == 2 else f"{when:%Y}"
        cell.value = DATE_RE.sub(f"{when:%d/%m}/{y}", old, count=1)
    else:
        cell.value = when
        cell.number_format = "DD/MM/YYYY"


def process_inventory(img_bytes, mime, store_names=()):
    path = INV_PATH if os.path.exists(INV_PATH) else DEFAULT_INV
    if not os.path.exists(path):
        return None, "ما عنديش فيشي INV. صيفط ليا الفيشي xlsx ديال INV LM DARB عاد صيفط التصويرة.", {}, []

    wb = load_workbook(path)                      # باش نحافظو على الفورميلات
    wb_vals = load_workbook(path, data_only=True)  # باش نقراو القيم المحسوبة
    ws, wsv, lay = None, None, None
    for s in wb.worksheets:
        lay = find_layout(s)
        if lay:
            ws, wsv = s, wb_vals[s.title]
            break
    if not lay:
        return None, "ما لقيتش عمود STOCK PHYSIQUE فالفيشي INV.", {}, []

    products = inv_products(ws, lay)
    names = [n for _, n in products]
    row_of = {n: r for r, n in products}

    # القاعدة: STOCK PHYSIQUE = غير اللي مكتوب فالورقة + اللي ففيشي الترانسفيرات. والو آخر.
    prev = {}
    photo = read_count_photo(img_bytes, mime, names)
    counts = {k: to_num(v) or 0 for k, v in photo.get("counts", {}).items() if k in row_of}
    still_missing = [n for n in names if n not in counts]

    # الترانسفيرات: غير من فيشي Suivi transferts
    added = {}
    tlines = read_transfers(names, list(store_names))
    for ln in tlines:
        inv = ln.get("inv_name")
        q = to_num(ln.get("qty"))
        if inv in row_of and q:
            added[inv] = added.get(inv, 0) + q * (to_num(ln.get("multiplier")) or 1)

    # نمسحو STOCK PHYSIQUE القديم (الموديل يقدر يكون فيه أرقام ديال إنفونتير فات) + اللون والتعليقات
    from openpyxl.styles import PatternFill as _PF
    for r in row_of.values():
        c = ws.cell(r, lay["physique"])
        if not (isinstance(c.value, str) and c.value.startswith("=")):
            c.value = None
        c.fill = _PF(fill_type=None)
        c.comment = None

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
    ecarts.sort(key=lambda x: x[1])

    # الخانات اللي فيها شك: صفرا + تعليق، باش يصححهم المستعمل من بعد
    from openpyxl.comments import Comment
    from openpyxl.styles import PatternFill
    yellow = PatternFill("solid", fgColor="FFFF00")
    doubt = {}
    for n, why in (photo.get("check") or {}).items():
        doubt[n] = why
    for n in photo.get("unclear") or []:
        doubt.setdefault(n, "الرقم ما بانش مزيان فالورقة")
    marked = []
    for n, why in doubt.items():
        r = row_of.get(n) or row_of.get(match_name(n, list(row_of)) or "")
        if not r:
            continue
        c = ws.cell(r, lay["physique"])
        c.fill = yellow  # غير اللون الصفر، بلا تعليق فالخانة
        marked.append(n)

    # التاريخ: من الورقة، ولا اليوم
    when = parse_date(photo.get("date")) or datetime.now()
    date_cell = find_date_cell(ws, lay["header_row"])
    if date_cell is not None:
        set_date(date_cell, when)
    global LAST_DATE
    LAST_DATE = when

    out = io.BytesIO()
    wb.save(out)

    lines = [f"✅ تعمّرو {filled} ديال السلعة فـ STOCK PHYSIQUE.",
             f"📅 التاريخ: {when:%d/%m/%Y}" + ("" if date_cell is not None else " (ما لقيتش خانة التاريخ فالفيشي)")]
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
    shelf_empty = [n for n in counts if not counts[n] and n not in zero]
    if zero:
        lines.append("\n🔴 سالات (0): " + "، ".join(zero[:30]))
    if shelf_empty:
        lines.append("\n🟠 سالات فالرف (ولكن كاينة عند المحلات): " + "، ".join(shelf_empty[:30]))
    if photo.get("check"):
        lines.append("\n🔍 تأكد من هاد الأرقام (بعاد على اللي فات ولا الكتابة فيها شك):")
        lines += [f"- {n}: قريت {fmt(counts.get(n, 0))}"
                  + (f"، المرة اللي فاتت {fmt(prev[n])}" if prev.get(n) is not None else "") + f" ({why})"
                  for n, why in photo["check"].items() if n in row_of]
        lines.append("إلا شي واحد غالط، قولها ليا (مثلا «POLLO راه 79») ونصلحو ونتعلم.")
    if marked:
        lines.append(f"\n🟨 لونت بالصفر {len(marked)} خانة فيها شك فالفيشي، راجعهم وصححهم: " + "، ".join(marked[:30]))
    if still_missing:
        lines.append("\n⬜ ما لقيتهمش فالورقة (خليتهم خاويين، إلا كان عندهم رقم قولو ليا): "
                     + "، ".join(still_missing[:40]))
    if photo.get("unclear"):
        lines.append("\n❓ أرقام ما بانوش (درت 0): " + "، ".join(photo["unclear"]))
    if photo.get("unmatched"):
        lines.append("\n🔎 سلعة ما لقيتهاش فالفيشي: " + "، ".join(photo["unmatched"]))
    # شكون كيتسالنا السلعة اللي سالات فالرف (المحسوبة 0 فالورقة، قبل ما نزيدو الترانسفيرات)
    owed = {}
    record = [(n, counts.get(n), added.get(n, 0), counts.get(n, 0) + added.get(n, 0))
              for n in row_of if n in counts or n in added]
    return out.getvalue(), "\n".join(lines), owed, record


HELP = ("سلام 👋 صيفط ليا:\n1) فيشي INV (xlsx)\n2) فيشي Suivi transferts إلا كان\n"
        "3) التصويرة ديال ورقة الإنفونتير")


def classify_photo(data, mime, caption=""):
    """inventory (ورقة الستوك) / car_part (بياسة ديال الطوموبيل) / other."""
    cap = caption.lower()
    if any(w in cap for w in ("facture", "bon", "fatura", "فاكتورة", "فاتورة", "بون", "دخلات", "entree", "entrée")):
        return "invoice"
    if any(w in cap for w in ("inv", "stock", "ستوك", "انفونتير", "إنفونتير", "لونفونتير")):
        return "inventory"
    try:
        r = claude.messages.create(model=CHAT_MODEL, max_tokens=5, messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": mime or "image/jpeg",
                                         "data": base64.b64encode(data).decode()}},
            {"type": "text", "text": ("Reply with exactly one word. 'inventory' if this is a stock/inventory "
                                      "count sheet or table (paper or screen). 'invoice' if it is a supplier invoice, "
                                      "delivery note (bon de livraison), receipt or bon de réception listing goods "
                                      "received. 'car_part' if it shows a car/vehicle part or spare part. Otherwise 'other'."
                                      + (f" User caption: {caption}" if caption else ""))}]}])
        word = "".join(b.text for b in r.content if b.type == "text").strip().lower()
        for k in ("inventory", "invoice", "car_part", "other"):
            if k in word:
                return k
    except Exception:  # noqa: BLE001
        app.logger.exception("classify_photo")
    return "inventory"


CAR_PART_SYSTEM = (
    "نتا خبير فبياسات الطوموبيلات فالمغرب. المستعمل صيفط تصويرة ديال بياسة. جاوب بالدارجة المغربية، قصير ومنظم:\n"
    "1. شنو هي البياسة (السمية بالفرنسية كيف كيقولوها الميكانيسيان + بالدارجة) وشنو الخدمة ديالها.\n"
    "2. لأي طوموبيلات كتجي غالبا (إلا بان شي رقم ولا ماركة فالتصويرة، قراه).\n"
    "3. الثمن التقريبي فالمغرب بالدرهم: جديدة أصلية (origine)، جديدة adaptable، ومستعملة (لاكاس / Derb Ghallef / Avito).\n"
    "4. نصيحة قصيرة (شنو يشوف قبل ما يشري، ولا يصيفط رقم البياسة ولا نوع الطوموبيل باش يكون الثمن دقيق).\n"
    "قول ديما بلي الثمن تقريبي وكيتبدل حسب الطوموبيل والحانوت. إلا ما كنتيش متأكد شنو هي البياسة، قولها وسول. "
    "إلا عندك البحث فالإنترنت، قلب على الأثمنة ديال المغرب (avito.ma، مواقع ديال البياسات) قبل ما تجاوب.")


def on_car_part(ch, data, mime, caption=""):
    ch.text("🔧 كنشوف البياسة...")
    content = [{"type": "image", "source": {"type": "base64", "media_type": mime or "image/jpeg",
                                            "data": base64.b64encode(data).decode()}},
               {"type": "text", "text": caption or "شنو هاد البياسة وشحال الثمن ديالها تقريبا فالمغرب؟"}]
    messages = [{"role": "user", "content": content}]
    lang = chat_lang(ch.key)
    system = CAR_PART_SYSTEM + lang_instruction(lang)
    web = [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}]
    try:
        msg = claude.messages.create(model=CLAUDE_MODEL, max_tokens=2000, system=system, tools=web, messages=messages)
        for _ in range(3):  # البحث الطويل كيرجع pause_turn: كنكملو
            if msg.stop_reason != "pause_turn":
                break
            messages = [messages[0], {"role": "assistant", "content": [b.model_dump() for b in msg.content]}]
            msg = claude.messages.create(model=CLAUDE_MODEL, max_tokens=2000, system=system, tools=web,
                                         messages=messages)
    except Exception:  # noqa: BLE001  البحث ماشي متوفر: بلا بيه
        app.logger.exception("car part web search")
        msg = claude.messages.create(model=CLAUDE_MODEL, max_tokens=2000, system=system, messages=messages)
    reply = "".join(b.text for b in msg.content if b.type == "text").strip() or "ما قدرتش نعرف البياسة، صيفط تصويرة أوضح."
    remember(ch.key, "user", f"[صيفطت تصويرة ديال بياسة ديال طوموبيل] {caption}".strip())
    remember(ch.key, "assistant", reply)
    getattr(ch, "native_text", ch.text)(reply)


def on_other_photo(ch, data, mime, caption=""):
    msg = claude.messages.create(model=CHAT_MODEL, max_tokens=1500, system=(
        "جاوب بالدارجة المغربية، قصير. المستعمل صيفط تصويرة: وصفها ولا جاوب على السؤال ديالو عليها. "
        "وقول ليه بلي إلا كانت ورقة الإنفونتير يكتب inv مع التصويرة." + lang_instruction(chat_lang(ch.key))),
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": mime or "image/jpeg",
                                         "data": base64.b64encode(data).decode()}},
            {"type": "text", "text": caption or "شنو هادي؟"}]}])
    reply = "".join(b.text for b in msg.content if b.type == "text").strip() or "✅"
    getattr(ch, "native_text", ch.text)(reply)


def on_image(ch, data, mime, caption=""):
    _last_photo[ch.key] = (data, mime or "image/jpeg")
    if re.search(r"(فيسبوك|facebook|نشر|انشر|بوست|post)", caption or "", re.I):
        return on_chat(ch, caption)
    kind = classify_photo(data, mime, caption)
    log_event(f"photo kind={kind}")
    if kind == "invoice":
        return on_invoice_image(ch, data, mime, caption)
    if kind == "car_part":
        return on_car_part(ch, data, mime, caption)
    if kind == "other":
        return on_other_photo(ch, data, mime, caption)
    return on_inventory_image(ch, data, mime)


def on_inventory_image(ch, data, mime):
    ch.text("⏳ كنقرا الورقة...")
    file_bytes, summary, owed, record = process_inventory(data, mime)
    if file_bytes:
        fname = f"INV_LM_DARB_LE_{(LAST_DATE or datetime.now()):%d_%m}.xlsx"
        try:
            extra = smart_checks(record, LAST_DATE or datetime.now())
            if extra:
                summary += "\n\n" + extra
        except Exception:  # noqa: BLE001
            app.logger.exception("smart_checks")
        persist_file("dernier", fname, file_bytes)
        ch.document(file_bytes, fname)
        if db.enabled() and record:
            try:
                db.save_inventory(f"{(LAST_DATE or datetime.now()):%Y-%m-%d}", record, summary)
                invalidate_inventories()
                n = len(_inventories())
                summary += f"\n📚 عندي دابا {n} إنفونتير فالتاريخ."
                summary += "\n\n💾 تحفظ فالتاريخ."
            except Exception:  # noqa: BLE001
                app.logger.exception("db save_inventory")
    ch.text(summary)
    remember(ch.key, "user", "[صيفطت تصويرة ديال ورقة الإنفونتير]")
    remember(ch.key, "assistant", summary)


# ---------- الهضرة مع البوت ----------
_history = {}  # آخر الهضرة لكل شات (كتمسح ملي السيرفر كيعاود يبدا)


def get_history(key):
    if key not in _history and db.enabled():
        try:
            _history[key] = db.kv_get(f"hadra:{key}", []) or []
        except Exception:  # noqa: BLE001
            app.logger.exception("db history")
    return _history.setdefault(key, [])


def remember(key, role, text):
    h = get_history(key)
    if h and h[-1]["role"] == role:
        h[-1]["content"] += "\n" + text
    else:
        h.append({"role": role, "content": text})
    del h[:-20]
    while h and h[0]["role"] != "user":
        h.pop(0)
    if db.enabled():
        db_later(db.kv_set, f"hadra:{key}", [dict(m) for m in h])


def data_context(limit=15000):
    parts = []
    inv = ("آخر INV معمّر", LAST_PATH) if os.path.exists(LAST_PATH) else ("INV (باقي ما تعمّرش)", INV_PATH)
    for label, path in (inv, ("Suivi transferts", TRANSFERS_PATH),
                        ("Entrées (السلعة اللي دخلات من الفورنيسورات)", ENTREES_PATH)):
        if os.path.exists(path):
            try:
                parts.append(f"=== {label} ===\n" + sheet_as_text(path)[:limit])
            except Exception as e:  # noqa: BLE001
                parts.append(f"=== {label} === (ما قدرتش نقراه: {e})")
    parts.append(history_context())
    return "\n\n".join(p for p in parts if p) or "(ما كاين حتى فيشي دابا)"


def history_context(n=8):
    """جدول صغير ديال آخر الإنفونتيرات (STOCK PHYSIQUE) باش البوت يجاوب على الاستهلاك والتطور."""
    if not db.enabled():
        return ""
    try:
        invs = recent_invs(n)
    except Exception:  # noqa: BLE001
        app.logger.exception("db history_context")
        return ""
    if not invs:
        return "=== تاريخ الإنفونتير ===\n(باقي حتى إنفونتير محفوظ)"
    invs = list(reversed(invs))  # من القديم للجديد
    items = sorted({i for *_, m in invs for i in m})
    head = "Article | " + " | ".join(d for _, d, _, _ in invs)
    rows = [f"{i} | " + " | ".join(fmt(m[i]) if m.get(i) is not None else "-" for *_, m in invs) for i in items]
    return "=== تاريخ الإنفونتير (STOCK PHYSIQUE، من القديم للجديد) ===\n" + head + "\n" + "\n".join(rows)



# ---------- الذكاء: القواعد، الترانسفيرات بالهضرة، الحد الأدنى، الاستهلاك، كشف المشاكل ----------
_mem = {}  # إلا ما كانتش داتا بيز


def kv(k, default=None):
    """كنقراو من الداتا بيز غير أول مرة، ومن بعد من الذاكرة (كنكتبو فبجوج)."""
    if k not in _mem and db.enabled():
        try:
            _mem[k] = db.kv_get(k, None)
        except Exception:  # noqa: BLE001
            app.logger.exception("db kv_get")
    v = _mem.get(k)
    return default if v is None else v


def kv_put(k, v):
    _mem[k] = v
    if db.enabled():
        db_later(db.kv_set, k, v)


def rules_block():
    rules = kv("rules", []) or []
    lessons = kv("lessons", []) or []
    out = ""
    if rules:
        out += ("\n\nقواعد خاصة علمهم ليك المستعمل (طبقهم ديما، وهوما أولى من أي حاجة أخرى):\n"
                + "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1)) + "\n")
    sticks = kv("sticks", []) or []
    if sticks:
        out += ("\n\n🔴 أخطاء خطيرة كليتي عليهم العصا من المستعمل. هادو أولى قاعدة عندك، "
                "ما تعاود حتى وحدة فيهم أبدا:\n"
                + "\n".join(f"- {x['rule']}" for x in sticks[-40:]) + "\n")
    if lessons:
        out += ("\nدروس تعلمتيهم من أخطاء فاتت (ما تعاودش نفس الغلطة):\n"
                + "\n".join(f"- {x['lesson']}" for x in lessons[-40:]) + "\n")
    return out


def lesson_tool(inp):
    """كيحفظ درس من غلطة، باش ما تتعاودش."""
    lessons = list(kv("lessons", []) or [])
    act = inp.get("action", "add")
    if act == "list":
        return "\n".join(f"{i}. {x['lesson']} ({x['date']})" for i, x in enumerate(lessons, 1)) or "حتى درس."
    if act == "remove":
        i = int(inp.get("number") or 0)
        if 1 <= i <= len(lessons):
            x = lessons.pop(i - 1)
            kv_put("lessons", lessons)
            return f"تحيد الدرس: {x['lesson']}"
        return "ما لقيتش هاد الرقم."
    lesson = (inp.get("lesson") or "").strip()
    if not lesson:
        return "خاص الدرس."
    if any(norm(lesson) == norm(x["lesson"]) for x in lessons):
        return "هاد الدرس ديجا محفوظ."
    lessons.append({"lesson": lesson, "mistake": inp.get("mistake", ""), "date": datetime.now().strftime("%d/%m/%Y")})
    kv_put("lessons", lessons[-80:])
    return f"تحفظ الدرس رقم {len(lessons)}."


def fix_inventory_tool(inp):
    """كيصلح رقم غالط فإنفونتير محفوظ فالتاريخ."""
    if not db.enabled():
        return "ما كايناش داتا بيز."
    d = _d(inp.get("date")) or (_inventories()[-1][0] if _inventories() else None)
    v = to_num(inp.get("value"))
    if not d or v is None or not inp.get("item"):
        return "خاص التاريخ، السلعة، والرقم الصحيح."
    ok = db.update_inventory_value(f"{d:%Y-%m-%d}", inp["item"], v)
    invalidate_inventories()
    return f"تصلح فالتاريخ: {inp['item']} = {fmt(v)} ({d:%d/%m})" if ok else f"ما لقيتش إنفونتير ديال {d:%d/%m}."


def rule_tool(inp):
    rules = list(kv("rules", []) or [])
    act = inp.get("action")
    if act == "add" and inp.get("rule"):
        rules.append(inp["rule"].strip())
        kv_put("rules", rules)
        return f"تحفظات القاعدة رقم {len(rules)}."
    if act == "remove":
        i = int(inp.get("number") or 0)
        if 1 <= i <= len(rules):
            r = rules.pop(i - 1)
            kv_put("rules", rules)
            return f"تحيدات: {r}"
        return "ما لقيتش هاد الرقم."
    return "\n".join(f"{i}. {r}" for i, r in enumerate(rules, 1)) or "حتى قاعدة."


def manual_transfers():
    return kv("manual_transfers", []) or []


def add_entry(item, inv_name, qty, source, date=None, note="Telegram"):
    """كيزيد دخول لسجل Entrées (بحال PDF) بلا ما يصيفط الفيشي."""
    rows = load_entrees()
    rows.append({"Date": (date or datetime.now()).strftime("%d/%m/%Y"), "Fournisseur": source,
                 "N° document": "", "Article": item, "Quantité": qty, "Unité": "",
                 "Article INV": inv_name, "Fichier": note})
    persist_file("entrees", "Entrees LM DARB.xlsx", entrees_xlsx(rows))


def transfer_tool(inp):
    q = to_num(inp.get("qty"))
    if not q or not inp.get("item"):
        return "خاص السلعة والكمية."
    if inp.get("direction") == "in":  # سلعة جات من محل آخر = دخول، ماشي سلفة
        add_entry(inp["item"], inp.get("inv_name"), abs(q), inp.get("store") or "محل LM",
                  _d(inp.get("date")) or datetime.now(), "وصل من محل")
        return f"تسجل كدخول: {fmt(abs(q))} {inp['item']} وصلو من {inp.get('store') or 'محل آخر'}."
    sign = -1 if inp.get("direction") == "back" else 1
    t = {"date": (_d(inp.get("date")) or datetime.now()).strftime("%d/%m/%Y"), "item": inp["item"],
         "inv_name": inp.get("inv_name"),
         "qty": sign * abs(q), "store": inp.get("store") or ""}
    lst = manual_transfers() + [t]
    kv_put("manual_transfers", lst)
    word = "رجعات" if sign < 0 else "تصيفطات"
    return f"تسجل: {word} {fmt(abs(q))} {inp['item']}" + (f" ({t['store']})" if t["store"] else "")


def manage_transfers_tool(inp):
    lst = manual_transfers()
    if inp.get("action") == "remove":
        i = int(inp.get("number") or 0)
        if 1 <= i <= len(lst):
            t = lst.pop(i - 1)
            kv_put("manual_transfers", lst)
            return f"تحيد: {t['date']} {t['item']} {fmt(to_num(t['qty']) or 0)} {t.get('store')}"
        return "ما لقيتش هاد الرقم."
    out = ["📝 المسجلين بالهضرة:"]
    out += [f"{i}. {t['date']} | {t['item']} ({t.get('inv_name') or '?'}) | "
            f"{fmt(to_num(t['qty']) or 0)} | {t.get('store')}" for i, t in enumerate(lst, 1)] or ["(حتى واحد)"]
    out.append("\n📄 من fiche suivi:")
    if os.path.exists(TRANSFERS_PATH):
        names = []
        try:
            wb = load_workbook(INV_PATH)
            for ws in wb.worksheets:
                lay = find_layout(ws)
                if lay:
                    names = [n for _, n in inv_products(ws, lay)]
                    break
        except Exception:  # noqa: BLE001
            pass
        try:
            tot = {}
            for ln in read_transfers(names):
                q = (to_num(ln.get("qty")) or 0) * (to_num(ln.get("multiplier")) or 1)
                key = (ln.get("inv_name") or f"{ln.get('item')} (ما كاينش فالـ INV)", ln.get("store") or "?")
                tot[key] = tot.get(key, 0) + q
            out += [f"- {n} | {fmt(q)} | {st}" for (n, st), q in sorted(tot.items())] or ["(خاوية)"]
        except Exception as e:  # noqa: BLE001
            out.append(f"(ما قدرتش نقراها: {e})")
    else:
        out.append("(ما كايناش، صيفطها)")
    return "\n".join(out)


def transfers_net():
    """الكمية اللي باقية عند المحلات لكل سلعة (من الترانسفيرات المسجلين بالهضرة)."""
    net = {}
    for t in manual_transfers():
        if t.get("inv_name"):
            net[t["inv_name"]] = net.get(t["inv_name"], 0) + (to_num(t.get("qty")) or 0)
    return {k: v for k, v in net.items() if v}


def min_tool(inp):
    mins = dict(kv("minimums", {}) or {})
    item = inp.get("inv_name") or inp.get("item")
    if not item:
        return "خاص السلعة."
    m = to_num(inp.get("minimum"))
    if m is None:
        mins.pop(item, None)
        kv_put("minimums", mins)
        return f"تحيد الحد الأدنى ديال {item}."
    mins[item] = m
    kv_put("minimums", mins)
    return f"الحد الأدنى ديال {item} ولا {fmt(m)}."


def _d(s):
    s = str(s or "")
    for f in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s[:10], f)
        except ValueError:
            pass
    return parse_date(s)


def match_name(text, names):
    """كيلقى السلعة ديال الإنفونتير اللي كتطابق مع شي سمية (Article INV ولا السمية ديال الـ PDF)."""
    t = norm(text)
    if not t:
        return None
    by_norm = {norm(n): n for n in names}
    if t in by_norm:
        return by_norm[t]
    words = set(t.split())
    best = None
    for k, n in by_norm.items():
        if k and (set(k.split()) <= words):
            if not best or len(k) > len(norm(best)):
                best = n
    return best


def _entries_between(start, end, names=()):
    """السلعة اللي دخلات (سجل PDF + اللي وصل من محلات أخرين) بين جوج تواريخ: start < date <= end.
    كترجع {سمية الإنفونتير: الكمية}."""
    tot = {}
    try:
        rows = load_entrees()
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows:
        d, q = _d(r.get("Date")), to_num(r.get("Quantité"))
        if not (d and q and start < d <= end):
            continue
        n = (match_name(r.get("Article INV"), names) or match_name(r.get("Article"), names)
             if names else r.get("Article INV"))
        n = n or r.get("Article INV")
        if n:
            tot[n] = tot.get(n, 0) + q
    return tot


_inv_cache = {}


def invalidate_inventories():
    _inv_cache.clear()


def recent_invs(n):
    if n not in _inv_cache:
        _inv_cache[n] = db.recent_inventories(n)
    return _inv_cache[n]


def _inventories():
    if not db.enabled():
        return []
    try:
        invs = recent_invs(120)
    except Exception:  # noqa: BLE001
        app.logger.exception("db inventories")
        return []
    out = [(_d(d), i, m) for i, d, _, m in invs if _d(d)]
    out.sort(key=lambda x: (x[0], x[1]))
    # إلا كانو جوج فنفس النهار، نخليو غير الأخير اللي تزاد
    dedup = {}
    for d, _, m in out:
        dedup[d] = m
    return sorted(dedup.items())


def consumption(days=7, item=None, date_from=None, date_to=None):
    """الاستهلاك = الستوك ديال البداية + اللي دخل − الستوك ديال اللخر."""
    invs = _inventories()
    if len(invs) < 2:
        return f"خاصني على الأقل جوج إنفونتيرات محفوظين باش نحسب الاستهلاك (عندي {len(invs)})."
    if date_from or date_to:
        a_d, b_d = _d(date_from), _d(date_to)
        cand = [x for x in invs if (not a_d or x[0] >= a_d) and (not b_d or x[0] <= b_d)]
        if len(cand) < 2:
            return ("ما لقيتش جوج إنفونتيرات فهاد المدة. التواريخ اللي عندي: "
                    + "، ".join(f"{d:%d/%m}" for d, _ in invs))
        (start_d, start_m), (end_d, end_m) = cand[0], cand[-1]
    else:
        end_d, end_m = invs[-1]
        limit = end_d.toordinal() - days
        start = [x for x in invs[:-1] if x[0].toordinal() >= limit] or [invs[-2]]
        start_d, start_m = start[0]
    n_days = max(1, (end_d - start_d).days)
    # كنطابقو السميات بلا ما نتأثرو بالحروف الكبار/الصغار والفراغات
    s_map = {norm(k): (k, v) for k, v in start_m.items()}
    e_map = {norm(k): (k, v) for k, v in end_m.items()}
    names = [k for k, _ in list(s_map.values()) + list(e_map.values())]
    ent = {norm(k): v for k, v in _entries_between(start_d, end_d, names).items()}
    rows = []
    for key in sorted(set(s_map) | set(e_map)):
        label = (e_map.get(key) or s_map.get(key))[0]
        if item and not (norm(item) in key or key in norm(item)):
            continue
        a, b = (s_map.get(key) or (None, None))[1], (e_map.get(key) or (None, None))[1]
        if a is None or b is None:
            continue
        e = ent.get(key, 0)
        rows.append((a + e - b, label, a, e, b))
    if not rows:
        have = "، ".join(sorted({k for k, _ in s_map.values()} & {k for k, _ in e_map.values()})[:30])
        return f"ما لقيتش «{item}» فجوج الإنفونتيرات ({start_d:%d/%m} و {end_d:%d/%m}). السلعة اللي عندي: {have}"
    rows.sort(reverse=True)
    head = f"الاستهلاك من {start_d:%d/%m} حتى {end_d:%d/%m} ({n_days} يام):"
    return head + "\n" + "\n".join(
        f"- {n}: {fmt(u)} (≈{fmt(round(u / n_days, 1))}/نهار) = {fmt(a)} + دخل {fmt(e)} − باقي {fmt(b)}"
        for u, n, a, e, b in rows[:40])


def smart_checks(record, when):
    """من بعد كل إنفونتير: الحد الأدنى + الاستهلاك اللي ماشي عادي."""
    now = {n: p for n, _, _, p in record}
    out = []
    mins = kv("minimums", {}) or {}
    low = [(n, now[n], m) for n, m in mins.items() if n in now and now[n] < m]
    if low:
        out.append("🛒 خاص تطلب (تحت الحد الأدنى):")
        out += [f"- {n}: باقي {fmt(p)} (الحد {fmt(m)})" for n, p, m in low]
    invs = [x for x in _inventories() if x[0].date() < when.date()]
    if invs:
        prev_d, prev = invs[-1]
        days = max(1, (when - prev_d).days)
        ent = _entries_between(prev_d, when, list(now) + list(prev))
        # الاستهلاك العادي فالنهار من الإنفونتيرات اللي قبل
        typical = {}
        for (d1, m1), (d2, m2) in zip(invs, invs[1:]):
            e = _entries_between(d1, d2, list(m1))
            nd = max(1, (d2 - d1).days)
            for n in m1:
                if n in m2:
                    u = (m1[n] + e.get(n, 0) - m2[n]) / nd
                    if u >= 0:
                        typical.setdefault(n, []).append(u)
        warn, gained = [], []
        for n, p in now.items():
            if n not in prev:
                continue
            used = prev[n] + ent.get(n, 0) - p
            if used <= -3:
                gained.append(f"- {n}: كان {fmt(prev[n])} وولا {fmt(p)} (+{fmt(-used)}) بلا ما يدخل")
            t = typical.get(n)
            if t:
                avg = sum(t) / len(t)
                if used >= 3 and used > 2 * avg * days + 2:
                    warn.append(f"- {n}: تصرف {fmt(used)} ف {days} يام، والعادة ≈{fmt(round(avg * days, 1))}")
        if warn:
            out.append("⚠️ رد البال، تصرف كثر من العادة:")
            out += warn
        if gained:
            out.append("❔ زادو بلا ما يبان شي دخول (ممكن ناقص PDF ديال السلعة اللي دخلات، ولا غلطة فالعدان):")
            out += gained
    return "\n".join(out)


def smart_context():
    parts = [f"=== رابط الداشبورد (عطيه للمستعمل غير إلا طلبو) ===\n{dash_link()}"]
    mins = kv("minimums", {}) or {}
    if mins:
        parts.append("=== الحد الأدنى ===\n" + "\n".join(f"{n}: {fmt(m)}" for n, m in mins.items()))
    mt = manual_transfers()
    if mt:
        parts.append("=== ترانسفيرات مسجلين بالهضرة (السالب = رجع) ===\n" + "\n".join(
            f"{t['date']} | {t['item']} ({t.get('inv_name') or '?'}) | {fmt(to_num(t['qty']) or 0)} | {t.get('store')}"
            for t in mt[-60:]))
    return ("\n\n" + "\n\n".join(parts)) if parts else ""


LESSON_TOOL = {
    "name": "learn_lesson",
    "description": (
        "ملي المستعمل كيصحح ليك شي غلطة (رقم غالط فالقراية، سلعة تطابقات غلط، فيشي تفهم غلط، جواب غالط...)، "
        "من بعد ما تصلحها، استعمل هاد الأداة باش تحفظ درس عام وقصير يمنعك تعاودها "
        "(مثلا: «فخط اليد ديال الورقة، 7 كتشبه لـ 1: إلا الرقم ما منطقيش قارنو مع الإنفونتير اللي فات»، "
        "«Poulet Suprême ≠ POLLO، عندو سطر بوحدو»). action=list باش تعرضهم، remove باش تحيد بالرقم."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["add", "list", "remove"]},
        "lesson": {"type": "string", "description": "الدرس، قاعدة عامة واضحة"},
        "mistake": {"type": "string", "description": "شنو كانت الغلطة بالضبط"},
        "number": {"type": "integer"}}, "required": ["action"]},
}

IMAGE_TOOL = {
    "name": "make_image",
    "description": ("كتصاوب تصويرة جديدة (رسم، صورة، لوغو، بوسطر، فكرة ديال طبق...) ملي المستعمل يطلبها، وكتصيفطها ليه. "
                    "prompt بالإنجليزية ومفصل (الموضوع، الستيل، الألوان، الضو). "
                    "ما تصاوبش: أشخاص حقيقيين معروفين، شخصيات محمية (Disney، Marvel...)، لوغوات ديال ماركات، "
                    "ولا محتوى جنسي ولا عنيف — قول ليه ما نقدرش واقترح حاجة أخرى."),
    "input_schema": {"type": "object", "properties": {
        "prompt": {"type": "string", "description": "وصف التصويرة بالإنجليزية، مفصل"},
        "shape": {"type": "string", "enum": ["square", "portrait", "landscape"]},
        "caption": {"type": "string", "description": "كلمة قصيرة تحت التصويرة بلغة المستعمل"}},
        "required": ["prompt"]},
}

OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
_SHAPES = {"square": (1024, 1024), "portrait": (1024, 1536), "landscape": (1536, 1024)}


def gen_image(prompt, shape="square"):
    """OPENAI_API_KEY إلا كان (جودة عالية)، ولا Pollinations (فابور، بلا key)."""
    w, h = _SHAPES.get(shape, _SHAPES["square"])
    if OPENAI_API_KEY:
        r = requests.post("https://api.openai.com/v1/images/generations",
                          headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
                          json={"model": os.environ.get("IMAGE_MODEL", "gpt-image-1"), "prompt": prompt,
                                "size": f"{w}x{h}", "n": 1}, timeout=180)
        r.raise_for_status()
        return base64.b64decode(r.json()["data"][0]["b64_json"])
    from urllib.parse import quote
    r = requests.get(f"https://image.pollinations.ai/prompt/{quote(prompt[:1500])}", params={
        "width": w, "height": h, "nologo": "true", "safe": "true",
        "seed": int.from_bytes(os.urandom(3), "big")}, timeout=180)
    r.raise_for_status()
    if not r.headers.get("Content-Type", "").startswith("image/"):
        raise RuntimeError("الخدمة ديال التصاور ما جاوباتش بتصويرة")
    return r.content


def image_tool(ch, inp):
    try:
        requests.post(f"{TG_API}/sendChatAction", json={"chat_id": getattr(ch, "chat_id", 0),
                                                       "action": "upload_photo"}, timeout=5)
    except Exception:  # noqa: BLE001
        pass
    data = gen_image(inp["prompt"], inp.get("shape", "square"))
    if not hasattr(ch, "photo"):
        return "هاد القناة ما كتصيفطش التصاور"
    ch.photo(data, inp.get("caption", ""))
    log_event(f"image sent {len(data)}b")
    return "✅ التصويرة تصيفطات للمستعمل (ما تعاودش تصيفطها، غير قول جملة قصيرة)."


FIX_INVENTORY_TOOL = {
    "name": "fix_inventory",
    "description": ("كيصلح رقم غالط فإنفونتير محفوظ فالتاريخ (باش الاستهلاك والمقارنات يبقاو صحاح). "
                    "item = السمية بالضبط كيفما فالـ INV. date = DD/MM/YYYY (الافتراضي آخر إنفونتير). "
                    "إلا الرقم غالط حتى فالفيشي، صلحو حتى بـ edit_excel (file=dernier)."),
    "input_schema": {"type": "object", "properties": {
        "item": {"type": "string"}, "value": {"type": "number"}, "date": {"type": "string"}},
        "required": ["item", "value"]},
}

RULE_TOOL = {
    "name": "manage_rule",
    "description": ("يحفظ (add) ولا يحيد (remove بالرقم) ولا يعرض (list) قاعدة علمها المستعمل للبوت، بحال: "
                    "«Pollo Parmigiana راه POLLO»، «ما تحسبش VISA»، «PLATEAU = 12 PATON». "
                    "استعملو ملي المستعمل كيقول ليك تعقل على شي حاجة ولا تعلم شي قاعدة."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["add", "remove", "list"]},
        "rule": {"type": "string", "description": "القاعدة واضحة وكاملة"},
        "number": {"type": "integer"}}, "required": ["action"]},
}

TRANSFER_TOOL = {
    "name": "record_transfer",
    "description": ("direction=out: سلعة ديالنا تسلفات لشي محل ديال LM (كتزاد لـ STOCK PHYSIQUE حيت باقة ديالنا). "
                    "direction=back: المحل رجع لينا السلعة اللي تسلفات. "
                    "direction=in: سلعة جات لينا من محل آخر (كتحسب كدخول بحال الفورنيسور). "
                    "inv_name = السمية بالضبط كيفما فالـ INV. date = DD/MM/YYYY إلا ماشي اليوم. "
                    "ما تسجل والو حتى يأكد المستعمل إلا ما كانش واضح."),
    "input_schema": {"type": "object", "properties": {
        "item": {"type": "string"}, "inv_name": {"type": "string"},
        "qty": {"type": "number"}, "store": {"type": "string"},
        "direction": {"type": "string", "enum": ["out", "back", "in"]}, "date": {"type": "string"}},
        "required": ["item", "qty", "direction"]},
}

MANAGE_TRANSFERS_TOOL = {
    "name": "manage_transfers",
    "description": ("list: كيعرض كاع الترانسفيرات: اللي فـ fiche suivi (مجموعين حسب السلعة والمحل) واللي تسجلو بالهضرة. "
                    "ملي المستعمل كيقول «وريني الترانسفيرات» استعمل list. "
                    "remove: كيحيد واحد من اللي تسجلو بالهضرة بالرقم."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "remove"]}, "number": {"type": "integer"}},
        "required": ["action"]},
}

MIN_TOOL = {
    "name": "set_minimum",
    "description": ("يحط الحد الأدنى ديال شي سلعة (inv_name بالضبط كيفما فالـ INV). minimum=null كيحيدو. "
                    "ملي الستوك كينزل تحتو، البوت كيقول خاص تطلب."),
    "input_schema": {"type": "object", "properties": {
        "inv_name": {"type": "string"}, "minimum": {"type": ["number", "null"]}}, "required": ["inv_name"]},
}

CONSUMPTION_TOOL = {
    "name": "consumption",
    "description": ("كيحسب بالضبط الاستهلاك من تاريخ الإنفونتيرات والسلعة اللي دخلات. "
                    "استعملو ديما لأسئلة «شحال تصرف / نقص / كنستهلكو»، وما تحسبش بيدك."),
    "input_schema": {"type": "object", "properties": {
        "days": {"type": "integer", "description": "شحال من نهار (الافتراضي 7)"},
        "item": {"type": "string", "description": "سلعة وحدة (اختياري)"},
        "date_from": {"type": "string", "description": "DD/MM/YYYY (اختياري): من هاد الإنفونتير"},
        "date_to": {"type": "string", "description": "DD/MM/YYYY (اختياري): حتى هاد الإنفونتير"}}},
}


# ---------- تحكم كامل فالإكسيل ----------
EXCEL_FILES = {"inv": ("INV", INV_PATH), "dernier": ("آخر إنفونتير معمّر", LAST_PATH),
               "transferts": ("Suivi transferts", TRANSFERS_PATH), "entrees": ("Entrées", ENTREES_PATH)}
_undo = {}


def _cell_ref(ws, op):
    from openpyxl.utils import get_column_letter
    if op.get("cell"):
        return op["cell"].upper()
    return f"{get_column_letter(int(op['col']))}{int(op['row'])}"


def excel_read(file, sheet=None, rng=None):
    """كيعطي محتوى الفيشي بالعناوين (A1=...) باش Claude يعرف فين يبدل."""
    label, path = EXCEL_FILES.get(file, (None, None))
    if not path or not os.path.exists(path):
        return f"ما عنديش هاد الفيشي ({file})."
    wb = load_workbook(path)
    out = [f"الفيشي: {label} — الأوراق: " + "، ".join(f"{w.title} ({w.dimensions})" for w in wb.worksheets)]
    sheets = [wb[sheet]] if sheet and sheet in wb.sheetnames else wb.worksheets[:3]
    for ws in sheets:
        out.append(f"### {ws.title}")
        if rng:
            cells = ws[rng]
            if not isinstance(cells, tuple):          # خانة وحدة
                cells = ((cells,),)
            elif cells and not isinstance(cells[0], tuple):  # سطر ولا عمود واحد
                cells = (cells,)
        else:
            cells = ws.iter_rows(max_row=min(ws.max_row, 120), max_col=min(ws.max_column, 20))
        n = 0
        for row in cells:
            vals = [f"{c.coordinate}={c.value}" for c in row if c.value not in (None, "")]
            if vals:
                out.append(" | ".join(vals))
                n += len(vals)
            if n > 1500:
                out.append("... (مقطوع، طلب range أصغر)")
                break
    return "\n".join(out)


def _style(cell, st):
    from openpyxl.styles import Font, PatternFill
    if not st:
        return
    f = cell.font
    if "bold" in st or "color" in st:
        cell.font = Font(name=f.name, size=f.size, italic=f.italic, bold=st.get("bold", f.bold),
                         color=(st.get("color") or (f.color.rgb if f.color and isinstance(f.color.rgb, str) else None)))
    if st.get("fill"):
        cell.fill = PatternFill("solid", fgColor=st["fill"].lstrip("#"))
    if st.get("number_format"):
        cell.number_format = st["number_format"]


def _val(v):
    if isinstance(v, str) and not v.startswith("="):
        n = to_num(v.replace(",", ".")) if re.fullmatch(r"-?\d+([.,]\d+)?", v.strip()) else None
        return n if n is not None else v
    return v


def excel_edit(ch, file, ops):
    """كيطبق لائحة ديال التبديلات، كيحفظ نسخة للـ undo، وكيصيفط الفيشي الجديد."""
    from openpyxl.utils import column_index_from_string
    label, path = EXCEL_FILES.get(file, (None, None))
    if not path or not os.path.exists(path):
        return f"ما عنديش هاد الفيشي ({file})."
    before = open(path, "rb").read()
    wb = load_workbook(path)
    done = []
    for op in ops or []:
        kind = op.get("op")
        ws = wb[op["sheet"]] if op.get("sheet") in wb.sheetnames else wb.worksheets[0]
        if kind == "set":
            c = ws[_cell_ref(ws, op)]
            c.value = _val(op.get("value"))
            _style(c, op.get("style"))
            done.append(f"{c.coordinate} = {op.get('value')}")
        elif kind == "set_range":  # values: لائحة ديال السطور، كتبدا من cell
            start = ws[_cell_ref(ws, op)]
            for i, row in enumerate(op.get("values") or []):
                for j, v in enumerate(row if isinstance(row, list) else [row]):
                    ws.cell(start.row + i, start.column + j).value = _val(v)
            done.append(f"عمّرت {len(op.get('values') or [])} سطور من {start.coordinate}")
        elif kind == "clear":
            for row in ws[op["range"]] if ":" in op.get("range", "") else [[ws[op.get("range") or _cell_ref(ws, op)]]]:
                for c in (row if isinstance(row, tuple) else row):
                    c.value = None
            done.append(f"مسحت {op.get('range') or _cell_ref(ws, op)}")
        elif kind == "style":
            cells = ws[op["range"]] if ":" in op.get("range", "") else ((ws[op.get("range") or _cell_ref(ws, op)],),)
            for row in cells:
                for c in row:
                    _style(c, op.get("style"))
            done.append(f"بدلت الشكل ديال {op.get('range') or _cell_ref(ws, op)}")
        elif kind in ("insert_rows", "delete_rows"):
            getattr(ws, kind)(int(op["row"]), int(op.get("count") or 1))
            done.append(f"{'زدت' if kind == 'insert_rows' else 'حيدت'} {op.get('count') or 1} سطر من {op['row']}")
        elif kind in ("insert_cols", "delete_cols"):
            col = op["col"]
            col = column_index_from_string(col) if isinstance(col, str) else int(col)
            getattr(ws, kind)(col, int(op.get("count") or 1))
            done.append(f"{'زدت' if kind == 'insert_cols' else 'حيدت'} {op.get('count') or 1} عمود من {op['col']}")
        elif kind == "col_width":
            ws.column_dimensions[str(op["col"]).upper()].width = float(op.get("width") or 15)
            done.append(f"العرض ديال {op['col']}")
        elif kind == "find_replace":
            n = 0
            for row in ws.iter_rows():
                for c in row:
                    if isinstance(c.value, str) and op.get("find") and op["find"] in c.value:
                        c.value = _val(c.value.replace(op["find"], op.get("replace", "")))
                        n += 1
            done.append(f"بدلت «{op.get('find')}» ف {n} خانات")
        elif kind == "rename_sheet":
            ws.title = op["new_name"]
            done.append(f"الورقة ولات {op['new_name']}")
        elif kind == "add_sheet":
            wb.create_sheet(op.get("new_name") or op.get("name") or "Feuille")
            done.append(f"زدت ورقة {op.get('new_name') or op.get('name')}")
        elif kind == "delete_sheet" and len(wb.worksheets) > 1:
            wb.remove(ws)
            done.append(f"حيدت الورقة {ws.title}")
        else:
            done.append(f"ما فهمتش: {kind}")
    out = io.BytesIO()
    wb.save(out)
    data = out.getvalue()
    _undo[file] = before
    persist_file(file, os.path.basename(path), data)
    try:
        ch.document(data, f"{label.replace(' ', '_')}_modifie.xlsx")
    except Exception:  # noqa: BLE001
        app.logger.exception("send edited file")
    return "تبدل (والفيشي تصيفط):\n" + "\n".join(f"- {d}" for d in done[:40])


def excel_undo(ch, file):
    if file not in _undo:
        return "ما كاين حتى تبديل نرجعو."
    data = _undo.pop(file)
    label, path = EXCEL_FILES[file]
    persist_file(file, os.path.basename(path), data)
    try:
        ch.document(data, f"{label.replace(' ', '_')}.xlsx")
    except Exception:  # noqa: BLE001
        pass
    return "رجعت الفيشي كيفما كان قبل آخر تبديل."


_FILE_ENUM = {"type": "string", "enum": list(EXCEL_FILES),
              "description": "inv = الموديل ديال INV، dernier = آخر إنفونتير معمّر، transferts = fiche suivi، entrees = سجل السلعة اللي دخلات"}

READ_EXCEL_TOOL = {
    "name": "read_excel",
    "description": "كيقرا الفيشي بالعناوين ديال الخانات (A1=...). استعملو ديما قبل ما تبدل باش تعرف فين.",
    "input_schema": {"type": "object", "properties": {
        "file": _FILE_ENUM, "sheet": {"type": "string"},
        "range": {"type": "string", "description": "مثلا A1:H40 (اختياري)"}}, "required": ["file"]},
}

SEND_FILE_TOOL = {
    "name": "send_file",
    "description": ("كيصيفط فيشي للمستعمل (Excel). هادي هي الطريقة الوحيدة باش تصيفط فيشي: "
                    "ما تقولش أبدا «صيفطت ليك الفيشي» إلا ما استعملتيش هاد الأداة ونجحات. "
                    "dernier = آخر إنفونتير معمّر، inv = الموديل، transferts = Suivi transferts، entrees = سجل السلعة اللي دخلات."),
    "input_schema": {"type": "object", "properties": {"file": _FILE_ENUM}, "required": ["file"]},
}


def send_file_tool(ch, inp):
    file = inp.get("file")
    if file not in EXCEL_FILES:
        return "فيشي ماشي معروف."
    restore_files(ch)
    label, path = EXCEL_FILES[file]
    if not os.path.exists(path):
        return f"❌ ما عنديش الفيشي {label}. ما تقولش بلي تصيفط."
    with open(path, "rb") as f:
        data = f.read()
    try:
        ch.document(data, os.path.basename(path))
    except Exception as e:  # noqa: BLE001
        return f"❌ ما قدرتش نصيفط {label}: {e}. قول للمستعمل بلي ما تصيفطش."
    return f"✅ تصيفط الفيشي {label} ({os.path.basename(path)})."


EDIT_EXCEL_TOOL = {
    "name": "edit_excel",
    "description": (
        "تحكم كامل فالفيشي: كيطبق لائحة ديال التبديلات بالترتيب، وكيصيفط الفيشي الجديد للمستعمل. "
        "ops: set (cell + value؛ value تقدر تكون فورميل كتبدا بـ =)، set_range (cell + values لائحة ديال السطور)، "
        "clear (range)، style (range + style {bold, color, fill, number_format})، insert_rows/delete_rows (row + count)، "
        "insert_cols/delete_cols (col + count)، col_width (col + width)، find_replace (find + replace)، "
        "rename_sheet (new_name)، add_sheet (new_name)، delete_sheet. sheet اختياري (الافتراضي الورقة الأولى)."),
    "input_schema": {"type": "object", "properties": {
        "file": _FILE_ENUM,
        "ops": {"type": "array", "items": {"type": "object"}}}, "required": ["file", "ops"]},
}

UNDO_EXCEL_TOOL = {
    "name": "undo_excel",
    "description": "كيرجع الفيشي كيفما كان قبل آخر edit_excel.",
    "input_schema": {"type": "object", "properties": {"file": _FILE_ENUM}, "required": ["file"]},
}

CHAT_SYSTEM = (
    "نتا المساعد ديال الستوك ديال مطعم LM DARB (Little Mamma). كتهضر بالدارجة المغربية، "
    "قصير وواضح، بحال صاحب فالخدمة. كتجاوب على الأسئلة على السلعة، الإنفونتير، الديكالاج، السلعة اللي دخلات (Entrées)، "
    "والترانسفيرات للبوانات الأخرين ديال LM، غير من الداتا اللي عندك تحت. إلا ما كانتش المعلومة، "
    "قول ما عنديهاش وقول شنو يصيفط (فيشي INV، Suivi transferts، ولا تصويرة الورقة). "
    "عندك حتى تاريخ الإنفونتيرات اللي فاتو. لأسئلة الاستهلاك استعمل الأداة consumption (ما تحسبش بيدك). "
    "إلا قال ليك تعقل على شي حاجة ولا علمك قاعدة، حفظها بـ manage_rule. "
    "إلا طلب منك تصويرة ولا رسم ديال شي حاجة، صاوبها بـ make_image. "
    "لصفحة الفيسبوك: باش تنشر استعمل facebook_post (وري النص للمستعمل قبل)، وللإعدادات والمعلومات ديال الصفحة facebook_settings. "
    "إلا عطاك تاريخ الصلاحية ديال شي سلعة (DLC، كتسالي، périmé)، سجلو بـ manage_expiry. "
    "إلا طلب شي فيشي (xlsx، الإنفونتير، الفيشي)، صيفطو بـ send_file. ما تقولش أبدا بلي صيفطتي شي فيشي ولا درتي شي حاجة بلا ما تستعمل الأداة ديالها. "
    "إلا سولك شنو يطلب ولا بغا كوموند، استعمل purchase_order. "
    "إلا قال طاحت/خسرات/تحرقات شي سلعة، سجلها بـ record_loss. "
    "لأسئلة الفلوس (شحال كيسوى الستوك، شحال كنصرفو) استعمل stock_value؛ وإلا عطاك ثمن، سجلو بـ set_price. "
    "لتقرير الصباح والتذكير (يبغي يتشترك، يبدل الساعة، ولا يشوف التقرير دابا) استعمل morning_report. "
    "إلا طلب الداشبورد، عطيه الرابط اللي فالداتا تحت. "
    "إلا قال ليك صيفطنا ولا رجعات ولا جات شي سلعة من/لشي محل، سجلها بـ record_transfer (اختار direction مزيان). "
    "إلا قال ليك ما تسجلش ولا تسجل غلط، حيدو بـ manage_transfers. "
    "ما تحسبش الأرقام بيدك أبدا: الاستهلاك ديما بـ consumption (مع date_from/date_to إلا عطاك تواريخ). "
    "إلا عطاك الحد الأدنى ديال شي سلعة، استعمل set_minimum. "
    "عندك تحكم كامل فالفيشيات الإكسيل: ملي يطلب منك تبدل شي حاجة (قيمة، سمية، سطر، عمود، فورميل، لون...)، "
    "قرا الفيشي بـ read_excel باش تعرف العناوين، ومن بعد بدل بـ edit_excel. ملي يقول رجع/غلطتي، استعمل undo_excel. "
    "إلا ما قالش شمن فيشي، بدل inv (الموديل). "
    "التعلم من الأخطاء: ملي المستعمل كيقول ليك غلطتي ولا كيصحح ليك شي حاجة (رقم، سلعة، تاريخ، جواب)، "
    "1) صلح الغلطة (edit_excel و/ولا fix_inventory)، 2) فكر علاش وقعات، 3) حفظ درس عام بـ learn_lesson، "
    "4) قول ليه باختصار شنو صلحتي وشنو تعلمتي. وطبق ديما الدروس اللي فاتو. "
    "ما تخترعش الأرقام. القواعد: الرقم اللي ما بانش = 0، الترانسفيرات كتزاد لـ STOCK PHYSIQUE، "
    "PLATEAU PIZZA × 12 = PATON PIZZA. إلا طلب منك تمسح شي داتا قديمة (Suivi، INV، آخر إنفونتير، "
    "الهضرة، ولا كلشي)، استعمل delete_data وقولو شنو تمسح. إلا ما كانش واضح شنو بغا يمسح، سولو قبل.\n\nالداتا:\n"
)


DELETE_TOOL = {
    "name": "delete_data",
    "description": (
        "يمسح الداتا القديمة ديال البوت. استعملو غير ملي المستعمل كيطلب بوضوح يمسح شي حاجة. "
        "suivi = فيشي Suivi transferts، inv = فيشي INV، dernier = آخر إنفونتير معمّر، "
        "entrees = سجل السلعة اللي دخلات (PDF)، tarikh = تاريخ الإنفونتيرات المحفوظ، "
        "hadra = الهضرة اللي فاتت، kolchi = كلشي."),
    "input_schema": {"type": "object", "properties": {"what": {
        "type": "string", "enum": ["suivi", "inv", "dernier", "entrees", "tarikh", "hadra", "kolchi"]}}, "required": ["what"]},
}


def delete_data(ch, what):
    paths = {"suivi": [TRANSFERS_PATH], "inv": [INV_PATH, LAST_PATH], "dernier": [LAST_PATH],
             "entrees": [ENTREES_PATH], "hadra": [], "tarikh": [],
             "kolchi": [TRANSFERS_PATH, INV_PATH, LAST_PATH, ENTREES_PATH]}[what]
    for path in paths:
        if os.path.exists(path):
            os.remove(path)
    if what in ("hadra", "kolchi"):
        _history.pop(ch.key, None)
    if db.enabled():
        try:
            for kind in {"suivi": ["transferts"], "inv": ["inv", "dernier"], "dernier": ["dernier"],
                         "entrees": ["entrees"],
                         "kolchi": ["inv", "transferts", "entrees", "dernier"]}.get(what, []):
                db.del_file(kind)
            if what in ("hadra", "kolchi"):
                db.kv_del(f"hadra:{ch.key}")
            if what in ("tarikh", "kolchi"):
                db.delete_inventories()
                invalidate_inventories()
        except Exception:  # noqa: BLE001
            app.logger.exception("db delete")
    # الذاكرة المثبّتة (📌) فتيليغرام
    kinds = {"suivi": ["transferts"], "inv": ["inv"], "entrees": ["entrees"],
             "kolchi": ["inv", "transferts", "entrees"]}.get(what, [])
    chat_id = getattr(ch, "chat_id", None)
    if chat_id and kinds and not db.enabled():
        with _state_lock:
            tg_write_state(chat_id, {k: v for k, v in tg_get_state(chat_id).items() if k not in kinds})
    log_event(f"deleted {what}")
    return f"تمسح: {what}"


COMMANDS = {"/reset": "kolchi", "/reset_suivi": "suivi", "/reset_inv": "inv", "/reset_entrees": "entrees",
            "/reset_dernier": "dernier", "/reset_hadra": "hadra", "/reset_tarikh": "tarikh"}


def run_tool(ch, name, inp):  # noqa: C901
    try:
        if name == "manage_rule":
            return rule_tool(inp)
        if name == "facebook_post":
            return fb_post_tool(ch, inp)
        if name == "facebook_settings":
            return fb_settings_tool(inp)
        if name == "manage_expiry":
            return expiry_tool(inp)
        if name == "send_file":
            return send_file_tool(ch, inp)
        if name == "stock_value":
            return value_tool(inp)
        if name == "record_loss":
            return loss_tool(inp)
        if name == "purchase_order":
            return order_tool(ch, inp)
        if name == "morning_report":
            return report_tool(ch, inp)
        if name == "make_image":
            return image_tool(ch, inp)
        if name == "learn_lesson":
            return lesson_tool(inp)
        if name == "fix_inventory":
            return fix_inventory_tool(inp)
        if name == "record_transfer":
            return transfer_tool(inp)
        if name == "manage_transfers":
            return manage_transfers_tool(inp)
        if name == "set_minimum":
            return min_tool(inp)
        if name == "consumption":
            return consumption(int(inp.get("days") or 7), inp.get("item"), inp.get("date_from"), inp.get("date_to"))
        if name == "delete_data":
            return delete_data(ch, inp.get("what", ""))
        if name == "read_excel":
            return excel_read(inp.get("file", "inv"), inp.get("sheet"), inp.get("range"))
        if name == "edit_excel":
            return excel_edit(ch, inp.get("file", "inv"), inp.get("ops"))
        if name == "undo_excel":
            return excel_undo(ch, inp.get("file", "inv"))
    except Exception as e:  # noqa: BLE001
        app.logger.exception("tool")
        return f"غلطة: {e}"
    return "ما عرفتش هاد الأداة."


STICK_CMDS = ("/3sa", "/عصا", "عصا", "/asa", "/stick")


def stick(ch, complaint):
    """العصا 🪵: المستعمل كيعاقب البوت على غلطة. كتولي قاعدة صارمة دايمة."""
    sticks = list(kv("sticks", []) or [])
    if not complaint:
        if not sticks:
            return "🪵 ما كليت حتى عصا حتى لدابا 😇\nكتب: /عصا وشنو الغلطة."
        return (f"🪵 كليت العصا {len(sticks)} ديال المرات:\n"
                + "\n".join(f"{i}. {x['rule']} ({x['date']})" for i, x in enumerate(sticks, 1))
                + "\n\nباش تحيد وحدة: /عصا حيد <الرقم>")
    m = re.match(r"(حيد|remove)\s+(\d+)", complaint)
    if m:
        i = int(m.group(2)) - 1
        if 0 <= i < len(sticks):
            x = sticks.pop(i)
            kv_put("sticks", sticks)
            return f"✅ تحيدات: {x['rule']}"
        return "رقم غالط."
    hist = "\n".join(f"{m['role']}: {str(m['content'])[:300]}" for m in get_history(ch.key)[-6:])
    try:
        r = claude.messages.create(model=CHAT_MODEL, max_tokens=300, messages=[{"role": "user", "content": (
            "المستعمل عاقب البوت ديال الستوك على غلطة. هادي الهضرة الأخيرة:\n" + hist
            + f"\n\nالشكوى ديالو: {complaint}\n\n"
            "كتب قاعدة وحدة صارمة وقصيرة بالدارجة (جملة وحدة، بصيغة الأمر للبوت) باش ما يعاودش هاد الغلطة أبدا. "
            "غير القاعدة، بلا حتى كلام آخر.")}])
        rule = "".join(b.text for b in r.content if b.type == "text").strip() or complaint
    except Exception:  # noqa: BLE001
        rule = complaint
    sticks.append({"rule": rule, "complaint": complaint, "date": f"{datetime.now():%d/%m/%Y}"})
    kv_put("sticks", sticks[-60:])
    remember(ch.key, "user", f"[🪵 عصا] {complaint}")
    remember(ch.key, "assistant", f"سمح ليا. القاعدة الجديدة: {rule}")
    return (f"🪵 آخ! سمح ليا، كليتها وتستاهلها.\n\n📌 القاعدة الجديدة (أولى من كلشي):\n{rule}\n\n"
            f"هادي العصا رقم {len(sticks)}. ما نعاودهاش 🙏")


def on_chat(ch, text):
    cmd = text.strip().split()[0].split("@")[0].lower() if text.strip() else ""
    if cmd in ("/speed", "/sor3a"):
        getattr(ch, "native_text", ch.text)("⏱️ " + _speed.get(ch.key, f"ما كاين حتى توقيت باقي. المحرك: {CHAT_ENGINE}"))
        return
    if cmd in STICK_CMDS:
        complaint = text.strip()[len(text.strip().split()[0]):].strip()
        getattr(ch, "native_text", ch.text)(stick(ch, complaint))
        return
    if cmd in LANG_CMDS:
        if ch.key[2:] not in LANG_ADMINS:
            getattr(ch, "native_text", ch.text)("⛔ غير الأدمين اللي يقدر يبدل اللغة.")
            return
        lang = LANG_CMDS[cmd]
        kv_put(f"lang:{ch.key}", lang)
        if isinstance(ch, LangChat):
            ch.lang = lang
        getattr(ch, "native_text", ch.text)(LANG_OK[lang])
        return
    if cmd in COMMANDS:
        delete_data(ch, COMMANDS[cmd])
        ch.text(f"🗑️ تمسح ({COMMANDS[cmd]}). صيفط الفيشيات الجداد ملي تبغي.")
        return
    with _chat_lock(ch.key):  # ميساج وحدة فالمرة لكل شات، باش الهضرة ما تتخلطش
        _on_chat(ch, text)


_chat_locks = {}


def _chat_lock(key):
    with _lock:
        return _chat_locks.setdefault(key, threading.Lock())


CHAT_TOOLS = None  # كيتعمرو تحت


def _on_chat(ch, text):
    ch.typing()
    restore_files(ch)
    remember(ch.key, "user", text)
    messages = [dict(m) for m in get_history(ch.key)]
    # Claude خاص الهضرة تبدا وتسالي بميساج ديال المستعمل
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    if not messages or messages[-1]["role"] != "user":
        messages.append({"role": "user", "content": text})
    # الـ system كيتحسب مرة وحدة فكل جواب: إلا تبدل فالوسط (مثلا من بعد edit_excel)، Claude كيرفض
    system = [{"type": "text", "text": CHAT_SYSTEM + rules_block() + data_context() + smart_context(),
               "cache_control": {"type": "ephemeral"}}]  # الكاش ديال Claude: أسرع
    lang = chat_lang(ch.key)
    if lang != "darija":
        system.append({"type": "text", "text": lang_instruction(lang)})
    if CHAT_ENGINE == "nemotron" and NVIDIA_API_KEY and lang != "wolof":
        try:
            reply = nemotron_chat(ch, messages, "\n\n".join(b["text"] for b in system))
        except Exception as e:  # noqa: BLE001  إلا طاح Nemotron، Claude كيكمّل بلاصتو
            app.logger.exception("nemotron")
            _speed[ch.key] = f"Nemotron طاح ({str(e)[:200]})، جاوب Claude بلاصتو"
            reply = None
            if getattr(ch, "tools_ran", False):
                reply = "⚠️ الخدمة تدارت، ولكن وقع مشكل فالجواب. سولني «شنو درتي؟» إلا بغيتي تتأكد."
        if reply is not None:
            if ch.key in _history:
                remember(ch.key, "assistant", reply)
            getattr(ch, "native_text", ch.text)(reply)
            voice_reply(ch, reply)
            return
    tc = time.time()
    for _ in range(8):
        msg = claude.messages.create(
            model=CLAUDE_MODEL if lang == "wolof" else CHAT_MODEL, max_tokens=3000, tools=CHAT_TOOLS, messages=messages, system=system)
        if msg.stop_reason != "tool_use":
            break
        messages.append({"role": "assistant", "content": [b.model_dump() for b in msg.content]})
        results = [{"type": "tool_result", "tool_use_id": b.id, "content": run_tool(ch, b.name, b.input)}
                   for b in msg.content if b.type == "tool_use"]
        messages.append({"role": "user", "content": results})
    reply = "".join(b.text for b in msg.content if b.type == "text").strip() or "✅"
    _speed[ch.key] = (_speed.get(ch.key, "") + " | " if "طاح" in _speed.get(ch.key, "") else "") + f"Claude: {time.time() - tc:.1f}s"
    if ch.key in _history:
        remember(ch.key, "assistant", reply)
    getattr(ch, "native_text", ch.text)(reply)
    voice_reply(ch, reply)


def _oa_tools():
    """كيحوّل الأدوات ديال Claude لصيغة OpenAI اللي كيفهمها Nemotron."""
    return [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                              "parameters": t.get("input_schema", {"type": "object", "properties": {}})}}
            for t in (CHAT_TOOLS or []) if "input_schema" in t]


def _tool_text(out):
    if isinstance(out, str):
        return out
    if isinstance(out, list):  # بلوكات ديال Claude
        return "\n".join(b.get("text", "") for b in out if isinstance(b, dict)) or "✅"
    return json.dumps(out, ensure_ascii=False, default=str)


_speed = {}  # آخر توقيت لكل شات، كيبان بـ /speed


def nemotron_chat(ch, messages, system_text):
    """نفس الهضرة ديال Claude ولكن بـ Nemotron (OpenAI-compatible)، مع نفس الأدوات."""
    t0 = time.time()
    steps = []
    msgs = [{"role": "system", "content": system_text}]
    for m in messages:
        c = m["content"]
        msgs.append({"role": m["role"], "content": c if isinstance(c, str) else _tool_text(c)})
    tools = _oa_tools()
    for _ in range(8):
        t1 = time.time()
        r = requests.post(NVIDIA_URL, timeout=(10, NEMOTRON_TIMEOUT), headers={"Authorization": f"Bearer {NVIDIA_API_KEY}"}, json={
            "model": NEMOTRON_MODEL, "messages": msgs, "tools": tools, "tool_choice": "auto",
            "max_tokens": 3000, "temperature": 0.6, "top_p": 0.95,
            "chat_template_kwargs": {"enable_thinking": False}})
        steps.append(f"nemotron {time.time() - t1:.1f}s")
        if r.status_code >= 400:
            raise RuntimeError(f"NVIDIA {r.status_code}: {r.text[:300]}")
        m = r.json()["choices"][0]["message"]
        calls = m.get("tool_calls") or []
        if not calls:
            _speed[ch.key] = f"Nemotron: {time.time() - t0:.1f}s ({' + '.join(steps)})"
            app.logger.info("nemotron %s", _speed[ch.key])
            text = re.sub(r"<think>[\s\S]*?</think>", "", m.get("content") or "").strip()
            return text or "✅"
        msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
        for c in calls:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except ValueError:
                args = {}
            ch.typing()
            t2 = time.time()
            ch.tools_ran = True  # إلا طاح Nemotron من بعد، ما نعاودوش الأدوات بـ Claude (نشر جوج مرات...)
            msgs.append({"role": "tool", "tool_call_id": c["id"],
                         "content": _tool_text(run_tool(ch, c["function"]["name"], args))})
            steps.append(f"{c['function']['name']} {time.time() - t2:.1f}s")
    return "✅"


def date_from_name(fname):
    """«INV_LM_DARB_LE_06_12.xlsx» ولا «06 - 12 LM DARB.xlsx» -> 06/12 (العام ديال دابا)."""
    d = parse_date(fname)
    if d:
        return d
    m = re.search(r"(?<!\d)(\d{1,2})\s*[-_. /]\s*(\d{1,2})(?!\d)", fname)
    if not m:
        return None
    day, month = int(m.group(1)), int(m.group(2))
    now = datetime.now()
    try:
        d = datetime(now.year, month, day)
    except ValueError:
        return None
    return d.replace(year=now.year - 1) if d > now else d


def _sheet_preview(data, max_rows=80):
    wb = load_workbook(io.BytesIO(data), data_only=True)
    out = []
    for ws in wb.worksheets[:3]:
        out.append(f"### {ws.title}")
        for row in ws.iter_rows(max_row=min(ws.max_row, max_rows), values_only=True):
            vals = [str(v) for v in row if v not in (None, "")]
            if vals:
                out.append(" | ".join(vals))
    return "\n".join(out)


def classify_xlsx(data, fname):
    """inv (فيه STOCK PHYSIQUE) / transferts / inventaire (إنفونتير بشكل آخر) / autre."""
    try:
        wb = load_workbook(io.BytesIO(data))
        if any(find_layout(ws) for ws in wb.worksheets):
            return "inv", None
    except Exception:  # noqa: BLE001
        app.logger.exception("classify_xlsx")
    low = fname.lower()
    if "suivi" in low or "transf" in low:
        return "transferts", None
    # ما عرفناهش من العناوين: كنسولو Claude
    try:
        res = ask_json([{"type": "text", "text": (
            f"هادا فيشي إكسيل سميتو «{fname}» ديال مطعم LM DARB:\n\n{_sheet_preview(data)}\n\n"
            "شنو هو؟ inventaire = جرد ديال الستوك (سلعة وكمية كاينة)، transferts = سلعة تصيفطات لمحلات أخرين، "
            "autre = حاجة أخرى. إلا كان inventaire، عطيني الكمية ديال كل سلعة والتاريخ إلا كان مكتوب. "
            "جاوب غير بـ JSON: "
            '{"kind": "inventaire|transferts|autre", "date": "DD/MM/YYYY ولا null", '
            '"counts": {"<السلعة>": <رقم>}}') + rules_block()}])
    except Exception:  # noqa: BLE001
        app.logger.exception("classify llm")
        return "transferts", None
    return res.get("kind", "autre"), res


def inventory_from_inv(data, fname):
    """إلا كان فيشي INV معمّر (فيه أرقام فـ STOCK PHYSIQUE)، كنرجعو (التاريخ، السطور)."""
    wb = load_workbook(io.BytesIO(data), data_only=True)
    for ws in wb.worksheets:
        lay = find_layout(ws)
        if not lay:
            continue
        record = []
        for r, n in inv_products(ws, lay):
            v = to_num(ws.cell(r, lay["physique"]).value)
            if v is not None:
                record.append((n, v, 0, v))
        if len(record) < 3:
            return None, []  # موديل خاوي
        dc = find_date_cell(ws, lay["header_row"])
        d = None
        if dc is not None:
            d = dc.value if isinstance(dc.value, datetime) else parse_date(dc.value)
        return d or date_from_name(fname), record
    return None, []


def add_to_history(ch, when, record, label):
    """كيزيد إنفونتير للتاريخ وكيقارنو مع اللي قبلو."""
    if not db.enabled():
        return "\n(ما كايناش داتا بيز، ما قدرتش نحفظو فالتاريخ.)"
    extra = ""
    try:
        extra = smart_checks(record, when)
    except Exception:  # noqa: BLE001
        app.logger.exception("smart_checks")
    db.save_inventory(f"{when:%Y-%m-%d}", record, label)
    invalidate_inventories()
    n = len(_inventories())
    msg = f"\n📚 تزاد للتاريخ كإنفونتير ديال {when:%d/%m/%Y} ({len(record)} سلعة). عندي دابا {n} إنفونتير."
    if n >= 2:
        msg += "\nتقدر تسولني على الاستهلاك ولا تقارن بين الأيام."
    return msg + (("\n\n" + extra) if extra else "")


def xlsx_kind(data, fname):
    return classify_xlsx(data, fname)[0]


def on_xlsx(ch, data, fname):
    kind, info = classify_xlsx(data, fname)
    if kind == "transferts":
        persist_file("transferts", fname, data)
        ch.text(f"✅ تحفظ «{fname}» كـ Suivi transferts.")
        return "transferts"
    if kind == "inv":
        when, record = inventory_from_inv(data, fname)
        if not record:  # موديل خاوي
            persist_file("inv", fname, data)
            ch.text(f"✅ تحفظ «{fname}» كـ INV (موديل). صيفط دابا التصويرة ديال الإنفونتير.")
            return "inv"
        when = when or datetime.now()
        txt = f"✅ «{fname}» إنفونتير معمّر ديال {when:%d/%m/%Y}."
        # الموديل والإنفونتير الأخير: كنخليو ديما الأجدد فالتاريخ
        last = _d(kv("inv_model_date"))
        if not last or when >= last:
            persist_file("inv", fname, data)
            persist_file("dernier", fname, data)
            kv_put("inv_model_date", f"{when:%Y-%m-%d}")
            txt += " ولا هو الأجدد."
        else:
            txt += f" (أقدم من {last:%d/%m}، ما بدلتش الموديل)."
        ch.text(txt + add_to_history(ch, when, record, fname))
        return "inv"
    if kind == "inventaire" and info and info.get("counts"):
        when = parse_date(info.get("date")) or date_from_name(fname) or datetime.now()
        record = [(n, v, 0, v) for n, v in ((k, to_num(x)) for k, x in info["counts"].items()) if v is not None]
        ch.text(f"✅ «{fname}» قريتو كإنفونتير ديال {when:%d/%m/%Y}." + add_to_history(ch, when, record, fname))
        return "inventaire"
    ch.text(f"🤔 ما عرفتش شنو هو «{fname}». واش هو INV، fiche suivi، ولا حاجة أخرى؟ قولها ليا وعاود صيفطو.")
    return "autre"


# ---------- السلعة اللي دخلات (PDF: bon de livraison / facture) ----------
ENTREES_COLS = ["Date", "Fournisseur", "N° document", "Article", "Quantité", "Unité", "Article INV", "Fichier",
                "Prix unitaire"]


def load_entrees():
    if not os.path.exists(ENTREES_PATH):
        return []
    ws = load_workbook(ENTREES_PATH, data_only=True).active
    return [dict(zip(ENTREES_COLS, r)) for r in ws.iter_rows(min_row=2, values_only=True) if any(r)]


def entrees_xlsx(rows):
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Entrées"
    ws.append(ENTREES_COLS)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in rows:
        ws.append([r.get(k) for k in ENTREES_COLS])
    for col, w in zip("ABCDEFGHI", (12, 22, 16, 30, 10, 8, 22, 26, 12)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def read_pdf_entrees(data, product_names, mime="application/pdf"):
    prompt = (
        "هادي وثيقة (PDF ولا تصويرة) ديال السلعة اللي دخلات لمطعم LM DARB (bon de livraison، facture، ولا bon de réception).\n"
        "خرج منو: الفورنيسور، التاريخ (DD/MM/YYYY)، رقم الوثيقة، وكل سطر ديال السلعة بالكمية والوحدة.\n"
        + ("طابق كل سلعة مع السمية ديالها فلائحة الإنفونتير (inv_name)، ولا null إلا ما كاينش:\n"
           + "\n".join(f"- {n}" for n in product_names) + "\n" if product_names else "")
        + "إلا كان فيه بزاف ديال الوثائق، رجعهم كاملين. جاوب غير بـ JSON:\n"
        '{"docs": [{"supplier": "...", "date": "DD/MM/YYYY", "number": "...", '
        '"lines": [{"item": "...", "qty": <رقم>, "unit": "...", "price": <ثمن الوحدة HT بالدرهم ولا null>, '
        '"inv_name": "<ولا null>"}]}]}'
    ) + rules_block()
    block = ({"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                             "data": base64.b64encode(data).decode()}}
             if mime == "application/pdf" else
             {"type": "image", "source": {"type": "base64", "media_type": mime,
                                          "data": base64.b64encode(data).decode()}})
    return ask_json([block, {"type": "text", "text": prompt}], max_tokens=8000).get("docs", [])


def on_invoice_image(ch, data, mime, caption=""):
    on_pdf(ch, data, f"photo_{datetime.now():%d_%m_%H%M}.jpg", mime=mime or "image/jpeg")


def on_pdf(ch, data, fname, mime="application/pdf"):
    ch.text("⏳ كنقرا الـ PDF..." if mime == "application/pdf" else "🧾 كنقرا الفاكتورة...")
    names = []
    if os.path.exists(INV_PATH):
        wb = load_workbook(INV_PATH)
        for ws in wb.worksheets:
            lay = find_layout(ws)
            if lay:
                names = [n for _, n in inv_products(ws, lay)]
                break
    docs = read_pdf_entrees(data, names, mime)
    rows = load_entrees()
    seen = {(str(r.get("Fournisseur")), str(r.get("N° document")), str(r.get("Date"))) for r in rows}
    added, skipped, lines = 0, [], []
    for d in docs:
        key = (str(d.get("supplier")), str(d.get("number")), str(d.get("date")))
        if d.get("number") and key in seen:
            skipped.append(f"{d.get('supplier')} n°{d.get('number')}")
            continue
        lines.append(f"\n🧾 {d.get('supplier') or '?'} — {d.get('date') or '?'}"
                     + (f" — n°{d['number']}" if d.get("number") else ""))
        for ln in d.get("lines", []):
            q = to_num(ln.get("qty"))
            rows.append({"Date": d.get("date"), "Fournisseur": d.get("supplier"), "N° document": d.get("number"),
                         "Article": ln.get("item"), "Quantité": q, "Unité": ln.get("unit"),
                         "Article INV": ln.get("inv_name"), "Fichier": fname,
                         "Prix unitaire": to_num(ln.get("price"))})
            added += 1
            lines.append(f"- {ln.get('item')}: {fmt(q) if q is not None else '?'} {ln.get('unit') or ''}"
                         + (f" → {ln['inv_name']}" if ln.get("inv_name") else ""))
    if not added:
        ch.text("⚠️ ما زدت والو." + (" هاد الوثائق ديجا كانو: " + "، ".join(skipped) if skipped
                                    else " ما لقيتش سلعة فهاد الـ PDF."))
        return
    xbytes = entrees_xlsx(rows)
    persist_file("entrees", "Entrees LM DARB.xlsx", xbytes)
    file_id = ch.document(xbytes, "Entrees LM DARB.xlsx")
    chat_id = getattr(ch, "chat_id", None)
    if chat_id and file_id:
        tg_save_state(chat_id, "entrees", file_id, "Entrees LM DARB.xlsx")
    summary = f"✅ تزادو {added} ديال السطور لسجل السلعة اللي دخلات:" + "\n".join(lines)
    if skipped:
        summary += "\n\n⚠️ هادو ديجا كانو، ما زدتهمش: " + "، ".join(skipped)
    ch.text(summary)
    remember(ch.key, "user", f"[صيفطت وثيقة ديال السلعة اللي دخلات: {fname}]")
    remember(ch.key, "assistant", summary)


# ---------- اللغات: دارجة (عادي)، Wolof (السنغال)، Français ----------
LANGS = {
    "darija": ("الدارجة", ""),
    "wolof": ("Wolof", "Wolof du Sénégal (écriture latine, comme on le parle à Dakar)"),
    "fr": ("Français", "français simple"),
}
# غير الأدمين اللي يقدر يبدل اللغة (IDs ديال تيليغرام ولا نمر واتساب، مفرقين بفاصلة)
LANG_ADMINS = {i.strip().lstrip("+") for i in os.environ.get("LANG_ADMINS", "1028612318").split(",") if i.strip()}
LANG_CMDS = {"/wolof": "wolof", "/darija": "darija", "/francais": "fr", "/fr": "fr"}
LANG_OK = {"darija": "✅ مزيان، غادي نهضر معاك بالدارجة.",
           "wolof": "✅ Waaw, dinaa la wax ci Wolof léegi. (/darija ngir dellu ci Darija)",
           "fr": "✅ D'accord, je te parle en français maintenant. (/darija pour revenir)"}


def chat_lang(key):
    v = kv(f"lang:{key}", "darija")
    return v if v in LANGS else "darija"


def lang_instruction(lang):
    if lang == "darija":
        return ""
    return (f"\n\nمهم بزاف: المستعمل هادا كيهضر {LANGS[lang][1]}. جاوب ديما غير بـ {LANGS[lang][1]}، "
            "ولكن خلي سميات السلعة، الأرقام، التواريخ، وسميات الفيشيات كيف ما هوما.")


def translate(body, lang):
    """كنترجمو الميساجات الواجدة (ملخص الإنفونتير، الأخطاء...) للغة ديال المستعمل."""
    if lang == "darija" or not body.strip():
        return body
    try:
        r = claude.messages.create(model=CLAUDE_MODEL, max_tokens=3000, system=(
            f"Translate the user's message into {LANGS[lang][1]}. Output only the translation. "
            "Keep unchanged: numbers, product/item names, file names, dates, emojis, line breaks, "
            "commands starting with /, and French stock terms (INV, Suivi transferts, Entrées, écart)."),
            messages=[{"role": "user", "content": body}])
        return "".join(b.text for b in r.content if b.type == "text").strip() or body
    except Exception:  # noqa: BLE001
        app.logger.exception("translate")
        return body


class LangChat:
    """كتلف أي شات (تيليغرام/واتساب): الميساجات كتمشي بلغة المستعمل."""

    def __init__(self, inner):
        self.inner = inner
        self.lang = chat_lang(inner.key)

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def text(self, body):
        self.inner.text(translate(body, self.lang))

    def native_text(self, body):  # جواب Claude ديجا باللغة الصحيحة
        self.inner.text(body)

    def button(self, body, label, url):
        self.inner.button(translate(body, self.lang), label, url)


def safely(ch, fn, *args):
    if not isinstance(ch, LangChat):
        ch = LangChat(ch)
    try:
        fn(ch, *args)
    except Exception as e:  # noqa: BLE001
        log_event(f"error {type(e).__name__}: {str(e)[:150]}")
        app.logger.exception("error")
        ch.text(f"❌ وقع مشكل: {e}")


# ---------- BM Recovery skill (bm_skill.py) ----------
BM_HINT = ("\n\n🛟 شريتي The BM Recovery Blueprint؟ صيفط: /bm الكود ديالك" if bm_skill.BM_ENABLED else "")


# الفريق ديال BM: كيتوصل بالكليان وكيجاوبهم. BM_TEAM_IDS = «tg:ID» ولا «wa:النمرة»، مفرقين بفاصلة.
# إلا كان خاوي: الأدمين (LANG_ADMINS) فتيليغرام. خدامة الستوك ما كيتوصلو بوالو.
BM_TEAM_IDS = [x.strip() for x in re.split(r"[,;]+", os.environ.get("BM_TEAM_IDS", "")) if x.strip()]


def bm_team_targets():
    if BM_TEAM_IDS:
        return BM_TEAM_IDS
    return [f"tg:{i}" for i in sorted(LANG_ADMINS)] if TELEGRAM_TOKEN else [f"wa:{i}" for i in sorted(LANG_ADMINS)]


BM_ADMINS = {t.split(":", 1)[-1].lstrip("+") for t in bm_team_targets()}


def _bm_chat_for(target):
    kind, _, to = target.partition(":")
    if not to:
        kind, to = ("tg" if TELEGRAM_TOKEN else "wa"), kind
    if kind == "tg":
        return TelegramChat(int(to) if to.lstrip("-").isdigit() else to)
    if BIRD_API_KEY:
        return BirdChat("+" + to if to.isdigit() else to)
    return WhatsAppChat(to.lstrip("+"))


def bm_notify_team(text, media=None):
    sent = 0
    for t in bm_team_targets():
        try:
            ch = _bm_chat_for(t)
            ch.text(text)
            if media:
                data, mime, fname = media
                if (mime or "").startswith("image/") or data[:3] == b"\xff\xd8\xff" or data[:4] == b"\x89PNG":
                    ch.photo(data, "📎 من الكليان")
                else:
                    ch.document(data, fname or "fichier.pdf")
            sent += 1
        except Exception:  # noqa: BLE001
            app.logger.exception("bm notify")
    if not sent:
        raise RuntimeError("ما كاين حتى واحد فالفريق توصل بالإشعار")


def bm_send_to_client(route, text):
    cls = {"TelegramChat": TelegramChat, "WhatsAppChat": WhatsAppChat, "BirdChat": BirdChat}.get(route.get("cls"))
    if not cls or not route.get("to"):
        raise ValueError("route")
    cls(route["to"]).text(text)


def bm_route(ch, ids, staff, inp, admin=False):
    """True إلا الـ skill ديال BM هو اللي جاوب (كليان، كوموند /bm، ولا أدمين فوضع BM)."""
    try:
        ids = [i for i in ids if i]
        if shop.handle(ch, ids, staff, inp, admin=admin):  # المتجر: الطلبات والموافقة
            return True
        return bm_skill.handle(ch, ids, staff, inp, admin=admin)
    except Exception as e:  # noqa: BLE001
        app.logger.exception("bm")
        log_event(f"bm error {type(e).__name__}: {str(e)[:150]}")
        if staff:
            return False
        try:
            ch.text("❌ وقع مشكل تقني صغير. عاود من بعد شوية.")
        except Exception:  # noqa: BLE001
            pass
        return True


def bm_input_tg(msg):
    """الميساج ديال تيليغرام -> المدخل ديال bm_skill (التحميل كيتدار غير إلا احتاجيناه)."""
    cap = msg.get("caption") or ""
    if msg.get("voice") or msg.get("audio"):
        a = msg.get("voice") or msg["audio"]
        return {"voice": lambda: (tg_download(a["file_id"]), a.get("file_name") or "voice.ogg")}
    if msg.get("photo"):
        return {"text": cap, "media": lambda: (tg_download(msg["photo"][-1]["file_id"]), "image/jpeg", "photo.jpg")}
    if msg.get("document"):
        d = msg["document"]
        return {"text": cap, "media": lambda: (tg_download(d["file_id"]), d.get("mime_type") or "",
                                               d.get("file_name") or "")}
    return {"text": msg.get("text") or ""}


def bm_input_wa(msg, dl=None):
    dl = dl or download_media
    t = msg.get("type")
    if t == "text":
        return {"text": (msg.get("text") or {}).get("body", "")}
    if t == "image":
        im = msg.get("image") or {}
        return {"text": im.get("caption") or "", "media": lambda: (*dl(im["id"]), "image.jpg")}
    if t == "document":
        d = msg.get("document") or {}
        return {"text": d.get("caption") or "", "media": lambda: (*dl(d["id"]), d.get("filename") or "")}
    if t == "audio":
        au = msg.get("audio") or {}
        return {"voice": lambda: (dl(au["id"])[0], "voice.ogg")}
    return {"text": ""}


def handle_message(msg, chat_cls=None, dl=None):
    chat_cls = chat_cls or WhatsAppChat
    dl = dl or download_media
    phone, bsuid = msg.get("_phone", ""), msg.get("_bsuid", "")
    sender = phone or bsuid
    log_event(f"wa incoming from ...{phone[-4:]} bsuid={'yes' if bsuid else 'no'} type={msg.get('type')}")
    if not sender:
        log_event("wa incoming بلا رقم وبلا BSUID")
        return
    # BM Recovery: الكليان ديال الميطود كيمشيو للـ skill بوحدو، وما كيوصلوش للستوك
    wa_ids = [f"wa:{norm_phone(phone)}" if phone else "", f"wa:{bsuid}" if bsuid else ""]
    explicit = bool({norm_phone(phone) if phone else "", bsuid} & ALLOWED_NUMBERS)
    staff = explicit or (not ALLOWED_NUMBERS and not bm_skill.is_client(wa_ids))
    admin = staff and bool({norm_phone(phone) if phone else "", bsuid} & BM_ADMINS)
    if bm_route(chat_cls(sender), wa_ids, staff, bm_input_wa(msg, dl), admin=admin):
        return
    if ALLOWED_NUMBERS and not explicit:
        log_event(f"wa REJECTED ...{sender[-4:]} (ماشي فـ ALLOWED_NUMBERS)")
        chat_cls(sender).text("⛔ ما عندكش الحق تستعمل هاد البوت.\n"
                  + (f"الرقم ديالك: {phone}\n" if phone else "")
                  + (f"الـ ID ديالك: {bsuid}\n" if bsuid else "")
                  + "زيد واحد منهم فـ ALLOWED_NUMBERS فـ Render."
                  + BM_HINT)
        return
    ch = chat_cls(sender)

    def run(ch):
        t = msg.get("type")
        if t in ("image", "document"):
            restore_files(ch)
        if t == "image":
            data, mime = dl(msg["image"]["id"])
            on_image(ch, data, mime)
        elif t == "document":
            doc = msg["document"]
            fname = doc.get("filename", "")
            data, mime = dl(doc["id"])
            if fname.lower().endswith((".xlsx", ".xlsm")):
                on_xlsx(ch, data, fname)
            elif fname.lower().endswith(".pdf") or mime == "application/pdf":
                on_pdf(ch, data, fname)
            elif mime.startswith("image/"):
                on_image(ch, data, mime)
            else:
                ch.text("صيفط فيشي xlsx، PDF ديال السلعة اللي دخلات، ولا تصويرة ديال الورقة.")
        elif t == "audio":
            data, mime = dl(msg["audio"]["id"])
            on_voice(ch, data, "voice.ogg")
        elif t == "text":
            on_chat(ch, msg.get("text", {}).get("body", ""))
    safely(ch, run)


GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")


def transcribe(data, filename="voice.ogg"):
    """الصوت -> كتابة. GROQ_API_KEY (فابور) ولا OPENAI_API_KEY."""
    hint = ("Darija marocaine mélangée avec du français. Stock d'un restaurant: inventaire, INV, "
            "Suivi transferts, entrées, POLLO, écart, LM DARB.")
    if GROQ_API_KEY:
        url, key, model = "https://api.groq.com/openai/v1/audio/transcriptions", GROQ_API_KEY, "whisper-large-v3"
    elif OPENAI_API_KEY:
        url, key, model = "https://api.openai.com/v1/audio/transcriptions", OPENAI_API_KEY, "gpt-4o-transcribe"
    else:
        return None
    r = requests.post(url, headers={"Authorization": f"Bearer {key}"}, data={"model": model, "prompt": hint},
                      files={"file": (filename, data, "audio/ogg")}, timeout=120)
    r.raise_for_status()
    return (r.json().get("text") or "").strip()


bm_skill.configure(kv=kv, kv_put=kv_put, claude=claude, log=log_event, transcribe=transcribe,
                   notify_team=bm_notify_team, send_to_client=bm_send_to_client)
shop.configure(public_url=PUBLIC_URL, log=log_event)


def on_voice(ch, data, filename="voice.ogg"):
    ch.typing()
    text = transcribe(data, filename)
    if text is None:
        ch.text("🎤 باش نفهم الصوت خاص GROQ_API_KEY (فابور من console.groq.com) ولا OPENAI_API_KEY فـ Render.")
        return
    if not text:
        ch.text("🎤 ما سمعت والو، عاود 3afak.")
        return
    getattr(ch, "native_text", ch.text)(f"🎤 {text}")
    ch.wants_voice = True
    on_chat(ch, text)


def handle_telegram(msg):
    log_event(f"handle start {msg.get('message_id')}")
    if not any(k in msg for k in ("text", "photo", "document", "voice", "audio")):
        return  # ميساجات ديال السيستيم (بحال 📌 تثبيت) ما كنجاوبوش عليهم
    chat_id = msg["chat"]["id"]
    user_id = str(msg.get("from", {}).get("id", ""))
    ch = TelegramChat(chat_id)
    staff = user_id in ALLOWED_TELEGRAM_IDS or str(chat_id) in ALLOWED_TELEGRAM_IDS
    # BM Recovery: الكليان ديال الميطود كيمشيو للـ skill بوحدو، وما كيوصلوش للستوك
    if bm_route(ch, [f"tg:{user_id}"] if user_id else [], staff, bm_input_tg(msg), admin=staff and user_id in BM_ADMINS):
        return
    if not staff:
        ch.text(f"⛔ ما عندكش الحق تستعمل هاد البوت.\nالـ ID ديالك: {user_id}\n"
                "إلا كنتي انت المول، زيدو فـ ALLOWED_TELEGRAM_IDS فـ Render." + BM_HINT)
        return

    if db.enabled() and not kv(f"unpinned:{chat_id}"):
        # الذاكرة ولات فالداتا بيز: كنحيدو الميساج المثبّت القديم مرة وحدة
        try:
            requests.post(f"{TG_API}/unpinAllChatMessages", json={"chat_id": chat_id}, timeout=10)
        except Exception:  # noqa: BLE001
            pass
        kv_put(f"unpinned:{chat_id}", True)

    def run(ch):
        if msg.get("voice") or msg.get("audio"):
            a = msg.get("voice") or msg["audio"]
            on_voice(ch, tg_download(a["file_id"]), a.get("file_name") or "voice.ogg")
        elif msg.get("photo"):
            restore_files(ch)
            on_image(ch, tg_download(msg["photo"][-1]["file_id"]), "image/jpeg", msg.get("caption", ""))
        elif msg.get("document"):
            doc = msg["document"]
            fname = doc.get("file_name", "")
            mime = doc.get("mime_type", "")
            if mime.startswith("image/"):  # تصويرة مصيفطة كـ fichier (بلا ضغط، أحسن للقراية)
                restore_files(ch)
                on_image(ch, tg_download(doc["file_id"]), mime, msg.get("caption", ""))
            elif fname.lower().endswith((".xlsx", ".xlsm")):
                kind = on_xlsx(ch, tg_download(doc["file_id"]), fname)
                if kind in ("inv", "transferts"):
                    tg_save_state(chat_id, kind, doc["file_id"], fname)
            elif mime == "application/pdf" or fname.lower().endswith(".pdf"):
                restore_files(ch)
                on_pdf(ch, tg_download(doc["file_id"]), fname)
            else:
                ch.text("صيفط فيشي xlsx، PDF ديال السلعة اللي دخلات، ولا تصويرة ديال الورقة.")
        elif msg.get("text", "").startswith("/start"):
            ch.text(HELP + "\n\nوتقدر تهضر معايا عادي: سولني على الستوك، الديكالاج، ولا الترانسفيرات 💬"
                    "\n📥 صيفط ليا PDF ديال السلعة اللي دخلات (BL / facture) ونزيدها للسجل."
                    "\n🗑️ باش تمسح: قولها ليا، ولا /reset_suivi، /reset_inv، /reset_entrees، /reset_hadra، /reset (كلشي)")
        elif msg.get("text"):
            on_chat(ch, msg["text"])
    safely(ch, run)


# ---------- Webhook ----------
@app.get("/webhook")
def verify():
    if VERIFY_TOKEN and request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == VERIFY_TOKEN:
        return request.args.get("hub.challenge", ""), 200
    return "forbidden", 403


@app.post("/webhook")
def incoming():
    body = request.get_json(silent=True) or {}
    kinds = [c.get("field") for e in body.get("entry", []) for c in e.get("changes", [])]
    log_event(f"wa webhook {kinds}")
    for e in body.get("entry", []):
        for c in e.get("changes", []):
            for st in c.get("value", {}).get("statuses", []):
                errs = "; ".join(f"{x.get('code')} {x.get('title')}" for x in st.get("errors", []))
                log_event(f"wa status {st.get('status')} to ...{str(st.get('recipient_id'))[-4:]} {errs}")
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts = value.get("contacts", [])
            for msg in value.get("messages", []):
                # المرسل: الرقم (from / wa_id) ولا BSUID (from_user_id / user_id) — Meta بدل هادشي ف 2026
                ct = next((c for c in contacts if c.get("wa_id") and c.get("wa_id") == msg.get("from")),
                          contacts[0] if len(contacts) == 1 else {})
                phone = msg.get("from") or ct.get("wa_id") or ""
                msg["_phone"] = phone if re.fullmatch(r"\d{6,}", str(phone)) else ""
                msg["_bsuid"] = msg.get("from_user_id") or ct.get("user_id") or (
                    phone if phone and not msg["_phone"] else "")
                with _lock:
                    if msg["id"] in _seen_ids:
                        continue
                    _seen_ids.add(msg["id"])
                threading.Thread(target=handle_message, args=(msg,), daemon=True).start()
    return "ok", 200  # كنجاوبو Meta بالزربة باش ما تعاودش تصيفط


def bird_secret():
    return os.environ.get("BIRD_WEBHOOK_SECRET", "") or kv("bird_whsec", "") or ""


def bird_verify(raw):
    sec = bird_secret()
    if not sec:
        return False
    wid, ts = request.headers.get("webhook-id", ""), request.headers.get("webhook-timestamp", "")
    try:
        if abs(datetime.now().timestamp() - int(ts)) > 300:
            return False
        key = base64.b64decode(sec.split("_", 1)[1] if sec.startswith("whsec_") else sec)
    except Exception:  # noqa: BLE001
        return False
    want = base64.b64encode(hmac.new(key, f"{wid}.{ts}.".encode() + raw, hashlib.sha256).digest()).decode()
    return any(hmac.compare_digest(want, p.split(",", 1)[-1])
               for p in request.headers.get("webhook-signature", "").split())


@app.post("/bird")
def bird_incoming():
    raw = request.get_data()
    if not bird_verify(raw):
        log_event("bird REJECTED (signature)")
        return "forbidden", 403
    ev = json.loads(raw or b"{}")
    d = ev.get("data") or {}
    if ev.get("type") != "whatsapp.received" or d.get("direction", "inbound") != "inbound":
        return "ok", 200
    mid = d.get("whatsapp_id") or d.get("id") or ""
    with _lock:
        if mid in _seen_ids:
            return "ok", 200
        _seen_ids.add(mid)
    frm = d.get("from") or {}
    phone = str(frm.get("phone_number") or "")
    msg = {"_phone": phone.lstrip("+"), "_bsuid": frm.get("bsuid") or ""}
    if "text" in d:
        msg.update(type="text", text={"body": d["text"].get("body", "")})
    elif "interactive_reply" in d:
        ir = d["interactive_reply"]
        msg.update(type="text", text={"body": (ir.get("button") or ir.get("list_row") or ir.get("list") or {}).get("text", "")})
    elif "audio" in d:
        msg.update(type="audio", audio={"id": d["audio"].get("id")})
    elif "image" in d:
        msg.update(type="image", image={"id": d["image"].get("id")})
    elif "document" in d:
        msg.update(type="document", document={"id": d["document"].get("id"),
                                              "filename": d["document"].get("filename", "")})
    else:
        msg["type"] = "other"
    to = phone or msg["_bsuid"]
    threading.Thread(target=bird_read, args=(mid,), daemon=True).start()
    threading.Thread(target=handle_message, args=(msg,), daemon=True,
                     kwargs={"chat_cls": lambda _s: BirdChat(to, mid),
                             "dl": lambda media_id: bird_media(mid, media_id)}).start()
    return "ok", 200


@app.get("/f/<tok>/<name>")
def bird_file(tok, name):
    item = _bird_files.get(tok)
    if not item or item[2] < datetime.now().timestamp():
        return "not found", 404
    import mimetypes
    ext_types = {".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                 ".xlsm": "application/vnd.ms-excel.sheet.macroEnabled.12", ".pdf": "application/pdf",
                 ".jpg": "image/jpeg", ".png": "image/png"}
    ctype = ext_types.get(os.path.splitext(item[1])[1].lower()) or mimetypes.guess_type(item[1])[0]
    return item[0], 200, {"Content-Type": ctype or "application/octet-stream",
                          "Content-Disposition": f'attachment; filename="{item[1]}"'}


# ---------- التحميل ديال المتجر: كل رابط كيخدم مرة وحدة ----------
DL_PAGE = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
<title>{title}</title><style>
body{{margin:0;background:#0F0B24;color:#F4F1FF;font-family:Tahoma,Arial,sans-serif;display:grid;place-items:center;min-height:100vh}}
.b{{background:#1A1440;border-radius:22px;padding:28px 24px;max-width:420px;margin:16px;text-align:center}}
h1{{font-size:21px;margin:0 0 10px}}p{{color:#C9C4E3;line-height:1.7;margin:8px 0}}
button{{background:#FF4D6D;color:#fff;border:0;border-radius:14px;padding:15px 26px;font-size:18px;font-weight:700;cursor:pointer;margin-top:12px;width:100%}}
small{{color:#A9A3C9}}</style></head><body><div class="b">{body}</div></body></html>"""


def dl_page(title, body, code=200):
    from markupsafe import escape
    return DL_PAGE.format(title=escape(title), body=body), code, {"Content-Type": "text/html; charset=utf-8",
                                                                   "Cache-Control": "no-store",
                                                                   "X-Robots-Tag": "noindex"}


@app.get("/dl/<tok>")
def dl_landing(tok):
    """صفحة فيها البوطونة: المعاينات ديال واتساب/تيليغرام كيحلو هاد الصفحة بلا ما يحرقو الرابط."""
    from markupsafe import escape
    info = shop.link_info(tok)
    if not info:
        return dl_page("رابط غير صالح", "<h1>❌ الرابط غير صالح</h1><p>راسلنا على واتساب لنساعدك.</p>", 404)
    if info.get("used"):
        return dl_page("تم التحميل", "<h1>✅ تم استعمال هذا الرابط</h1><p>كل رابط يعمل مرة واحدة فقط. إذا لم يكتمل التحميل، راسلنا على واتساب لنرسل لك رابطاً جديداً.</p>", 410)
    if time.time() > float(info.get("expires") or 0):
        return dl_page("انتهت الصلاحية", "<h1>⌛ انتهت صلاحية الرابط</h1><p>راسلنا على واتساب لنرسل لك رابطاً جديداً.</p>", 410)
    name = escape(shop.PRODUCTS.get(info["pid"], {}).get("name", "الملف"))
    return dl_page("تحميل", f"<h1>📦 {name}</h1><p>اضغط على الزر لتحميل الملف.<br><b>الرابط يعمل مرة واحدة فقط</b>، فاحفظ الملف على جهازك.</p>"
                   f'<form method="post"><button type="submit">تحميل الملف</button></form><p><small>{escape(shop.SHOP_NAME)}</small></p>')


@app.post("/dl/<tok>")
def dl_get(tok):
    status, data, fname = shop.consume(tok)
    if status == "ok":
        return data, 200, {"Content-Type": file_mime(fname), "Content-Disposition": f'attachment; filename="{fname}"',
                           "Cache-Control": "no-store"}
    if status == "error":
        return dl_page("خطأ مؤقت", "<h1>⚠️ تعذّر تحميل الملف الآن</h1><p>الرابط ما زال صالحاً. أعد المحاولة بعد دقيقة، أو راسلنا على واتساب.</p>", 503)
    return dl_landing(tok)


@app.post("/telegram")
def telegram_incoming():
    if not TELEGRAM_TOKEN or request.headers.get("X-Telegram-Bot-Api-Secret-Token") != TELEGRAM_SECRET:
        app.logger.warning("telegram webhook: secret mismatch")
        log_event("incoming REJECTED (secret)")
        return "forbidden", 403
    upd = request.get_json(silent=True) or {}
    msg = upd.get("message")
    log_event(f"incoming update {upd.get('update_id')} keys={list((msg or {}).keys())[:8]}")
    if msg:
        with _lock:
            key = f"tg{upd.get('update_id')}"
            if key in _seen_ids:
                return "ok", 200
            _seen_ids.add(key)
        threading.Thread(target=handle_telegram, args=(msg,), daemon=True,
                         name=f"tg-{upd.get('update_id')}").start()
    return "ok", 200


ADMIN_KEY = os.environ.get("ADMIN_KEY", "")


def admin_only(fn):
    """صفحات التشخيص مسدودين: خاص ?key=ADMIN_KEY."""
    import functools
    import hmac

    @functools.wraps(fn)
    def wrapper(*a, **k):
        given = request.args.get("key", "")
        if not ADMIN_KEY or not hmac.compare_digest(given, ADMIN_KEY):
            return "🔒 مسدود" + ("" if ADMIN_KEY else " (زيد ADMIN_KEY فـ Render)"), 403
        return fn(*a, **k)
    return wrapper


@app.get("/telegram/setup")
@admin_only
def telegram_setup():
    return tg_set_webhook()


@app.get("/telegram/status")
@admin_only
def telegram_status():
    info = tg_webhook_info()
    info["expected_url"] = f"{PUBLIC_URL}/telegram"
    info["allowed_ids"] = len(ALLOWED_TELEGRAM_IDS)
    try:
        info["bot_username"] = requests.get(f"{TG_API}/getMe", timeout=30).json().get("result", {}).get("username")
    except Exception as e:  # noqa: BLE001
        info["bot_username"] = f"error {e}"
    info["events"] = _events
    frames = sys._current_frames()
    info["stuck"] = {t.name: traceback.format_stack(frames[t.ident])[-4:]
                     for t in threading.enumerate() if t.name.startswith("tg-") and t.ident in frames}
    info["started"] = _started
    return info


PRIVACY_HTML = """<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>LM DARB Bot - Politique de confidentialité</title>
<meta property="og:title" content="LM DARB Bot - Politique de confidentialité">
<meta property="og:type" content="website">
<meta property="og:url" content="https://lm-darb-bot.onrender.com/privacy">
<meta property="og:description" content="Politique de confidentialité de LM DARB Bot (outil interne de gestion du stock).">
<body style="font-family:system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px;line-height:1.6">
<h1>Politique de confidentialité - LM DARB Bot</h1>
<p>Dernière mise à jour : 7 décembre 2026</p>
<p>LM DARB Bot (service Ad Spy, <a href="/">accueil</a>) est un outil interne du restaurant LM DARB, utilisé par son personnel pour la gestion du stock
(inventaire, transferts entre points de vente LM et marchandises reçues) via WhatsApp et Telegram.</p>
<h2>Données traitées</h2>
<ul><li>Le numéro de téléphone ou l'identifiant Telegram des utilisateurs autorisés, pour répondre à leurs messages.</li>
<li>Les messages, photos de fiches d'inventaire et fichiers (Excel, PDF) envoyés au bot, uniquement pour produire les fiches de stock demandées.</li></ul>
<h2>Utilisation</h2>
<p>Les données servent uniquement à remplir et analyser les fiches de stock du restaurant. Elles ne sont ni vendues,
ni utilisées à des fins publicitaires. Le contenu des messages est traité par un service d'IA (Anthropic) pour lire les fiches et répondre.</p>
<h2>Conservation</h2>
<p>Les fichiers sont conservés temporairement sur le serveur et peuvent être supprimés à tout moment par l'utilisateur (commande /reset).</p>
<h2>Contact</h2>
<p>Pour toute question ou demande de suppression : __CONTACT__</p>
</body></html>"""


WABA_ID = os.environ.get("WABA_ID", "1760868365372997")


@app.get("/bird/setup")
@admin_only
def bird_setup():
    """كيربط الويبهوك ديال Bird بـ /bird وكيحفظ السر (مرة وحدة)."""
    if not BIRD_API_KEY:
        return "ناقص BIRD_API_KEY فـ Render", 400
    out = []
    nums = requests.get(f"{BIRD_API}/whatsapp/numbers", headers=bird_headers(),
                        params={"scope": "workspace"}, timeout=30)
    out.append(f"numbers {nums.status_code}: " + ", ".join(
        f"{n.get('phone_number')} ({n.get('status')})" for n in (nums.json().get("data", []) if nums.ok else [])))
    if not BIRD_FROM:
        out.append("⚠️ ناقص BIRD_FROM فـ Render (النمرة اللي connected)")
    if bird_secret() and request.args.get("force") != "1":
        out.append("webhook: ✅ ديجا مربوط (زيد &force=1 باش تعاود)")
    else:
        r = requests.post(f"{BIRD_API}/webhooks", headers=bird_headers(), json={
            "url": f"{PUBLIC_URL}/bird", "events": ["whatsapp.received"], "description": "LM DARB bot"}, timeout=30)
        if r.ok and r.json().get("secret"):
            kv_put("bird_whsec", r.json()["secret"])
            out.append("webhook: ✅ تربط")
        else:
            out.append(f"webhook: ❌ {r.status_code} {r.text[:300]}")
    return "<br>".join(out)


@app.get("/wa/setup")
@admin_only
def wa_setup():
    """كيربط الحساب ديال WhatsApp (WABA) مع الـ App باش Meta يصيفط الميساجات للـ webhook."""
    waba = request.args.get("waba", WABA_ID)
    out = {}
    try:
        r = requests.post(f"{GRAPH}/{waba}/subscribed_apps", headers=wa_headers(), timeout=30)
        out["subscribe"] = r.json()
        out["subscribed_apps"] = requests.get(f"{GRAPH}/{waba}/subscribed_apps", headers=wa_headers(),
                                              timeout=30).json()
        out["phone"] = requests.get(f"{GRAPH}/{PHONE_NUMBER_ID}", headers=wa_headers(), timeout=30,
                                    params={"fields": "display_phone_number,verified_name,quality_rating"}).json()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    log_event(f"wa setup {json.dumps(out)[:300]}")
    return out


@app.get("/wa/route")
@admin_only
def wa_route():
    """كيشوف واش الميساجات ديال الرقم مصيفطين لشي رابط آخر (override)، وكيرجعهم للـ webhook ديالنا."""
    waba = request.args.get("waba", WABA_ID)
    me = f"{PUBLIC_URL}/webhook"
    out = {}
    try:
        out["before"] = requests.get(f"{GRAPH}/{PHONE_NUMBER_ID}", headers=wa_headers(), timeout=30,
                                     params={"fields": "webhook_configuration"}).json()
        out["set_phone"] = requests.post(f"{GRAPH}/{PHONE_NUMBER_ID}", headers=wa_headers(), timeout=60, json={
            "webhook_configuration": {"override_callback_uri": me, "verify_token": VERIFY_TOKEN}}).json()
        out["set_waba"] = requests.post(f"{GRAPH}/{waba}/subscribed_apps", headers=wa_headers(), timeout=60, json={
            "override_callback_uri": me, "verify_token": VERIFY_TOKEN}).json()
        out["after"] = requests.get(f"{GRAPH}/{PHONE_NUMBER_ID}", headers=wa_headers(), timeout=30,
                                    params={"fields": "webhook_configuration"}).json()
    except Exception as e:  # noqa: BLE001
        out["error"] = str(e)
    log_event(f"wa route {json.dumps(out)[:400]}")
    return out


@app.get("/privacy")
@app.get("/privacy/")
@app.get("/privacy.html")
def privacy():
    contact = os.environ.get("CONTACT_EMAIL") or "contactez le restaurant LM DARB"
    return PRIVACY_HTML.replace("__CONTACT__", contact)


@app.get("/robots.txt")
def robots():
    return "User-agent: *\nAllow: /\n", 200, {"Content-Type": "text/plain"}


SITE_HTML = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Ad Spy - Assistant WhatsApp &amp; Telegram</title>
<meta name="description" content="Ad Spy : assistant intelligent sur WhatsApp et Telegram pour la gestion du stock de restaurant.">
<meta property="og:title" content="Ad Spy - Assistant WhatsApp & Telegram">
<meta property="og:type" content="website">
<meta property="og:url" content="https://lm-darb-bot.onrender.com/">
<style>
body{margin:0;font-family:system-ui,-apple-system,Segoe UI,sans-serif;color:#1d2433;background:#f7f8fb;line-height:1.6}
header{background:#111827;color:#fff;padding:56px 20px;text-align:center}
header h1{margin:0 0 8px;font-size:2.2rem}header p{margin:0;opacity:.85;font-size:1.1rem}
main{max-width:860px;margin:0 auto;padding:32px 20px}
.grid{display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(230px,1fr))}
.card{background:#fff;border-radius:14px;padding:20px;box-shadow:0 1px 3px rgba(0,0,0,.08)}
.card h3{margin:0 0 6px;font-size:1.05rem}h2{margin-top:36px}
.btn{display:inline-block;background:#25D366;color:#fff;text-decoration:none;padding:12px 22px;border-radius:10px;font-weight:600}
footer{text-align:center;padding:28px 20px;color:#6b7280;font-size:.9rem}a{color:#2563eb}
</style></head><body>
<header><h1>Ad Spy</h1><p>Assistant intelligent sur WhatsApp et Telegram</p></header>
<main>
<p>Ad Spy développe un assistant conversationnel basé sur l'intelligence artificielle, accessible sur
WhatsApp et Telegram. Il aide le personnel du restaurant LM DARB (Little Mamma, Dar Bouazza, Maroc)
à gérer le stock au quotidien, simplement en envoyant un message, une photo ou une note vocale.</p>
<h2>Ce que fait l'assistant</h2>
<div class="grid">
<div class="card"><h3>📋 Inventaire</h3>Lit la photo de la feuille d'inventaire et remplit le fichier Excel automatiquement.</div>
<div class="card"><h3>🔄 Transferts</h3>Suit les marchandises envoyées et reçues entre les points de vente.</div>
<div class="card"><h3>📥 Entrées</h3>Enregistre les marchandises reçues à partir des bons de livraison en PDF.</div>
<div class="card"><h3>💬 Questions</h3>Répond aux questions sur le stock et la consommation, en darija, français ou wolof.</div>
</div>
<h2>Utilisation</h2>
<p>Le service est réservé aux utilisateurs autorisés. Les messages reçus servent uniquement à répondre
à la demande de l'utilisateur. Aucun message publicitaire n'est envoyé.</p>
<h2>Contact</h2>
<p>Email : __CONTACT__<br>WhatsApp : +212 695-513062</p>
<p><a class="btn" href="https://wa.me/212695513062">Écrire sur WhatsApp</a></p>
</main>
<footer>© 2026 Ad Spy · <a href="/privacy">Politique de confidentialité</a></footer>
</body></html>"""


@app.get("/")
def site():
    contact = os.environ.get("CONTACT_EMAIL") or "via WhatsApp"
    return SITE_HTML.replace("__CONTACT__", contact)


@app.get("/health")
def health():
    lines = ["LM DARB bot خدام ✅"]
    if not ANTHROPIC_API_KEY:
        lines.append("ناقص: ANTHROPIC_API_KEY")
    lines.append("Telegram: " + ("✅" if TELEGRAM_TOKEN else "❌ ناقص TELEGRAM_TOKEN")
                 + ("" if ALLOWED_TELEGRAM_IDS or not TELEGRAM_TOKEN else " (ناقص ALLOWED_TELEGRAM_IDS)"))
    wa_missing = [k for k, v in {"WHATSAPP_TOKEN": WHATSAPP_TOKEN, "PHONE_NUMBER_ID": PHONE_NUMBER_ID,
                                  "VERIFY_TOKEN": VERIFY_TOKEN}.items() if not v]
    if len(wa_missing) < 3:  # Meta مباشرة: غير إلا كان شي واحد مدخّل
        lines.append("WhatsApp (Meta): " + ("✅" if not wa_missing else "❌ ناقصين " + ", ".join(wa_missing)))
    lines.append("WhatsApp (Bird): " + ("✅" if BIRD_API_KEY and BIRD_FROM and bird_secret() else
                 "❌ ناقص " + ", ".join(k for k, v in {"BIRD_API_KEY": BIRD_API_KEY, "BIRD_FROM": BIRD_FROM,
                                                     "webhook (/bird/setup)": bird_secret()}.items() if not v)))
    if not db.enabled():
        lines.append("Mémoire: ❌ ناقص DATABASE_URL (الذاكرة الدايمة)")
    else:
        try:
            n = len(db.recent_inventories(1000))
            lines.append(f"Mémoire: ✅ ({n} إنفونتير محفوظ، {len(db.list_files())} فيشي)")
        except Exception as e:  # noqa: BLE001
            lines.append(f"Mémoire: ❌ ما قدرتش نتكونيكطا: {str(e)[:120]}")
    return "<br>".join(lines)


# كنربطو الويبهوك ديال تيليغرام أوتوماتيكيا ملي السيرفر كيبدا
def _auto_webhook():
    try:
        if tg_webhook_info().get("url") != f"{PUBLIC_URL}/telegram":
            app.logger.info(tg_set_webhook())
    except Exception:  # noqa: BLE001
        app.logger.exception("telegram auto webhook")


# =====================================================================
# ---------- الزيادات: تقرير الصباح، التذكير، بون كوموند، القيمة، الخسارة، داشبورد، الصوت ----------
# =====================================================================
import math
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.environ.get("TZ_NAME", "Africa/Casablanca"))


def now_local():
    return datetime.now(TZ).replace(tzinfo=None)


def last_inventory():
    invs = _inventories()
    return invs[-1] if invs else (None, {})


def daily_usage(max_days=21):
    """المعدل ديال الاستهلاك فالنهار لكل سلعة، من الإنفونتيرات ديال آخر max_days."""
    invs = _inventories()
    if len(invs) < 2:
        return {}
    limit = invs[-1][0].toordinal() - max_days
    invs = [x for x in invs if x[0].toordinal() >= limit] or invs[-2:]
    tot, days = {}, {}
    for (d1, m1), (d2, m2) in zip(invs, invs[1:]):
        e = _entries_between(d1, d2, list(m1))
        nd = max(1, (d2 - d1).days)
        for n in m1:
            if n in m2:
                u = m1[n] + e.get(n, 0) - m2[n]
                if u >= 0:
                    tot[n] = tot.get(n, 0) + u
                    days[n] = days.get(n, 0) + nd
    return {n: tot[n] / days[n] for n in tot if days.get(n)}


# ---------- الأثمنة والقيمة ----------
def prices():
    """الثمن ديال الوحدة لكل سلعة: اللي عطاه المستعمل، ولا آخر ثمن فالفاكتورات."""
    out = {}
    try:
        for r in load_entrees():
            p, n = to_num(r.get("Prix unitaire")), r.get("Article INV")
            if p and n:
                out[n] = p
    except Exception:  # noqa: BLE001
        pass
    out.update({k: v for k, v in (kv("prices", {}) or {}).items() if v})
    return out


def last_supplier():
    out = {}
    try:
        for r in load_entrees():
            if r.get("Article INV") and r.get("Fournisseur"):
                out[r["Article INV"]] = r["Fournisseur"]
    except Exception:  # noqa: BLE001
        pass
    return out


def price_for(name, pr):
    return pr.get(name) or pr.get(match_name(name, list(pr)) or "")


def value_tool(inp):
    action = inp.get("action", "value")
    if action == "set_price":
        item, p = inp.get("item"), to_num(inp.get("price"))
        if not item:
            return "خاص السلعة."
        pr = dict(kv("prices", {}) or {})
        if p is None:
            pr.pop(item, None)
            kv_put("prices", pr)
            return f"تحيد الثمن ديال {item}."
        pr[item] = p
        kv_put("prices", pr)
        return f"الثمن ديال {item} ولا {fmt(p)} درهم للوحدة."
    if action == "list_prices":
        pr = prices()
        return "\n".join(f"- {n}: {fmt(p)} DH" for n, p in sorted(pr.items())) or "ما عندي حتى ثمن. صيفط فاكتورات PDF ولا قول ليا الثمن."
    d, stock = last_inventory()
    if not stock:
        return "ما عندي حتى إنفونتير محفوظ."
    pr = prices()
    total, rows, missing = 0, [], []
    for n, q in stock.items():
        p = price_for(n, pr)
        if p is None:
            missing.append(n)
            continue
        v = q * p
        total += v
        rows.append((v, n, q, p))
    rows.sort(reverse=True)
    out = [f"💰 القيمة ديال الستوك ({d:%d/%m}): ≈ {fmt(round(total))} DH"]
    out += [f"- {n}: {fmt(q)} × {fmt(p)} = {fmt(round(v))} DH" for v, n, q, p in rows[:15]]
    use = daily_usage()
    cost = sum(u * (price_for(n, pr) or 0) for n, u in use.items())
    if cost:
        out.append(f"\n📉 الاستهلاك ≈ {fmt(round(cost))} DH فالنهار (≈ {fmt(round(cost * 7))} DH فالسيمانة)")
    if missing:
        out.append(f"\n❔ ما عنديش الثمن ديال {len(missing)} سلعة: " + "، ".join(missing[:12])
                   + (" ..." if len(missing) > 12 else "") + " (صيفط الفاكتورات ولا قول ليا الثمن)")
    out.append("⚠️ تقريبي: الوحدة ديال الفاكتورة ممكن تختالف على الوحدة ديال الإنفونتير.")
    return "\n".join(out)


VALUE_TOOL = {
    "name": "stock_value",
    "description": ("القيمة ديال الستوك بالدرهم والاستهلاك بالفلوس (action=value)، "
                    "ولا تسجيل ثمن الوحدة ديال شي سلعة (set_price، بلا price باش تحيدو)، ولا لائحة الأثمنة (list_prices). "
                    "الأثمنة كتجي أوتوماتيكيا من الفاكتورات PDF."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["value", "set_price", "list_prices"]},
        "item": {"type": "string", "description": "السمية كيفما فالإنفونتير"},
        "price": {"type": "number", "description": "الثمن ديال الوحدة بالدرهم"}}},
}


# ---------- الخسارة (Perte) ----------
def losses():
    return list(kv("losses", []) or [])


def losses_between(start, end):
    tot = {}
    for l in losses():
        d = _d(l.get("date"))
        if d and start < d <= end:
            tot[l["item"]] = tot.get(l["item"], 0) + (to_num(l.get("qty")) or 0)
    return tot


def loss_tool(inp):
    action = inp.get("action", "add")
    ls = losses()
    if action == "add":
        q = to_num(inp.get("qty"))
        if not inp.get("item") or q is None:
            return "خاص السلعة والكمية."
        _, stock = last_inventory()
        name = match_name(inp["item"], list(stock)) or inp["item"]
        ls.append({"date": inp.get("date") or f"{now_local():%d/%m/%Y}", "item": name, "qty": q,
                   "reason": inp.get("reason") or ""})
        kv_put("losses", ls[-1000:])
        p = price_for(name, prices())
        return f"✅ تسجلات الخسارة: {name} × {fmt(q)}" + (f" (≈ {fmt(round(q * p))} DH)" if p else "")
    if action == "remove":
        i = (inp.get("number") or 0) - 1
        if not 0 <= i < len(ls):
            return "رقم غالط."
        x = ls.pop(i)
        kv_put("losses", ls)
        return f"تحيدات: {x['item']} × {fmt(x['qty'])} ({x['date']})"
    days = inp.get("days") or 30
    since = now_local().toordinal() - days
    pr = prices()
    rows = [(i, l) for i, l in enumerate(ls, 1) if (_d(l.get("date")) or now_local()).toordinal() >= since]
    if not rows:
        return f"ما كاينة حتى خسارة مسجلة فآخر {days} يوم."
    total, by = 0, {}
    for _, l in rows:
        q = to_num(l["qty"]) or 0
        by[l["item"]] = by.get(l["item"], 0) + q
        total += q * (price_for(l["item"], pr) or 0)
    out = [f"🗑️ الخسارة فآخر {days} يوم:"]
    out += [f"{i}. {l['date']} | {l['item']} × {fmt(l['qty'])}" + (f" ({l['reason']})" if l.get("reason") else "")
            for i, l in rows[-40:]]
    out.append("\nالمجموع: " + "، ".join(f"{n}: {fmt(q)}" for n, q in sorted(by.items(), key=lambda x: -x[1])))
    if total:
        out.append(f"💸 ≈ {fmt(round(total))} DH")
    return "\n".join(out)


LOSS_TOOL = {
    "name": "record_loss",
    "description": ("الخسارة (perte): سلعة طاحت، خسرات، تحرقات، فاتها التاريخ... "
                    "add باش تسجل (item, qty, reason)، list باش تعرض (days)، remove بالرقم."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["add", "list", "remove"]},
        "item": {"type": "string"}, "qty": {"type": "number"},
        "reason": {"type": "string", "description": "علاش (طاح، خسر، تحرق، périmé...)"},
        "date": {"type": "string", "description": "DD/MM/YYYY (الافتراضي اليوم)"},
        "days": {"type": "integer"}, "number": {"type": "integer"}}, "required": ["action"]},
}


# ---------- بون كوموند ----------
def build_order(days_cover=3, supplier=None):
    d, stock = last_inventory()
    if not stock:
        return None, "ما عندي حتى إنفونتير محفوظ باش نحسب الكوموند."
    use = daily_usage()
    mins = kv("minimums", {}) or {}
    sup = last_supplier()
    pr = prices()
    age = max(0, (now_local() - d).days)
    lines = []
    for n, q in stock.items():
        u = use.get(n, 0)
        left = q - u * age  # التقدير ديال دابا
        target = max(mins.get(n, 0), u * (days_cover + 1))
        need = target - left
        if need > 0 and (u > 0 or n in mins):
            s = sup.get(n) or "Sans fournisseur"
            if supplier and norm(supplier) not in norm(s):
                continue
            lines.append({"supplier": s, "item": n, "stock": q, "per_day": round(u, 1),
                          "qty": math.ceil(need), "price": price_for(n, pr)})
    if not lines:
        return None, f"✅ ما خاصك تطلب والو باش تكفيك {days_cover} يام (على حساب الإنفونتير ديال {d:%d/%m})."
    lines.sort(key=lambda x: (x["supplier"], x["item"]))
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Bon de commande"
    ws.append([f"BON DE COMMANDE — LM DARB — {now_local():%d/%m/%Y}"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([f"Couverture: {days_cover} jours · Inventaire du {d:%d/%m/%Y}"])
    ws.append([])
    cols = ["Fournisseur", "Article", "Stock", "Conso/jour", "À commander", "Prix unit.", "Total (DH)"]
    ws.append(cols)
    for c in ws[4]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="111827")
    grand = 0
    for l in lines:
        tot = l["qty"] * l["price"] if l["price"] else None
        grand += tot or 0
        ws.append([l["supplier"], l["item"], l["stock"], l["per_day"], l["qty"], l["price"], tot])
    if grand:
        ws.append([])
        ws.append(["", "", "", "", "", "TOTAL", round(grand, 2)])
        ws.cell(ws.max_row, 7).font = Font(bold=True)
    for col, w in zip("ABCDEFG", (22, 30, 10, 12, 13, 11, 12)):
        ws.column_dimensions[col].width = w
    out = io.BytesIO()
    wb.save(out)
    text = [f"🛒 بون كوموند ({days_cover} يام):"]
    cur = None
    for l in lines:
        if l["supplier"] != cur:
            cur = l["supplier"]
            text.append(f"\n🏪 {cur}")
        text.append(f"- {l['item']}: {l['qty']} (باقي {fmt(l['stock'])}، ≈{fmt(l['per_day'])}/نهار)")
    if grand:
        text.append(f"\n💰 ≈ {fmt(round(grand))} DH")
    return out.getvalue(), "\n".join(text)


def order_tool(ch, inp):
    data, text = build_order(inp.get("days") or 3, inp.get("supplier"))
    if data:
        ch.document(data, f"Bon_de_commande_{now_local():%d_%m}.xlsx")
    return text + ("\n\n(الفيشي تصيفط للمستعمل)" if data else "")


ORDER_TOOL = {
    "name": "purchase_order",
    "description": ("كيصاوب بون كوموند (فيشي Excel) على حساب الاستهلاك والحد الأدنى والستوك، مقسم على الفورنيسورات. "
                    "استعملو ملي يقول «شنو نطلب»، «دير ليا كوموند»، «bon de commande»."),
    "input_schema": {"type": "object", "properties": {
        "days": {"type": "integer", "description": "شحال من نهار خاص الكوموند تكفي (الافتراضي 3)"},
        "supplier": {"type": "string", "description": "غير فورنيسور واحد (اختياري)"}}},
}


# ---------- تقرير الصباح + التذكير ----------
def report_settings():
    # الأدمين (تيليغرام) مشترك من الأول، والتذكير مع 3 ديال الليل (الإنفونتير كيتدار من بعد ما يسد المطعم)
    admins = [{"kind": "tg", "id": int(i)} for i in LANG_ADMINS if i.isdigit()]
    s = {"report_hour": 8, "remind_hour": 3, "subs": admins}
    s.update(kv("report_settings", {}) or {})
    return s


def chat_from_sub(sub):
    if sub.get("kind") == "tg":
        return LangChat(TelegramChat(sub["id"]))
    if sub.get("kind") == "bird":
        return LangChat(BirdChat(sub["id"]))
    return None


def sub_of(ch):
    inner = getattr(ch, "inner", ch)
    if isinstance(inner, TelegramChat):
        return {"kind": "tg", "id": inner.chat_id}
    if isinstance(inner, BirdChat):
        return {"kind": "bird", "id": inner.to}
    return None


def build_report():
    d, stock = last_inventory()
    if not stock:
        return "☀️ صباح الخير! ما عندي حتى إنفونتير محفوظ. صيفط تصويرة الورقة باش نبداو."
    out = [f"☀️ صباح الخير! تقرير LM DARB — {now_local():%d/%m}",
           f"📋 آخر إنفونتير: {d:%d/%m}" + ("" if (now_local() - d).days <= 1 else f" ⚠️ ({(now_local() - d).days} يام هادي)")]
    mins = kv("minimums", {}) or {}
    low = [(n, stock[n], m) for n, m in mins.items() if n in stock and stock[n] < m]
    if low:
        out.append("\n🔴 تحت الحد الأدنى:")
        out += [f"- {n}: {fmt(p)} (الحد {fmt(m)})" for n, p, m in low]
    use = daily_usage()
    soon = sorted(((stock[n] / u, n) for n, u in use.items() if n in stock and u > 0 and stock[n] / u < 2))
    if soon:
        out.append("\n⏳ غادي تسالي قريب:")
        out += [f"- {n}: كافية ≈ {fmt(round(r, 1))} نهار" for r, n in soon[:10]]
    exp = expiry_alerts(1)
    if exp:
        out.append("\n📅 الصلاحية:")
        out += exp
    invs = _inventories()
    if len(invs) >= 2:
        (d1, m1), (d2, m2) = invs[-2], invs[-1]
        e = _entries_between(d1, d2, list(m1))
        top = sorted(((m1[n] + e.get(n, 0) - m2[n], n) for n in m1 if n in m2), reverse=True)[:5]
        top = [(u, n) for u, n in top if u > 0]
        if top:
            out.append(f"\n📊 أكثر حاجة تصرفات ({d1:%d/%m} → {d2:%d/%m}):")
            out += [f"- {n}: {fmt(u)}" for u, n in top]
    from datetime import timedelta
    lost = losses_between(datetime.combine(now_local().date(), datetime.min.time()) - timedelta(days=1), now_local())
    if lost:
        out.append("\n🗑️ الخسارة من البارح: " + "، ".join(f"{n} × {fmt(q)}" for n, q in lost.items()))
    _, order_text = build_order(3)
    if order_text and order_text.startswith("🛒"):
        n_lines = order_text.count("\n- ")
        out.append(f"\n🛒 خاصك تطلب {n_lines} سلعة. قول ليا «دير الكوموند» باش نعطيك الفيشي.")
    return "\n".join(out)


def report_tool(ch, inp):
    s = report_settings()
    action = inp.get("action", "show")
    me = sub_of(ch)
    if action == "subscribe" and me:
        if me not in s["subs"]:
            s["subs"].append(me)
    elif action == "unsubscribe" and me:
        s["subs"] = [x for x in s["subs"] if x != me]
    elif action == "set_hours":
        for k in ("report_hour", "remind_hour"):
            if inp.get(k) is not None:
                s[k] = int(inp[k]) % 24
    elif action == "now":
        return build_report()
    kv_put("report_settings", s)
    on = me in s["subs"]
    return (f"{'✅ مشترك' if on else '❌ ماشي مشترك'} فتقرير الصباح.\n"
            f"⏰ التقرير: {s['report_hour']:02d}:00 · تذكير الإنفونتير: {s['remind_hour']:02d}:00 (بتوقيت المغرب)"
            + ("\n⚠️ فالواتساب، التقرير كيوصل غير إلا كنتي هضرتي مع البوت فآخر 24 ساعة (قانون ديال WhatsApp). تيليغرام ديما كيوصل."
               if me and me.get("kind") == "bird" else ""))


REPORT_TOOL = {
    "name": "morning_report",
    "description": ("تقرير الصباح الأوتوماتيكي + تذكير الإنفونتير. subscribe/unsubscribe (هاد الشات)، "
                    "set_hours (report_hour, remind_hour بالساعة ديال المغرب)، show (الإعدادات)، now (التقرير دابا)."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["subscribe", "unsubscribe", "set_hours", "show", "now"]},
        "report_hour": {"type": "integer"}, "remind_hour": {"type": "integer"}}, "required": ["action"]},
}


def _scheduler_tick():
    s = report_settings()
    if not s["subs"]:
        return
    t = now_local()
    today = f"{t:%Y-%m-%d}"
    if t.hour == s["report_hour"] and kv("report_sent") != today:
        kv_put("report_sent", today)
        text = build_report()
        for sub in s["subs"]:
            ch = chat_from_sub(sub)
            if ch:
                safely(ch, lambda c: c.text(text))
        log_event("morning report sent")
    if t.hour == s["remind_hour"] and kv("remind_sent") != today:
        kv_put("remind_sent", today)
        last_saved = latest_inventory_saved()
        if not last_saved or (t - last_saved).total_seconds() > 20 * 3600:
            for sub in s["subs"]:
                ch = chat_from_sub(sub)
                if ch:
                    safely(ch, lambda c: c.text("⏰ ما صيفطتيش الإنفونتير ديال اليوم. صيفط تصويرة الورقة ملي تكمل 📋"))
            log_event("inventory reminder sent")


def latest_inventory_saved():
    """الوقت اللي تسجل فيه آخر إنفونتير (ماشي التاريخ ديال الورقة)."""
    try:
        invs = db.recent_inventories(1)
        if invs:
            created = invs[0][2]
            return datetime.strptime(str(created)[:19], "%Y-%m-%d %H:%M:%S") if created else _d(invs[0][1])
    except Exception:  # noqa: BLE001
        app.logger.exception("latest_inventory_saved")
    d, _ = last_inventory()
    return d


def _scheduler():
    while True:
        threading.Event().wait(60)
        try:
            _scheduler_tick()
        except Exception:  # noqa: BLE001
            app.logger.exception("scheduler")


if os.environ.get("SCHEDULER", "1") != "0":
    threading.Timer(15, lambda: threading.Thread(target=_scheduler, daemon=True).start()).start()


# ---------- الجواب بالصوت ----------
ELEVENLABS_API_KEY = os.environ.get("ELEVENLABS_API_KEY", "")


def tts(text):
    """الكتابة -> صوت OGG/Opus (فوكال). OPENAI_API_KEY ولا ELEVENLABS_API_KEY."""
    text = re.sub(r"[*_`#>]", "", text)[:1500]
    if OPENAI_API_KEY:
        r = requests.post("https://api.openai.com/v1/audio/speech",
                          headers={"Authorization": f"Bearer {OPENAI_API_KEY}"},
                          json={"model": os.environ.get("TTS_MODEL", "gpt-4o-mini-tts"), "voice": "alloy",
                                "input": text, "response_format": "opus",
                                "instructions": "Speak in Moroccan Darija when the text is Darija; natural, friendly, quick."},
                          timeout=90)
        r.raise_for_status()
        return r.content
    if ELEVENLABS_API_KEY:
        vid = os.environ.get("ELEVENLABS_VOICE_ID", "EXAVITQu4vr4xnSDxMaL")
        r = requests.post(f"https://api.elevenlabs.io/v1/text-to-speech/{vid}",
                          params={"output_format": "opus_48000_64"},
                          headers={"xi-api-key": ELEVENLABS_API_KEY},
                          json={"text": text, "model_id": "eleven_multilingual_v2"}, timeout=90)
        r.raise_for_status()
        return r.content
    return None


def _tg_voice(self, data):
    r = requests.post(f"{TG_API}/sendVoice", data={"chat_id": self.chat_id},
                      files={"voice": ("reply.ogg", data, "audio/ogg")}, timeout=60)
    log_event(f"send voice {r.status_code}")


TelegramChat.voice = _tg_voice


def _bird_voice(self, data):
    tok = base64.urlsafe_b64encode(os.urandom(18)).decode().rstrip("=")
    _bird_files[tok] = (data, "reply.ogg", datetime.now().timestamp() + 3600)
    bird_send(self.to, {"audio": {"url": f"{PUBLIC_URL}/f/{tok}/reply.ogg", "voice": True}})


BirdChat.voice = _bird_voice


def voice_reply(ch, text):
    if not getattr(ch, "wants_voice", False) or not hasattr(ch, "voice"):
        return
    try:
        audio = tts(text)
        if audio:
            ch.voice(audio)
    except Exception:  # noqa: BLE001
        app.logger.exception("tts")


# ---------- الداشبورد ----------
DASH_HTML = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>LM DARB · Dashboard</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>body{margin:0;font-family:system-ui,sans-serif;background:#f6f7f9;color:#1d2433}
header{background:#111827;color:#fff;padding:18px 20px}header h1{margin:0;font-size:1.3rem}
main{max-width:1100px;margin:auto;padding:16px;display:grid;gap:16px;grid-template-columns:repeat(auto-fit,minmax(320px,1fr))}
.card{background:#fff;border-radius:12px;padding:16px;box-shadow:0 1px 3px rgba(0,0,0,.08)}
.kpi{font-size:1.8rem;font-weight:700}.muted{color:#6b7280;font-size:.85rem}
table{width:100%;border-collapse:collapse;font-size:.9rem}td,th{padding:5px;border-bottom:1px solid #eee;text-align:left}
.red{color:#b91c1c}</style></head><body>
<header><h1>LM DARB · Dashboard</h1><div class="muted" style="color:#cbd5e1">__UPDATED__</div></header>
<main>
<div class="card"><div class="muted">Valeur du stock</div><div class="kpi">__VALUE__</div><div class="muted">Inventaire du __INVDATE__</div></div>
<div class="card"><div class="muted">Pertes (30 jours)</div><div class="kpi">__LOSSES__</div></div>
<div class="card"><div class="muted">Sous le minimum</div><div class="kpi red">__LOWN__</div><div>__LOWLIST__</div></div>
<div class="card" style="grid-column:1/-1"><h3>Consommation moyenne / jour (top 15)</h3><canvas id="c1" height="110"></canvas></div>
<div class="card" style="grid-column:1/-1"><h3>Évolution du stock (top 6)</h3><canvas id="c2" height="110"></canvas></div>
<div class="card" style="grid-column:1/-1"><h3>Stock actuel</h3>__TABLE__</div>
</main>
<script>const D=__DATA__;
new Chart(c1,{type:'bar',data:{labels:D.use.map(x=>x[0]),datasets:[{label:'/jour',data:D.use.map(x=>x[1]),backgroundColor:'#2563eb'}]},options:{indexAxis:'y',plugins:{legend:{display:false}}}});
new Chart(c2,{type:'line',data:{labels:D.dates,datasets:D.series.map(s=>({label:s.name,data:s.data,tension:.25}))}});
</script></body></html>"""


@app.get("/dash")
@admin_only
def dashboard():
    import html as _h
    d, stock = last_inventory()
    pr = prices()
    value = sum(q * (price_for(n, pr) or 0) for n, q in stock.items())
    use = sorted(daily_usage().items(), key=lambda x: -x[1])[:15]
    invs = _inventories()[-20:]
    top = [n for n, _ in use[:6]]
    series = [{"name": n, "data": [m.get(n) for _, m in invs]} for n in top]
    mins = kv("minimums", {}) or {}
    low = [n for n, m in mins.items() if n in stock and stock[n] < m]
    since = now_local().toordinal() - 30
    lost = sum((to_num(l["qty"]) or 0) * (price_for(l["item"], pr) or 0) for l in losses()
               if (_d(l.get("date")) or now_local()).toordinal() >= since)
    rows = "".join(f"<tr><td>{_h.escape(n)}</td><td>{fmt(q)}</td><td>{fmt(round(dict(use).get(n, daily_usage().get(n, 0)), 1))}</td>"
                   f"<td class='{'red' if n in low else ''}'>{fmt(mins[n]) if n in mins else ''}</td></tr>"
                   for n, q in sorted(stock.items()))
    table = f"<table><tr><th>Article</th><th>Stock</th><th>Conso/j</th><th>Min</th></tr>{rows}</table>"
    data = {"use": [[n, round(u, 1)] for n, u in use], "dates": [f"{x:%d/%m}" for x, _ in invs], "series": series}
    return (DASH_HTML.replace("__UPDATED__", f"{now_local():%d/%m/%Y %H:%M}")
            .replace("__VALUE__", f"{fmt(round(value))} DH" if value else "—")
            .replace("__INVDATE__", f"{d:%d/%m/%Y}" if d else "—")
            .replace("__LOSSES__", f"{fmt(round(lost))} DH" if lost else "0")
            .replace("__LOWN__", str(len(low))).replace("__LOWLIST__", _h.escape("، ".join(low)))
            .replace("__TABLE__", table).replace("__DATA__", json.dumps(data, ensure_ascii=False)))


# ---------- المكالمات (ElevenLabs Agent فالواتساب): الأجنت كيسول البوت هنا ----------
def agent_secret():
    return os.environ.get("AGENT_SECRET") or (
        hashlib.sha256(f"agent:{ADMIN_KEY}".encode()).hexdigest()[:32] if ADMIN_KEY else "")


class CaptureChat:
    def __init__(self, key):
        self.key = key
        self.out = []

    def text(self, body):
        self.out.append(body)

    def typing(self):
        pass

    def document(self, data, filename):
        self.out.append(f"(الفيشي {filename} واجد، يقدر يطلبو فالواتساب ولا تيليغرام)")

    def button(self, body, label, url):
        self.out.append(body)


VOICE_RULES = ("\n\nمهم: هاد الجواب غادي يتقرا بالصوت فمكالمة. جاوب قصير بزاف (جملة ولا جوج)، "
               "بلا لائحات، بلا رموز، بلا إيموجي، والأرقام بالحروف إلا كانو صغار.")


@app.post("/agent/ask")
def agent_ask():
    sec = agent_secret()
    if not sec or not hmac.compare_digest(request.headers.get("X-Agent-Secret", ""), sec):
        return {"error": "forbidden"}, 403
    body = request.get_json(silent=True) or {}
    q = (body.get("question") or "").strip()
    if not q:
        return {"answer": "شنو بغيتي تعرف؟"}
    ch = CaptureChat("call" + re.sub(r"\W", "", str(body.get("caller") or "agent"))[:30])
    log_event(f"agent ask {q[:60]!r}")
    try:
        with _chat_lock(ch.key):
            _on_chat(ch, q + VOICE_RULES)
    except Exception as e:  # noqa: BLE001
        app.logger.exception("agent ask")
        return {"answer": f"وقع مشكل: {e}"}
    return {"answer": "\n".join(ch.out)[:2000]}


# ---------- تاريخ الصلاحية (DLC) ----------
def expiries():
    return list(kv("expiry", []) or [])


def expiry_tool(inp):
    action = inp.get("action", "add")
    ex = expiries()
    if action == "add":
        d = _d(inp.get("date"))
        if not inp.get("item") or not d:
            return "خاص السلعة والتاريخ (DD/MM/YYYY)."
        _, stock = last_inventory()
        name = match_name(inp["item"], list(stock)) or inp["item"]
        ex.append({"item": name, "date": f"{d:%d/%m/%Y}", "qty": inp.get("qty"), "note": inp.get("note") or ""})
        ex.sort(key=lambda x: _d(x["date"]) or datetime.max)
        kv_put("expiry", ex[-300:])
        left = (d.date() - now_local().date()).days
        return f"✅ تسجل: {name} كتسالي {d:%d/%m/%Y} (باقي {left} يوم). غادي نفكرك نهار قبل."
    if action == "remove":
        i = (inp.get("number") or 0) - 1
        if not 0 <= i < len(ex):
            return "رقم غالط."
        x = ex.pop(i)
        kv_put("expiry", ex)
        return f"تحيد: {x['item']} ({x['date']})"
    if not ex:
        return "ما كاين حتى تاريخ صلاحية مسجل."
    today = now_local().date()
    out = ["📅 تواريخ الصلاحية:"]
    for i, x in enumerate(ex, 1):
        d = _d(x["date"])
        left = (d.date() - today).days if d else None
        tag = "❌ فاتت" if left is not None and left < 0 else ("🔴 اليوم" if left == 0 else ("🟠 غدا" if left == 1 else f"{left} يوم"))
        out.append(f"{i}. {x['item']}" + (f" × {fmt(to_num(x['qty']))}" if to_num(x.get("qty")) else "")
                   + f" — {x['date']} ({tag})")
    return "\n".join(out)


def expiry_alerts(days=1):
    today = now_local().date()
    out = []
    for x in expiries():
        d = _d(x["date"])
        if d and (d.date() - today).days <= days:
            left = (d.date() - today).days
            out.append(f"- {x['item']}: " + ("فاتت ❌" if left < 0 else "اليوم 🔴" if left == 0 else "غدا 🟠"))
    return out


EXPIRY_TOOL = {
    "name": "manage_expiry",
    "description": ("تاريخ الصلاحية (DLC / péremption). add: سجل سلعة وتاريخ (item, date DD/MM/YYYY, qty اختياري)، "
                    "list: عرض الكل، remove: حيد بالرقم (ملي تسالي ولا تستعملات). البوت كيفكر نهار قبل فتقرير الصباح."),
    "input_schema": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["add", "list", "remove"]},
        "item": {"type": "string"}, "date": {"type": "string"}, "qty": {"type": "number"},
        "note": {"type": "string"}, "number": {"type": "integer"}}, "required": ["action"]},
}


# ---------- صفحة فيسبوك: نشر، Messenger، كومونطيرات ----------
FB_PAGE_ID = os.environ.get("FB_PAGE_ID", "")
FB_PAGE_TOKEN = os.environ.get("FB_PAGE_TOKEN", "")
FB_VERIFY_TOKEN = os.environ.get("FB_VERIFY_TOKEN", "")
FB_APP_SECRET = os.environ.get("FB_APP_SECRET", "")
_last_photo = {}  # chat key -> (bytes, mime): آخر تصويرة باش تتنشر


def fb_on():
    return bool(FB_PAGE_ID and FB_PAGE_TOKEN)


def fb_settings():
    s = {"auto_messages": True, "auto_comments": True, "info": ""}
    s.update(kv("fb_settings", {}) or {})
    return s


def fb_api(method, path, **kw):
    params = kw.pop("params", {}) or {}
    params["access_token"] = FB_PAGE_TOKEN
    r = requests.request(method, f"{GRAPH}/{path}", params=params, timeout=60, **kw)
    log_event(f"fb {method} {path.split('?')[0]} {r.status_code} {'' if r.ok else r.text[:200]}")
    r.raise_for_status()
    return r.json()


def fb_post_tool(ch, inp):
    if not fb_on():
        return "❌ الصفحة ما مربوطاش (ناقص FB_PAGE_ID و FB_PAGE_TOKEN فـ Render)."
    text = (inp.get("message") or "").strip()
    src = inp.get("image", "none")
    when = None
    if inp.get("schedule"):
        try:
            when = datetime.strptime(inp["schedule"], "%d/%m/%Y %H:%M").replace(tzinfo=TZ)
        except ValueError:
            return "التوقيت خاصو يكون DD/MM/YYYY HH:MM."
        if (when.timestamp() - datetime.now(TZ).timestamp()) < 11 * 60:
            return "فيسبوك كيقبل البرمجة غير من 10 دقايق للفوق. ولا نشر دابا."
    extra = {"published": "false", "scheduled_publish_time": str(int(when.timestamp()))} if when else {}
    img = None
    if src == "last_photo":
        img = _last_photo.get(ch.key)
        if not img:
            return "ما لقيتش تصويرة. صيفط التصويرة اللي بغيتي تنشر عاد قول ليا ننشرها."
    elif src == "generate":
        img = (gen_image(inp.get("image_prompt") or text, "square"), "image/png")
    if img:
        res = fb_api("POST", f"{FB_PAGE_ID}/photos", data={"caption": text, **extra},
                     files={"source": ("post.jpg", img[0], img[1])})
    else:
        if not text:
            return "خاص الكتابة ديال البوست."
        res = fb_api("POST", f"{FB_PAGE_ID}/feed", data={"message": text, **extra})
    pid = res.get("post_id") or res.get("id")
    return (f"✅ {'تبرمج للنشر ' + inp['schedule'] if when else 'تنشر'} فالصفحة (id {pid})."
            + ("" if when else f"\nhttps://facebook.com/{pid}"))


FB_POST_TOOL = {
    "name": "facebook_post",
    "description": ("كينشر بوست فصفحة الفيسبوك. اكتب message مزيان (بلغة المستعمل ولا كيف طلب، مع إيموجي خفاف). "
                    "image: last_photo (آخر تصويرة صيفطها المستعمل)، generate (تصويرة جديدة بـ image_prompt بالإنجليزية)، ولا none. "
                    "schedule: DD/MM/YYYY HH:MM إلا بغا يبرمجو. قبل ما تنشر، وري للمستعمل النص وتسنى الموافقة ديالو، إلا قال «نشر دغيا»."),
    "input_schema": {"type": "object", "properties": {
        "message": {"type": "string"}, "image": {"type": "string", "enum": ["last_photo", "generate", "none"]},
        "image_prompt": {"type": "string"}, "schedule": {"type": "string"}}, "required": ["message"]},
}


def fb_settings_tool(inp):
    s = fb_settings()
    for k in ("auto_messages", "auto_comments"):
        if inp.get(k) is not None:
            s[k] = bool(inp[k])
    if inp.get("info") is not None:
        s["info"] = inp["info"] if inp.get("replace_info") else (s["info"] + "\n" + inp["info"]).strip()
    kv_put("fb_settings", s)
    return (f"📘 الصفحة: {'✅ مربوطة' if fb_on() else '❌ ما مربوطاش'}\n"
            f"💬 جواب Messenger أوتوماتيكي: {'✅' if s['auto_messages'] else '❌'}\n"
            f"🗨️ جواب الكومونطيرات: {'✅' if s['auto_comments'] else '❌'}\n"
            f"ℹ️ المعلومات اللي كيجاوب منها:\n{s['info'] or '(خاويين: زيد الأوقات، العنوان، التيليفون، المنيو...)'}")


FB_SETTINGS_TOOL = {
    "name": "facebook_settings",
    "description": ("إعدادات صفحة الفيسبوك: تشعل/تطفي الجواب الأوتوماتيكي (auto_messages, auto_comments)، "
                    "وتزيد المعلومات اللي البوت كيجاوب منها الكليان (info: الأوقات، العنوان، التيليفون، المنيو، الأثمنة، الريزيرفاسيون). "
                    "replace_info=true باش تبدل كلشي. بلا حتى حاجة كيعرض الإعدادات."),
    "input_schema": {"type": "object", "properties": {
        "auto_messages": {"type": "boolean"}, "auto_comments": {"type": "boolean"},
        "info": {"type": "string"}, "replace_info": {"type": "boolean"}}},
}


def fb_answer(kind, text, name=""):
    """جواب الكليان من المعلومات ديال الصفحة غير. None = خاص بنادم يجاوب."""
    info = fb_settings()["info"]
    r = claude.messages.create(model=CHAT_MODEL, max_tokens=400, system=(
        "نتا كتجاوب باسم صفحة فيسبوك ديال مطعم، على " + ("ميساج فـ Messenger" if kind == "message" else "كومونطير تحت بوست")
        + ". جاوب بنفس اللغة ديال الكليان (دارجة، فرنسية، عربية...)، قصير، دريف ومرحب.\n"
        "جاوب غير من هاد المعلومات، وما تخترع والو (لا أثمنة، لا أوقات، لا وعود):\n" + (info or "(ما كاين حتى معلومة)")
        + "\n\nإلا السؤال ما عندوش الجواب فالمعلومات، ولا شكاية، ولا طلب خاص (ريزيرفاسيون، مشكل، فلوس)، "
        "جاوب غير بـ: HUMAN\nإلا كان كومونطير عادي (مزيان، شكرا، إيموجي)، جاوب بشكر قصير."),
        messages=[{"role": "user", "content": f"{name}: {text}" if name else text}])
    out = "".join(b.text for b in r.content if b.type == "text").strip()
    return None if not out or out.startswith("HUMAN") else out


def notify_admins(text):
    for sub in report_settings()["subs"]:
        ch = chat_from_sub(sub)
        if ch:
            try:
                getattr(ch, "native_text", ch.text)(text)
            except Exception:  # noqa: BLE001
                pass


def fb_handle_message(ev):
    psid = ev.get("sender", {}).get("id")
    text = (ev.get("message") or {}).get("text") or ""
    if not psid or psid == FB_PAGE_ID or (ev.get("message") or {}).get("is_echo") or not text:
        return
    if not fb_settings()["auto_messages"]:
        notify_admins(f"💬 ميساج جديد فالصفحة: {text[:300]}")
        return
    ans = fb_answer("message", text)
    if ans is None:
        ans = "شكرا على الميساج ديالك 🙏 غادي يجاوبك واحد من الفريق ديالنا قريب."
        notify_admins(f"💬 كليان فـ Messenger محتاج جواب ديالك:\n«{text[:400]}»")
    fb_api("POST", "me/messages", json={"recipient": {"id": psid}, "messaging_type": "RESPONSE",
                                         "message": {"text": ans[:1900]}})


def fb_handle_comment(v):
    if v.get("item") != "comment" or v.get("verb") != "add":
        return
    frm = v.get("from") or {}
    if frm.get("id") == FB_PAGE_ID or not v.get("message"):
        return
    if not fb_settings()["auto_comments"]:
        return
    ans = fb_answer("comment", v["message"], frm.get("name", ""))
    if ans is None:
        notify_admins(f"🗨️ كومونطير محتاج جواب ديالك ({frm.get('name', '')}):\n«{v['message'][:400]}»")
        return
    fb_api("POST", f"{v['comment_id']}/comments", data={"message": ans[:1500]})


@app.get("/fb")
def fb_verify():
    if FB_VERIFY_TOKEN and request.args.get("hub.verify_token") == FB_VERIFY_TOKEN:
        return request.args.get("hub.challenge", ""), 200
    return "forbidden", 403


@app.post("/fb")
def fb_incoming():
    raw = request.get_data()
    if FB_APP_SECRET:
        want = "sha256=" + hmac.new(FB_APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(want, request.headers.get("X-Hub-Signature-256", "")):
            log_event("fb REJECTED (signature)")
            return "forbidden", 403
    body = json.loads(raw or b"{}")
    for e in body.get("entry", []):
        for ev in e.get("messaging", []):
            mid = (ev.get("message") or {}).get("mid", "")
            with _lock:
                if mid and mid in _seen_ids:
                    continue
                _seen_ids.add(mid)
            threading.Thread(target=lambda ev=ev: _fb_safe(fb_handle_message, ev), daemon=True).start()
        for c in e.get("changes", []):
            if c.get("field") == "feed":
                cid = (c.get("value") or {}).get("comment_id", "")
                with _lock:
                    if cid and cid in _seen_ids:
                        continue
                    _seen_ids.add(cid)
                threading.Thread(target=lambda v=c.get("value") or {}: _fb_safe(fb_handle_comment, v), daemon=True).start()
    return "ok", 200


def _fb_safe(fn, arg):
    try:
        fn(arg)
    except Exception:  # noqa: BLE001
        app.logger.exception("fb")


@app.get("/fb/setup")
@admin_only
def fb_setup():
    """كيشترك الصفحة فالويبهوك (messages + feed)."""
    if not fb_on():
        return "ناقص FB_PAGE_ID و FB_PAGE_TOKEN فـ Render", 400
    try:
        r = fb_api("POST", f"{FB_PAGE_ID}/subscribed_apps",
                   params={"subscribed_fields": "messages,feed"})
        me = fb_api("GET", FB_PAGE_ID, params={"fields": "name,fan_count"})
        return {"subscribe": r, "page": me}
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}, 500


def dash_link():
    return f"{PUBLIC_URL}/dash?key={ADMIN_KEY}" if ADMIN_KEY else "(ناقص ADMIN_KEY فـ Render)"


# Render الفابور كيعس السيرفر من بعد 15 دقيقة بلا زيارات، وكياخد ~50 ثانية باش يفيق.
# كنزورو راسنا كل 10 دقايق باش يبقى فايق (750 ساعة فابور فالشهر كيكفيو لسيرفيس واحد).
KEEP_AWAKE = os.environ.get("KEEP_AWAKE", "1") != "0"


def _keep_awake():
    while True:
        threading.Event().wait(600)
        try:
            requests.get(f"{PUBLIC_URL}/health", timeout=30)
        except Exception:  # noqa: BLE001
            pass


if KEEP_AWAKE and PUBLIC_URL:
    threading.Timer(10, lambda: threading.Thread(target=_keep_awake, daemon=True).start()).start()

if TELEGRAM_TOKEN and PUBLIC_URL:
    # كنبداو من بعد 5 ثواني باش ما نخدموش ثريد وسط الـ import ديال الموديل
    threading.Timer(5, _auto_webhook).start()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))


CHAT_TOOLS = [DELETE_TOOL, RULE_TOOL, LESSON_TOOL, FIX_INVENTORY_TOOL, TRANSFER_TOOL, MANAGE_TRANSFERS_TOOL, MIN_TOOL, CONSUMPTION_TOOL,
              READ_EXCEL_TOOL, EDIT_EXCEL_TOOL, UNDO_EXCEL_TOOL, IMAGE_TOOL,
              VALUE_TOOL, LOSS_TOOL, ORDER_TOOL, REPORT_TOOL, SEND_FILE_TOOL, EXPIRY_TOOL,
              FB_POST_TOOL, FB_SETTINGS_TOOL]
