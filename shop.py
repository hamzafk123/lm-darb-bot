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
import demo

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


def probe_file(fid):
    """كيشوف الفيشي فدرايف بلا ما يحملو كامل. كيرجع (السمية، الحجم، الغلط)."""
    try:
        r = requests.get("https://drive.google.com/uc", params={"export": "download", "id": fid, "confirm": "t"},
                         timeout=60, allow_redirects=True, stream=True)
    except Exception as e:  # noqa: BLE001
        return None, 0, f"ما قدرتش نوصل لدرايف ({str(e)[:60]})"
    try:
        if r.status_code != 200 or "text/html" in r.headers.get("Content-Type", ""):
            return None, 0, "الفيشي ما مشاركش، ولا الرابط غالط. فدرايف: Share ← General access ← Anyone with the link"
        cd = r.headers.get("Content-Disposition", "")
        m = re.search(r"filename\*=UTF-8''([^;]+)", cd) or re.search(r'filename="?([^";]+)', cd)
        name = requests.utils.unquote(m.group(1)) if m else ""
        return name, int(r.headers.get("Content-Length") or 0), None
    finally:
        r.close()


def _products_list():
    return "\n".join(f"#{k} {p['name']} ({p['file']})" for k, p in PRODUCTS.items())


def set_file(pid, link):
    """كيربط فيشي ديال درايف بمنتج، من بعد ما يتأكد بلي مشارك وبلي نوعو هو اللي خاص. كيرجع (ok, الميساج)."""
    fid = drive_id(link)
    if pid not in PRODUCTS:
        return False, "⚠️ ما كاينش هاد المنتج. المنتجات:\n" + _products_list()
    if not fid:
        return False, "كتب: /shop_file 2 https://drive.google.com/file/d/…"
    p = PRODUCTS[pid]
    files = dict(_kv("shop_files", {}) or {})
    other = [k for k, v in files.items() if v == fid and k != pid]
    if other:
        return False, f"⚠️ ما ربطتش: هاد الفيشي مربوط ديجا بـ #{other[0]} ({PRODUCTS[other[0]]['name']})."
    name, size, err = probe_file(fid)
    if err:
        return False, f"⚠️ ما ربطتش #{pid}: {err}"
    want = os.path.splitext(p["file"])[1].lower()
    if name and os.path.splitext(name)[1].lower() != want:
        return False, (f"⚠️ ما ربطتش #{pid} ({p['name']}): الفيشي «{name}» ماشي {want}.\n"
                       f"تأكد من النمرة ديال المنتج:\n" + _products_list())
    files[pid] = fid
    _kv_put("shop_files", files)
    _log(f"file {pid} -> {fid[:10]} {name}")
    return True, f"✅ #{pid} {p['name']} ← {name or fid[:10] + '…'}" + (f" ({size // 1024} KB)" if size else "")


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


def _warn_once(tok, kind, text):
    """كيعلم الأدمين بمشكل ديال التحميل، مرة وحدة لكل رابط ولكل نوع (كل 10 دقايق على الأكثر)."""
    key = f"dl_warn:{tok}:{kind}"
    if time.time() - float(_kv(key, 0) or 0) < 600:
        return
    _kv_put(key, time.time())
    bm_skill._notify(text)


def consume(tok):
    """كيرجع (status, data, filename). status: ok / used / expired / missing / error."""
    with _dl_lock:
        info = link_info(tok)
        if not info:
            return "missing", None, None
        if info.get("used") or time.time() > float(info.get("expires") or 0):
            kind = "used" if info.get("used") else "expired"
            oid = info.get("order") or ""
            fix = f"/link_{oid.replace('-', '')}" if oid.startswith("RB") else "/bm_reply " + str(info.get("uid"))
            _warn_once(tok, kind, f"🔁 {info.get('uid')} حاول يحمّل {PRODUCTS.get(info.get('pid'), {}).get('name', '')} "
                       f"({oid or '—'}) برابط {'تستعمل من قبل' if kind == 'used' else 'فات الوقت ديالو'}.\n"
                       f"إلا بغيتي تعطيه رابط جديد: {fix}")
            return kind, None, None
    try:
        data, fname = fetch_file(info["pid"])
    except Exception as e:  # noqa: BLE001  الرابط ما كيتحرقش إلا ما قدرناش نجيبو الفيشي
        _log(f"fetch error {info.get('pid')} {str(e)[:80]}")
        _warn_once(tok, "error", f"⚠️ {info.get('uid')} ما قدرش يحمّل {PRODUCTS[info['pid']]['name']} ({info.get('order') or '—'}).\n"
                   f"Google Drive رجع: {str(e)[:150]}\nالرابط باقي صالح. تأكد بلي الفيشي مازال «Anyone with the link»: /shop_files")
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
                     f"تأكد من التحويل، ومن بعد ضغط «✅ تأكيد» ولا كتب: ok_{compact}\nرفض: no_{compact}",
                     buttons=_order_buttons(o["id"]))
    _log(f"order {o['id']} {uid[-4:]}")


