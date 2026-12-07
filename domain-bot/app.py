"""
Domain bot - بوت تيليغرام كيفحص الدومينات.

صيفط ليه:
  - دومين ولا بزاف (example.com, monsite.ma)  -> متاح؟ جودة السمية، العمر، التاريخ، SEO
  - كلمة ولا فكرة بلا نقطة (مثلا: "مطعم إيطالي فكازا") -> أفكار ديال سميات متاحين
"""
import hashlib
import json
import netrc  # noqa: F401  requests كيستوردها وسط الثريدات وكتسد (import lock) على Python 3.14
import os
import re
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import anthropic
import requests
from flask import Flask, request

# ---------- الإعدادات (Environment ديال Render) ----------
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
ALLOWED_TELEGRAM_IDS = {i.strip() for i in os.environ.get("ALLOWED_TELEGRAM_IDS", "").split(",") if i.strip()}
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
OPR_API_KEY = os.environ.get("OPR_API_KEY", "")  # Open PageRank (فابور): domcop.com/openpagerank
DEFAULT_TLDS = [t.strip() for t in os.environ.get("TLDS", "com,ma,net,io,co").split(",") if t.strip()]
TELEGRAM_SECRET = os.environ.get("TELEGRAM_SECRET") or (
    hashlib.sha256(TELEGRAM_TOKEN.encode()).hexdigest()[:40] if TELEGRAM_TOKEN else "")
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL", "")).rstrip("/")
TG_API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"

app = Flask(__name__)
claude = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY or "missing")
_seen = set()
_lock = threading.Lock()
UA = {"User-Agent": "domain-bot/1.0"}

DOMAIN_RE = re.compile(r"\b((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})\b", re.I)


# ---------- تيليغرام ----------
def tg_send(chat_id, text):
    for i in range(0, len(text), 4000):
        requests.post(f"{TG_API}/sendMessage", json={
            "chat_id": chat_id, "text": text[i:i + 4000], "disable_web_page_preview": True}, timeout=30)


def tg_set_webhook():
    if not (TELEGRAM_TOKEN and PUBLIC_URL):
        return "ناقص TELEGRAM_TOKEN ولا PUBLIC_URL"
    return requests.post(f"{TG_API}/setWebhook", json={
        "url": f"{PUBLIC_URL}/telegram", "secret_token": TELEGRAM_SECRET,
        "allowed_updates": ["message"]}, timeout=30).text


# ---------- واش متاح؟ (RDAP ومن بعد WHOIS) ----------
_rdap_map = {}
_whois_srv = {"ma": "whois.registre.ma"}


def rdap_base(tld):
    if not _rdap_map:
        data = requests.get("https://data.iana.org/rdap/dns.json", timeout=20, headers=UA).json()
        for tlds, urls in data.get("services", []):
            for t in tlds:
                _rdap_map[t.lower()] = urls[0].rstrip("/") + "/"
    return _rdap_map.get(tld)


def whois_query(server, q):
    with socket.create_connection((server, 43), timeout=15) as s:
        s.sendall((q + "\r\n").encode())
        chunks = []
        while True:
            b = s.recv(4096)
            if not b:
                break
            chunks.append(b)
    return b"".join(chunks).decode("utf-8", "ignore")


def whois_server(tld):
    if tld not in _whois_srv:
        m = re.search(r"^whois:\s*(\S+)", whois_query("whois.iana.org", tld), re.M | re.I)
        _whois_srv[tld] = m.group(1) if m else None
    return _whois_srv[tld]


NOT_FOUND = ("no match", "not found", "no data found", "no entries found", "status: free",
             "no object found", "domain not found", "object does not exist", "is free", "available for registration")


def parse_whois_date(text, keys):
    for k in keys:
        m = re.search(rf"^\s*{k}\s*:\s*(\S+)", text, re.M | re.I)
        if m:
            return m.group(1)[:10]
    return None


def lookup(domain):
    """كيرجع: {"status": available/taken/unknown, created, expires, registrar, source}"""
    tld = domain.rsplit(".", 1)[-1].lower()
    try:
        base = rdap_base(tld)
        if base:
            r = requests.get(f"{base}domain/{domain}", timeout=20, headers=UA)
            if r.status_code == 404:
                return {"status": "available", "source": "RDAP"}
            if r.ok:
                j = r.json()
                ev = {e.get("eventAction"): (e.get("eventDate") or "")[:10] for e in j.get("events", [])}
                registrar = None
                for ent in j.get("entities", []):
                    if "registrar" in ent.get("roles", []):
                        for item in (ent.get("vcardArray") or [None, []])[1]:
                            if item[0] == "fn":
                                registrar = item[3]
                return {"status": "taken", "created": ev.get("registration"), "expires": ev.get("expiration"),
                        "registrar": registrar, "source": "RDAP"}
    except Exception:  # noqa: BLE001
        pass
    try:
        srv = whois_server(tld)
        if srv:
            text = whois_query(srv, domain)
            low = text.lower()
            if any(k in low for k in NOT_FOUND):
                return {"status": "available", "source": "WHOIS"}
            return {"status": "taken", "source": "WHOIS",
                    "created": parse_whois_date(text, ["creation date", "created", "registered on", "registration time"]),
                    "expires": parse_whois_date(text, ["registry expiry date", "expiration date", "expiry date", "expires"]),
                    "registrar": (re.search(r"^\s*registrar\s*:\s*(.+)$", text, re.M | re.I) or [None, None])[1]}
    except Exception:  # noqa: BLE001
        pass
    return {"status": "unknown"}


