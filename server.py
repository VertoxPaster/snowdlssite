import base64
import calendar
import hashlib
import hmac
import http.server
import logging
from logging.handlers import RotatingFileHandler
import math
import struct
import json
import os
import re
import secrets
import threading
import psycopg2
import psycopg2.extras
import psycopg2.errors
import psycopg2.pool
import sys
import traceback
import time
import urllib.request
import urllib.parse
import urllib.error
from urllib.parse import urlsplit, unquote
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ROOT = os.path.dirname(os.path.abspath(__file__))
UPLOADS_LOCAL = os.environ.get("UPLOADS_DIR") or os.path.join(ROOT, "uploads", "local")
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")
TRUST_PROXY = os.environ.get("TRUST_PROXY", "0") == "1"
DATABASE_URL = os.environ["DATABASE_URL"]
PORT = int(os.environ.get("PORT", "8080"))
MAX_JSON = 64 * 1024
MAX_UPLOAD = 3 * 1024 * 1024
UPLOAD_PATHS = ("/api/profile/me/avatar", "/api/profile/me/cover")
MIN_PW, MAX_PW = 8, 128
LOADER_TTL = 300
TERMS_VERSION = "2026-11-24"
LOADER_ALLOWED = {
    ("GET", "/api/loader/download"),
}

DEFAULT_PAK_URL = "https://github.com/VertoxPaster/gfdsgfdgfdgffdg/releases/download/snowclient/mixin-cache.bin"
LAUNCHER_ATTEST_KEY = b"SNOW_LAUNCHER_ATTEST_2026_V3"

LOG_DIR = os.path.join(ROOT, "logs")
os.makedirs(LOG_DIR, exist_ok=True)
SERVER_LOG_PATH = os.path.join(LOG_DIR, "server.log")

logger = logging.getLogger("snowclient.server")
logger.setLevel(logging.DEBUG)
logger.propagate = False

if not logger.handlers:
    _fmt = logging.Formatter(
        "%(asctime)s.%(msecs)03d [%(levelname)s] [%(threadName)s] %(message)s",
        "%Y-%m-%d %H:%M:%S",
    )
    _sh = logging.StreamHandler(sys.stdout)
    _sh.setLevel(logging.DEBUG)
    _sh.setFormatter(_fmt)
    _fh = RotatingFileHandler(SERVER_LOG_PATH, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8")
    _fh.setLevel(logging.DEBUG)
    _fh.setFormatter(_fmt)
    logger.addHandler(_sh)
    logger.addHandler(_fh)

_db_lock = threading.RLock()
_pool = psycopg2.pool.ThreadedConnectionPool(1, 8, DATABASE_URL)
_pool_sem = threading.BoundedSemaphore(8)

_USED_NONCES = {}
_NONCE_LOCK = threading.Lock()
_NONCE_TTL = 180

_SESSION_PAK_TTL = 600

_BASE_PAK_CACHE_LOCK = threading.Lock()
_BASE_PAK_MEM_CACHE = {"key": None, "data": None}


def _load_disk_manifest() -> dict:
    for path in (
        os.path.join(ROOT, "dist_guard", "manifest.json"),
        os.path.join(ROOT, "static", "manifest.json"),
        os.environ.get("MANIFEST_PATH", "").strip(),
    ):
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
            except Exception:
                pass
    return {}


def _verify_launcher_attestation(h, body: dict, hwid: str, nonce: str, client_pub: str) -> tuple[bool, str]:
    if (h.headers.get("X-Snow-Client") or "").strip() != "1":
        return False, "Неподдерживаемый клиент (обновите лаунчер)"

    loader_hash = str(body.get("loader_hash") or "").strip().lower()
    attestation = str(body.get("attestation") or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", loader_hash) or not re.fullmatch(r"[0-9a-f]{64}", attestation):
        return False, "Ошибка аттестации лаунчера"

    expected_loader = os.environ.get("LOADER_SHA256", "").strip().lower()
    if expected_loader and not secrets.compare_digest(loader_hash, expected_loader):
        return False, "Вышла новая версия лаунчера. Скачайте актуальную сборку в кабинете."

    msg = f"{loader_hash}:{hwid}:{nonce}:{client_pub}".encode("utf-8")
    expected_mac = hmac.new(LAUNCHER_ATTEST_KEY, msg, hashlib.sha256).hexdigest()
    if not secrets.compare_digest(attestation, expected_mac):
        return False, "Недействительная подпись сессии лаунчера"

    return True, ""


def _store_session_pak(pak_token: str, session_key: bytes, hwid: str) -> None:
    now = time.time()
    _db("DELETE FROM session_paks WHERE created_at < ?", (now - _SESSION_PAK_TTL,))
    _db(
        "INSERT INTO session_paks(token, session_key, hwid, created_at) VALUES(?, ?, ?, ?)"
        " ON CONFLICT (token) DO UPDATE SET session_key=EXCLUDED.session_key, hwid=EXCLUDED.hwid, created_at=EXCLUDED.created_at",
        (pak_token, session_key.hex(), hwid, now),
    )


def _pop_session_pak(pak_token: str) -> dict | None:
    now = time.time()
    row = _db1("SELECT session_key, hwid, created_at FROM session_paks WHERE token=?", (pak_token,))
    if not row or (now - float(row["created_at"]) > _SESSION_PAK_TTL):
        _db("DELETE FROM session_paks WHERE token=?", (pak_token,))
        return None
    return {
        "key": bytes.fromhex(row["session_key"]),
        "hwid": row["hwid"],
        "ts": float(row["created_at"]),
    }


def _get_base_pak_bytes() -> bytes:
    local_path = os.environ.get("BASE_PAK_PATH", "").strip()
    if local_path and os.path.isfile(local_path):
        with open(local_path, "rb") as f:
            return f.read()

    disk_mf = _load_disk_manifest()
    pak_url = os.environ.get("PAK_URL", "").strip() or DEFAULT_PAK_URL
    expected_sha = os.environ.get("PAK_SHA256", "").strip().lower() or str(disk_mf.get("pakSha256") or "").lower()
    cache_key = expected_sha if expected_sha else hashlib.sha256(pak_url.encode("utf-8")).hexdigest()[:16]

    with _BASE_PAK_CACHE_LOCK:
        if _BASE_PAK_MEM_CACHE["key"] == cache_key and _BASE_PAK_MEM_CACHE["data"]:
            return _BASE_PAK_MEM_CACHE["data"]

        logger.info("Downloading base pak from remote: url=%s", pak_url)
        headers = {"User-Agent": "Mozilla/5.0 SnowClient-Server/2.0"}
        gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
        if gh_token and "github.com" in pak_url:
            headers["Authorization"] = f"Bearer {gh_token}"

        req = urllib.request.Request(pak_url, headers=headers)
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = resp.read()

        if len(data) < 12 or data[:8] != b"SNOWENC2":
            raise ValueError(
                f"Downloaded file is not SNOWENC2 (size={len(data)}, head={data[:24]!r}) — check if GitHub repo is public"
            )

        if expected_sha:
            actual_sha = hashlib.sha256(data).hexdigest()
            if actual_sha != expected_sha:
                raise ValueError(f"Base pak SHA256 mismatch: expected {expected_sha}, got {actual_sha}")

        _BASE_PAK_MEM_CACHE["key"] = cache_key
        _BASE_PAK_MEM_CACHE["data"] = data
        logger.info("Cached base pak in memory (%d bytes)", len(data))
        return data


def _build_session_rekeyed_pak(raw: bytes, storage_key: bytes, session_key: bytes) -> bytes:
    if len(raw) < 12 or raw[:8] != b"SNOWENC2":
        raise ValueError("Invalid SNOWENC2 container header")

    count = struct.unpack("<I", raw[8:12])[0]
    pos = 12
    aes_storage = AESGCM(storage_key)
    aes_session = AESGCM(session_key)

    out = bytearray()
    out += b"SNOWENC2"
    out += struct.pack("<I", count)

    found_routes = False
    for _ in range(count):
        if pos + 2 > len(raw):
            raise ValueError("Truncated SNOWENC2 name length")
        name_len = struct.unpack("<H", raw[pos : pos + 2])[0]
        pos += 2
        if pos + name_len + 1 + 12 + 16 + 4 > len(raw):
            raise ValueError("Truncated SNOWENC2 entry header")

        name_b = raw[pos : pos + name_len]
        pos += name_len

        entry_type = raw[pos]
        pos += 1

        iv = raw[pos : pos + 12]
        pos += 12

        tag = raw[pos : pos + 16]
        pos += 16

        ct_len = struct.unpack("<I", raw[pos : pos + 4])[0]
        pos += 4
        if pos + ct_len > len(raw):
            raise ValueError("Truncated SNOWENC2 ciphertext")

        ct = raw[pos : pos + ct_len]
        pos += ct_len

        if entry_type == 2 and name_b == b"__routes__":
            plain_routes = aes_storage.decrypt(iv, ct + tag, name_b)
            new_iv = os.urandom(12)
            new_ct_tag = aes_session.encrypt(new_iv, plain_routes, name_b)
            new_ct, new_tag = new_ct_tag[:-16], new_ct_tag[-16:]

            out += struct.pack("<H", name_len)
            out += name_b
            out += struct.pack("<B", entry_type)
            out += new_iv
            out += new_tag
            out += struct.pack("<I", len(new_ct))
            out += new_ct
            found_routes = True
        else:
            out += struct.pack("<H", name_len)
            out += name_b
            out += struct.pack("<B", entry_type)
            out += iv
            out += tag
            out += struct.pack("<I", ct_len)
            out += ct

    if pos != len(raw):
        raise ValueError("Trailing bytes in SNOWENC2 container")
    if not found_routes:
        raise ValueError("Missing __routes__ block in SNOWENC2 container")

    return bytes(out)


def _consume_nonce(nonce_hex: str) -> bool:
    now = time.time()
    with _NONCE_LOCK:
        expired = [k for k, ts in _USED_NONCES.items() if now - ts > _NONCE_TTL]
        for k in expired:
            del _USED_NONCES[k]
        if nonce_hex in _USED_NONCES:
            return False
        if len(_USED_NONCES) > 50000:
            oldest = sorted(_USED_NONCES.items(), key=lambda x: x[1])[:10000]
            for k, _ in oldest:
                del _USED_NONCES[k]
        _USED_NONCES[nonce_hex] = now
        return True


def _validate_crypto_env():
    val = os.environ.get("MOD_MASTER_KEY", "").strip()
    try:
        raw = bytes.fromhex(val)
    except ValueError:
        raw = b""
    if len(raw) != 32:
        raise RuntimeError("MOD_MASTER_KEY must be a 64-character hex string (32 bytes)")


def _run(sql, params=(), want_rows=True):
    with _pool_sem:
        return _run_inner(sql, params, want_rows)


def _run_inner(sql, params=(), want_rows=True):
    sql = sql.replace("?", "%s")
    last = None
    for attempt in range(2):
        conn = _pool.getconn()
        try:
            conn.autocommit = True
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute(sql, params)
                rows = cur.fetchall() if (want_rows and cur.description) else []
            _pool.putconn(conn)
            return rows
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
            last = e
            _pool.putconn(conn, close=True)
        except Exception:
            _pool.putconn(conn)
            raise
    raise last


def _db(sql, params=()):
    return _run(sql, params)


def _db1(sql, params=()):
    rows = _db(sql, params)
    return rows[0] if rows else None


def _exec_script(script):
    for stmt in [x.strip() for x in script.split(";") if x.strip()]:
        _run(stmt, (), False)


def init_db():
    _exec_script(
        """
        CREATE TABLE IF NOT EXISTS users(
            id SERIAL PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            pass_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            balance DOUBLE PRECISION NOT NULL DEFAULT 0,
            total_deposits DOUBLE PRECISION NOT NULL DEFAULT 0,
            total_purchases DOUBLE PRECISION NOT NULL DEFAULT 0,
            display_name TEXT DEFAULT '',
            bio TEXT DEFAULT '',
            avatar TEXT DEFAULT '',
            cover TEXT DEFAULT '',
            ref_code TEXT,
            ref_uses INTEGER NOT NULL DEFAULT 0,
            ref_earned DOUBLE PRECISION NOT NULL DEFAULT 0,
            hwid TEXT DEFAULT '',
            hwid_bound_at TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tokens(
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS inventory(
            user_id INTEGER NOT NULL,
            cosmetic_id INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 0,
            granted_at TEXT NOT NULL,
            PRIMARY KEY(user_id, cosmetic_id)
        );
        CREATE TABLE IF NOT EXISTS purchases(
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            title TEXT,
            price DOUBLE PRECISION NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'buy',
            purchased_at TEXT NOT NULL,
            expires_at TEXT
        );
        CREATE TABLE IF NOT EXISTS keys(
            key TEXT PRIMARY KEY,
            product_id INTEGER NOT NULL,
            created_by INTEGER,
            used_by INTEGER,
            used_at TEXT,
            created_at TEXT NOT NULL
        );
        """
    )


def _pbkdf2(pw, salt, it):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), it).hex()


def hash_password(pw):
    salt = secrets.token_hex(16)
    return "i600000$%s$%s" % (salt, _pbkdf2(pw, salt, 600000))


def check_password(pw, stored):
    try:
        if stored.startswith("i"):
            it, salt, h = stored.split("$", 2)
            return secrets.compare_digest(_pbkdf2(pw, salt, int(it[1:])), h)
        salt, h = stored.split("$", 1)
        return secrets.compare_digest(_pbkdf2(pw, salt, 60000), h)
    except ValueError:
        return False


_DUMMY = {}


def _dummy_hash():
    if "h" not in _DUMMY:
        _DUMMY["h"] = hash_password(secrets.token_hex(8))
    return _DUMMY["h"]


def _th(token):
    return hashlib.sha256(token.encode()).hexdigest()


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + ".000Z"


def has_active_subscription(u):
    if not u:
        return False
    if u.get("role") in ("admin", "beta_tester", "moderator"):
        return True
    row = _db1(
        "SELECT id FROM purchases WHERE user_id=? AND (expires_at IS NULL OR expires_at='') LIMIT 1",
        (u["id"],),
    )
    if row:
        return True
    row_exp = _db1(
        "SELECT id FROM purchases WHERE user_id=? AND expires_at > ? LIMIT 1",
        (u["id"], now_iso()),
    )
    return bool(row_exp)