def _order_buttons(oid):
    c = oid.replace("-", "")
    return [(f"/ok_{c}", "✅ تأكيد"), (f"/no_{c}", "❌ رفض")]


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
        ok = bm_skill._notify(f"📸 لقطة الدفع ديال {o['id']} ({uid})\n💰 {o.get('total') or '—'} · 📦 {_items_text(o.get('items', []))}\n"
                              f"تأكد ومن بعد ضغط «✅ تأكيد» ولا كتب: ok_{o['id'].replace('-', '')}",
                              media[:3] if media[1].startswith("image/") or media[2].lower().endswith(".pdf") else None,
                              buttons=_order_buttons(o["id"]))
        _say(ch, f"📸 وصلت لقطة الشاشة الخاصة بالطلب {o['id']}. نتأكد من الدفع ونرسل لك رابط التحميل هنا.")
        return ok
    label = text or ("[📎 ملف]" if media else "[رسالة]")
    ok = bm_skill._notify(f"💬 {uid}:\n{label}\n\nجاوب: /bm_reply {uid} النص", media)
    now = time.time()
    if now - float(_kv(f"shop_ack:{uid}", 0) or 0) > ACK_EVERY:
        _kv_put(f"shop_ack:{uid}", now)
        if demo.DEMO_ENABLED and not last:  # نمرة جديدة (بلا طلب من قبل): كنعرضو عليها تجربة البوت
            demo.intro(ch, uid, text, SHOP_NAME)
            return ok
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
    compact = oid.replace("-", "")
    if o.get("status") == "paid" and not override_items:
        return f"✅ {oid} مأكد من قبل ({o.get('paid', '')}). إلا بغيتي تعاود تصيفط الرابط: /link_{compact}"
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
    try:
        sent = bm_skill._send_client(o["uid"], msg)
    except Exception as e:  # noqa: BLE001
        sent, err = None, f"{type(e).__name__}: {str(e)[:200]}"
    if sent is False:
        return f"❌ {oid}: ما قدرتش نصيفط للكليان {o['uid']} (ما عندوش طريق فالبوت). صيفط ليه بيدك."
    o.update(status="paid", items=items, paid=f"{datetime.now():%Y-%m-%d %H:%M}")
    _save_order(o)
    _log(f"approved {oid}")
    if sent is None:
        return (f"❌ {oid}: الدفع تأكد، ولكن الرابط ما وصلش للكليان {o['uid']}.\nالسبب: {err}\n"
                f"عاود جرب: /link_{compact}")
    if sent == "queued":
        out = (f"⏳ {oid}: الدفع تأكد، ولكن الكليان {o['uid']} ما كتبش للبوت فـ 24 ساعة وواتساب ما كيخليناش نكتبو ليه.\n"
               "الروابط تحفظو وغادي يوصلوه أوتوماتيكيا ملي يكتب أي حاجة. قول ليه يكتب للبوت إلا عندك نمرتو.")
    else:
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
    # إلا كان هاد الطلب فعّل الدعم المميز (باك 2) وتأكد بالغلط، كنحيدوه: الدعم غير لللي خلص
    clients = dict(_kv("bm_clients", {}) or {})
    c = clients.get(o["uid"])
    if c and c.get("via") == f"order:{oid}":
        clients.pop(o["uid"])
        _kv_put("bm_clients", clients)
        _log(f"support revoked {oid}")
    try:
        sent = bm_skill._send_client(o["uid"], f"⚠️ لم نجد بعدُ التحويل الخاص بالطلب {oid}."
                                     + (f"\n{reason}" if reason else "")
                                     + "\nإذا كنت قد حوّلت المبلغ، أرسل لنا لقطة شاشة واضحة للعملية هنا.")
    except Exception as e:  # noqa: BLE001
        return f"❌ {oid} ترفض، ولكن الميساج ما وصلش للكليان: {type(e).__name__}: {str(e)[:150]}"
    if sent == "queued":
        return f"❌ {oid} ترفض. الميساج غادي يوصل للكليان ملي يكتب (فاتو 24 ساعة)."
    return f"❌ {oid} ترفض، وتصيفط للكليان." if sent else f"❌ {oid} ترفض، ولكن الكليان ما عندوش طريق فالبوت."


