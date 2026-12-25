"""
RedBall Store bot (واتساب فقط): الطلبات ديال المتجر والدعم المميز ديال BM Recovery.

  - shop.py: الطلبات من redball.si، الموافقة ديال الأدمين، والروابط ديال التحميل (كل رابط مرة وحدة).
  - bm_skill.py: المساعد ديال الكليان اللي شراو الباك 2، والفريق (handoff + /bm_reply).
الأدمين (اللي كيتوصلو بالطلبات وكيوافقو): BM_TEAM_IDS (wa:النمرة)، ولا ADMIN_WA إلا كان خاوي.
واتساب ما كيخليش البوت يكتب لشي واحد ما كتب ليه فـ 24 ساعة: الميساج كيتحفظ (outbox) وكيوصل ملي يكتب.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
import traceback
from datetime import datetime

import anthropic
import requests
from flask import Flask, request

import bm_skill
import db
import shop

# ---------- الإعدادات (كتحطّهم فـ Environment ديال Render) ----------
# ---------- الإعدادات (كتحطّهم فـ Environment ديال Render) ----------
WHATSAPP_TOKEN = os.environ.get("WHATSAPP_TOKEN", "")

PHONE_NUMBER_ID = os.environ.get("PHONE_NUMBER_ID", "")

VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "")

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")  # قراية الصور والـ PDF (دقة)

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


PUBLIC_URL = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL", "")).rstrip("/")


GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}"


app = Flask(__name__)
claude = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY or "missing")
_seen_ids = set()
_started = datetime.now().strftime("%H:%M:%S")
_events = []  # آخر الأحداث (باش نعرفو فين كيحبس)

def log_event(txt):
    _events.append(f"{datetime.now():%H:%M:%S} {txt}")
    del _events[:-30]


_lock = threading.Lock()


# ---------- واتساب (Meta) ----------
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

    def choices(self, body, options):
        self.text(body)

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


class SendError(RuntimeError):
    """Bird رفض الميساج (ماشي مشكل 24 ساعة)."""


class WindowClosed(RuntimeError):
    """واتساب ما كيخليش البوت يكتب لشي واحد ما كتب ليه حتى ميساج فـ 24 ساعة (Bird: 422 E15044)."""


def _closed(r):
    return r is not None and getattr(r, "status_code", 0) == 422 and "E15044" in (getattr(r, "text", "") or "")


class BirdChat:
    def __init__(self, to, mid=""):
        self.to = to
        self.mid = mid
        self.key = f"wa{str(to).lstrip('+')}"

    def typing(self):
        bird_read(self.mid)

    def text(self, body):
        for i in range(0, len(body), 4000):
            r = bird_send(self.to, {"text": {"body": body[i:i + 4000]}})
            if _closed(r):
                raise WindowClosed(self.to)
            if not getattr(r, "ok", True):
                raise SendError(f"Bird {r.status_code}: {(r.text or '')[:150]}")

    def choices(self, body, options):
        """ميساج فيه حتى 3 بوطونات: options = [(slug, العنوان)]. ملي يضغط، كيرجع الـ slug كميساج."""
        r = bird_send(self.to, {"interactive": {"type": "button", "body_text": body[:1024], "buttons": [
            {"type": "quick_reply", "quick_reply": {"slug": slug, "text": label[:20]}} for slug, label in options[:3]]}})
        if _closed(r):
            raise WindowClosed(self.to)
        if not getattr(r, "ok", True):
            self.text(body)  # البوطونات ما دازوش: النص بوحدو (فيه الكوموندات)

    def document(self, data, filename):
        tok = base64.urlsafe_b64encode(os.urandom(18)).decode().rstrip("=")
        now = datetime.now().timestamp()
        for k in [k for k, v in _bird_files.items() if v[2] < now]:
            _bird_files.pop(k, None)
        _bird_files[tok] = (data, filename, now + 3600)
        r = bird_send(self.to, {"document": {"url": f"{PUBLIC_URL}/f/{tok}/{filename}", "filename": filename}})
        if _closed(r):
            raise WindowClosed(self.to)
        if not r.ok:
            self.text(f"❌ تعذّر إرسال {filename}")
        return None

    def photo(self, data, caption=""):
        tok = base64.urlsafe_b64encode(os.urandom(18)).decode().rstrip("=")
        name = img_kind(data)[0]
        _bird_files[tok] = (data, name, datetime.now().timestamp() + 3600)
        r = bird_send(self.to, {"image": {"url": f"{PUBLIC_URL}/f/{tok}/{name}", "caption": caption[:1000]}})
        if _closed(r):
            raise WindowClosed(self.to)
        if not r.ok:
            self.text("❌ تعذّر إرسال الصورة")

    def button(self, body, label, url):
        r = bird_send(self.to, {"interactive": {"type": "cta_url", "body_text": body[:1024],
                                                "cta_url": {"text": label[:20], "url": url}}})
        if not r.ok:
            self.text(f"{body}\n\n{label}:\n{url}")


def img_kind(data):
    return ("image.jpg", "image/jpeg") if data[:3] == b"\xff\xd8\xff" else ("image.png", "image/png")


# ---------- الذاكرة (kv): الداتا بيز إلا كانت، ولا الرام ----------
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


# الأدمين الافتراضي فواتساب إلا ما كانش BM_TEAM_IDS: النمرة اللي كيتوصل فيها بالطلبات.
ADMIN_WA = [norm_phone(n) for n in re.split(r"[,;]+", os.environ.get("ADMIN_WA", "212708761238")) if n.strip()]
# حسابات واتساب ديال الأدمين اللي كيبانو بلا نمرة (BSUID بحال MA.123...): كيتعرفو كأدمين، والإشعارات كتمشي للنمرة.
ADMIN_ALIASES = {x.strip() for x in re.split(r"[,;]+", os.environ.get("ADMIN_ALIASES", "MA.29238830109118776")) if x.strip()}


OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")


GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")


def transcribe(data, filename="voice.ogg"):
    """الصوت -> كتابة. GROQ_API_KEY (فابور) ولا OPENAI_API_KEY."""
    hint = ("Darija marocaine mélangée avec du français et de l'anglais. Support de comptes publicitaires: "
            "Business Manager, compte publicitaire, Request review, Business Support Home, commande RedBall.")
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


# ---------- BM Recovery skill (bm_skill.py) ----------


# الفريق ديال BM: كيتوصل بالطلبات والكليان وكيجاوبهم. BM_TEAM_IDS = «wa:النمرة»، مفرقين بفاصلة.
# إلا كان خاوي: ADMIN_WA. هوما بوحدهم اللي عندهم الكوموندات. (أي «tg:...» قديم كيتجاهل: ما بقاش تيليغرام.)
BM_TEAM_IDS = [x.strip() for x in re.split(r"[,;]+", os.environ.get("BM_TEAM_IDS", "")) if x.strip()]


def bm_team_targets():
    wa = []
    for t in BM_TEAM_IDS:
        kind, _, to = t.partition(":")
        if not to:
            kind, to = "wa", kind
        if kind == "wa" and to:
            wa.append(f"wa:{norm_phone(to)}")
    return wa or [f"wa:{n}" for n in ADMIN_WA]


BM_ADMINS = {t.split(":", 1)[-1] for t in bm_team_targets()} | ADMIN_ALIASES


def _wa_chat(to):
    to = str(to)
    if BIRD_API_KEY:
        return BirdChat("+" + to if to.isdigit() else to)
    return WhatsAppChat(to.lstrip("+"))


def _bm_chat_for(target):
    to = target.partition(":")[2] or target
    if to in ADMIN_WA and kv("admin_to"):  # الأدمين: نكتبو ليه فين كتب آخر مرة (النمرة ولا اليوزر بلا نمرة)
        to = kv("admin_to")
    return _wa_chat(to)


# ---------- outbox: واتساب كيسد الشات من بعد 24 ساعة بلا ميساج من الشخص ----------
OUTBOX_MAX = 30
OUTBOX_MEDIA_MAX = 1_500_000


def _outbox_key(to):
    return f"outbox:{norm_phone(str(to).split(':', 1)[-1])}"


def outbox_add(to, text, media=None):
    item = {"t": text, "at": f"{datetime.now():%d/%m %H:%M}"}
    if media and len(media[0]) <= OUTBOX_MEDIA_MAX:
        item.update(m=base64.b64encode(media[0]).decode(), mime=media[1], fn=media[2])
    elif media:
        item["t"] += "\n📎 (كان معاه ملف كبير بزاف، طلبو من المرسل عاوتاني)"
    q = list(kv(_outbox_key(to), []) or [])
    q.append(item)
    kv_put(_outbox_key(to), q[-OUTBOX_MAX:])
    log_event(f"outbox +1 ...{str(to)[-4:]} ({len(q)})")


def _send_media(ch, media, caption):
    data, mime, fname = media
    if (mime or "").startswith("image/") or data[:3] == b"\xff\xd8\xff" or data[:4] == b"\x89PNG":
        ch.photo(data, caption)
    else:
        ch.document(data, fname or "fichier.pdf")


def outbox_flush(ch, ids, admin=False):
    """كيصيفط الميساجات اللي تحبسو حيت الشات كان مسدود. كيرجع شحال تصيفط."""
    done = 0
    for i in dict.fromkeys(x for x in ids if x):
        key = _outbox_key(i)
        q = list(kv(key, []) or [])
        if not q:
            continue
        if admin and not done:
            ch.text(f"📬 وصلو {len(q)} ميساج ملي كان الشات مسدود (واتساب كيسدو من بعد 24 ساعة بلا ميساج منك):")
        while q:
            it = q[0]
            ch.text((f"🕓 {it['at']}\n" if admin else "") + it["t"])
            if it.get("m"):
                _send_media(ch, (base64.b64decode(it["m"]), it.get("mime", ""), it.get("fn", "")), "📎 من الكليان")
            q.pop(0)
            kv_put(key, q)
            done += 1
    return done


ADMIN_PING_EVERY = int(os.environ.get("ADMIN_PING_MINUTES", "120") or 120) * 60


def admin_ping(target, text):
    """الشات مع الأدمين مسدود (24 ساعة): كنصيفطو ليه template ديال Bird باش يعرف بلي كاين شي حاجة كتسناه.
    الـ template كيجي من نمرة Bird، ماشي من نمرة البوت: الأدمين خاصو يكتب للبوت باش يوصلو الميساجات."""
    to = target.partition(":")[2] or target
    if not re.fullmatch(r"\d{8,15}", to or "") or not BIRD_API_KEY:
        return
    last = float(kv("admin_ping_at", 0) or 0)
    if time.time() - last < ADMIN_PING_EVERY:
        return
    kv_put("admin_ping_at", time.time())
    m = re.search(r"RB-[A-Z0-9]{4,10}", text or "")
    ref = f"{m.group(0)} (new order)" if m else "new message"
    bot = BIRD_FROM or "the bot"
    try:
        r = requests.post(f"{BIRD_API}/whatsapp/messages", headers=bird_headers(), timeout=30, json={
            "to": "+" + to, "template": {"slug": "bird_order_confirmation", "language": "en",
                                         "parameters": {"ref": ref, "amount": f"— open your chat with {bot} to read it"}}})
        log_event(f"admin ping {r.status_code} {'' if r.ok else r.text[:200]}")
    except Exception as e:  # noqa: BLE001
        log_event(f"admin ping error {type(e).__name__}")


def bm_notify_team(text, media=None, buttons=None):
    sent = 0
    for t in bm_team_targets():
        try:
            ch = _bm_chat_for(t)
            if buttons:  # السكرين هو الأول، والبوطونات تحتو باش تضغط ملي تشوفو
                if media:
                    _send_media(ch, media, "📎 من الكليان")
                ch.choices(text, buttons)
            else:
                ch.text(text)
                if media:
                    _send_media(ch, media, "📎 من الكليان")
            sent += 1
        except WindowClosed:
            outbox_add(t, text, media)  # كيوصل للأدمين ملي يكتب للبوت
            admin_ping(t, text)  # تنبيه بـ template (كيوصل حتى والشات مسدود)
            sent += 1
        except Exception:  # noqa: BLE001
            app.logger.exception("bm notify")
    if not sent:
        raise RuntimeError("ما كاين حتى واحد فالفريق توصل بالإشعار")


def bm_send_to_client(route, text):
    cls = {"WhatsAppChat": WhatsAppChat, "BirdChat": BirdChat}.get(route.get("cls"))
    if not cls or not route.get("to"):
        raise ValueError("route")
    try:
        cls(route["to"]).text(text)
    except WindowClosed:
        outbox_add(route["to"], text)  # كيوصل ملي الكليان يكتب
        return "queued"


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
            try:
                ch.text(f"❌ وقع مشكل: {type(e).__name__}: {str(e)[:250]}")
            except Exception:  # noqa: BLE001
                pass
            return True
        try:
            ch.text("❌ حدث خلل تقني بسيط. أعد المحاولة بعد قليل من فضلك.")
        except Exception:  # noqa: BLE001
            pass
        return True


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


bm_skill.configure(kv=kv, kv_put=kv_put, claude=claude, log=log_event, transcribe=transcribe,
                   notify_team=bm_notify_team, send_to_client=bm_send_to_client)
# روابط التحميل كيبانو بسمية السيت: redball.si/dl/... (ملف صغير فـ Hostinger كيدوزهم للبوت)
DL_BASE_URL = (os.environ.get("DL_BASE_URL") or "https://redball.si").rstrip("/")
shop.configure(public_url=DL_BASE_URL, log=log_event)

ADMIN_HELP = bm_skill.ADMIN_HELP + "\n\n" + shop.SHOP_HELP
BOT_WA = re.sub(r"\D", "", BIRD_FROM or "")


def handle_message(msg, chat_cls=None, dl=None):
    """واتساب (Meta ولا Bird): الأدمين كيدير الكوموندات، والباقي كليان ديال المتجر."""
    chat_cls = chat_cls or WhatsAppChat
    dl = dl or download_media
    phone, bsuid = msg.get("_phone", ""), msg.get("_bsuid", "")
    sender = phone or bsuid
    log_event(f"wa incoming from ...{phone[-4:]} bsuid={'yes' if bsuid else 'no'} type={msg.get('type')}")
    if not sender:
        log_event("wa incoming بلا رقم وبلا BSUID")
        return
    admin = bool({norm_phone(phone) if phone else "", bsuid} & BM_ADMINS)
    wa_ids = [f"wa:{norm_phone(phone)}" if phone else "", f"wa:{bsuid}" if bsuid else ""]
    ch = chat_cls(sender)
    if admin and kv("admin_to") != sender:
        kv_put("admin_to", sender)
    flushed = 0
    try:  # الشات تحل دابا: نصيفطو اللي كان محبوس
        flushed = outbox_flush(ch, wa_ids + ([f"wa:{n}" for n in ADMIN_WA] if admin else []), admin=admin)
    except Exception:  # noqa: BLE001
        app.logger.exception("outbox flush")
    if bm_route(ch, wa_ids, admin, bm_input_wa(msg, dl), admin=admin):
        return
    if admin and not flushed:
        ch.text(ADMIN_HELP)


# ---------- Webhooks ----------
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
        b = ir.get("button") or ir.get("list_row") or ir.get("list") or {}
        msg.update(type="text", text={"body": b.get("slug") or b.get("text", "")})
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


@app.get("/status")
@admin_only
def status():
    frames = sys._current_frames()
    return {"started": _started, "events": _events,
            "busy": {t.name: traceback.format_stack(frames[t.ident])[-4:]
                     for t in threading.enumerate() if t is not threading.main_thread() and t.ident in frames
                     and t.name.startswith("Thread-")}}


PRIVACY_HTML = """<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Ad Spy - Politique de confidentialité</title>
<meta property="og:title" content="Ad Spy - Politique de confidentialité">
<meta property="og:type" content="website">
<meta property="og:url" content="https://lm-darb-bot.onrender.com/privacy">
<meta property="og:description" content="Politique de confidentialité de l'assistant WhatsApp d'Ad Spy (RedBall Store).">
<body style="font-family:system-ui,sans-serif;max-width:720px;margin:40px auto;padding:0 16px;line-height:1.6">
<h1>Politique de confidentialité - Ad Spy</h1>
<p>Dernière mise à jour : 15 décembre 2026</p>
<p>L'assistant WhatsApp d'Ad Spy (<a href="/">accueil</a>) traite les commandes et le support des produits
numériques de RedBall Store (redball.si).</p>
<h2>Données traitées</h2>
<ul><li>Le numéro de téléphone des clients qui nous écrivent, pour leur répondre.</li>
<li>Les messages, captures d'écran et fichiers envoyés : détails de commande, preuve de paiement et, pour le support,
les informations sur le compte publicitaire concerné.</li></ul>
<h2>Utilisation</h2>
<p>Les données servent uniquement à confirmer les commandes, envoyer les produits achetés et répondre aux demandes de
support. Elles ne sont ni vendues, ni utilisées à des fins publicitaires. Le contenu des messages de support peut être
traité par un service d'IA (Anthropic) pour répondre. Nous ne demandons jamais de mot de passe ni de code de vérification.</p>
<h2>Conservation</h2>
<p>Les données de commande sont conservées le temps nécessaire au service. Pour toute demande de suppression, écrivez-nous.</p>
<h2>Contact</h2>
<p>__CONTACT__</p>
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
            "url": f"{PUBLIC_URL}/bird", "events": ["whatsapp.received"], "description": "RedBall bot"}, timeout=30)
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
    contact = os.environ.get("CONTACT_EMAIL") or "via WhatsApp"
    return PRIVACY_HTML.replace("__CONTACT__", contact)