def subscription_info(u) -> dict:
    """Остаток и общий срок подписки в днях для лаунчера."""
    lifetime = {"sub_lifetime": True, "sub_left": 0, "sub_total": 0}
    if u.get("role") in ("admin", "beta_tester", "moderator"):
        return lifetime
    if _db1("SELECT id FROM purchases WHERE user_id=? AND (expires_at IS NULL OR expires_at='') LIMIT 1", (u["id"],)):
        return lifetime
    now = now_iso()
    last = _db1("SELECT expires_at FROM purchases WHERE user_id=? AND expires_at > ? ORDER BY expires_at DESC LIMIT 1", (u["id"], now))
    first = _db1("SELECT purchased_at FROM purchases WHERE user_id=? AND expires_at > ? ORDER BY purchased_at ASC LIMIT 1", (u["id"], now))
    none = {"sub_lifetime": False, "sub_left": -1, "sub_total": 0}
    if not last or not first:
        return none
    try:
        ts = lambda s: calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
        end, start = ts(last["expires_at"]), ts(first["purchased_at"])
    except (ValueError, TypeError):
        return none
    left = max(0, -int(-(end - time.time()) // 86400))
    total = max(left, int(round((end - start) / 86400)))
    return {"sub_lifetime": False, "sub_left": left, "sub_total": total}


def user_json(u):
    name = u["username"]
    hwid_val = (u.get("hwid") or "").strip()
    return {
        "id": u["id"],
        "username": u["username"],
        "display_name": name,
        "displayName": name,
        "email": u["email"],
        "role": u["role"],
        "balance": u["balance"],
        "totalDeposits": u["total_deposits"],
        "totalPurchases": u["total_purchases"],
        "avatar": u["avatar"],
        "avatar_url": u["avatar"],
        "cover": u["cover"],
        "bio": u["bio"],
        "hwid": hwid_val,
        "hwid_bound_at": u.get("hwid_bound_at") or "",
        "has_subscription": has_active_subscription(u),
        "launch_count": int(u.get("launch_count") or 0),
        "last_launch_at": u.get("last_launch_at") or "",
        "is_blocked": False,
        "isBlocked": False,
        "is_verified": False,
        "created_at": u["created_at"],
        "presence": {"status": "online", "mode": "online", "online": True},
        "friendship_status": None,
    }


def public_user_json(u):
    d = user_json(u)
    for k in (
        "email", "balance", "totalDeposits", "totalPurchases", "hwid", "hwid_bound_at",
        "ref_code", "ref_uses", "ref_earned", "has_subscription", "is_blocked", "isBlocked",
        "launch_count", "last_launch_at",
    ):
        d.pop(k, None)
    return d


def get_user_by_id(uid):
    return _db1("SELECT * FROM users WHERE id=?", (uid,))


TOKEN_TTL = 30 * 86400
ADMIN_MFA_TTL = 8 * 3600


def get_user_by_token(token):
    if not token or len(token) > 128:
        return None
    token = _th(token)
    row = _db1("SELECT user_id,created_at,mfa_at,scope FROM tokens WHERE token=?", (token,))
    if not row or row["scope"] in ("launcher", "launch_refresh"):
        # токены лаунчера годятся только для проверки/перевыпуска сессии, не для API сайта
        return None
    try:
        born = calendar.timegm(time.strptime(row["created_at"][:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        born = 0
    ttl = TOKEN_TTL if row["scope"] == "web" else LOADER_TTL
    if time.time() - born > ttl:
        _db("DELETE FROM tokens WHERE token=?", (token,))
        return None
    u = get_user_by_id(row["user_id"])
    if not u or u["banned"]:
        return None
    u = dict(u)
    u["_token"], u["_mfa_at"], u["_scope"] = token, float(row["mfa_at"] or 0), row["scope"]
    return u


_products_cache = {"t": 0, "data": None}
_cosmetics_cache = {"t": 0, "data": None}


DEFAULT_AVATAR = "/static/ava.png"


def launcher_avatar(u) -> str:
    """Свой аватар, а если его нет или файл пропал, то стандартный."""
    rel = u.get("avatar") or ""
    if rel.startswith("/uploads/local/"):
        name = os.path.basename(rel)
        if _db1("SELECT name FROM uploads WHERE name=?", (name,)) or os.path.isfile(os.path.join(UPLOADS_LOCAL, name)):
            return rel
    return DEFAULT_AVATAR


REMEMBER_TTL = 30 * 86400


def _pw_fp(u) -> str:
    return hashlib.sha256(u["pass_hash"].encode()).hexdigest()


def revoke_remember(user_id) -> None:
    _db("DELETE FROM launcher_remember WHERE user_id=?", (user_id,))


def issue_remember(u, hwid: str, expires_at=None) -> str:
    """Токен автовхода лаунчера. В базе хранится только его хэш."""
    _db("DELETE FROM launcher_remember WHERE expires_at<?", (time.time(),))
    raw = secrets.token_urlsafe(36)
    _db(
        "INSERT INTO launcher_remember(token,user_id,hwid,pw_fp,expires_at) VALUES(?,?,?,?,?)",
        (_th(raw), u["id"], hwid, _pw_fp(u), expires_at or time.time() + REMEMBER_TTL),
    )
    return raw


def get_user_by_remember(raw: str, hwid: str):
    if not raw or len(raw) > 128 or not hwid:
        return None
    row = _db1("SELECT * FROM launcher_remember WHERE token=?", (_th(raw),))
    if not row:
        return None
    if row["used"]:
        # старый токен предъявлен повторно: возможно, его скопировали
        revoke_remember(row["user_id"])
        return None
    u = get_user_by_id(row["user_id"])
    if (
        not u
        or row["expires_at"] < time.time()
        or row["pw_fp"] != _pw_fp(u)
        or row["hwid"] != hwid
        or (u.get("hwid") or "") != hwid
    ):
        return None
    u = dict(u)
    u["_scope"], u["_token"], u["_expires"] = "remember", row["token"], row["expires_at"]
    return u


def issue_check_token(user_id) -> str:
    """Токен проверки сессии лаунчера. Удаляется вместе с остальными сессиями пользователя."""
    raw = secrets.token_hex(32)
    _db("DELETE FROM tokens WHERE user_id=? AND scope='launcher'", (user_id,))
    _db("INSERT INTO tokens(token,user_id,created_at,scope) VALUES(?,?,?,'launcher')", (_th(raw), user_id, now_iso()))
    return raw


def _issue_launch_refresh_token(user_id: int) -> str:
    """Токен для автоматического перевыпуска крипто-сессии при повторном запуске игры без разлогина."""
    raw = secrets.token_hex(32)
    _db("DELETE FROM tokens WHERE user_id=? AND scope='launch_refresh'", (user_id,))
    _db(
        "INSERT INTO tokens(token,user_id,created_at,scope) VALUES(?,?,?,'launch_refresh')",
        (_th(raw), user_id, now_iso()),
    )
    return raw


def _get_user_by_launch_refresh(raw: str, hwid: str):
    if not raw or len(raw) > 128 or not hwid:
        return None
    row = _db1("SELECT user_id, created_at FROM tokens WHERE token=? AND scope='launch_refresh'", (_th(raw),))
    if not row:
        return None
    try:
        born = calendar.timegm(time.strptime(row["created_at"][:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        born = 0
    if time.time() - born > 12 * 3600:
        _db("DELETE FROM tokens WHERE token=?", (_th(raw),))
        return None
    u = get_user_by_id(row["user_id"])
    if not u or u["banned"] or (u.get("hwid") or "").strip() != hwid:
        return None
    return u


def fetch_cosmetics():
    return _cosmetics_cache["data"] or []


def fetch_products():
    return [
        {"id": 1, "slug": "month",    "title": "SnowClient — 30 Дней",   "price": 180, "duration": 30},
        {"id": 2, "slug": "3months",  "title": "SnowClient — 3 Месяца",  "price": 340, "duration": 90, "hidden": True},
        {"id": 3, "slug": "6months",  "title": "SnowClient — 6 Месяцев", "price": 570, "duration": 180},
        {"id": 4, "slug": "lifetime", "title": "SnowClient — Навсегда",  "price": 800, "duration": None},
        {"id": 5, "slug": "hwid",     "title": "Сброс HWID",             "price": 149, "duration": None, "type": "hwid_reset"},
    ]


def find_product(pid):
    if isinstance(pid, str):
        s = pid.strip().lower()
        for p in fetch_products():
            if p.get("slug") == s:
                return p
    try:
        num_id = int(pid or 0)
    except (TypeError, ValueError):
        return None
    for p in fetch_products():
        if int(p.get("id") or 0) == num_id:
            return p
    return None


def find_cosmetic(cid):
    try:
        cid = int(cid or 0)
    except (TypeError, ValueError):
        return None
    for c in fetch_cosmetics():
        if int(c.get("id") or 0) == cid:
            return c
    return None


EXPIRED_TS = "1970-01-01T00:00:00.000Z"


def is_hwid_reset(product):
    return (product or {}).get("type") == "hwid_reset"


def reset_user_hwid(user_id):
    _db("UPDATE users SET hwid='', hwid_bound_at='' WHERE id=?", (user_id,))


def grant_product(user_id, product, source):
    if is_hwid_reset(product):
        reset_user_hwid(user_id)
        _db(
            "INSERT INTO purchases(user_id,product_id,title,price,source,purchased_at,expires_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (
                user_id, int(product.get("id") or 0), product.get("title") or "Сброс HWID",
                float(product.get("price") or 0), source, now_iso(), EXPIRED_TS,
            ),
        )
        return
    title = (product or {}).get("title") or "Подписка SnowClient"
    price = float((product or {}).get("price") or 0)
    duration = (product or {}).get("duration")
    expires = None
    if duration:
        base_ts = time.time()
        active_row = _db1(
            "SELECT expires_at FROM purchases WHERE user_id=? AND expires_at > ? ORDER BY expires_at DESC LIMIT 1",
            (user_id, now_iso()),
        )
        if active_row and active_row.get("expires_at"):
            try:
                cur_exp = calendar.timegm(time.strptime(active_row["expires_at"][:19], "%Y-%m-%dT%H:%M:%S"))
                if cur_exp > base_ts:
                    base_ts = cur_exp
            except ValueError:
                pass
        expires = time.strftime(
            "%Y-%m-%dT%H:%M:%S", time.gmtime(base_ts + int(duration) * 86400)
        ) + ".000Z"
    _db(
        "INSERT INTO purchases(user_id,product_id,title,price,source,purchased_at,expires_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (user_id, int((product or {}).get("id") or 0), title, price, source, now_iso(), expires),
    )
    role = (product or {}).get("grant_role")
    if role in ("beta_tester", "moderator"):
        _db("UPDATE users SET role=? WHERE id=?", (role, user_id))


def get_balance(user_id):
    row = _db1("SELECT balance,total_deposits,total_purchases FROM users WHERE id=?", (user_id,))
    if not row:
        return 0.0, 0.0, 0.0
    return float(row["balance"]), float(row["total_deposits"]), float(row["total_purchases"])


ROUTES = {}
PREFIX_ROUTES = []
PROXY_PUBLIC_GET = ("/api/cosmetics/", "/api/products", "/api/public/")


def route(method, path):
    def deco(fn):
        ROUTES[(method, path)] = fn
        return fn

    return deco


def proute(method, pattern):
    def deco(fn):
        PREFIX_ROUTES.append((method, re.compile(pattern), fn))
        return fn

    return deco


def require(user):
    return user is not None


def add_balance(uid, amount, deposit=True):
    if deposit:
        _db(
            "UPDATE users SET balance=balance+?, total_deposits=total_deposits+? WHERE id=?",
            (amount, amount, uid),
        )
    else:
        _db("UPDATE users SET balance=balance+? WHERE id=?", (amount, uid))


def _resolve_base_url(h=None) -> str:
    if SITE_URL:
        return SITE_URL
    if h is not None:
        host = (h.headers.get("X-Forwarded-Host") or h.headers.get("Host") or "").strip()
        proto = (h.headers.get("X-Forwarded-Proto") or "https").strip()
        if host:
            return f"{proto}://{host}".rstrip("/")
    return f"http://127.0.0.1:{PORT}"


def _client_manifest(pak_token: str = "", base_url: str = "") -> dict:
    disk_mf = _load_disk_manifest()
    resolved_base = (base_url or SITE_URL or f"http://127.0.0.1:{PORT}").rstrip("/")
    pak_url = (
        f"{resolved_base}/api/launcher/pak?token={pak_token}"
        if pak_token
        else (os.environ.get("PAK_URL", "").strip() or DEFAULT_PAK_URL)
    )
    stub_sha = os.environ.get("STUB_SHA256", "").strip().lower() or str(disk_mf.get("stubSha256") or "").lower()
    pak_sha = "" if pak_token else (os.environ.get("PAK_SHA256", "").strip().lower() or str(disk_mf.get("pakSha256") or "").lower())
    dll_sha = os.environ.get("DLL_SHA256", "").strip().lower() or str(disk_mf.get("dllSha256") or "").lower()
    jre_hashes = disk_mf.get("jreHashes") if isinstance(disk_mf.get("jreHashes"), dict) else {}

    return {
        "stub_sha256": stub_sha,
        "pak_sha256": pak_sha,
        "dll_sha256": dll_sha,
        "jre_hashes": {
            "jvm_dll": os.environ.get("JRE_JVM_SHA256", "").strip().lower() or str(jre_hashes.get("jvm_dll") or "").lower(),
            "java_dll": os.environ.get("JRE_JAVA_DLL_SHA256", "").strip().lower() or str(jre_hashes.get("java_dll") or "").lower(),
            "modules": os.environ.get("JRE_MODULES_SHA256", "").strip().lower() or str(jre_hashes.get("modules") or "").lower(),
        },
        "urls": {
            "archive": os.environ.get("ARCHIVE_URL", "").strip(),
            "stub": os.environ.get("STUB_URL", "").strip(),
            "pak": pak_url,
            "guard": os.environ.get("GUARD_URL", "").strip(),
            "java": os.environ.get("JAVA_URL", "").strip(),
            "java_fallback": os.environ.get("JAVA_FALLBACK_URL", "").strip(),
            "update": os.environ.get("UPDATE_URL", "").strip(),
            "discord": os.environ.get("DISCORD_URL", "").strip(),
            "telegram": os.environ.get("TELEGRAM_URL", "").strip(),
            "support": os.environ.get("SUPPORT_URL", "").strip(),
        },
    }


def _is_valid_hwid(hwid: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{8,128}", hwid))


def _bind_or_verify_hwid(user_id: int, hwid: str) -> bool:
    bound = _db1(
        "UPDATE users SET hwid=?, hwid_bound_at=? WHERE id=? AND (hwid IS NULL OR hwid='') RETURNING hwid",
        (hwid, now_iso(), user_id),
    )
    if bound:
        return True
    row = _db1("SELECT hwid FROM users WHERE id=?", (user_id,))
    saved_hwid = ((row or {}).get("hwid") or "").strip()
    return bool(saved_hwid) and secrets.compare_digest(saved_hwid, hwid)


def note_launch(user_id: int) -> None:
    _db("UPDATE users SET launch_count=launch_count+1, last_launch_at=? WHERE id=?", (now_iso(), user_id))


def make_key_envelope(hwid: str, nonce_hex: str, client_pub_b64: str) -> tuple[str, str, bytes]:
    session_vault_key = os.urandom(32)

    try:
        client_pub_bytes = base64.b64decode(client_pub_b64, validate=True)
    except Exception as exc:
        raise ValueError("Invalid client_pub base64") from exc

    if len(client_pub_bytes) != 65 or client_pub_bytes[0] != 0x04:
        raise ValueError("Invalid client P-256 public key length/header")

    client_pub_key = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), client_pub_bytes
    )

    server_priv_key = ec.generate_private_key(ec.SECP256R1())
    server_pub_bytes = server_priv_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )

    shared_secret = server_priv_key.exchange(ec.ECDH(), client_pub_key)
    wrap_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=nonce_hex.encode("utf-8"),
        info=hwid.encode("utf-8"),
    ).derive(shared_secret)

    iv = os.urandom(12)
    aad = nonce_hex.encode("utf-8")
    ct_and_tag = AESGCM(wrap_key).encrypt(iv, session_vault_key, aad)

    ciphertext = ct_and_tag[:-16]
    tag = ct_and_tag[-16:]

    envelope = iv + tag + ciphertext + server_pub_bytes
    envelope_b64 = base64.b64encode(envelope).decode("ascii")

    verifier_msg = f"verify:{hwid}:{nonce_hex}".encode("utf-8")
    session_verifier = hmac.new(session_vault_key, verifier_msg, hashlib.sha256).hexdigest()
    logger.debug(
        "make_key_envelope ok (per-session key): hwid=%s nonce=%s env_len=%d verifier=%s...",
        hwid[:16], nonce_hex[:8], len(envelope), session_verifier[:12],
    )
    return envelope_b64, session_verifier, session_vault_key


@route("GET", "/api/launcher/pak")
def launcher_session_pak(h, body, user):
    if (h.headers.get("X-Snow-Client") or "").strip() != "1":
        logger.warning("launcher_session_pak missing X-Snow-Client header: ip=%s", h.client_ip())
        return h.json_out({"status": "error", "message": "Forbidden"}, 403)

    qs = urllib.parse.parse_qs(urlsplit(h.path).query)
    pak_token = (qs.get("token") or [""])[0].strip()
    logger.info("launcher_session_pak req: ip=%s token=%s...", h.client_ip(), pak_token[:12])

    if not re.fullmatch(r"[0-9a-f]{64}", pak_token):
        logger.warning("launcher_session_pak bad token format: ip=%s", h.client_ip())
        return h.json_out({"status": "error", "message": "Некорректный токен пакета"}, 400)

    try:
        storage_key = bytes.fromhex(os.environ["MOD_MASTER_KEY"].strip())
        base_raw = _get_base_pak_bytes()
    except Exception as e:
        logger.exception("Failed to prepare base pak before token pop: %s", e)
        return h.json_out({"status": "error", "message": f"Ошибка подготовки базового пака: {e}"}, 500)

    sess = _pop_session_pak(pak_token)
    if not sess:
        logger.warning("launcher_session_pak expired/used token: ip=%s token=%s...", h.client_ip(), pak_token[:12])
        return h.json_out({"status": "error", "message": "Токен пакета истёк или уже использован"}, 401)

    _db("DELETE FROM session_paks WHERE token=?", (pak_token,))

    try:
        rekeyed_blob = _build_session_rekeyed_pak(base_raw, storage_key, sess["key"])
    except Exception as e:
        logger.exception("Failed to rekey SNOWENC2 pak: %s", e)
        return h.json_out({"status": "error", "message": f"Ошибка сборки сессионного контейнера: {e}"}, 500)

    logger.info(
        "launcher_session_pak ok: ip=%s token=%s... bytes=%d",
        h.client_ip(), pak_token[:12], len(rekeyed_blob),
    )
    h.send_response(200)
    h.send_header("Content-Type", "application/octet-stream")
    h.send_header("Content-Length", str(len(rekeyed_blob)))
    h.end_headers()
    h.wfile.write(rekeyed_blob)


@route("POST", "/api/launcher/refresh-session")
def launcher_refresh_session(h, body, user):
    if not isinstance(body, dict):
        return h.json_out({"status": "error", "message": "Некорректный формат запроса"}, 400)

    hwid = str(body.get("hwid") or "").strip()
    nonce = str(body.get("nonce") or "").strip().lower()
    client_pub = str(body.get("client_pub") or "").strip()
    refresh_tok = str(body.get("refresh_token") or "").strip()
    check_tok = str(body.get("check_token") or "").strip()
    logger.info("launcher_refresh_session req: ip=%s hwid=%s nonce=%s", h.client_ip(), hwid[:16], nonce[:8])

    if not _is_valid_hwid(hwid) or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        return h.json_out({"status": "error", "message": "Некорректные параметры сессии"}, 400)
    if not client_pub or len(client_pub) > 256:
        return h.json_out({"status": "error", "message": "Отсутствует ключ сессии"}, 400)
    if not _consume_nonce(nonce):
        return h.json_out({"status": "error", "message": "Nonce уже использован"}, 401)

    att_ok, att_err = _verify_launcher_attestation(h, body, hwid, nonce, client_pub)
    if not att_ok:
        return h.json_out({"status": "outdated" if "версия" in att_err else "error", "message": att_err}, 403)

    u = _get_user_by_launch_refresh(refresh_tok, hwid)
    if not u and check_tok and len(check_tok) <= 128:
        row = _db1("SELECT user_id FROM tokens WHERE token=? AND scope='launcher'", (_th(check_tok),))
        cand = get_user_by_id(row["user_id"]) if row else None
        if cand and not cand["banned"] and (cand.get("hwid") or "").strip() == hwid:
            u = cand

    if not u:
        return h.json_out({"status": "error", "message": "Сессия истекла, войдите заново"}, 401)
    if not has_active_subscription(u):
        return h.json_out({"status": "error", "message": "Нет активной подписки"}, 403)

    if throttled("launch_cd:%s" % u["id"], 6, 30):
        return h.json_out({"status": "error", "message": "Слишком частые запуски. Подождите 30 секунд"}, 429)
    note_fail("launch_cd:%s" % u["id"])

    try:
        envelope_b64, session_verifier, session_vault_key = make_key_envelope(hwid, nonce, client_pub)
    except ValueError:
        return h.json_out({"status": "error", "message": "Некорректный крипто-ключ клиента"}, 400)

    pak_token = secrets.token_hex(32)
    _store_session_pak(pak_token, session_vault_key, hwid)
    note_launch(u["id"])
    manifest = _client_manifest(pak_token, _resolve_base_url(h))
    logger.info("launcher_refresh_session ok: id=%s user=%s nonce=%s", u["id"], u["username"], nonce[:8])

    return h.json_out({
        "status": "ok",
        "refresh_token": _issue_launch_refresh_token(u["id"]),
        "key_envelope": envelope_b64,
        "session_verifier": session_verifier,
        **manifest,
    })


@route("POST", "/api/launcher/auth")
@route("POST", "/api/login")
def launcher_auth(h, body, user):
    if not isinstance(body, dict):
        return h.json_out({"status": "error", "message": "Некорректный формат запроса"}, 400)

    ident = str(body.get("username") or body.get("email") or "").strip()
    password = str(body.get("password") or "")
    hwid = str(body.get("hwid") or "").strip()
    nonce = str(body.get("nonce") or "").strip().lower()
    client_pub = str(body.get("client_pub") or body.get("clientPub") or "").strip()
    logger.info("launcher_auth req: ip=%s ident=%s hwid=%s nonce=%s", h.client_ip(), ident, hwid[:16], nonce[:8])

    if not ident or not password:
        return h.json_out({"status": "error", "message": "Введите логин и пароль"}, 400)
    if not _is_valid_hwid(hwid):
        return h.json_out({"status": "error", "message": "Некорректный HWID устройства"}, 400)
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        return h.json_out({"status": "error", "message": "Некорректный nonce сессии"}, 400)
    if not client_pub or len(client_pub) > 256:
        return h.json_out({"status": "error", "message": "Отсутствует ключ сессии (обновите лаунчер)"}, 400)
    if not _consume_nonce(nonce):
        return h.json_out({"status": "error", "message": "Сессия устарела, повторите вход"}, 401)

    att_ok, att_err = _verify_launcher_attestation(h, body, hwid, nonce, client_pub)
    if not att_ok:
        return h.json_out({"status": "outdated" if "версия" in att_err else "error", "message": att_err}, 403)

    if len(password) > MAX_PW or len(ident) > 254:
        return h.json_out({"status": "error", "message": "Неверный логин или пароль"}, 401)

    k_ip = "lnc_ip:" + h.client_ip()
    k_id = "lnc_id:" + ident.lower()
    if throttled(k_ip, 20, 900) or throttled(k_id, 8, 900):
        return h.json_out({"status": "error", "message": "Слишком много попыток. Подождите 15 минут"}, 429)

    u = _db1(
        "SELECT * FROM users WHERE lower(username)=lower(?) OR lower(email)=lower(?)",
        (ident, ident),
    )
    pw_ok = check_password(password, u["pass_hash"] if u else _dummy_hash())
    if not u or not pw_ok:
        note_fail(k_ip)
        note_fail(k_id)
        return h.json_out({"status": "error", "message": "Неверный логин или пароль"}, 401)

    if u["banned"]:
        return h.json_out({"status": "error", "message": "Аккаунт заблокирован"}, 403)

    if not has_active_subscription(u):
        return h.json_out({"status": "error", "message": "Нет активной подписки. Оформите на сайте"}, 403)

    if throttled("launch_cd:%s" % u["id"], 3, 30):
        return h.json_out({"status": "error", "message": "Слишком частые запуски. Подождите 30 секунд"}, 429)
    note_fail("launch_cd:%s" % u["id"])

    if not _bind_or_verify_hwid(u["id"], hwid):
        _db(
            "INSERT INTO audit(ts,admin_id,admin_name,action,detail) VALUES(?,?,?,?,?)",
            (now_iso(), u["id"], u["username"], "hwid_mismatch", f"ip={h.client_ip()} hwid={hwid[:32]}"),
        )
        return h.json_out(
            {"status": "error", "message": "Аккаунт привязан к другому ПК (HWID mismatch)"},
            403,
        )

    try:
        envelope_b64, session_verifier, session_vault_key = make_key_envelope(hwid, nonce, client_pub)
    except ValueError as e:
        logger.warning("launcher_auth bad client_pub: id=%s err=%s", u["id"], e)
        return h.json_out({"status": "error", "message": "Некорректный крипто-ключ клиента"}, 400)

    pak_token = secrets.token_hex(32)
    _store_session_pak(pak_token, session_vault_key, hwid)

    note_launch(u["id"])
    revoke_remember(u["id"])
    remember_token = issue_remember(u, hwid) if body.get("remember") is True else ""
    manifest = _client_manifest(pak_token, _resolve_base_url(h))
    logger.info(
        "launcher_auth ok: id=%s user=%s role=%s nonce=%s pak_url=%s",
        u["id"], u["username"], u["role"], nonce[:8], manifest["urls"]["pak"],
    )
    return h.json_out({
        "status": "ok",
        "username": u["username"],
        "role": u["role"],
        "avatar": launcher_avatar(u),
        "remember_token": remember_token,
        "refresh_token": _issue_launch_refresh_token(u["id"]),
        "check_token": issue_check_token(u["id"]),
        "key_envelope": envelope_b64,
        "session_verifier": session_verifier,
        **subscription_info(u),
        **manifest,
    })


@route("POST", "/api/launcher/web-session")
def launcher_web_session(h, body, user):
    if not isinstance(body, dict):
        return h.json_out({"status": "error", "message": "Некорректный формат запроса"}, 400)

    k_ip = "lnc_ws:" + h.client_ip()
    if throttled(k_ip, 20, 900):
        return h.json_out({"status": "error", "message": "Слишком много попыток. Подождите 15 минут"}, 429)

    token = str(body.get("token") or "").strip()
    hwid = str(body.get("hwid") or "").strip()
    nonce = str(body.get("nonce") or "").strip().lower()
    client_pub = str(body.get("client_pub") or body.get("clientPub") or "").strip()
    logger.info("launcher_web_session req: ip=%s hwid=%s nonce=%s", h.client_ip(), hwid[:16], nonce[:8])

    if not _is_valid_hwid(hwid):
        return h.json_out({"status": "error", "message": "Некорректный HWID устройства"}, 400)
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        return h.json_out({"status": "error", "message": "Некорректный nonce сессии"}, 400)
    if not client_pub or len(client_pub) > 256:
        return h.json_out({"status": "error", "message": "Отсутствует ключ сессии (обновите лаунчер)"}, 400)
    if not _consume_nonce(nonce):
        return h.json_out({"status": "error", "message": "Сессия устарела, повторите вход"}, 401)

    att_ok, att_err = _verify_launcher_attestation(h, body, hwid, nonce, client_pub)
    if not att_ok:
        return h.json_out({"status": "outdated" if "версия" in att_err else "error", "message": att_err}, 403)

    u = get_user_by_token(token)
    if u and u.get("_scope") != "loader":
        u = None
    if not u:
        u = get_user_by_remember(token, hwid)
    if not u:
        note_fail(k_ip)
        return h.json_out({"status": "error", "message": "Сессия сайта недействительна"}, 401)
    if u["banned"]:
        return h.json_out({"status": "error", "message": "Аккаунт заблокирован"}, 403)
    if not has_active_subscription(u):
        return h.json_out({"status": "error", "message": "Нет активной подписки"}, 403)

    if u.get("_scope") == "loader":
        burned = _db1("DELETE FROM tokens WHERE token=? AND scope='loader' RETURNING token", (u["_token"],))
        if not burned:
            return h.json_out({"status": "error", "message": "Токен уже использован"}, 401)

    if throttled("launch_cd:%s" % u["id"], 3, 30):
        return h.json_out({"status": "error", "message": "Слишком частые запуски. Подождите 30 секунд"}, 429)
    note_fail("launch_cd:%s" % u["id"])

    if not _bind_or_verify_hwid(u["id"], hwid):
        _db(
            "INSERT INTO audit(ts,admin_id,admin_name,action,detail) VALUES(?,?,?,?,?)",
            (now_iso(), u["id"], u["username"], "hwid_mismatch", f"ip={h.client_ip()} hwid={hwid[:32]}"),
        )
        return h.json_out({"status": "error", "message": "Аккаунт привязан к другому ПК (HWID mismatch)"}, 403)

    try:
        envelope_b64, session_verifier, session_vault_key = make_key_envelope(hwid, nonce, client_pub)
    except ValueError as e:
        logger.warning("launcher_web_session bad client_pub: id=%s err=%s", u["id"], e)
        return h.json_out({"status": "error", "message": "Некорректный крипто-ключ клиента"}, 400)

    pak_token = secrets.token_hex(32)
    _store_session_pak(pak_token, session_vault_key, hwid)

    remember_token = ""
    if u["_scope"] == "remember":
        # одноразовый: гасим старый и выдаём новый, общий срок не продлевается
        used = _db1("UPDATE launcher_remember SET used=1 WHERE token=? AND used=0 RETURNING token", (u["_token"],))
        if not used:
            return h.json_out({"status": "error", "message": "Войдите заново"}, 401)
        remember_token = issue_remember(u, hwid, u["_expires"])

    note_launch(u["id"])
    manifest = _client_manifest(pak_token, _resolve_base_url(h))
    logger.info(
        "launcher_web_session ok: id=%s user=%s role=%s nonce=%s pak_url=%s",
        u["id"], u["username"], u["role"], nonce[:8], manifest["urls"]["pak"],
    )
    return h.json_out({
        "status": "ok",
        "username": u["username"],
        "role": u["role"],
        "avatar": launcher_avatar(u),
        "remember_token": remember_token,
        "refresh_token": _issue_launch_refresh_token(u["id"]),
        "check_token": issue_check_token(u["id"]),
        "key_envelope": envelope_b64,
        "session_verifier": session_verifier,
        **subscription_info(u),
        **manifest,
    })


@route("POST", "/api/launcher/check")
def launcher_check(h, body, user):
    raw = str(body.get("token") or "").strip() if isinstance(body, dict) else ""
    row = None
    if raw and len(raw) <= 128:
        row = _db1("SELECT user_id FROM tokens WHERE token=? AND scope='launcher'", (_th(raw),))
    u = get_user_by_id(row["user_id"]) if row else None
    if not u or u["banned"] or not has_active_subscription(u):
        return h.json_out({"status": "revoked"}, 401)
    return h.json_out({"status": "ok"})


@route("POST", "/api/launcher/logout")
def launcher_logout(h, body, user):
    check = str(body.get("check_token") or "").strip() if isinstance(body, dict) else ""
    if check and len(check) <= 128:
        _db("DELETE FROM tokens WHERE token=? AND scope='launcher'", (_th(check),))
    refresh = str(body.get("refresh_token") or "").strip() if isinstance(body, dict) else ""
    if refresh and len(refresh) <= 128:
        _db("DELETE FROM tokens WHERE token=? AND scope='launch_refresh'", (_th(refresh),))
    raw = str(body.get("token") or "").strip() if isinstance(body, dict) else ""
    if raw and len(raw) <= 128:
        row = _db1("SELECT user_id FROM launcher_remember WHERE token=?", (_th(raw),))
        if row:
            revoke_remember(row["user_id"])
    return h.json_out({"status": "ok"})


_pub_stats = {"t": 0, "data": None}


@route("GET", "/api/public/stats")
def public_stats(h, body, user):
    now = time.time()
    if not _pub_stats["data"] or now - _pub_stats["t"] > 30:
        r = _db1("SELECT COUNT(*) AS users, COALESCE(SUM(launch_count),0) AS launches FROM users")
        _pub_stats["data"] = {"users": int(r["users"]), "launches": int(r["launches"])}
        _pub_stats["t"] = now
    return h.json_out({"success": True, "data": _pub_stats["data"]})


@route("GET", "/api/loader/download")
def loader_download(h, body, user):
    if not require(user):
        return h.json_out({"message": "Сначала войдите в аккаунт"}, 401)
    if not has_active_subscription(user):
        return h.json_out({"message": "Для скачивания клиента нужна активная подписка"}, 403)

    ext_url = os.environ.get("LOADER_URL", "").strip()
    want_json = "application/json" in (h.headers.get("Accept") or "")

    if ext_url:
        if want_json:
            return h.json_out({"success": True, "url": ext_url, "filename": "SnowClient.exe"})
        h.send_response(302)
        h.send_header("Location", ext_url)
        h.end_headers()
        return

    local_exe = os.path.join(ROOT, "static", "SnowClient.exe")
    if os.path.isfile(local_exe):
        if want_json:
            return h.json_out({"success": True, "direct": True, "filename": "SnowClient.exe"})
        size = os.path.getsize(local_exe)
        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Content-Disposition", 'attachment; filename="SnowClient.exe"')
        h.send_header("Content-Length", str(size))
        h.end_headers()
        with open(local_exe, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                h.wfile.write(chunk)
        return

    return h.json_out({
        "message": "Файл клиента ещё не загружен на сервер (добавьте static/SnowClient.exe или LOADER_URL)"
    }, 404)


TURNSTILE_SECRET = os.environ.get("TURNSTILE_SECRET", "").strip()


def verify_turnstile(token: str, ip: str | None = None) -> bool:
    if not TURNSTILE_SECRET:
        return True
    if not token or len(token) > 2048:
        return False
    fields = {"secret": TURNSTILE_SECRET, "response": token}
    if ip:
        fields["remoteip"] = ip
    data = urllib.parse.urlencode(fields).encode("utf-8")
    try:
        req = urllib.request.Request(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return payload.get("success") is True
    except Exception:
        traceback.print_exc()
        return False


@route("POST", "/api/auth/register")
def auth_register(h, body, user):
    username = str(body.get("username") or "").strip()
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")
    ts_token = str(body.get("turnstileToken") or body.get("cf-turnstile-response") or "").strip()
    if not verify_turnstile(ts_token, h.client_ip()):
        return h.json_out({"message": "Проверка капчи не пройдена"}, 400)
    if not re.fullmatch(r"[A-Za-z0-9_]{3,20}", username):
        return h.json_out({"message": "Ник: 3-20 символов (латиница, цифры, _)"}, 400)
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return h.json_out({"message": "Некорректный email"}, 400)
    if len(email) > 254:
        return h.json_out({"message": "Некорректный email"}, 400)
    if len(password) < MIN_PW or len(password) > MAX_PW:
        return h.json_out({"message": "Пароль: от %d до %d символов" % (MIN_PW, MAX_PW)}, 400)
    if body.get("acceptTerms") is not True:
        return h.json_out({"message": "Необходимо принять пользовательское соглашение"}, 400)
    if throttled("reg:" + h.client_ip(), 5, 3600):
        return h.json_out({"message": "Слишком много регистраций, попробуйте позже"}, 429)
    note_fail("reg:" + h.client_ip())
    if _db1("SELECT id FROM users WHERE lower(username)=lower(?) OR lower(email)=lower(?)", (username, email)):
        return h.json_out({"message": "Пользователь с таким ником или email уже существует"}, 400)
    boot_u = os.environ.get("ADMIN_USERNAME", "").lower()
    boot_e = os.environ.get("ADMIN_EMAIL", "").lower()
    is_boot = bool(
        boot_u and boot_e and username.lower() == boot_u and email == boot_e
        and not _db1("SELECT 1 FROM users WHERE role='admin'")
    )
    role = "admin" if is_boot else "user"
    try:
        uid = _db1(
            "INSERT INTO users(username,email,pass_hash,role,created_at,terms_accepted_at,terms_version)"
            " VALUES(?,?,?,?,?,?,?) RETURNING id",
            (username, email, hash_password(password), role, now_iso(), now_iso(), TERMS_VERSION),
        )["id"]
    except psycopg2.errors.UniqueViolation:
        return h.json_out({"message": "Пользователь с таким ником или email уже существует"}, 400)
    token = secrets.token_hex(32)
    _db("INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)", (_th(token), uid, now_iso()))
    u = get_user_by_id(uid)
    return h.json_out({"success": True, "token": token, "user": user_json(u), "data": {"token": token, "user": user_json(u)}})


@route("POST", "/api/auth/login")
def auth_login(h, body, user):
    password = str(body.get("password") or "")
    ident = str(body.get("email") or "").strip()
    ts_token = str(body.get("turnstileToken") or body.get("cf-turnstile-response") or "").strip()
    if not verify_turnstile(ts_token, h.client_ip()):
        return h.json_out({"message": "Проверка капчи не пройдена"}, 400)
    if len(password) > MAX_PW or len(ident) > 254:
        return h.json_out({"message": "Неверный email или пароль"}, 401)
    u = _db1("SELECT * FROM users WHERE lower(email)=lower(?) OR lower(username)=lower(?)", (ident, ident))
    k1, k2 = "ip:" + h.client_ip(), "id:" + ident.lower()
    if throttled(k1, 20) or throttled(k2, 5):
        return h.json_out({"message": "Слишком много попыток. Подождите 15 минут"}, 429)
    pw_ok = check_password(password, u["pass_hash"] if u else _dummy_hash())
    if not u or not pw_ok:
        note_fail(k1)
        note_fail(k2)
        return h.json_out({"message": "Неверный email или пароль"}, 401)
    if u["banned"]:
        return h.json_out({"message": "Аккаунт заблокирован"}, 403)
    if not u["pass_hash"].startswith("i"):
        _db("UPDATE users SET pass_hash=? WHERE id=?", (hash_password(password), u["id"]))
    token = secrets.token_hex(32)
    _db("INSERT INTO tokens(token,user_id,created_at) VALUES(?,?,?)", (_th(token), u["id"], now_iso()))
    return h.json_out({"success": True, "token": token, "user": user_json(u), "data": {"token": token, "user": user_json(u)}})


@route("GET", "/api/auth/me")
def auth_me(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True, "data": user_json(user), "user": user_json(user)})


@route("POST", "/api/auth/logout")
def auth_logout(h, body, user):
    token = h.bearer_token()
    if token:
        _db("DELETE FROM tokens WHERE token=?", (_th(token),))
    return h.json_out({"success": True})


@route("POST", "/api/auth/loader-token")
def loader_token(h, body, user):
    if not require(user) or user.get("_scope") != "web":
        return h.json_out({"message": "Не авторизован"}, 401)
    if throttled("ltok:%s" % user["id"], 20, 3600):
        return h.json_out({"message": "Слишком много запросов"}, 429)
    note_fail("ltok:%s" % user["id"])
    token = secrets.token_hex(32)
    _db("DELETE FROM tokens WHERE user_id=? AND scope='loader'", (user["id"],))
    _db("INSERT INTO tokens(token,user_id,created_at,scope) VALUES(?,?,?,'loader')", (_th(token), user["id"], now_iso()))
    return h.json_out({"success": True, "token": token, "expires_in": LOADER_TTL})


@route("PUT", "/api/auth/password")
def auth_password(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    cur_pw = str(body.get("currentPassword") or "")
    new_pw = str(body.get("newPassword") or "")
    if throttled("pw:%s" % user["id"], 5, 900):
        return h.json_out({"message": "Слишком много попыток. Подождите 15 минут"}, 429)
    if len(cur_pw) > MAX_PW or not check_password(cur_pw, user["pass_hash"]):
        note_fail("pw:%s" % user["id"])
        return h.json_out({"message": "Текущий пароль неверен"}, 400)
    if len(new_pw) < MIN_PW or len(new_pw) > MAX_PW:
        return h.json_out({"message": "Новый пароль: от %d до %d символов" % (MIN_PW, MAX_PW)}, 400)
    _db("UPDATE users SET pass_hash=? WHERE id=?", (hash_password(new_pw), user["id"]))
    _db("DELETE FROM tokens WHERE user_id=? AND token<>?", (user["id"], user["_token"]))
    return h.json_out({"success": True})


@route("POST", "/api/auth/telegram/generate-code")
def tg_generate(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True, "code": "000000", "data": {"code": "000000"}})


@route("GET", "/api/auth/telegram/status")
def tg_status(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True, "linked": False, "status": "unlinked", "data": {"linked": False}})


@route("DELETE", "/api/auth/telegram/unlink")
def tg_unlink(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True})


@route("POST", "/api/auth/forgot-password")
def forgot(h, body, user):
    return h.json_out({"success": True, "method": "email"})


@route("GET", "/api/balance")
def balance_get(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    b, dep, pur = get_balance(user["id"])
    d = {"balance": b, "totalDeposits": dep, "totalPurchases": pur}
    return h.json_out({"success": True, "data": dict(d), **d})


@route("POST", "/api/balance/purchase-product")
def purchase_product(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    pid = body.get("productId")
    prod = find_product(pid)
    if not prod or prod.get("hidden"):
        return h.json_out({"message": "Товар не найден"}, 400)
    price = float(prod.get("price") or 0)
    if is_hwid_reset(prod) and not (user.get("hwid") or "").strip():
        return h.json_out({"message": "HWID не привязан — сбрасывать нечего"}, 400)
    ok = _db1(
        "UPDATE users SET balance=balance-?, total_purchases=total_purchases+?"
        " WHERE id=? AND balance>=? RETURNING id",
        (price, price, user["id"], price),
    )
    if not ok:
        b, dep, pur = get_balance(user["id"])
        return h.json_out(
            {"message": "Недостаточно средств. Требуется: %.2f ₽, у вас: %.2f ₽" % (price, b)}, 400
        )
    grant_product(user["id"], prod, "buy")
    b, dep, pur = get_balance(user["id"])
    d = {"balance": b}
    return h.json_out({"success": True, "message": "Товар успешно приобретен", "data": dict(d), **d})


@route("POST", "/api/balance/purchase-cosmetic")
def purchase_cosmetic(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    cid = body.get("cosmeticId")
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return h.json_out({"message": "Некорректный товар"}, 400)
    if _db1("SELECT 1 FROM inventory WHERE user_id=? AND cosmetic_id=?", (user["id"], cid)):
        return h.json_out({"message": "Эта косметика уже у вас"}, 400)
    cos = find_cosmetic(cid)
    if not cos:
        return h.json_out({"message": "Косметика не найдена"}, 400)
    price = float(cos.get("price") or 0)
    ok = _db1(
        "UPDATE users SET balance=balance-?, total_purchases=total_purchases+?"
        " WHERE id=? AND balance>=? RETURNING id",
        (price, price, user["id"], price),
    )
    if not ok:
        b, dep, pur = get_balance(user["id"])
        return h.json_out(
            {"message": "Недостаточно средств. Требуется: %.2f ₽, у вас: %.2f ₽" % (price, b)}, 400
        )
    _db(
        "INSERT INTO inventory(user_id,cosmetic_id,active,granted_at) VALUES(?,?,0,?)"
        " ON CONFLICT DO NOTHING",
        (user["id"], cid, now_iso()),
    )
    b, dep, pur = get_balance(user["id"])
    d = {"balance": b}
    return h.json_out({"success": True, "message": "Косметика приобретена", "data": dict(d), **d})


@route("GET", "/api/profile/me")
def profile_me(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True, "data": user_json(user), "user": user_json(user)})


@route("PATCH", "/api/profile/me")
def profile_patch(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    for k in ("display_name", "displayName", "display-name", "username"):
        if k in body:
            return h.json_out({"message": "Имя и ник изменить нельзя"}, 403)
    mapping = {
        "bio": "bio",
    }
    for k, col in mapping.items():
        if k in body and body[k] is not None:
            val = str(body[k]).strip()
            val = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", val)
            if len(val) > 500:
                return h.json_out({"message": "Bio максимум 500 символов"}, 400)
            _db("UPDATE users SET %s=? WHERE id=?" % col, (val, user["id"]))
    u = get_user_by_id(user["id"])
    return h.json_out({"success": True, "data": user_json(u), "user": user_json(u)})


def _rm_upload(rel):
    if rel and rel.startswith("/uploads/local/"):
        _db("DELETE FROM uploads WHERE name=?", (os.path.basename(rel),))
        p = os.path.join(UPLOADS_LOCAL, os.path.basename(rel))
        try:
            os.remove(p)
        except OSError:
            pass


def _upload_limited(h, user):
    if throttled("up:%s" % user["id"], 10, 3600):
        h.json_out({"message": "Слишком много загрузок, попробуйте позже"}, 429)
        return True
    note_fail("up:%s" % user["id"])
    return False


def save_upload(h, body, field):
    ctype = h.headers.get("Content-Type", "")
    if not body or "multipart/form-data" not in ctype:
        return None
    m = re.search(r'boundary="?([^";]+)"?', ctype)
    if not m:
        return None
    boundary = b"--" + m.group(1).encode()
    for part in body.split(boundary):
        if b"Content-Disposition" not in part:
            continue
        header, _, data = part.partition(b"\r\n\r\n")
        if not re.search(rb'name="%s"' % field.encode(), header):
            continue
        data = data.rstrip(b"\r\n")
        if not data:
            continue
        if len(data) > 2 * 1024 * 1024:
            return None
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            ext = ".png"
        elif data.startswith(b"\xff\xd8\xff"):
            ext = ".jpg"
        elif data[:6] in (b"GIF87a", b"GIF89a"):
            ext = ".gif"
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            ext = ".webp"
        else:
            return None
        rel = "/uploads/local/%s_%s%s" % (field, secrets.token_hex(8), ext)
        # храним в базе: диск на Render очищается при каждом деплое
        _db("INSERT INTO uploads(name,data) VALUES(?,?)", (os.path.basename(rel), psycopg2.Binary(data)))
        return rel
    return None


@route("POST", "/api/profile/me/avatar")
def profile_avatar(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    if _upload_limited(h, user):
        return
    rel = save_upload(h, body, "avatar")
    if not rel:
        return h.json_out({"message": "Файл не получен"}, 400)
    _rm_upload(user["avatar"])
    _db("UPDATE users SET avatar=? WHERE id=?", (rel, user["id"]))
    u = get_user_by_id(user["id"])
    return h.json_out({"success": True, "avatar": rel, "data": {"avatar": rel, "user": user_json(u)}, "user": user_json(u)})


@route("DELETE", "/api/profile/me/avatar")
def profile_avatar_delete(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    _rm_upload(user["avatar"])
    _db("UPDATE users SET avatar='' WHERE id=?", (user["id"],))
    u = get_user_by_id(user["id"])
    return h.json_out({"success": True, "avatar": "", "data": {"avatar": "", "user": user_json(u)}, "user": user_json(u)})


@route("POST", "/api/profile/me/cover")
def profile_cover(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    if _upload_limited(h, user):
        return
    rel = save_upload(h, body, "cover")
    if not rel:
        return h.json_out({"message": "Файл не получен"}, 400)
    _rm_upload(user["cover"])
    _db("UPDATE users SET cover=? WHERE id=?", (rel, user["id"]))
    u = get_user_by_id(user["id"])
    return h.json_out({"success": True, "cover": rel, "data": {"cover": rel, "user": user_json(u)}, "user": user_json(u)})


@route("PATCH", "/api/profile/me/presence")
def profile_presence(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    mode = body.get("mode")
    return h.json_out({"success": True, "mode": mode, "data": {"mode": mode}})


@route("GET", "/api/cosmetics/user/my")
def cosmetics_my(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    rows = _db("SELECT cosmetic_id,active FROM inventory WHERE user_id=? ORDER BY granted_at", (user["id"],))
    cat = {int(c["id"]): c for c in fetch_cosmetics()}
    out = []
    for r in rows:
        cid = r["cosmetic_id"]
        c = dict(cat.get(cid) or {"id": cid, "name": "Косметика #%d" % cid, "type": "unknown", "price": 0})
        c["cosmetic_id"] = cid
        c["is_active"] = 1 if r["active"] else 0
        c["activated"] = bool(r["active"])
        out.append(c)
    return h.json_out({"success": True, "data": out, "cosmetics": out, "count": len(out)})


@proute("PUT", r"^/api/cosmetics/user/(\d+)/(activate|deactivate)$")
def cosmetics_toggle(h, mo, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    cid, action = int(mo.group(1)), mo.group(2)
    if not _db1("SELECT 1 FROM inventory WHERE user_id=? AND cosmetic_id=?", (user["id"], cid)):
        return h.json_out({"message": "Косметика не куплена"}, 404)
    if action == "activate":
        cos = find_cosmetic(cid)
        ctype = (cos or {}).get("type")
        if ctype:
            same = [
                r["cosmetic_id"]
                for r in _db(
                    "SELECT i.cosmetic_id FROM inventory i WHERE i.user_id=? AND i.active=1", (user["id"],)
                )
                if (find_cosmetic(r["cosmetic_id"]) or {}).get("type") == ctype
            ]
            for other in same:
                _db("UPDATE inventory SET active=0 WHERE user_id=? AND cosmetic_id=?", (user["id"], other))
        _db("UPDATE inventory SET active=1 WHERE user_id=? AND cosmetic_id=?", (user["id"], cid))
    else:
        _db("UPDATE inventory SET active=0 WHERE user_id=? AND cosmetic_id=?", (user["id"], cid))
    active = 1 if action == "activate" else 0
    return h.json_out({"success": True, "data": {"id": cid, "is_active": active}})


@proute("GET", r"^/api/profile/([^/]+)$")
def profile_by_name(h, mo, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    uname = unquote(mo.group(1))[:40]
    target = _db1("SELECT * FROM users WHERE lower(username)=lower(?)", (uname,))
    if not target:
        return h.json_out({"message": "Пользователь не найден"}, 404)
    pj = public_user_json(target)
    return h.json_out({"success": True, "data": pj, "user": pj})


@proute("GET", r"^/api/profile/([^/]+)/inventory$")
def profile_inventory(h, mo, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    uname = unquote(mo.group(1))[:40]
    target = _db1("SELECT id FROM users WHERE lower(username)=lower(?)", (uname,))
    if not target:
        return h.json_out({"message": "Пользователь не найден"}, 404)
    rows = _db("SELECT cosmetic_id FROM inventory WHERE user_id=?", (target["id"],))
    cat = {int(c["id"]): c for c in fetch_cosmetics()}
    out = [dict(cat.get(r["cosmetic_id"]) or {"id": r["cosmetic_id"], "name": "Косметика #%d" % r["cosmetic_id"]}) for r in rows]
    return h.json_out({"success": True, "data": out, "count": len(out)})


@route("GET", "/api/friends")
def friends_list(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True, "data": [], "friends": [], "count": 0})


@route("GET", "/api/friends/requests")
def friends_requests(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True, "data": [], "requests": [], "incoming": [], "outgoing": [], "count": 0})


@route("POST", "/api/friends/requests")
def friends_add(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True, "data": {"status": "pending"}})


@proute("POST", r"^/api/friends/requests/[^/]+/accept$")
def friends_accept(h, mo, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True})


@proute("DELETE", r"^/api/friends/requests/[^/]+$")
def friends_reject(h, mo, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True})


def _has_paid(uid):
    return bool(_db1("SELECT 1 FROM purchases WHERE user_id=? AND source IN ('buy','key','pay') LIMIT 1", (uid,)))


@route("GET", "/api/daily-bonus/status")
def daily_status(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    last = float(user["last_daily"] or 0)
    left = max(0, int(last + 86400 - time.time()))
    d = {
        "canClaim": left == 0 and _has_paid(user["id"]),
        "purchasePrice": 99,
        "paidOpensRemaining": 0,
        "timeUntilNext": left * 1000,
        "cards": [],
    }
    return h.json_out({"success": True, "data": dict(d), **d})


@route("POST", "/api/daily-bonus/claim")
def daily_claim(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    if not _has_paid(user["id"]):
        return h.json_out({"message": "Бонус доступен после первой покупки или активации ключа"}, 403)
    amt = 5 + secrets.randbelow(46)
    now = time.time()
    ok = _db1(
        "UPDATE users SET balance=balance+?, total_deposits=total_deposits+?, last_daily=?"
        " WHERE id=? AND last_daily<=? RETURNING id",
        (amt, amt, now, user["id"], now - 86400),
    )
    if not ok:
        return h.json_out({"message": "Бонус уже получен, приходите позже"}, 400)
    reward = {
        "rarity": "common",
        "displayText": "+%d ₽" % amt,
        "displayDesc": "Ежедневный бонус",
        "isBurned": False,
        "type": "balance",
        "details": {"amount": amt},
    }
    return h.json_out({
        "success": True, "data": dict(reward), "reward": dict(reward),
        "claimed": True, "balance": get_balance(user["id"])[0],
    })


@route("POST", "/api/keys/activate")
def keys_activate(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    key = str(body.get("key") or "").strip().upper()
    k_u, k_ip = "key_u:%s" % user["id"], "key_ip:" + h.client_ip()
    if throttled(k_u, 10, 900) or throttled(k_ip, 30, 900):
        return h.json_out({"message": "Слишком много попыток. Подождите 15 минут"}, 429)
    if not key or len(key) > 64:
        return h.json_out({"message": "Ключ недействителен или уже использован"}, 400)
    peek = _db1("SELECT product_id FROM keys WHERE upper(key)=? AND used_by IS NULL", (key,))
    if peek and is_hwid_reset(find_product(peek["product_id"])) and not (user.get("hwid") or "").strip():
        return h.json_out({"message": "HWID не привязан — ключ сброса пока не нужен. Ключ не потрачен"}, 400)
    row = _db1(
        "UPDATE keys SET used_by=?, used_at=? WHERE upper(key)=? AND used_by IS NULL RETURNING key, product_id",
        (user["id"], now_iso(), key),
    )
    if not row:
        note_fail(k_u)
        note_fail(k_ip)
        return h.json_out({"message": "Ключ недействителен или уже использован"}, 400)
    prod = find_product(row["product_id"]) or {"id": row["product_id"], "title": "Подписка SnowClient #%s" % row["product_id"], "price": 0}
    try:
        grant_product(user["id"], prod, "key")
    except Exception:
        _db("UPDATE keys SET used_by=NULL, used_at=NULL WHERE key=?", (row["key"],))
        raise
    product = {"id": prod.get("id"), "title": prod.get("title")}
    return h.json_out({"success": True, "data": {"product": dict(product)}, "product": dict(product)})


@route("GET", "/api/creator-configs/my")
def creator_cfg(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True, "hasConfig": False, "data": {"hasConfig": False}})


@route("GET", "/api/creator-resource-packs/my")
def creator_packs(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    return h.json_out({"success": True, "hasPacks": False, "data": {"hasPacks": False}})


CRYPTO_TOKEN = os.environ.get("CRYPTOBOT_TOKEN", "").strip()
CRYPTO_API = os.environ.get("CRYPTOBOT_API", "https://pay.crypt.bot/api").rstrip("/")
CRYPTO_ASSETS = {
    "cryptobot": "USDT,TON,BTC,ETH,LTC,TRX,USDC",
    "usdt": "USDT", "ton": "TON", "btc": "BTC", "eth": "ETH",
    "ltc": "LTC", "trx": "TRX", "usdc": "USDC",
}


def crypto_call(method, params=None, post=False):
    url = CRYPTO_API + "/" + method
    data = None
    if post:
        data = json.dumps(params or {}).encode()
    elif params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url, data=data,
        headers={
            "Crypto-Pay-API-Token": CRYPTO_TOKEN, "Content-Type": "application/json",
            "Accept": "application/json", "User-Agent": "Mozilla/5.0 (SnowClient/1.0)",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            j = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raise RuntimeError("cryptobot HTTP %s: %s" % (e.code, e.read()[:300].decode("utf-8", "replace")))
    if not j.get("ok"):
        raise RuntimeError("cryptobot: %s" % j.get("error"))
    return j["result"]


def promo_lookup(code, uid=None):
    code = str(code or "").strip().upper()[:32]
    if not code:
        return None, None
    p = _db1("SELECT * FROM promocodes WHERE code=?", (code,))
    if not p or not p["active"]:
        return None, "Промокод не найден"
    if p["expires_at"] and p["expires_at"] < now_iso():
        return None, "Срок действия промокода истёк"
    if p["max_uses"] and p["uses"] >= p["max_uses"]:
        return None, "Промокод закончился"
    if uid and _db1("SELECT 1 FROM promo_uses WHERE code=? AND user_id=?", (code, uid)):
        return None, "Вы уже использовали этот промокод"
    return p, None


def settle_payment(order_id):
    row = _db1(
        "UPDATE payments SET status='paid', paid_at=? WHERE order_id=? AND status='pending' RETURNING *",
        (now_iso(), order_id),
    )
    if not row:
        return False
    try:
        prod = dict(find_product(row["product_id"]) or {"id": row["product_id"], "title": "Подписка SnowClient", "duration": None})
        prod["price"] = row["amount"]
        grant_product(row["user_id"], prod, "pay")
    except Exception:
        _db("UPDATE payments SET status='pending', paid_at=NULL WHERE order_id=?", (order_id,))
        raise
    if row["promo"]:
        d = _db1("SELECT discount FROM promocodes WHERE code=?", (row["promo"],))
        _db("UPDATE promocodes SET uses=uses+1 WHERE code=?", (row["promo"],))
        _db(
            "INSERT INTO promo_uses(code,user_id,order_id,discount,amount,used_at) VALUES(?,?,?,?,?,?)",
            (row["promo"], row["user_id"], order_id, int(d["discount"]) if d else 0, row["amount"], now_iso()),
        )
    return True


@route("POST", "/api/payments/create")
def payments_create(h, body, user):
    if not require(user):
        return h.json_out({"message": "Сначала войдите в аккаунт"}, 401)
    if not CRYPTO_TOKEN:
        return h.json_out({"message": "Оплата криптой временно недоступна. Используйте FunPay"}, 400)
    k = "pay:%s" % user["id"]
    if throttled(k, 10, 600):
        return h.json_out({"message": "Слишком много попыток, подождите немного"}, 429)
    note_fail(k)
    prod = find_product(body.get("planId") or body.get("productId"))
    if not prod or prod.get("hidden"):
        return h.json_out({"message": "Тариф не найден"}, 400)
    assets = CRYPTO_ASSETS.get(str(body.get("method") or "cryptobot").strip().lower())
    if not assets:
        return h.json_out({"message": "Способ оплаты недоступен"}, 400)
    price = float(prod.get("price") or 0)
    promo_code, discount = None, 0
    if str(body.get("promoCode") or "").strip():
        p, err = promo_lookup(body.get("promoCode"), user["id"])
        if not p:
            return h.json_out({"message": err or "Промокод не найден"}, 400)
        promo_code, discount = p["code"], int(p["discount"])
    amount = max(1, int(price * (100 - discount) / 100 + 0.5)) if discount else int(price)
    order_id = "SNW-" + secrets.token_hex(6).upper()
    params = {
        "currency_type": "fiat", "fiat": "RUB", "amount": str(amount),
        "accepted_assets": assets, "description": prod["title"][:200],
        "payload": order_id, "expires_in": 3600, "allow_comments": False,
    }
    if SITE_URL:
        params.update({"paid_btn_name": "callback", "paid_btn_url": SITE_URL + "/cabinet"})
    if "testnet" in CRYPTO_API:
        params.pop("accepted_assets", None)
    try:
        inv = crypto_call("createInvoice", params, post=True)
    except Exception:
        traceback.print_exc()
        return h.json_out({"message": "Не удалось создать счёт, попробуйте позже или купите через FunPay"}, 502)
    method = str(body.get("method") or "cryptobot").strip().lower()
    if method == "cryptobot":
        pay_url = inv.get("bot_invoice_url") or inv.get("web_app_invoice_url") or inv.get("pay_url")
    else:
        pay_url = inv.get("web_app_invoice_url") or inv.get("bot_invoice_url") or inv.get("pay_url")
    _db(
        "INSERT INTO payments(order_id,user_id,product_id,amount,promo,invoice_id,created_at) VALUES(?,?,?,?,?,?,?)",
        (order_id, user["id"], int(prod["id"]), amount, promo_code, inv["invoice_id"], now_iso()),
    )
    return h.json_out({"success": True, "orderId": order_id, "amount": amount, "payUrl": pay_url})


@route("POST", "/api/payments/webhook")
def payments_webhook(h, body, user):
    if not CRYPTO_TOKEN or not isinstance(body, dict):
        return h.json_out({"ok": False}, 400)
    sig = (h.headers.get("Crypto-Pay-API-Signature") or "").strip().lower()
    secret = hashlib.sha256(CRYPTO_TOKEN.encode("utf-8")).digest()
    raw_check = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    expected = hmac.new(secret, raw_check, hashlib.sha256).hexdigest()
    if not sig or not secrets.compare_digest(sig, expected):
        return h.json_out({"ok": False}, 403)
    if body.get("update_type") == "invoice_paid":
        inv = body.get("payload") or {}
        order_id = str(inv.get("payload") or "").strip()
        if order_id:
            settle_payment(order_id)
    return h.json_out({"ok": True})


@proute("GET", r"^/api/payments/([A-Za-z0-9-]{1,40})$")
def payments_status(h, mo, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    row = _db1("SELECT * FROM payments WHERE order_id=? AND user_id=?", (mo.group(1), user["id"]))
    if not row:
        return h.json_out({"message": "Заказ не найден"}, 404)
    status = row["status"]
    if status == "pending":
        try:
            res = crypto_call("getInvoices", {"invoice_ids": str(row["invoice_id"])})
            items = res.get("items", []) if isinstance(res, dict) else res
            st = items[0]["status"] if items else "active"
            if st == "paid":
                settle_payment(row["order_id"])
                status = "paid"
            elif st == "expired":
                _db("UPDATE payments SET status='expired' WHERE order_id=? AND status='pending'", (row["order_id"],))
                status = "expired"
        except Exception:
            traceback.print_exc()
    return h.json_out({"success": True, "status": status, "paid": status == "paid"})


@route("POST", "/api/orders/check-promo")
def check_promo(h, body, user):
    k = "promo:" + h.client_ip()
    if throttled(k, 30, 600):
        return h.json_out({"message": "Слишком много попыток"}, 429)
    p, err = promo_lookup(body.get("code"), user["id"] if user else None)
    if not p:
        note_fail(k)
        return h.json_out({"success": True, "valid": False, "discount": 0, "message": err or "Промокод не найден"})
    d = int(p["discount"])
    return h.json_out({"success": True, "valid": True, "discount": d, "data": {"valid": True, "discount": d}})


@route("GET", "/api/users/products")
def users_products(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    rows = _db("SELECT * FROM purchases WHERE user_id=? ORDER BY purchased_at DESC", (user["id"],))
    out = [
        {
            "id": r["id"],
            "product_id": r["product_id"],
            "title": r["title"],
            "price": r["price"],
            "source": r["source"],
            "purchased_at": r["purchased_at"],
            "expires_at": r["expires_at"],
        }
        for r in rows
    ]
    return h.json_out({"success": True, "data": out, "count": len(out)})


@route("POST", "/api/presence/web/heartbeat")
def presence_hb(h, body, user):
    return h.json_out({"success": True, "online": True})


@route("POST", "/api/presence/web/offline")
def presence_off(h, body, user):
    return h.json_out({"success": True})


@proute("GET", r"^/api/presence/")
def presence_get(h, mo, body, user):
    d = {"status": "online", "online": True, "mode": "online"}
    return h.json_out({"success": True, "data": dict(d), **d})


@proute("GET", r"^/api/tokens/")
def tokens_get(h, mo, body, user):
    return h.json_out({"success": False, "message": "Используйте /api/loader/download"})


@proute("GET", r"^/api/freeze/")
def freeze_get(h, mo, body, user):
    d = {"active": False, "frozen": False, "until": None}
    return h.json_out({"success": True, "data": dict(d), **d})


def is_admin_role(user):
    return user is not None and user["role"] == "admin"


def require_admin(user):
    return (
        is_admin_role(user)
        and bool(user["totp_enabled"])
        and time.time() - user["_mfa_at"] < ADMIN_MFA_TTL
    )


def num(v):
    f = float(v or 0)
    if not math.isfinite(f) or abs(f) > 1e9:
        raise ValueError("bad number")
    return f


@route("GET", "/api/admin/users")
def admin_users(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    rows = _db(
        "SELECT u.*, COALESCE(p.c, 0) AS purchases_cnt, COALESCE(i.c, 0) AS cosmetics_cnt"
        " FROM users u"
        " LEFT JOIN (SELECT user_id, COUNT(*) c FROM purchases GROUP BY user_id) p ON p.user_id = u.id"
        " LEFT JOIN (SELECT user_id, COUNT(*) c FROM inventory GROUP BY user_id) i ON i.user_id = u.id"
        " ORDER BY u.id"
    )
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "username": r["username"],
            "email": r["email"],
            "display_name": r["display_name"],
            "role": r["role"],
            "balance": r["balance"],
            "total_deposits": r["total_deposits"],
            "total_purchases": r["total_purchases"],
            "hwid": r.get("hwid") or "",
            "hwid_bound_at": r.get("hwid_bound_at") or "",
            "created_at": r["created_at"],
            "banned": bool(r["banned"]),
            "purchases": r["purchases_cnt"],
            "cosmetics": r["cosmetics_cnt"],
        })
    return h.json_out({"success": True, "data": out, "count": len(out)})


@route("POST", "/api/admin/users/update")
def admin_update(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    uid = body.get("userId")
    target = get_user_by_id(uid)
    if not target:
        return h.json_out({"message": "Пользователь не найден"}, 404)
    if target["role"] == "admin" and target["id"] != user["id"]:
        return h.json_out({"message": "Другого админа менять нельзя"}, 403)
    audit(
        user, "update_user",
        "user=%s fields=%s" % (uid, ",".join(k for k in body if k != "password" and k != "userId"))
        + (",password" if body.get("password") else ""),
    )
    if body.get("reset_hwid"):
        reset_user_hwid(target["id"])
    if "role" in body:
        role = str(body.get("role"))
        if role not in ("user", "beta_tester", "moderator", "admin"):
            return h.json_out({"message": "Неизвестная роль"}, 400)
        if target["id"] == user["id"] and role != "admin":
            return h.json_out({"message": "Нельзя снять админку с самого себя"}, 400)
        _db("UPDATE users SET role=? WHERE id=?", (role, uid))
    if "balance" in body:
        try:
            val = num(body.get("balance"))
        except (TypeError, ValueError):
            return h.json_out({"message": "Некорректный баланс"}, 400)
        _db("UPDATE users SET balance=? WHERE id=?", (val, uid))
    if "password" in body and body.get("password"):
        if len(str(body["password"])) < 8:
            return h.json_out({"message": "Пароль минимум 8 символов"}, 400)
        _db("UPDATE users SET pass_hash=? WHERE id=?", (hash_password(str(body["password"])), uid))
        _db("DELETE FROM tokens WHERE user_id=? AND token<>?", (uid, user.get("_token")))
    if "username" in body and body.get("username"):
        val = str(body["username"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9_]{3,20}", val):
            return h.json_out({"message": "Ник: 3-20 символов (латиница, цифры, _)"}, 400)
        if _db1("SELECT id FROM users WHERE lower(username)=lower(?) AND id<>?", (val, uid)):
            return h.json_out({"message": "Ник занят"}, 400)
        _db("UPDATE users SET username=? WHERE id=?", (val, uid))
    if "email" in body and body.get("email"):
        val = str(body["email"]).strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", val):
            return h.json_out({"message": "Некорректный email"}, 400)
        if _db1("SELECT id FROM users WHERE lower(email)=lower(?) AND id<>?", (val, uid)):
            return h.json_out({"message": "Email занят"}, 400)
        _db("UPDATE users SET email=? WHERE id=?", (val, uid))
    u = get_user_by_id(uid)
    return h.json_out({"success": True, "data": user_json(u), "user": user_json(u)})


@route("POST", "/api/admin/users/grant")
def admin_grant(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    uid = body.get("userId")
    target = get_user_by_id(uid)
    if not target:
        return h.json_out({"message": "Пользователь не найден"}, 404)
    if "amount" in body:
        try:
            amt = num(body.get("amount"))
        except (TypeError, ValueError):
            return h.json_out({"message": "Некорректная сумма"}, 400)
        audit(user, "grant_balance", "user=%s amount=%s" % (uid, amt))
        _db("UPDATE users SET balance=balance+?, total_deposits=total_deposits+? WHERE id=?", (amt, amt, uid))
        u = get_user_by_id(uid)
        return h.json_out({"success": True, "message": "Начислено %.2f ₽" % amt, "data": user_json(u)})
    if "productId" in body:
        prod = find_product(body.get("productId"))
        if not prod:
            return h.json_out({"message": "Товар не найден"}, 400)
        audit(user, "grant_product", "user=%s product=%s" % (uid, prod.get("id")))
        grant_product(target["id"], prod, "admin")
        msg = "HWID сброшен" if is_hwid_reset(prod) else "Выдан: %s" % prod.get("title")
        return h.json_out({"success": True, "message": msg})
    if "cosmeticId" in body:
        try:
            cid = int(body.get("cosmeticId"))
        except (TypeError, ValueError):
            return h.json_out({"message": "Некорректная косметика"}, 400)
        audit(user, "grant_cosmetic", "user=%s cosmetic=%s" % (uid, cid))
        if not _db1("SELECT 1 FROM inventory WHERE user_id=? AND cosmetic_id=?", (uid, cid)):
            _db(
                "INSERT INTO inventory(user_id,cosmetic_id,active,granted_at) VALUES(?,?,0,?)",
                (target["id"], cid, now_iso()),
            )
        return h.json_out({"success": True, "message": "Косметика #%d выдана" % cid})
    return h.json_out({"message": "Нечего выдавать"}, 400)


@route("GET", "/api/admin/users/subscriptions")
def admin_user_subs(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    uid = h.path.split("userId=")[-1].split("&")[0] if "userId=" in h.path else ""
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return h.json_out({"message": "Некорректный userId"}, 400)
    rows = _db(
        "SELECT id, product_id, title, price, source, purchased_at, expires_at"
        " FROM purchases WHERE user_id=? ORDER BY id DESC",
        (uid,),
    )
    inv = _db("SELECT cosmetic_id, active, granted_at FROM inventory WHERE user_id=? ORDER BY granted_at DESC", (uid,))
    return h.json_out({"success": True, "subscriptions": rows, "cosmetics": inv})


@route("POST", "/api/admin/subscriptions/update")
def admin_sub_update(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    try:
        sub_id = int(body.get("id"))
    except (TypeError, ValueError):
        return h.json_out({"message": "Некорректный ID подписки"}, 400)
    row = _db1("SELECT * FROM purchases WHERE id=?", (sub_id,))
    if not row:
        return h.json_out({"message": "Подписка не найдена"}, 404)

    action = str(body.get("action") or "")
    if action == "delete":
        _db("DELETE FROM purchases WHERE id=?", (sub_id,))
        audit(user, "delete_subscription", "sub=%s user=%s title=%s" % (sub_id, row["user_id"], row["title"]))
        return h.json_out({"success": True, "message": "Подписка удалена"})

    if action == "lifetime":
        _db("UPDATE purchases SET expires_at=NULL WHERE id=?", (sub_id,))
        audit(user, "lifetime_subscription", "sub=%s user=%s" % (sub_id, row["user_id"]))
        return h.json_out({"success": True, "message": "Подписка сделана бессрочной"})

    if action == "add_days":
        try:
            days = int(body.get("days"))
        except (TypeError, ValueError):
            return h.json_out({"message": "Укажите количество дней"}, 400)
        if days == 0 or abs(days) > 36500:
            return h.json_out({"message": "Дни: от -36500 до 36500 (не 0)"}, 400)
        base_ts = time.time()
        if row["expires_at"]:
            try:
                cur_exp = calendar.timegm(time.strptime(row["expires_at"][:19], "%Y-%m-%dT%H:%M:%S"))
                if cur_exp > base_ts or days < 0:
                    base_ts = cur_exp
            except ValueError:
                pass
        new_exp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(base_ts + days * 86400)) + ".000Z"
        _db("UPDATE purchases SET expires_at=? WHERE id=?", (new_exp, sub_id))
        audit(user, "shift_subscription_days", "sub=%s user=%s days=%s" % (sub_id, row["user_id"], days))
        return h.json_out({"success": True, "message": "Срок изменён (%+d дн.)" % days, "expires_at": new_exp})

    if action == "set_expires":
        raw_exp = str(body.get("expires_at") or "").strip()
        if not raw_exp:
            _db("UPDATE purchases SET expires_at=NULL WHERE id=?", (sub_id,))
            audit(user, "set_subscription_expires", "sub=%s user=%s expires=NULL" % (sub_id, row["user_id"]))
            return h.json_out({"success": True, "message": "Установлено навсегда"})
        try:
            ts = calendar.timegm(time.strptime(raw_exp[:19], "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            try:
                ts = calendar.timegm(time.strptime(raw_exp[:10], "%Y-%m-%d"))
            except ValueError:
                return h.json_out({"message": "Неверный формат даты (YYYY-MM-DD)"}, 400)
        new_exp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + ".000Z"
        _db("UPDATE purchases SET expires_at=? WHERE id=?", (new_exp, sub_id))
        audit(user, "set_subscription_expires", "sub=%s user=%s expires=%s" % (sub_id, row["user_id"], new_exp))
        return h.json_out({"success": True, "message": "Дата окончания обновлена", "expires_at": new_exp})

    return h.json_out({"message": "Неизвестное действие"}, 400)


@route("POST", "/api/admin/users/ban")
def admin_ban(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    uid = body.get("userId")
    target = get_user_by_id(uid)
    if not target:
        return h.json_out({"message": "Пользователь не найден"}, 404)
    if target["role"] == "admin":
        return h.json_out({"message": "Админа заблокировать нельзя"}, 403)
    banned = 1 if body.get("banned") else 0
    audit(user, "ban" if banned else "unban", "user=%s" % uid)
    _db("UPDATE users SET banned=? WHERE id=?", (banned, uid))
    if banned:
        _db("DELETE FROM tokens WHERE user_id=?", (uid,))
        revoke_remember(uid)
    return h.json_out({"success": True, "banned": bool(banned)})


@route("POST", "/api/admin/users/delete")
def admin_delete_user(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    uid = body.get("userId")
    target = get_user_by_id(uid)
    if not target:
        return h.json_out({"message": "Пользователь не найден"}, 404)
    if target["role"] == "admin" or target["id"] == user["id"]:
        return h.json_out({"message": "Нельзя удалить администратора"}, 403)
    audit(user, "delete_user", "user=%s username=%s" % (uid, target["username"]))
    _rm_upload(target.get("avatar"))
    _rm_upload(target.get("cover"))
    _db("DELETE FROM tokens WHERE user_id=?", (uid,))
    revoke_remember(uid)
    _db("DELETE FROM inventory WHERE user_id=?", (uid,))
    _db("DELETE FROM purchases WHERE user_id=?", (uid,))
    _db("UPDATE keys SET used_by=NULL, used_at=NULL WHERE used_by=?", (uid,))
    _db("DELETE FROM users WHERE id=?", (uid,))
    return h.json_out({"success": True})


@route("GET", "/api/admin/keys")
def admin_keys(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    rows = _db(
        "SELECT k.*, u.username AS used_by_name FROM keys k LEFT JOIN users u ON u.id=k.used_by ORDER BY k.created_at DESC"
    )
    out = []
    for r in rows:
        p = find_product(r["product_id"]) or {}
        out.append({
            "key": r["key"],
            "product_id": r["product_id"],
            "product_title": p.get("title") or ("#%s" % r["product_id"]),
            "used_by": r["used_by_name"],
            "used_at": r["used_at"],
            "created_at": r["created_at"],
        })
    return h.json_out({"success": True, "data": out})


@route("POST", "/api/admin/keys/generate")
def admin_keys_gen(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    prod = find_product(body.get("productId"))
    if not prod:
        return h.json_out({"message": "Выберите товар"}, 400)
    try:
        count = max(1, min(100, int(body.get("count") or 1)))
    except (TypeError, ValueError):
        return h.json_out({"message": "Некорректное количество"}, 400)
    audit(user, "generate_keys", "product=%s count=%s" % (prod["id"], count))
    created = []
    for _ in range(count):
        k = "SNOW-" + "-".join(secrets.token_hex(2).upper() for _ in range(3))
        _db(
            "INSERT INTO keys(key,product_id,created_by,created_at) VALUES(?,?,?,?)",
            (k, int(prod["id"]), user["id"], now_iso()),
        )
        created.append(k)
    return h.json_out({"success": True, "keys": created})


@route("POST", "/api/admin/keys/delete")
def admin_keys_del(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    k = str(body.get("key") or "")
    audit(user, "delete_key", k)
    _db("DELETE FROM keys WHERE key=?", (k,))
    return h.json_out({"success": True})


@route("GET", "/api/admin/promos")
def admin_promos(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    rows = _db("SELECT * FROM promocodes ORDER BY created_at DESC")
    return h.json_out({"success": True, "data": [dict(r) for r in rows]})


@route("POST", "/api/admin/promos/create")
def admin_promos_create(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    code = str(body.get("code") or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{2,32}", code):
        return h.json_out({"message": "Код: 2-32 символа (латиница, цифры, _-)"}, 400)
    try:
        disc = int(body.get("discount") or 0)
        max_u = int(body.get("maxUses") or 0)
        days = int(body.get("days") or 0)
    except (TypeError, ValueError):
        return h.json_out({"message": "Некорректные числа"}, 400)
    if not 1 <= disc <= 99:
        return h.json_out({"message": "Скидка от 1% до 99%"}, 400)
    if max_u < 0 or max_u > 1000000 or days < 0 or days > 3650:
        return h.json_out({"message": "Некорректные лимиты"}, 400)
    if _db1("SELECT 1 FROM promocodes WHERE code=?", (code,)):
        return h.json_out({"message": "Такой промокод уже есть"}, 400)
    exp = (
        time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + days * 86400)) + ".000Z"
        if days > 0 else None
    )
    _db(
        "INSERT INTO promocodes(code,discount,max_uses,expires_at,created_by,created_at) VALUES(?,?,?,?,?,?)",
        (code, disc, max_u, exp, user["id"], now_iso()),
    )
    audit(user, "create_promo", "code=%s discount=%s%%" % (code, disc))
    return h.json_out({"success": True})


@route("POST", "/api/admin/promos/toggle")
def admin_promos_toggle(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    code = str(body.get("code") or "").strip().upper()
    active = 1 if body.get("active") else 0
    _db("UPDATE promocodes SET active=? WHERE code=?", (active, code))
    audit(user, "promo_active", "code=%s active=%s" % (code, active))
    return h.json_out({"success": True})


@route("POST", "/api/admin/promos/delete")
def admin_promos_delete(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    code = str(body.get("code") or "").strip().upper()
    _db("DELETE FROM promocodes WHERE code=?", (code,))
    audit(user, "delete_promo", code)
    return h.json_out({"success": True})


@route("GET", "/api/admin/payments")
def admin_payments(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    rows = _db(
        "SELECT p.*, u.username FROM payments p LEFT JOIN users u ON u.id=p.user_id"
        " ORDER BY p.created_at DESC LIMIT 200"
    )
    out = []
    for r in rows:
        pr = find_product(r["product_id"]) or {}
        d = dict(r)
        d["product_title"] = pr.get("title") or ("#%s" % r["product_id"])
        out.append(d)
    return h.json_out({"success": True, "data": out})


def _b32(s):
    s = s.upper().replace(" ", "")
    return base64.b32decode(s + "=" * ((8 - len(s) % 8) % 8))


def totp_code(secret, t=None):
    msg = struct.pack(">Q", int((t if t is not None else time.time()) // 30))
    dig = hmac.new(_b32(secret), msg, hashlib.sha1).digest()
    off = dig[-1] & 0x0F
    num_val = ((dig[off] & 0x7F) << 24) | (dig[off + 1] << 16) | (dig[off + 2] << 8) | dig[off + 3]
    return "%06d" % (num_val % 1000000)


def totp_verify(secret, code):
    code = re.sub(r"\s+", "", str(code or ""))
    if not re.fullmatch(r"\d{6}", code):
        return False
    now = time.time()
    return any(secrets.compare_digest(totp_code(secret, now + d), code) for d in (-30, 0, 30))


def audit(user, action, detail=""):
    _db(
        "INSERT INTO audit(ts,admin_id,admin_name,action,detail) VALUES(?,?,?,?,?)",
        (now_iso(), user["id"], user["username"], action, detail[:500]),
    )


_FAILS = {}
_FAIL_LOCK = threading.Lock()


def throttled(key, limit=10, window=900):
    now = time.time()
    with _FAIL_LOCK:
        arr = [t for t in _FAILS.get(key, []) if now - t < window]
        if arr:
            _FAILS[key] = arr
        else:
            _FAILS.pop(key, None)
        return len(arr) >= limit


def note_fail(key):
    with _FAIL_LOCK:
        if len(_FAILS) > 20000:
            _FAILS.clear()
        _FAILS.setdefault(key, []).append(time.time())


@route("GET", "/api/admin/mfa/status")
def admin_mfa_status(h, body, user):
    if not is_admin_role(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    return h.json_out({
        "success": True,
        "enrolled": bool(user["totp_enabled"]),
        "verified": require_admin(user),
    })


@route("POST", "/api/admin/mfa/enroll")
def admin_mfa_enroll(h, body, user):
    if not is_admin_role(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    if user["totp_enabled"]:
        return h.json_out({"message": "2FA уже привязана"}, 400)
    sec = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    _db("UPDATE users SET totp_secret=? WHERE id=?", (sec, user["id"]))
    label = urllib.parse.quote("SnowClient:" + user["username"])
    uri = "otpauth://totp/%s?secret=%s&issuer=SnowClient" % (label, sec)
    return h.json_out({"success": True, "secret": sec, "uri": uri})


@route("POST", "/api/admin/mfa/verify")
def admin_mfa_verify(h, body, user):
    if not is_admin_role(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    k = "mfa:%s" % user["id"]
    if throttled(k, 5, 300):
        return h.json_out({"message": "Слишком много неверных кодов. Подождите 5 минут"}, 429)
    sec = user["totp_secret"] or ""
    if not sec or not totp_verify(sec, body.get("code")):
        note_fail(k)
        return h.json_out({"message": "Неверный 6-значный код"}, 400)
    if not user["totp_enabled"]:
        _db("UPDATE users SET totp_enabled=1 WHERE id=?", (user["id"],))
        audit(user, "mfa_enabled")
    _db("UPDATE tokens SET mfa_at=? WHERE token=?", (time.time(), user["_token"]))
    audit(user, "mfa_verified")
    return h.json_out({"success": True})


# ───────── совместимость с admin.js: 2FA (с резервными кодами), товары, покупки и т.д. ─────────
def _bk_hash(code):
    return hashlib.sha256(re.sub(r"[\s-]", "", str(code or "")).lower().encode()).hexdigest()


def _bk_load(u):
    try:
        v = json.loads(u.get("totp_backup") or "[]")
        return v if isinstance(v, list) else []
    except (ValueError, TypeError):
        return []


def _mfa_code_ok(u, code, consume=True):
    """TOTP или резервный код. Резервный код одноразовый."""
    sec = u["totp_secret"] or ""
    if sec and totp_verify(sec, code):
        return True
    raw = re.sub(r"[\s-]", "", str(code or ""))
    if re.fullmatch(r"[0-9a-fA-F]{10}", raw):
        hs = _bk_load(u)
        hc = _bk_hash(raw)
        for x in hs:
            if secrets.compare_digest(x, hc):
                if consume:
                    hs.remove(x)
                    _db("UPDATE users SET totp_backup=? WHERE id=?", (json.dumps(hs), u["id"]))
                return True
    return False


def _need_admin_role(h, user):
    if not is_admin_role(user):
        h.json_out({"message": "Доступ только для админа"}, 403)
        return False
    return True


@route("GET", "/api/admin/2fa/status")
def admin_2fa_status(h, body, user):
    if not _need_admin_role(h, user):
        return
    return h.json_out({
        "success": True,
        "enabled": bool(user["totp_enabled"]),
        "verified": require_admin(user),
        "backup_left": len(_bk_load(user)),
    })


@route("POST", "/api/admin/2fa/setup")
def admin_2fa_setup(h, body, user):
    if not _need_admin_role(h, user):
        return
    if user["totp_enabled"]:
        return h.json_out({"message": "2FA уже включена"}, 400)
    sec = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    _db("UPDATE users SET totp_secret=? WHERE id=?", (sec, user["id"]))
    label = urllib.parse.quote("SnowClient:" + user["username"])
    uri = "otpauth://totp/%s?secret=%s&issuer=SnowClient" % (label, sec)
    return h.json_out({"success": True, "secret": sec, "uri": uri})


@route("POST", "/api/admin/2fa/enable")
def admin_2fa_enable(h, body, user):
    if not _need_admin_role(h, user):
        return
    if user["totp_enabled"]:
        return h.json_out({"message": "2FA уже включена"}, 400)
    k = "mfa:%s" % user["id"]
    if throttled(k, 5, 300):
        return h.json_out({"message": "Слишком много неверных кодов. Подождите 5 минут"}, 429)
    sec = user["totp_secret"] or ""
    if not sec or not totp_verify(sec, body.get("code")):
        note_fail(k)
        return h.json_out({"message": "Неверный 6-значный код"}, 400)
    plain = [secrets.token_hex(5) for _ in range(8)]
    _db(
        "UPDATE users SET totp_enabled=1, totp_backup=? WHERE id=?",
        (json.dumps([_bk_hash(c) for c in plain]), user["id"]),
    )
    _db("UPDATE tokens SET mfa_at=? WHERE token=?", (time.time(), user["_token"]))
    audit(user, "mfa_enabled")
    return h.json_out({"success": True, "backup_codes": plain})


@route("POST", "/api/admin/2fa/verify")
def admin_2fa_verify(h, body, user):
    if not _need_admin_role(h, user):
        return
    if not user["totp_enabled"]:
        return h.json_out({"message": "2FA не включена"}, 400)
    k = "mfa:%s" % user["id"]
    if throttled(k, 5, 300):
        return h.json_out({"message": "Слишком много неверных кодов. Подождите 5 минут"}, 429)
    if not _mfa_code_ok(user, body.get("code")):
        note_fail(k)
        return h.json_out({"message": "Неверный код"}, 400)
    _db("UPDATE tokens SET mfa_at=? WHERE token=?", (time.time(), user["_token"]))
    audit(user, "mfa_verified")
    return h.json_out({"success": True})


@route("POST", "/api/admin/2fa/disable")
def admin_2fa_disable(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    k = "mfaoff:%s" % user["id"]
    if throttled(k, 5, 300):
        return h.json_out({"message": "Слишком много попыток. Подождите 5 минут"}, 429)
    pw = str(body.get("password") or "")
    if not check_password(pw, user["pass_hash"]) or not _mfa_code_ok(user, body.get("code")):
        note_fail(k)
        return h.json_out({"message": "Неверный пароль или код"}, 400)
    _db("UPDATE users SET totp_enabled=0, totp_secret='', totp_backup='[]' WHERE id=?", (user["id"],))
    audit(user, "mfa_disabled")
    return h.json_out({"success": True})


@route("GET", "/api/admin/products")
def admin_products(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    return h.json_out({"success": True, "data": fetch_products()})


@route("GET", "/api/admin/purchases")
def admin_purchases(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    rows = _db(
        "SELECT p.id, p.user_id, u.username, p.product_id, p.title, p.price, p.source,"
        " p.purchased_at, p.expires_at FROM purchases p LEFT JOIN users u ON u.id=p.user_id"
        " ORDER BY p.id DESC LIMIT 5000"
    )
    return h.json_out({"success": True, "data": [dict(r) for r in rows]})


@route("POST", "/api/admin/promos/update")
def admin_promos_update(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    code = str(body.get("code") or "").strip().upper()
    action = str(body.get("action") or "")
    row = _db1("SELECT active FROM promocodes WHERE code=?", (code,))
    if not row:
        return h.json_out({"message": "Промокод не найден"}, 404)
    if action == "toggle":
        new = 0 if row["active"] else 1
        _db("UPDATE promocodes SET active=? WHERE code=?", (new, code))
        audit(user, "promo_active", "code=%s active=%s" % (code, new))
        return h.json_out({"success": True, "active": new})
    if action == "delete":
        _db("DELETE FROM promocodes WHERE code=?", (code,))
        audit(user, "delete_promo", code)
        return h.json_out({"success": True})
    return h.json_out({"message": "Неизвестное действие"}, 400)


@route("POST", "/api/admin/promos/uses")
def admin_promos_uses(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    code = str(body.get("code") or "").strip().upper()
    rows = _db(
        "SELECT pu.user_id, u.username, pu.discount, pu.amount, pu.used_at FROM promo_uses pu"
        " LEFT JOIN users u ON u.id=pu.user_id WHERE pu.code=? ORDER BY pu.used_at DESC LIMIT 500",
        (code,),
    )
    return h.json_out({"success": True, "data": [dict(r) for r in rows]})


@route("POST", "/api/admin/users/logout")
def admin_users_logout(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    try:
        uid = int(body.get("userId"))
    except (TypeError, ValueError):
        return h.json_out({"message": "Некорректный userId"}, 400)
    target = get_user_by_id(uid)
    if not target:
        return h.json_out({"message": "Пользователь не найден"}, 404)
    if target["role"] == "admin" and target["id"] != user["id"]:
        return h.json_out({"message": "Нельзя трогать другого админа"}, 403)
    _db("DELETE FROM tokens WHERE user_id=?", (uid,))
    revoke_remember(uid)
    audit(user, "kick_sessions", "user=%s" % uid)
    return h.json_out({"success": True})


@route("POST", "/api/admin/cosmetics/delete")
def admin_cosmetics_delete(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    try:
        uid, cid = int(body.get("userId")), int(body.get("cosmeticId"))
    except (TypeError, ValueError):
        return h.json_out({"message": "Некорректные данные"}, 400)
    _db("DELETE FROM inventory WHERE user_id=? AND cosmetic_id=?", (uid, cid))
    audit(user, "remove_cosmetic", "user=%s cosmetic=%s" % (uid, cid))
    return h.json_out({"success": True})


@route("GET", "/api/admin/audit")
def admin_audit(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    rows = _db("SELECT * FROM audit ORDER BY id DESC LIMIT 200")
    return h.json_out({"success": True, "data": [dict(r) for r in rows]})


@route("GET", "/api/admin/stats")
def admin_stats(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    d = {
        "users": _db1("SELECT COUNT(*) c FROM users")["c"],
        "purchases": _db1("SELECT COUNT(*) c FROM purchases")["c"],
        "revenue": _db1("SELECT COALESCE(SUM(price),0) s FROM purchases WHERE source='buy'")["s"],
        "keysTotal": _db1("SELECT COUNT(*) c FROM keys")["c"],
        "keysUnused": _db1("SELECT COUNT(*) c FROM keys WHERE used_by IS NULL")["c"],
        "products": fetch_products(),
        "cosmetics": fetch_cosmetics(),
    }
    return h.json_out({"success": True, "data": d, **d})


def migrate_db():
    _exec_script(
        """
        ALTER TABLE users ADD COLUMN IF NOT EXISTS banned INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS last_daily DOUBLE PRECISION NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_secret TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_enabled INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_backup TEXT DEFAULT '[]';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS terms_accepted_at TEXT;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS terms_version TEXT;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS hwid TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS hwid_bound_at TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS launch_count INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS last_launch_at TEXT DEFAULT '';
        ALTER TABLE tokens ADD COLUMN IF NOT EXISTS mfa_at DOUBLE PRECISION NOT NULL DEFAULT 0;
        ALTER TABLE tokens ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'web';
        CREATE TABLE IF NOT EXISTS launcher_remember(
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            hwid TEXT NOT NULL,
            pw_fp TEXT NOT NULL,
            expires_at DOUBLE PRECISION NOT NULL,
            used INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS uploads(
            name TEXT PRIMARY KEY,
            data BYTEA NOT NULL
        );
        CREATE TABLE IF NOT EXISTS session_paks(
            token TEXT PRIMARY KEY,
            session_key TEXT NOT NULL,
            hwid TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit(
            id SERIAL PRIMARY KEY,
            ts TEXT NOT NULL,
            admin_id INTEGER,
            admin_name TEXT,
            action TEXT NOT NULL,
            detail TEXT
        );
        CREATE TABLE IF NOT EXISTS promocodes(
            code TEXT PRIMARY KEY,
            discount INTEGER NOT NULL,
            max_uses INTEGER NOT NULL DEFAULT 0,
            uses INTEGER NOT NULL DEFAULT 0,
            expires_at TEXT,
            active INTEGER NOT NULL DEFAULT 1,
            created_by INTEGER,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS promo_uses(
            code TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            order_id TEXT,
            discount INTEGER,
            amount DOUBLE PRECISION,
            used_at TEXT NOT NULL,
            PRIMARY KEY(code, user_id)
        );
        CREATE TABLE IF NOT EXISTS payments(
            order_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            amount DOUBLE PRECISION NOT NULL,
            promo TEXT,
            invoice_id BIGINT,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            paid_at TEXT
        );
        """
    )


MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".txt": "text/plain; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
}

SPA_PAGES = ("/", "/login", "/register")
PAGE_FILES = {
    "/cabinet": "cabinet.html",
    "/admin": "admin.html",
    "/documents": "documents.html",
}
PAGE_REDIRECTS = {
    "/terms": "/documents#terms",
    "/privacy": "/documents#privacy",
}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        if len(args) >= 2 and str(args[1]) >= "400":
            logger.warning("%s - %s", self.client_ip(), fmt % args)

    def client_ip(self):
        if TRUST_PROXY:
            xff = self.headers.get("X-Forwarded-For", "")
            if xff:
                return xff.split(",")[-1].strip()[:64]
        return self.client_address[0]

    def bearer_token(self):
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        cookie = self.headers.get("Cookie", "")
        m = re.search(r"(?:^|;\s*)snow_token=([^;\s]+)", cookie)
        return m.group(1) if m else ""

    def json_out(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def end_headers(self):
        origin = self.headers.get("Origin", "")
        if origin and (not SITE_URL or origin == SITE_URL):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://static.cloudflareinsights.com https://challenges.cloudflare.com; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: https:; "
            "connect-src 'self' https://cloudflareinsights.com https://challenges.cloudflare.com; "
            "frame-src https://challenges.cloudflare.com; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
        )
        if self.headers.get("X-Forwarded-Proto") == "https":
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        parsed = urlsplit(self.path)
        path = parsed.path
        if method in ("GET", "HEAD") and path in ("/health", "/api/health"):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", "2")
            self.end_headers()
            if method == "GET":
                self.wfile.write(b"OK")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.json_out({"message": "Некорректный запрос"}, 400)
        if length < 0:
            return self.json_out({"message": "Некорректный запрос"}, 400)
        limit = MAX_UPLOAD if path in UPLOAD_PATHS else MAX_JSON
        if length > limit:
            return self.json_out({"message": "Слишком большой запрос"}, 413)
        raw_body = self.rfile.read(length) if length > 0 else b""
        if path.startswith("/api/"):
            with _db_lock:
                self._api(method, path, raw_body)
            return
        if method != "GET":
            self.send_error(405)
            return
        self._static(path)

    def _api(self, method, path, raw_body):
        ctype = self.headers.get("Content-Type", "")
        if "multipart/form-data" in ctype:
            body = raw_body
        else:
            try:
                body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                return self.json_out({"message": "Некорректный JSON"}, 400)
        user = get_user_by_token(self.bearer_token())
        if user and user.get("_scope") == "loader" and (method, path) not in LOADER_ALLOWED:
            return self.json_out({"message": "Токен только для загрузки"}, 403)
        try:
            fn = ROUTES.get((method, path))
            if fn:
                fn(self, body, user)
                return
            for m, rx, pfn in PREFIX_ROUTES:
                if m == method:
                    mo = rx.match(path)
                    if mo:
                        pfn(self, mo, body, user)
                        return
        except Exception:
            traceback.print_exc()
            return self.json_out({"message": "Внутренняя ошибка сервера"}, 500)
        if method == "GET" and any(path.startswith(p) for p in PROXY_PUBLIC_GET):
            if path == "/api/products":
                items = [p for p in fetch_products() if not p.get("hidden")]
                return self.json_out({"success": True, "data": items, "products": items})
            if path.startswith("/api/cosmetics/"):
                items = fetch_cosmetics()
                return self.json_out({"success": True, "data": items, "cosmetics": items})
            return self.json_out({"success": True, "data": []})
        self.json_out({"message": "Not found: %s %s" % (method, path)}, 404)

    def _static(self, path):
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")
        if path in PAGE_REDIRECTS:
            self.send_response(302)
            self.send_header("Location", PAGE_REDIRECTS[path])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path in PAGE_FILES:
            rel = PAGE_FILES[path]
        elif path in SPA_PAGES or re.fullmatch(r"/profile/[^/]+", path):
            rel = "index.html"
        else:
            rel = unquote(path).lstrip("/")
        if rel.startswith("uploads/local/"):
            name = os.path.basename(rel)
            ext = os.path.splitext(name)[1].lower()
            row = _db1("SELECT data FROM uploads WHERE name=?", (name,))
            if row and ext in MIME:
                data = bytes(row["data"])
                self.send_response(200)
                self.send_header("Content-Type", MIME[ext])
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            full = os.path.realpath(os.path.join(UPLOADS_LOCAL, os.path.basename(rel)))
            base_dir = os.path.realpath(UPLOADS_LOCAL)
        else:
            full = os.path.realpath(os.path.join(ROOT, rel))
            base_dir = os.path.realpath(ROOT)
        if os.path.commonpath([base_dir, full]) != base_dir or not os.path.isfile(full):
            self.send_error(404)
            return
        ext = os.path.splitext(full)[1].lower()
        if ext not in MIME:
            self.send_error(404)
            return
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", MIME[ext])
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


def main():
    _validate_crypto_env()
    init_db()
    migrate_db()
    os.chdir(ROOT)
    srv = Server(("0.0.0.0", PORT), Handler)
    logger.info("SnowClient server started on http://0.0.0.0:%d (log=%s)", PORT, SERVER_LOG_PATH)
    srv.serve_forever()


if __name__ == "__main__":
    main()