def relink(oid):
    o = _order(oid)
    if not o or o.get("status") != "paid":
        return f"الطلب {oid} ما مأكدش. استعمل /ok {oid}."
    files = _files()
    lines = [f"📦 {PRODUCTS[p]['name']}:\n{make_link(p, o['uid'], oid)}" for p in o.get("items", []) if p in files]
    if not lines:
        return "ما كاين حتى فيشي مربوط."
    try:
        sent = bm_skill._send_client(o["uid"], "🔁 رابط جديد للتحميل:\n\n" + "\n\n".join(lines)
                                     + f"\n\n⚠️ يعمل مرة واحدة وصالح {LINK_HOURS} ساعة.")
    except Exception as e:  # noqa: BLE001
        return f"❌ الرابط الجديد ما وصلش لـ {o['uid']}: {type(e).__name__}: {str(e)[:150]}"
    if sent == "queued":
        return f"⏳ الرابط الجديد تحفظ، وغادي يوصل لـ {o['uid']} ملي يكتب (فاتو 24 ساعة)."
    return f"🔁 تصيفط رابط جديد لـ {o['uid']}." if sent else f"❌ {o['uid']} ما عندوش طريق فالبوت."


def orders_text():
    ids = _kv("orders_open", []) or []
    if not ids:
        return "ما كاين حتى طلب كيتسنى."
    rows = []
    for i in ids[-20:]:
        o = _order(i) or {}
        rows.append(f"• {i} · {o.get('total') or '—'} · {_items_text(o.get('items', []))} · {o.get('uid')}\n"
                    f"  ok_{i.replace('-', '')}")
    return "🛒 الطلبات اللي كتسنى:\n" + "\n".join(rows)


def files_text():
    files = _files()
    return "📁 الفيشيات:\n" + "\n".join(
        f"#{pid} {p['name']}: {'✅ ' + files[pid][:10] + '…' if pid in files else '❌ ما مربوطش'}" for pid, p in PRODUCTS.items())


# =====================================================================
# المدخل
# =====================================================================
ADMIN_CMDS = ("/demo", "/ok", "/no", "/link", "/orders", "/shop_file", "/shop_files", "/shop_help")
SHOP_HELP = ("🛒 RedBall (أدمين):\n/orders — الطلبات اللي كتسنى\nok RB-X (ولا بوطونة «✅ تأكيد») — أكد الدفع وصيفط الروابط\n"
             "no RB-X [السبب] — ما لقيتيش التحويل\nlink RB-X — رابط جديد\n"
             "/shop_file ID رابط_درايف — اربط فيشي بمنتج\n/shop_files — شوف الفيشيات\n/demo — جرب البوت بحال الكليان (stop باش تخرج)")


def _admin(ch, text):
    t = text.strip()
    m = re.match(r"^/?(ok|no|link)(?:@\w+)?[_\s-]*(RB-?[A-Z0-9]{4,10})\b(.*)$", t, re.I | re.S)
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
        _say(ch, orders_text() if head == "/ok" else f"كتب: {head[1:]}_RBXXXX")
        return True
    if head == "/orders":
        _say(ch, orders_text())
        return True
    if head == "/shop_file":
        parts = t.split()
        if len(parts) < 3:
            _say(ch, "كتب: /shop_file رقم_المنتج رابط_درايف\n" + _products_list())
            return True
        _say(ch, set_file(parts[1].lstrip("#"), parts[2])[1])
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
        if not admin:
            return False
        return _admin(ch, text) or demo.handle(ch, "staff:" + (ids[0] if ids else ch.key), inp, staff=True)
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
    last = _order(_kv(f"shop_last:{uid}", None) or "-")
    paying = bool(inp.get("media")) and bool(last) and last["status"] == "pending"  # السكرين ديال طلب حقيقي ما كيدخلش للتجربة
    if not paying and demo.handle(ch, uid, inp):
        return True
    _forward(ch, uid, inp)
    return True
