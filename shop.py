"""
RedBall Store فواتساب: الطلبات، الموافقة ديال الأدمين، والروابط ديال التحميل (كل رابط كيخدم مرة وحدة).

كيفاش خدام:
  1. الكليان كيدوز الطلب فـ redball.si ← السيت كيحل واتساب ديال البوت بميساج فيه «طلب جديد RB-XXXX» و (#ID) ديال كل منتج.
  2. البوت كيسجل الطلب، كيجاوب الكليان، وكيصيفط للأدمين (الفريق ديال BM) الطلب + السكرين ديال التحويل.
  3. الأدمين كيتأكد من الحساب البنكي وكيكتب /ok RB-XXXX (ولا كيكليكي على /ok_RBXXXX فتيليغرام).
  4. البوت كيصيفط للكليان رابط تحميل لكل منتج: الرابط كيخدم مرة وحدة وصالح SHOP_LINK_HOURS ساعة.
     الباك 2 كيفعّل حتى الدعم المميز (bm_skill) لنفس النمرة.
  الفيشيات كتجي من Google Drive (رابط «Anyone with the link»): /shop_file ID رابط_درايف.
  الرابط ديال درايف ما كيوصلش للكليان: السيرفر هو اللي كيجيب الفيشي وكيعطيه.

كوموندات الأدمين: /ok RB-X [IDs]، /no RB-X [السبب]، /link RB-X، /orders، /shop_file ID رابط، /shop_files
"""
import os
import re
import secrets
import threading
import time
from datetime import datetime

import requests

import bm_skill

SHOP_ENABLED = os.environ.get("SHOP_ENABLED", "1") != "0"
LINK_HOURS = int(os.environ.get("SHOP_LINK_HOURS", "72") or 72)
SHOP_NAME = os.environ.get("SHOP_NAME", "RedBall Store")
PRODUCTS = {  # نفس الـ id اللي فالسيت
    "1": {"name": "Pack Gestion Restaurant & Café", "file": "Pack-Gestion-Restaurant-Cafe.zip"},
    "2": {"name": "الباك 1 · استرجع حسابك الإعلاني بنفسك", "file": "Pack-1-BM-Recovery-Blueprint-Darija-English.zip"},
    "3": {"name": "الباك 2 · فريقنا يتكفّل بحالتك", "file": "Pack-2-BM-Recovery-Premium-English-Arabic.zip",
          "bm": True},
}
ORDER_RE = re.compile(r"\bRB-?([A-Z0-9]{4,10})\b", re.I)
DRIVE_ID_RE = re.compile(r"(?:/d/|[?&]id=|^)([A-Za-z0-9_-]{20,})")
ACK_EVERY = 30 * 60

_ctx = {"public_url": "", "log": None}
_dl_lock = threading.Lock()


def configure(public_url="", log=None):
    _ctx.update(public_url=(public_url or "").rstrip("/"), log=log)


def _log(t):
    if _ctx["log"]:
        try:
            _ctx["log"](f"shop {t}")
        except Exception:  # noqa: BLE001
            pass


_kv, _kv_put, _say = bm_skill._kv, bm_skill._kv_put, bm_skill._say


def norm_order(text):
    m = ORDER_RE.search(text or "")
    return ("RB-" + m.group(1).upper()) if m else None


# =====================================================================
# الفيشيات (Google Drive)
# =====================================================================
def _files():
    out = {}
    for part in re.split(r"[,;\s]+", os.environ.get("SHOP_FILES", "")):  # «2=DRIVE_ID,3=DRIVE_ID»
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = v.strip()
    out.update(_kv("shop_files", {}) or {})
    return out


def drive_id(link):
    m = DRIVE_ID_RE.search((link or "").strip())
    return m.group(1) if m else None


def set_file(pid, link):
    fid = drive_id(link)
    if pid not in PRODUCTS or not fid:
        return None
    files = dict(_kv("shop_files", {}) or {})
    files[pid] = fid
    _kv_put("shop_files", files)
    return fid


def fetch_file(pid):
    """كيرجع (bytes, filename) من درايف، ولا كيطيح بـ RuntimeError."""
    fid = _files().get(pid)
    if not fid:
        raise RuntimeError("no_file")
    r = requests.get("https://drive.google.com/uc", params={"export": "download", "id": fid, "confirm": "t"},
                     timeout=60, allow_redirects=True)
    ctype = r.headers.get("Content-Type", "")
    if r.status_code != 200 or "text/html" in ctype or len(r.content) < 100:
        raise RuntimeError(f"drive {r.status_code} {ctype[:40]}")
    return r.content, PRODUCTS[pid]["file"]