@app.get("/robots.txt")
def robots():
    return "User-agent: *\nAllow: /\n", 200, {"Content-Type": "text/plain"}


SITE_HTML = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Ad Spy - Assistant WhatsApp</title>
<meta name="description" content="Ad Spy : assistant WhatsApp pour les commandes et le support des produits numériques RedBall Store.">
<meta property="og:title" content="Ad Spy - Assistant WhatsApp">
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
<header><h1>Ad Spy</h1><p>Assistant intelligent sur WhatsApp</p></header>
<main>
<p>Ad Spy gère l'assistant WhatsApp de <a href="https://redball.si">RedBall Store</a>, une boutique de produits
numériques. L'assistant confirme les commandes, envoie les produits achetés et accompagne les clients du support premium.</p>
<h2>Ce que fait l'assistant</h2>
<div class="grid">
<div class="card"><h3>🛒 Commandes</h3>Reçoit les commandes passées sur redball.si et la preuve de paiement.</div>
<div class="card"><h3>📦 Livraison</h3>Envoie un lien de téléchargement personnel, valable une seule fois, après confirmation du paiement.</div>
<div class="card"><h3>🛟 Support</h3>Aide les clients à récupérer leurs comptes publicitaires par les procédures officielles.</div>
</div>
<h2>Utilisation</h2>
<p>Les messages reçus servent uniquement à répondre à la demande du client. Aucun message publicitaire n'est envoyé.</p>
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
    lines = ["RedBall bot خدام ✅"]
    if not ANTHROPIC_API_KEY:
        lines.append("ناقص: ANTHROPIC_API_KEY")
    wa_missing = [k for k, v in {"WHATSAPP_TOKEN": WHATSAPP_TOKEN, "PHONE_NUMBER_ID": PHONE_NUMBER_ID,
                                  "VERIFY_TOKEN": VERIFY_TOKEN}.items() if not v]
    if len(wa_missing) < 3:  # Meta مباشرة: غير إلا كان شي واحد مدخّل
        lines.append("WhatsApp (Meta): " + ("✅" if not wa_missing else "❌ ناقصين " + ", ".join(wa_missing)))
    lines.append("WhatsApp (Bird): " + ("✅" if BIRD_API_KEY and BIRD_FROM and bird_secret() else
                 "❌ ناقص " + ", ".join(k for k, v in {"BIRD_API_KEY": BIRD_API_KEY, "BIRD_FROM": BIRD_FROM,
                                                     "webhook (/bird/setup)": bird_secret()}.items() if not v)))
    lines.append("الأدمين: " + (", ".join(bm_team_targets()) or "❌ ما كاين حتى واحد (BM_TEAM_IDS)"))
    files = shop._files()
    lines.append("الفيشيات: " + ", ".join(f"#{p}{'✅' if p in files else '❌'}" for p in shop.PRODUCTS))
    lines.append("التجربة (demo): " + ("✅" if shop.demo.DEMO_ENABLED else "❌"))
    lines.append("Mémoire: " + ("✅" if db.enabled() else "❌ ناقص DATABASE_URL (الطلبات والكليان كيتمسحو ملي السيرفر يعاود يبدا)"))
    return "<br>".join(lines)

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


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