# ---------- التاريخ (Wayback Machine) ----------
def history(domain):
    def one(limit):
        r = requests.get("https://web.archive.org/cdx/search/cdx", timeout=20, headers=UA, params={
            "url": domain, "output": "json", "fl": "timestamp", "limit": limit})
        rows = r.json()[1:] if r.ok and r.text.strip() else []
        return rows[0][0][:4] if rows else None
    try:
        first = one(1)
        last = one(-1) if first else None
        return {"first": first, "last": last or first}
    except Exception:  # noqa: BLE001
        return None


# ---------- SEO (Open PageRank) ----------
def seo(domains):
    if not OPR_API_KEY or not domains:
        return {}
    try:
        r = requests.get("https://openpagerank.com/api/v1.0/getPageRank", timeout=25,
                         headers={"API-OPR": OPR_API_KEY}, params=[("domains[]", d) for d in domains[:100]])
        return {x["domain"]: x for x in r.json().get("response", []) if x.get("status_code") == 200}
    except Exception:  # noqa: BLE001
        return {}


# ---------- جودة السمية ----------
TLD_SCORE = {"com": 25, "ma": 20, "io": 15, "co": 15, "net": 12, "org": 12, "ai": 15, "app": 12, "shop": 10}
VOWELS = set("aeiouy")


def name_quality(domain):
    name, tld = domain.lower().rsplit(".", 1)
    name = name.split(".")[-1]
    score, notes = 0, []
    n = len(name)
    pts = 35 if n <= 6 else 30 if n <= 9 else 22 if n <= 12 else 12 if n <= 15 else 5
    score += pts
    notes.append("قصير" if n <= 9 else "متوسط" if n <= 12 else "طويل")
    score += TLD_SCORE.get(tld, 6)
    if tld in ("com", "ma"):
        notes.append(f".{tld} 👍")
    if "-" in name:
        score -= 10
        notes.append("فيه -")
    if any(c.isdigit() for c in name):
        score -= 8
        notes.append("فيه أرقام")
    # ساهل ينطق: ما فيهش بزاف ديال الحروف الساكنة مجموعين
    worst = max((len(m) for m in re.findall(r"[^aeiouy\d-]+", name)), default=0)
    vr = sum(c in VOWELS for c in name) / max(n, 1)
    if worst <= 3 and 0.25 <= vr <= 0.65:
        score += 25
        notes.append("ساهل ينطق")
    elif worst <= 4:
        score += 12
    else:
        notes.append("صعيب ينطق")
    if re.search(r"(.)\1\1", name):
        score -= 5
    score += 15 if n >= 3 else 0
    return max(0, min(100, score)), "، ".join(notes)


# ---------- التقرير ----------
def fmt_report(domain, info, hist, rank):
    q, why = name_quality(domain)
    st = {"available": "✅ متاح", "taken": "❌ محجوز", "unknown": "❔ ما عرفتش"}[info["status"]]
    lines = [f"🌐 {domain} — {st}", f"⭐ جودة السمية: {q}/100 ({why})"]
    if info["status"] == "taken":
        if info.get("created"):
            try:
                age = (datetime.now() - datetime.fromisoformat(info["created"][:10])).days // 365
                lines.append(f"📅 تسجل: {info['created'][:10]} (عندو {age} عام)")
            except ValueError:
                lines.append(f"📅 تسجل: {info['created']}")
        if info.get("expires"):
            lines.append(f"⌛ كيسالي: {info['expires'][:10]}")
        if info.get("registrar"):
            lines.append(f"🏢 Registrar: {info['registrar'].strip()}")
    if hist is not None:
        if hist["first"]:
            used = f"🕰️ مستعمل من قبل: أول أرشيف {hist['first']}، آخر واحد {hist['last']}"
            if info["status"] == "available":
                used += " ← دومين قديم سالا، يقدر يكون عندو backlinks"
            lines.append(used)
        else:
            lines.append("🕰️ حتى أرشيف: جديد، ما تستعملش من قبل")
    if rank:
        lines.append(f"📈 SEO: PageRank {rank.get('page_rank_decimal')}/10، الترتيب {rank.get('rank') or '—'}")
    elif not OPR_API_KEY:
        lines.append("📈 SEO: زيد OPR_API_KEY باش يبان")
    return "\n".join(lines)


def check_domains(domains):
    domains = list(dict.fromkeys(d.lower() for d in domains))[:10]
    with ThreadPoolExecutor(8) as ex:
        infos = list(ex.map(lookup, domains))
        hists = list(ex.map(history, domains))
    ranks = seo(domains)
    return [fmt_report(d, i, h, ranks.get(d)) for d, i, h in zip(domains, infos, hists)]


