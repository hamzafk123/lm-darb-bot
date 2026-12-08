"""
Shop bot - a Telegram bot that sells digital products (PDFs, files).

Buyers: /start -> catalog -> product -> pay with Telegram Stars (file delivered instantly)
        or open the Gumroad page.
Admin (ADMIN_IDS):
  send a file with caption   /add Title | stars | gumroad_url | description
  send more files with       /addfile <id>
  /products  /edit <id> <field> <value>  /hide <id>  /show <id>  /delete <id>
  /sales  /refund <user_id> <charge_id>
"""
import hashlib
import json
import netrc  # noqa: F401  requests imports it lazily inside threads (import lock on Python 3.14)
import os
import threading
from datetime import datetime

import requests
from flask import Flask, request

import db

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
ADMIN_IDS = {i.strip() for i in os.environ.get("ADMIN_IDS", "").split(",") if i.strip()}
SHOP_NAME = os.environ.get("SHOP_NAME", "Digital Shop")
SUPPORT_CONTACT = os.environ.get("SUPPORT_CONTACT", "the shop owner")
TELEGRAM_SECRET = os.environ.get("TELEGRAM_SECRET") or (
    hashlib.sha256(("shop" + TELEGRAM_TOKEN).encode()).hexdigest()[:40] if TELEGRAM_TOKEN else "")
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL", "")).rstrip("/")
TG_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"

app = Flask(__name__)
_lock = threading.Lock()
_seen = set()
_mem = {}


# ---------- storage (Postgres via DATABASE_URL, or memory) ----------
def kv(k, default=None):
    if k not in _mem and db.enabled():
        try:
            _mem[k] = db.kv_get(f"shop:{k}", None)
        except Exception:  # noqa: BLE001
            app.logger.exception("kv_get")
    v = _mem.get(k)
    return default if v is None else v


def kv_put(k, v):
    _mem[k] = v
    if db.enabled():
        try:
            db.kv_set(f"shop:{k}", v)
        except Exception:  # noqa: BLE001
            app.logger.exception("kv_set")


def products():
    return kv("products", {}) or {}


def save_products(p):
    kv_put("products", p)


# ---------- Telegram helpers ----------
def tg(method, **payload):
    r = requests.post(f"{TG_API}/{method}", json=payload, timeout=30)
    if not r.ok:
        app.logger.error("%s %s %s", method, r.status_code, r.text[:300])
    return r.json() if r.headers.get("content-type", "").startswith("application/json") else {}