# =====================================================================
# الروابط ديال التحميل (مرة وحدة)
# =====================================================================
def make_link(pid, uid, order_id=""):
    tok = secrets.token_urlsafe(18)
    _kv_put(f"dl:{tok}", {"pid": pid, "uid": uid, "order": order_id, "created": time.time(),
                          "expires": time.time() + LINK_HOURS * 3600, "used": None})
    return f"{_ctx['public_url']}/dl/{tok}"


def link_info(tok):
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,64}", tok or ""):
        return None
    return _kv(f"dl:{tok}", None)


def consume(tok):
    """كيرجع (status, data, filename). status: ok / used / expired / missing / error."""
    with _dl_lock:
        info = link_info(tok)
        if not info:
            return "missing", None, None
        if info.get("used"):
            return "used", None, None
        if time.time() > float(info.get("expires") or 0):
            return "expired", None, None
    try:
        data, fname = fetch_file(info["pid"])
    except Exception as e:  # noqa: BLE001  الرابط ما كيتحرقش إلا ما قدرناش نجيبو الفيشي
        _log(f"fetch error {info.get('pid')} {str(e)[:80]}")
        return "error", None, None
    with _dl_lock:
        info = link_info(tok)
        if not info or info.get("used"):
            return "used", None, None
        info["used"] = time.time()
        _kv_put(f"dl:{tok}", info)
    bm_skill._notify(f"⬇️ تحمّل {PRODUCTS[info['pid']]['name']} ({info.get('order') or info.get('uid')})")
    return "ok", data, fname


# =====================================================================
# الطلبات
# =====================================================================
def _order(oid):
    return _kv(f"order:{oid}", None)


def _save_order(o):
    _kv_put(f"order:{o['id']}", o)
    open_ids = list(_kv("orders_open", []) or [])
    if o["status"] == "pending" and o["id"] not in open_ids:
        open_ids.append(o["id"])
    if o["status"] != "pending":
        open_ids = [i for i in open_ids if i != o["id"]]
    _kv_put("orders_open", open_ids[-200:])


def parse_order(text):
    oid = norm_order(text)
    if not oid:
        return None
    field = lambda name: (re.search(rf"{name}\s*[:：]\s*(.+)", text) or [None, ""])[1].strip()  # noqa: E731
    ids = re.findall(r"#(\d+)", field("المنتجات") or text)
    if not ids:  # ميساج قديم بلا (#ID): كنقلبو بالسمية
        ids = [pid for pid, p in PRODUCTS.items() if p["name"] in text]
    return {"id": oid, "name": field("الاسم")[:80], "email": field("البريد")[:120],
            "items": list(dict.fromkeys(i for i in ids if i in PRODUCTS)), "total": field("الإجمالي")[:40],
            "method": field("طريقة الدفع")[:60]}


def _remember_route(ch, uid):
    route = {"cls": type(ch).__name__, "to": getattr(ch, "to", None) or getattr(ch, "chat_id", None)}
    if _kv(f"bm_route:{uid}", None) != route:
        _kv_put(f"bm_route:{uid}", route)


def _items_text(items):
    return "، ".join(PRODUCTS[i]["name"] for i in items) or "؟ (ما بانوش فالميساج)"


def new_order(ch, uid, text):
    p = parse_order(text)
    old = _order(p["id"])
    if old and old.get("uid") != uid:
        _say(ch, "⚠️ رقم الطلب هذا مسجل من رقم آخر. راسلنا هنا وسنساعدك.")
        bm_skill._notify(f"⚠️ {uid} صيفط طلب {p['id']} ديال نمرة أخرى ({old.get('uid')}).")
        return
    o = old or {"id": p["id"], "uid": uid, "status": "pending", "created": f"{datetime.now():%Y-%m-%d %H:%M}"}
    if o["status"] != "pending":
        _say(ch, f"✅ الطلب {p['id']} مؤكَّد من قبل. إذا احتجت رابطاً جديداً اكتب لنا هنا.")
        return
    o.update({k: v for k, v in p.items() if v})
    _save_order(o)
    _kv_put(f"shop_last:{uid}", o["id"])
    _say(ch, f"✅ وصلنا طلبك {o['id']}\n📦 {_items_text(o.get('items', []))}\n💰 {o.get('total') or '—'}\n\n"
             "إذا لم ترسل لقطة شاشة التحويل بعد، أرسلها هنا. بعد التأكد من الدفع نرسل لك رابط التحميل مباشرة في هذه المحادثة.")
    compact = o["id"].replace("-", "")
    bm_skill._notify(f"🛒 طلب جديد {o['id']} من {uid}\n👤 {o.get('name') or '—'} · {o.get('email') or '—'}\n"
                     f"📦 {_items_text(o.get('items', []))}\n💰 {o.get('total') or '—'} · {o.get('method') or '—'}\n\n"
                     f"تأكد من التحويل، ومن بعد: /ok_{compact}\nرفض: /no_{compact}")
    _log(f"order {o['id']} {uid[-4:]}")