def ideas(text):
    if not ANTHROPIC_API_KEY:
        return "ناقص ANTHROPIC_API_KEY باش نعطيك أفكار."
    msg = claude.messages.create(model=CLAUDE_MODEL, max_tokens=800, messages=[{"role": "user", "content": (
        f"عطيني 20 سمية ديال دومين (بلا extension) لهاد الفكرة: «{text}».\n"
        "قصار (4-12 حرف)، ساهلين ينطقو ويتعقلو، بلا أرقام وبلا -، حروف لاتينية صغار. "
        'جاوب غير بـ JSON: {"names": ["..."]}')}])
    raw = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", raw, re.S)
    names = [re.sub(r"[^a-z0-9-]", "", n.lower()) for n in json.loads(m.group(0)).get("names", [])] if m else []
    cands = [f"{n}.{t}" for n in names if n for t in DEFAULT_TLDS[:2]]
    with ThreadPoolExecutor(10) as ex:
        res = list(ex.map(lookup, cands))
    free = sorted((d for d, r in zip(cands, res) if r["status"] == "available"),
                  key=lambda d: -name_quality(d)[0])[:10]
    if not free:
        return "ما لقيت حتى سمية متاحة 😕 جرب فكرة أخرى ولا كلمات أخرين."
    lines = [f"💡 سميات متاحين لـ «{text}»:"]
    lines += [f"✅ {d} — ⭐ {name_quality(d)[0]}/100" for d in free]
    lines.append("\nصيفط ليا شي وحدة منهم باش نعطيك التفاصيل كاملين.")
    return "\n".join(lines)


HELP = ("سلام 👋 أنا البوت ديال الدومينات.\n\n"
        "🔎 صيفط ليا دومين ولا بزاف (مثلا: monsite.ma example.com) ونقولك:\n"
        "متاح ولا لا، جودة السمية، العمر، واش تستعمل من قبل، و SEO.\n\n"
        "💡 ولا صيفط ليا فكرة بلا نقطة (مثلا: مطعم إيطالي فكازا) ونعطيك سميات متاحين.\n\n"
        f"🌍 اللي كنقلب فيهم للأفكار: {', '.join('.' + t for t in DEFAULT_TLDS[:2])}")


def handle(msg):
    chat_id = msg["chat"]["id"]
    uid = str(msg.get("from", {}).get("id", ""))
    if uid not in ALLOWED_TELEGRAM_IDS and str(chat_id) not in ALLOWED_TELEGRAM_IDS:
        tg_send(chat_id, f"⛔ ما عندكش الحق.\nالـ ID ديالك: {uid}\nزيدو فـ ALLOWED_TELEGRAM_IDS فـ Render.")
        return
    text = (msg.get("text") or "").strip()
    try:
        if not text or text.startswith("/start") or text.startswith("/help"):
            tg_send(chat_id, HELP)
            return
        found = DOMAIN_RE.findall(text.lower())
        if found:
            tg_send(chat_id, "⏳ كنفحص...")
            tg_send(chat_id, "\n\n".join(check_domains(found)))
        else:
            tg_send(chat_id, "⏳ كنقلب على سميات...")
            tg_send(chat_id, ideas(text))
    except Exception as e:  # noqa: BLE001
        app.logger.exception("error")
        tg_send(chat_id, f"❌ وقع مشكل: {e}")


@app.post("/telegram")
def incoming():
    if not TELEGRAM_TOKEN or request.headers.get("X-Telegram-Bot-Api-Secret-Token") != TELEGRAM_SECRET:
        return "forbidden", 403
    upd = request.get_json(silent=True) or {}
    msg = upd.get("message")
    if msg and ("text" in msg):
        with _lock:
            if upd.get("update_id") in _seen:
                return "ok", 200
            _seen.add(upd.get("update_id"))
        threading.Thread(target=handle, args=(msg,), daemon=True).start()
    return "ok", 200


@app.get("/telegram/setup")
def setup():
    return tg_set_webhook()


@app.get("/")
def health():
    miss = [k for k, v in {"TELEGRAM_TOKEN": TELEGRAM_TOKEN, "ALLOWED_TELEGRAM_IDS": ALLOWED_TELEGRAM_IDS,
                           "ANTHROPIC_API_KEY": ANTHROPIC_API_KEY}.items() if not v]
    extra = "" if OPR_API_KEY else "<br>اختياري: OPR_API_KEY (SEO)"
    return "Domain bot خدام ✅" + (("<br>ناقص: " + ", ".join(miss)) if miss else "") + extra


def _auto_webhook():
    try:
        info = requests.get(f"{TG_API}/getWebhookInfo", timeout=30).json().get("result", {})
        if info.get("url") != f"{PUBLIC_URL}/telegram":
            app.logger.info(tg_set_webhook())
    except Exception:  # noqa: BLE001
        app.logger.exception("auto webhook")


if TELEGRAM_TOKEN and PUBLIC_URL:
    threading.Timer(5, _auto_webhook).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
