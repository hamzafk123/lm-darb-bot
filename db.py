"""
الذاكرة الدايمة ديال البوت (Postgres فابور بحال Neon، ولا SQLite للتجربة).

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
SCOPE = "lmdarb"  # الفيشيات مشتركين بين تيليغرام وواتساب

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
    blob = "BYTEA" if _kind == "pg" else "BLOB"
    serial = "SERIAL PRIMARY KEY" if _kind == "pg" else "INTEGER PRIMARY KEY AUTOINCREMENT"
    c = _conn.cursor()
    for q in (
        f"CREATE TABLE IF NOT EXISTS files (scope TEXT, kind TEXT, name TEXT, data {blob}, updated TEXT, "
        "PRIMARY KEY (scope, kind))",
        "CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT, updated TEXT)",
        f"CREATE TABLE IF NOT EXISTS inventories (id {serial}, scope TEXT, inv_date TEXT, created TEXT, "
        "summary TEXT)",
        "CREATE TABLE IF NOT EXISTS inventory_lines (inventory_id INTEGER, item TEXT, counted REAL, "
        "transfers REAL, physique REAL)",
    ):
        c.execute(q)
    if _kind == "sqlite":
        _conn.commit()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------- الفيشيات ----------
def put_file(kind, name, data):
    _exec("INSERT INTO files (scope, kind, name, data, updated) VALUES (?, ?, ?, ?, ?) "
          "ON CONFLICT (scope, kind) DO UPDATE SET name = excluded.name, data = excluded.data, "
          "updated = excluded.updated", (SCOPE, kind, name, data, now()))


def get_file(kind):
    rows = _exec("SELECT name, data FROM files WHERE scope = ? AND kind = ?", (SCOPE, kind), fetch=True)
    return (rows[0][0], bytes(rows[0][1])) if rows else (None, None)


def del_file(kind):
    _exec("DELETE FROM files WHERE scope = ? AND kind = ?", (SCOPE, kind))


def list_files():
    return _exec("SELECT kind, name, updated FROM files WHERE scope = ?", (SCOPE,), fetch=True) or []


# ---------- key/value (المحلات، الهضرة...) ----------
def kv_get(k, default=None):
    rows = _exec("SELECT v FROM kv WHERE k = ?", (k,), fetch=True)
    return json.loads(rows[0][0]) if rows else default


def kv_set(k, v):
    _exec("INSERT INTO kv (k, v, updated) VALUES (?, ?, ?) "
          "ON CONFLICT (k) DO UPDATE SET v = excluded.v, updated = excluded.updated",
          (k, json.dumps(v, ensure_ascii=False), now()))


def kv_del(k):
    _exec("DELETE FROM kv WHERE k = ?", (k,))


# ---------- تاريخ الإنفونتير ----------
def save_inventory(inv_date, lines, summary):
    """lines: [(item, counted, transfers, physique)]"""
    created = now()
    _exec("INSERT INTO inventories (scope, inv_date, created, summary) VALUES (?, ?, ?, ?)",
          (SCOPE, inv_date, created, summary))
    rows = _exec("SELECT id FROM inventories WHERE scope = ? AND created = ? ORDER BY id DESC",
                 (SCOPE, created), fetch=True)
    inv_id = rows[0][0]
    for item, counted, transfers, physique in lines:
        _exec("INSERT INTO inventory_lines (inventory_id, item, counted, transfers, physique) "
              "VALUES (?, ?, ?, ?, ?)", (inv_id, item, counted, transfers, physique))
    return inv_id


def recent_inventories(limit=10):
    """كيرجع [(id, inv_date, created, {item: physique})] من الجديد للقديم."""
    invs = _exec("SELECT id, inv_date, created FROM inventories WHERE scope = ? ORDER BY id DESC LIMIT ?",
                 (SCOPE, limit), fetch=True) or []
    out = []
    for inv_id, d, created in invs:
        lines = _exec("SELECT item, physique FROM inventory_lines WHERE inventory_id = ?",
                      (inv_id,), fetch=True) or []
        out.append((inv_id, d, created, {i: p for i, p in lines}))
    return out


def delete_inventories():
    _exec("DELETE FROM inventory_lines WHERE inventory_id IN (SELECT id FROM inventories WHERE scope = ?)",
          (SCOPE,))
    _exec("DELETE FROM inventories WHERE scope = ?", (SCOPE,))


def update_inventory_value(inv_date, item, value):
    """كيصلح رقم فإنفونتير محفوظ (آخر واحد ديال داك النهار)."""
    rows = _exec("SELECT id FROM inventories WHERE scope = ? AND inv_date = ? ORDER BY id DESC LIMIT 1",
                 (SCOPE, inv_date), fetch=True)
    if not rows:
        return False
    inv_id = rows[0][0]
    hit = _exec("SELECT item FROM inventory_lines WHERE inventory_id = ? AND item = ?", (inv_id, item), fetch=True)
    if hit:
        _exec("UPDATE inventory_lines SET physique = ?, counted = ? WHERE inventory_id = ? AND item = ?",
              (value, value, inv_id, item))
    else:
        _exec("INSERT INTO inventory_lines (inventory_id, item, counted, transfers, physique) VALUES (?, ?, ?, 0, ?)",
              (inv_id, item, value, value))
    return True