def send(chat_id, text, buttons=None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    return tg("sendMessage", **payload)


def esc(s):
    return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def is_admin(user_id):
    return str(user_id) in ADMIN_IDS


# ---------- buyer screens ----------
def show_catalog(chat_id):
    items = [(pid, p) for pid, p in products().items() if p.get("visible", True)]
    if not items:
        send(chat_id, f"<b>{esc(SHOP_NAME)}</b>\n\nNo products yet. Please check back soon.")
        return
    buttons = [[{"text": f"{p['title']} — ⭐{p['stars']}", "callback_data": f"p:{pid}"}] for pid, p in items]
    send(chat_id, f"<b>Welcome to {esc(SHOP_NAME)}</b> 👋\n\nPick a product to see the details:", buttons)


def show_product(chat_id, pid):
    p = products().get(pid)
    if not p or not p.get("visible", True):
        send(chat_id, "This product is no longer available.")
        return
    text = f"<b>{esc(p['title'])}</b>\n\n{esc(p.get('description'))}\n\n"
    text += f"📦 {len(p.get('files', []))} file(s), delivered instantly in this chat after payment."
    buttons = [[{"text": f"Buy with ⭐ {p['stars']} Stars", "callback_data": f"b:{pid}"}]]
    if p.get("gumroad"):
        buttons.append([{"text": "Buy on Gumroad (card / PayPal)", "url": p["gumroad"]}])
    buttons.append([{"text": "⬅️ All products", "callback_data": "home"}])
    send(chat_id, text, buttons)


def send_invoice(chat_id, user_id, pid):
    p = products().get(pid)
    if not p or not p.get("visible", True):
        send(chat_id, "This product is no longer available.")
        return
    tg("sendInvoice", chat_id=chat_id, title=p["title"][:32],
       description=(p.get("description") or p["title"])[:255],
       payload=json.dumps({"pid": pid, "uid": str(user_id)}), currency="XTR", provider_token="",
       prices=[{"label": p["title"][:32], "amount": int(p["stars"])}])


def deliver(chat_id, pid):
    p = products().get(pid, {})
    files = p.get("files", [])
    send(chat_id, f"✅ Thank you! Here is <b>{esc(p.get('title'))}</b>:")
    for f in files:
        tg("sendDocument", chat_id=chat_id, document=f)
    if not files:
        send(chat_id, f"The file is being prepared. Please contact {esc(SUPPORT_CONTACT)} with /paysupport.")


def on_paid(msg):
    pay = msg["successful_payment"]
    info = json.loads(pay.get("invoice_payload") or "{}")
    pid, uid = info.get("pid"), str(msg["from"]["id"])
    sale = {"time": datetime.now().strftime("%Y-%m-%d %H:%M"), "pid": pid, "user_id": uid,
            "user": msg["from"].get("username") or msg["from"].get("first_name"),
            "stars": pay.get("total_amount"), "charge_id": pay.get("telegram_payment_charge_id")}
    sales = kv("sales", []) or []
    sales.append(sale)
    kv_put("sales", sales)
    owned = kv(f"owned:{uid}", []) or []
    if pid not in owned:
        kv_put(f"owned:{uid}", owned + [pid])
    deliver(msg["chat"]["id"], pid)
    for a in ADMIN_IDS:
        title = products().get(pid, {}).get("title", pid)
        send(a, f"💰 New sale: <b>{esc(title)}</b> — ⭐{sale['stars']} by @{esc(sale['user'])}")


# ---------- admin ----------
def next_id():
    ids = [int(i) for i in products() if str(i).isdigit()]
    return str(max(ids, default=0) + 1)


def admin_add(msg, args):
    doc = msg.get("document")
    if not doc:
        return "Send the file with the caption:\n/add Title | stars | gumroad_url | description"
    parts = [x.strip() for x in args.split("|")]
    if len(parts) < 2 or not parts[1].isdigit():
        return "Format: /add Title | stars | gumroad_url | description"
    p = products()
    pid = next_id()
    p[pid] = {"title": parts[0], "stars": int(parts[1]),
              "gumroad": parts[2] if len(parts) > 2 and parts[2].startswith("http") else "",
              "description": parts[3] if len(parts) > 3 else "", "files": [doc["file_id"]], "visible": True}
    save_products(p)
    return f"✅ Product #{pid} added: {parts[0]} (⭐{parts[1]}). Add more files with caption /addfile {pid}"


def admin_command(msg, text):
    cmd, _, args = text.partition(" ")
    cmd = cmd.split("@")[0].lower()
    p = products()
    if cmd == "/add":
        return admin_add(msg, args)
    if cmd == "/addfile":
        pid = args.strip()
        if pid not in p or not msg.get("document"):
            return "Send a file with the caption /addfile <id>"
        p[pid].setdefault("files", []).append(msg["document"]["file_id"])
        save_products(p)
        return f"✅ File added to #{pid} ({len(p[pid]['files'])} files)."
    if cmd == "/products":
        if not p:
            return "No products. Send a file with caption /add Title | stars | gumroad_url | description"
        return "\n".join(f"#{i} {'👁' if x.get('visible', True) else '🙈'} {x['title']} — ⭐{x['stars']} — "
                         f"{len(x.get('files', []))} file(s){' — Gumroad' if x.get('gumroad') else ''}"
                         for i, x in p.items())
    if cmd == "/edit":
        pid, _, rest = args.partition(" ")
        field, _, value = rest.partition(" ")
        if pid not in p or field not in ("title", "stars", "gumroad", "description"):
            return "Format: /edit <id> <title|stars|gumroad|description> <value>"
        p[pid][field] = int(value) if field == "stars" and value.isdigit() else value
        save_products(p)
        return f"✅ #{pid} {field} updated."
    if cmd in ("/hide", "/show"):
        pid = args.strip()
        if pid not in p:
            return "Unknown id."
        p[pid]["visible"] = cmd == "/show"
        save_products(p)
        return f"✅ #{pid} is now {'visible' if cmd == '/show' else 'hidden'}."
    if cmd == "/delete":
        pid = args.strip()
        if p.pop(pid, None) is None:
            return "Unknown id."
        save_products(p)
        return f"🗑 #{pid} deleted."
    if cmd == "/sales":
        sales = kv("sales", []) or []
        if not sales:
            return "No sales yet."
        total = sum(int(s.get("stars") or 0) for s in sales)
        lines = [f"{s['time']} — {p.get(s['pid'], {}).get('title', s['pid'])} — ⭐{s['stars']} — "
                 f"@{s.get('user')} ({s['user_id']}) — {s.get('charge_id')}" for s in sales[-20:]]
        return f"💰 {len(sales)} sales, ⭐{total} total.\n\n" + "\n".join(lines)
    if cmd == "/refund":
        uid, _, charge = args.partition(" ")
        r = tg("refundStarPayment", user_id=int(uid), telegram_payment_charge_id=charge.strip())
        return "✅ Refunded." if r.get("ok") else f"❌ {r.get('description')}"
    return None


ADMIN_HELP = ("🛠 Admin:\n"
              "• Send a file with caption: /add Title | stars | gumroad_url | description\n"
              "• More files: send with caption /addfile <id>\n"
              "• /products  /edit <id> <field> <value>  /hide <id>  /show <id>  /delete <id>\n"
              "• /sales  /refund <user_id> <charge_id>")


# ---------- updates ----------
def handle(upd):
    try:
        if "pre_checkout_query" in upd:
            q = upd["pre_checkout_query"]
            pid = json.loads(q.get("invoice_payload") or "{}").get("pid")
            ok = pid in products() and products()[pid].get("visible", True)
            tg("answerPreCheckoutQuery", pre_checkout_query_id=q["id"], ok=ok,
               **({} if ok else {"error_message": "This product is no longer available."}))
            return
        if "callback_query" in upd:
            q = upd["callback_query"]
            tg("answerCallbackQuery", callback_query_id=q["id"])
            chat_id, data = q["message"]["chat"]["id"], q.get("data", "")
            if data == "home":
                show_catalog(chat_id)
            elif data.startswith("p:"):
                show_product(chat_id, data[2:])
            elif data.startswith("b:"):
                send_invoice(chat_id, q["from"]["id"], data[2:])
            return
        msg = upd.get("message")
        if not msg:
            return
        chat_id, uid = msg["chat"]["id"], msg["from"]["id"]
        if "successful_payment" in msg:
            on_paid(msg)
            return
        text = (msg.get("text") or msg.get("caption") or "").strip()
        if is_admin(uid) and text.startswith("/") and not text.startswith(("/start", "/paysupport", "/terms",
                                                                            "/mypurchases")):
            reply = admin_command(msg, text)
            send(chat_id, esc(reply) if reply else ADMIN_HELP)
            return
        if text.startswith("/paysupport"):
            send(chat_id, f"For any problem with a payment or a file, contact {esc(SUPPORT_CONTACT)}. "
                          "Include your Telegram username and the product name.")
        elif text.startswith("/terms"):
            send(chat_id, "Digital products are delivered instantly as files in this chat. "
                          "Because files cannot be returned, refunds are handled case by case via /paysupport.")
        elif text.startswith("/mypurchases"):
            owned = kv(f"owned:{uid}", []) or []
            if not owned:
                send(chat_id, "You have no purchases yet.")
            for pid in owned:
                deliver(chat_id, pid)
        else:
            show_catalog(chat_id)
            if is_admin(uid):
                send(chat_id, esc(ADMIN_HELP))
    except Exception:  # noqa: BLE001
        app.logger.exception("handle")


@app.post("/telegram")
def incoming():
    if not TELEGRAM_TOKEN or request.headers.get("X-Telegram-Bot-Api-Secret-Token") != TELEGRAM_SECRET:
        return "forbidden", 403
    upd = request.get_json(silent=True) or {}
    with _lock:
        if upd.get("update_id") in _seen:
            return "ok", 200
        _seen.add(upd.get("update_id"))
    # pre_checkout must be answered within 10 s: handle it right away
    if "pre_checkout_query" in upd:
        handle(upd)
    else:
        threading.Thread(target=handle, args=(upd,), daemon=True).start()
    return "ok", 200


@app.get("/")
def health():
    miss = [k for k, v in {"TELEGRAM_TOKEN": TELEGRAM_TOKEN, "ADMIN_IDS": ADMIN_IDS}.items() if not v]
    mem = "✅" if db.enabled() else "⚠️ no DATABASE_URL (products are lost on restart)"
    return (f"Shop bot ✅<br>Products: {len(products())}<br>Memory: {mem}"
            + (f"<br>Missing: {', '.join(miss)}" if miss else ""))


def set_webhook():
    if TELEGRAM_TOKEN and PUBLIC_URL:
        try:
            tg("setWebhook", url=f"{PUBLIC_URL}/telegram", secret_token=TELEGRAM_SECRET,
               allowed_updates=["message", "callback_query", "pre_checkout_query"])
            tg("setMyCommands", commands=[
                {"command": "start", "description": "Browse products"},
                {"command": "mypurchases", "description": "Get your files again"},
                {"command": "paysupport", "description": "Payment support"},
                {"command": "terms", "description": "Terms"}])
        except Exception:  # noqa: BLE001
            app.logger.exception("set_webhook")


if TELEGRAM_TOKEN and PUBLIC_URL:
    threading.Timer(5, set_webhook).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
