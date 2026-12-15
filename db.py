"""
الذاكرة الدايمة ديال البوت: key/value (الطلبات، الكليان، الكودات، الروابط، الهضرة).
Postgres فابور بحال Neon، ولا SQLite للتجربة.

DATABASE_URL:
  postgresql://user:pass@host/dbname?sslmode=require   (Neon / Supabase)
  sqlite:////tmp/lm-darb/bot.db                         (تجربة محلية)
إلا ما كانش DATABASE_URL، البوت كيخدم بلا داتا بيز (بحال قبل).
"""
import json
import os
import ssl
import threading
from datetime import datetime
from urllib.parse import parse_qs, unquote, urlparse

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

_lock = threading.Lock()
_conn = None
_kind = None  # "pg" ولا "sqlite"


def enabled():
    return bool(DATABASE_URL)


def _connect():
    global _conn, _kind
    if _conn is not None:
        return _conn
    u = urlparse(DATABASE_URL)
    if u.scheme.startswith("sqlite"):
        import sqlite3
        path = DATABASE_URL.split("sqlite:///", 1)[1]
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        _conn = sqlite3.connect(path, check_same_thread=False)
        _kind = "sqlite"
    else:
        import pg8000.dbapi
        q = parse_qs(u.query)
        ctx = None
        if q.get("sslmode", ["require"])[0] != "disable":
            ctx = ssl.create_default_context()
        _conn = pg8000.dbapi.connect(
            user=unquote(u.username or ""), password=unquote(u.password or ""),
            host=u.hostname, port=u.port or 5432, database=(u.path or "/").lstrip("/") or "postgres",
            ssl_context=ctx, timeout=30)
        _conn.autocommit = True
        _kind = "pg"
    _init()
    return _conn


def _sql(q):
    return q.replace("?", "%s") if _kind == "pg" else q


def _exec(q, args=(), fetch=False):
    """كيعاود يتكونيكطا مرة وحدة إلا طاح الكونيكسيون (Neon كيعس)."""
    global _conn
    with _lock:
        for attempt in (1, 2):
            try:
                c = _connect().cursor()
                c.execute(_sql(q), args)
                rows = c.fetchall() if fetch else None
                if _kind == "sqlite":
                    _conn.commit()
                return rows
            except Exception:
                if attempt == 2:
                    raise
                try:
                    _conn.close()
                except Exception:  # noqa: BLE001
                    pass
                _conn = None


def _init():
    c = _conn.cursor()
    c.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT, updated TEXT)")
    if _kind == "sqlite":
        _conn.commit()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------- key/value ----------
def kv_get(k, default=None):
    rows = _exec("SELECT v FROM kv WHERE k = ?", (k,), fetch=True)
    return json.loads(rows[0][0]) if rows else default


def kv_set(k, v):
    _exec("INSERT INTO kv (k, v, updated) VALUES (?, ?, ?) "
          "ON CONFLICT (k) DO UPDATE SET v = excluded.v, updated = excluded.updated",
          (k, json.dumps(v, ensure_ascii=False), now()))


def kv_del(k):
    _exec("DELETE FROM kv WHERE k = ?", (k,))


# ---------- المسح ديال الداتا القديمة ديال المطعم (الستوك والإنفونتير) ----------
OLD_TABLES = ("inventory_lines", "inventories", "files")
KEEP_KEYS = ("bird_whsec", "orders_open", "wipe_pending")  # السر ديال Bird خاصو يبقى، والباقي ديال المتجر
KEEP_PREFIXES = ("bm_", "shop_", "order:", "dl:")


def _table_exists(name):
    if _kind == "pg":
        rows = _exec("SELECT to_regclass(?)", (f"public.{name}",), fetch=True)
        return bool(rows and rows[0][0])
    rows = _exec("SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (name,), fetch=True)
    return bool(rows)


def old_keys():
    keys = [r[0] for r in (_exec("SELECT k FROM kv", fetch=True) or [])]
    return sorted(k for k in keys if k not in KEEP_KEYS and not k.startswith(KEEP_PREFIXES))


def stock_summary():
    """شنو غادي يتمسح: عدد السطور فكل جدول قديم، والمفاتيح القديمة فـ kv."""
    _connect()
    tables = {}
    for t in OLD_TABLES:
        if _table_exists(t):
            tables[t] = _exec(f"SELECT COUNT(*) FROM {t}", fetch=True)[0][0]
    return {"tables": tables, "keys": old_keys()}


def wipe_stock():
    """كيمسح نهائيا الجداول ديال الإنفونتير والفيشيات، وكاع المفاتيح القديمة. كيخلي المتجر وBird."""
    before = stock_summary()
    for t in OLD_TABLES:
        if t in before["tables"]:
            _exec(f"DROP TABLE {t}")
    for k in before["keys"]:
        kv_del(k)
    return before