def _forward(ch, uid, inp):
    """ميساج من كليان (ماشي طلب): كيوصل للفريق، والكليان كيتجاوب مرة كل نص ساعة."""
    text = (inp.get("text") or "").strip()
    media = None
    try:
        if inp.get("media"):
            media = inp["media"]()
        elif inp.get("voice"):
            data, fname = inp["voice"]()
            media = (data, "audio/ogg", fname or "voice.ogg")
    except Exception as e:  # noqa: BLE001
        _log(f"media error {type(e).__name__}")
    last = _kv(f"shop_last:{uid}", None)
    o = _order(last) if last else None
    if media and o and o["status"] == "pending":
        ok = bm_skill._notify(f"📸 لقطة الدفع ديال {o['id']} ({uid})\n💰 {o.get('total') or '—'}\n"
                              f"تأكد ومن بعد: /ok_{o['id'].replace('-', '')}", media[:3] if media[1].startswith("image/") or media[2].lower().endswith(".pdf") else None)
        _say(ch, f"📸 وصلت لقطة الشاشة الخاصة بالطلب {o['id']}. نتأكد من الدفع ونرسل لك رابط التحميل هنا.")
        return ok
    label = text or ("[📎 ملف]" if media else "[رسالة]")
    ok = bm_skill._notify(f"💬 {uid}:\n{label}\n\nجاوب: /bm_reply {uid} النص", media)
    now = time.time()
    if now - float(_kv(f"shop_ack:{uid}", 0) or 0) > ACK_EVERY:
        _kv_put(f"shop_ack:{uid}", now)
        _say(ch, f"👋 مرحباً بك في {SHOP_NAME}! وصلت رسالتك، وسيرد عليك فريقنا هنا في أقرب وقت.\n"
                 "🛒 للطلب: اختر المنتج من redball.si، وبعد الدفع أرسل لنا لقطة شاشة التحويل هنا.")
    return ok


# =====================================================================
# الموافقة
# =====================================================================
def approve(oid, override_items=None):
    o = _order(oid)
    if not o:
        return f"ما لقيتش الطلب {oid}."
    items = override_items or o.get("items") or []
    if not items:
        return f"الطلب {oid} ما فيهش منتجات معروفين. كتب: /ok {oid} 2 3 (الـ IDs ديال السيت)."
    files = _files()
    lines, missing = [], []
    for pid in items:
        if pid in files:
            lines.append(f"📦 {PRODUCTS[pid]['name']}:\n{make_link(pid, o['uid'], oid)}")
        else:
            missing.append(PRODUCTS[pid]["name"])
    bm_on = any(PRODUCTS[p].get("bm") for p in items)
    if bm_on:
        clients = dict(_kv("bm_clients", {}) or {})
        clients[o["uid"]] = {"since": f"{datetime.now():%Y-%m-%d %H:%M}", "via": f"order:{oid}"}
        _kv_put("bm_clients", clients)
    msg = f"✅ تأكدنا من الدفع للطلب {oid}. شكراً لثقتك! 🎉\n\n"
    if lines:
        msg += "\n\n".join(lines) + f"\n\n⚠️ كل رابط يعمل مرة واحدة فقط وصالح {LINK_HOURS} ساعة. حمّل الملف على جهاز تحتفظ فيه به."
    if missing:
        msg += "\n\n📩 سنرسل لك هنا قريباً: " + "، ".join(missing)
    if bm_on:
        msg += ("\n\n🛟 تم تفعيل الدعم المميز على هذا الرقم: اكتب لنا هنا ما حدث لحسابك، أو أرسل لقطة شاشة من "
                "Business Support Home، وسنبدأ معك فوراً.")
    if not bm_skill._send_client(o["uid"], msg):
        return f"ما قدرتش نصيفط للكليان {o['uid']} (ما عندوش طريق). صيفط ليه بيدك."
    o.update(status="paid", items=items, paid=f"{datetime.now():%Y-%m-%d %H:%M}")
    _save_order(o)
    _log(f"approved {oid}")
    out = f"✅ {oid}: تصيفطو {len(lines)} رابط لـ {o['uid']}" + (" + تفعّل الدعم المميز" if bm_on else "")
    if missing:
        out += "\n⚠️ ما كاينش فيشي ديال: " + "، ".join(missing) + " ← صيفطو بيدك ولا /shop_file"
    return out


def reject(oid, reason=""):
    o = _order(oid)
    if not o:
        return f"ما لقيتش الطلب {oid}."
    o["status"] = "rejected"
    _save_order(o)
    bm_skill._send_client(o["uid"], f"⚠️ لم نجد بعدُ التحويل الخاص بالطلب {oid}."
                          + (f"\n{reason}" if reason else "")
                          + "\nإذا كنت قد حوّلت المبلغ، أرسل لنا لقطة شاشة واضحة للعملية هنا.")
    return f"❌ {oid} ترفض، وتصيفط للكليان."


def relink(oid):
    o = _order(oid)
    if not o or o.get("status") != "paid":
        return f"الطلب {oid} ما مأكدش. استعمل /ok {oid}."
    files = _files()
    lines = [f"📦 {PRODUCTS[p]['name']}:\n{make_link(p, o['uid'], oid)}" for p in o.get("items", []) if p in files]
    if not lines:
        return "ما كاين حتى فيشي مربوط."
    bm_skill._send_client(o["uid"], "🔁 رابط جديد للتحميل:\n\n" + "\n\n".join(lines)
                          + f"\n\n⚠️ يعمل مرة واحدة وصالح {LINK_HOURS} ساعة.")
    return f"🔁 تصيفط رابط جديد لـ {o['uid']}."


def orders_text():
    ids = _kv("orders_open", []) or []
    if not ids:
        return "ما كاين حتى طلب كيتسنى."
    rows = []
    for i in ids[-20:]:
        o = _order(i) or {}
        rows.append(f"• {i} · {o.get('total') or '—'} · {_items_text(o.get('items', []))} · {o.get('uid')}\n"
                    f"  /ok_{i.replace('-', '')}")
    return "🛒 الطلبات اللي كتسنى:\n" + "\n".join(rows)


def files_text():
    files = _files()
    return "📁 الفيشيات:\n" + "\n".join(
        f"#{pid} {p['name']}: {'✅ ' + files[pid][:10] + '…' if pid in files else '❌ ما مربوطش'}" for pid, p in PRODUCTS.items())


# =====================================================================
# المدخل
# =====================================================================
ADMIN_CMDS = ("/ok", "/no", "/link", "/orders", "/shop_file", "/shop_files", "/shop_help")
SHOP_HELP = ("🛒 RedBall (أدمين):\n/orders — الطلبات اللي كتسنى\n/ok RB-X — أكد الدفع وصيفط الروابط\n"
             "/no RB-X [السبب] — ما لقيتيش التحويل\n/link RB-X — رابط جديد\n"
             "/shop_file ID رابط_درايف — اربط فيشي بمنتج\n/shop_files — شوف الفيشيات")


def _admin(ch, text):
    t = text.strip()
    m = re.match(r"^/(ok|no|link)(?:@\w+)?[_\s]+(RB-?[A-Z0-9]{4,10})\b(.*)$", t, re.I | re.S)
    if m:
        cmd, oid, rest = m.group(1).lower(), norm_order(m.group(2)), m.group(3).strip()
        if cmd == "ok":
            ids = [i for i in re.findall(r"\d+", rest) if i in PRODUCTS] or None
            _say(ch, approve(oid, ids))
        elif cmd == "no":
            _say(ch, reject(oid, rest))
        else:
            _say(ch, relink(oid))
        return True
    head = t.split()[0].split("@")[0].lower() if t else ""
    if head in ("/ok", "/no", "/link"):
        _say(ch, f"كتب: {head} RB-XXXX")
        return True
    if head == "/orders":
        _say(ch, orders_text())
        return True
    if head == "/shop_file":
        parts = t.split()
        fid = set_file(parts[1], parts[2]) if len(parts) >= 3 else None
        _say(ch, f"✅ #{parts[1]} مربوط ({fid[:10]}…)" if fid else "كتب: /shop_file 2 https://drive.google.com/file/d/…")
        return True
    if head == "/shop_files":
        _say(ch, files_text())
        return True
    if head == "/shop_help":
        _say(ch, SHOP_HELP)
        return True
    return False


def handle(ch, ids, staff, inp, admin=False):
    """True إلا الطلب ولا الميساج تعالج هنا. app.py كيعيط ليها قبل bm_skill."""
    if not SHOP_ENABLED:
        return False
    text = inp.get("text") or ""
    if staff:
        return bool(admin) and text.startswith("/") and _admin(ch, text)
    wa = [i for i in ids if str(i).startswith("wa:")]
    if not wa:
        return False  # المتجر غير فواتساب؛ تيليغرام كيبقى بحال ما كان
    uid = bm_skill.client_uid(wa) or wa[0]
    _remember_route(ch, uid)
    if norm_order(text) and ("طلب" in text or "#" in text):
        new_order(ch, uid, text)
        return True
    if bm_skill.client_uid(wa) is not None:
        return False  # كليان ديال الدعم المميز: bm_skill كيتكلف
    if text.strip().lower().startswith("/bm"):
        return False  # التفعيل بالكود
    _forward(ch, uid, inp)
    return True
