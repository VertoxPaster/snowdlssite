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
TURNSTILE_SECRET = os.environ.get("TURNSTILE_SECRET", "").strip()
_ROOT_STATIC_EXT = {".js", ".css", ".html", ".svg", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".ico", ".woff2"}


def verify_turnstile(token, ip=None) -> bool:
    """Проверка токена Cloudflare Turnstile. Токен одноразовый."""
    if not token or not isinstance(token, str) or len(token) > 2048:
        return False
    fields = {"secret": TURNSTILE_SECRET, "response": token}
    if ip:
        fields["remoteip"] = ip
    data = urllib.parse.urlencode(fields).encode()
    try:
        req = urllib.request.Request(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify", data=data, method="POST")
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.load(r).get("success") is True
    except Exception:
        logger.warning("turnstile siteverify failed", exc_info=True)
        return False
LOADER_TTL = 300
LAUNCHER_CHECK_TTL = 86400
TERMS_VERSION = "2026-11-24"
LOADER_ALLOWED = {
    ("GET", "/api/loader/download"),
}

DEFAULT_PAK_URL = "https://github.com/VertoxPaster/gfdsgfdgfdgffdg/releases/download/snowclient/mixin-cache.bin"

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

_pool = psycopg2.pool.ThreadedConnectionPool(1, 16, DATABASE_URL)
_pool_sem = threading.BoundedSemaphore(16)

_NONCE_TTL = 180
_SESSION_PAK_TTL = 45

_BASE_PAK_CACHE_LOCK = threading.Lock()
_BASE_PAK_MEM_CACHE = {"key": None, "data": None}


def _store_session_pak(pak_token: str, session_key: bytes, hwid: str, verifier: str) -> None:
    now = time.time()
    _db("DELETE FROM session_paks WHERE created_at < ?", (now - _SESSION_PAK_TTL,))
    _db(
        "INSERT INTO session_paks(token, session_key, hwid, verifier, created_at) VALUES(?, ?, ?, ?, ?)"
        " ON CONFLICT (token) DO UPDATE SET session_key=EXCLUDED.session_key, hwid=EXCLUDED.hwid, verifier=EXCLUDED.verifier, created_at=EXCLUDED.created_at",
        (pak_token, session_key.hex(), hwid, verifier, now),
    )


def _pop_session_pak(pak_token: str) -> dict | None:
    now = time.time()
    row = _db1(
        "DELETE FROM session_paks WHERE token=? AND created_at >= ? RETURNING session_key, hwid, verifier, created_at",
        (pak_token, now - _SESSION_PAK_TTL),
    )
    if not row:
        _db("DELETE FROM session_paks WHERE token=?", (pak_token,))
        return None
    return {
        "key": bytes.fromhex(row["session_key"]),
        "hwid": row["hwid"],
        "verifier": row.get("verifier") or "",
        "ts": float(row["created_at"]),
    }


def _get_base_pak_bytes() -> bytes:
    local_path = os.environ.get("BASE_PAK_PATH", "").strip()
    if local_path and os.path.isfile(local_path):
        with open(local_path, "rb") as f:
            return f.read()

    pak_url = os.environ.get("PAK_URL", "").strip() or DEFAULT_PAK_URL
    expected_sha = os.environ.get("PAK_SHA256", "").strip().lower()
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
    _db("DELETE FROM used_nonces WHERE expires_at < ?", (now,))
    row = _db1(
        "INSERT INTO used_nonces(nonce, expires_at) VALUES(?, ?) ON CONFLICT (nonce) DO NOTHING RETURNING nonce",
        (nonce_hex, now + _NONCE_TTL),
    )
    return bool(row)


def _validate_crypto_env():
    val = os.environ.get("MOD_MASTER_KEY", "").strip()
    try:
        raw = bytes.fromhex(val)
    except ValueError:
        raw = b""
    if len(raw) != 32:
        raise RuntimeError("MOD_MASTER_KEY must be a 64-character hex string (32 bytes)")
    if not os.environ.get("DLL_SHA256", "").strip():
        logger.warning("DLL_SHA256 is not set — Release launchers will refuse to launch until DLL_SHA256 is configured")
    if not os.environ.get("DLL_CODE_SHA256", "").strip():
        logger.warning("DLL_CODE_SHA256 is not set — VM code binding will use fallback")
    if not os.environ.get("JVM_SHA256", "").strip():
        logger.warning("JVM_SHA256 is not set — jvm.dll integrity pinning will use fallback")
    if not os.environ.get("STUB_SHA256", "").strip():
        logger.warning("STUB_SHA256 is not set — Release launchers will refuse to launch until STUB_SHA256 is configured")
    if not TURNSTILE_SECRET:
        logger.warning("TURNSTILE_SECRET is not set — captcha is NOT verified on login/register")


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
    for _sql in (
        "ALTER TABLE tokens ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'web'",
        "ALTER TABLE tokens ADD COLUMN IF NOT EXISTS mfa_at DOUBLE PRECISION NOT NULL DEFAULT 0",
        "ALTER TABLE tokens ALTER COLUMN scope SET DEFAULT 'web'",
        "UPDATE tokens SET scope='web' WHERE scope IS NULL OR scope=''",
    ):
        try:
            _run(_sql, (), False)
        except Exception:
            logger.warning("tokens migration skipped: %s", _sql, exc_info=True)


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
    if not row or row["scope"] == "launcher":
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
    raw = secrets.token_hex(32)
    _db("DELETE FROM tokens WHERE user_id=? AND scope='launcher'", (user_id,))
    _db("INSERT INTO tokens(token,user_id,created_at,scope) VALUES(?,?,?,'launcher')", (_th(raw), user_id, now_iso()))
    return raw


def check_launcher_token(raw: str) -> bool:
    if not raw or len(raw) > 128:
        return False
    row = _db1("SELECT user_id,created_at FROM tokens WHERE token=? AND scope='launcher'", (_th(raw),))
    if not row:
        return False
    try:
        born = calendar.timegm(time.strptime(row["created_at"][:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        born = 0
    if time.time() - born > LAUNCHER_CHECK_TTL:
        _db("DELETE FROM tokens WHERE token=?", (_th(raw),))
        return False
    u = get_user_by_id(row["user_id"])
    return bool(u and not u["banned"] and has_active_subscription(u))


def compute_code_binding_vm_digest(combined_hashes_64: bytes) -> int:
    """
    Точный эквивалент vmp::ComputeCodeBindingVmDigest из vm_protect.h:
    Вход: combined_hashes_64 = selfCodeSha256(32) || jvmFileSha256(32).
    """
    if len(combined_hashes_64) != 64:
        raise ValueError("combined_hashes_64 must be 64 bytes")
    mask64 = 0xFFFFFFFFFFFFFFFF
    r1 = 0x9E3779B97F4A7C15
    r2 = 0xCBF29CE484222325
    for idx in range(64):
        b = combined_hashes_64[idx]
        r2 = ((r2 ^ b) * 0x100000001B3) & mask64
        x = (r2 ^ idx) & mask64
        x = ((x << 13) | (x >> (64 - 13))) & mask64
        r2 = (x + 0x9E3779B97F4A7C15) & mask64
        prod = (r2 * r1) & mask64
        r2 = (prod ^ (prod >> 32)) & mask64
    r2 = (r2 ^ r1) & mask64
    return r2


def make_key_envelope(client_pub_b64: str, hwid: str, nonce_hex: str, session_key: bytes) -> str:
    pub_bytes = base64.b64decode(client_pub_b64)
    if len(pub_bytes) != 65 or pub_bytes[0] != 0x04:
        raise ValueError("Invalid uncompressed P-256 public key")

    client_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub_bytes)
    server_priv = ec.generate_private_key(ec.SECP256R1())
    server_pub_bytes = server_priv.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    shared_secret = server_priv.exchange(ec.ECDH(), client_pub)

    # Привязываем wrapKey к SHA-256 секций (.text+.rdata) jvm_ext.dll и SHA-256 оригинального jvm.dll
    dll_code_hex = (os.environ.get("DLL_CODE_SHA256") or os.environ.get("DLL_SHA256") or "").strip().lower()
    jvm_file_hex = (os.environ.get("JVM_SHA256") or "").strip().lower()

    dll_code_bytes = bytes.fromhex(dll_code_hex) if len(dll_code_hex) == 64 else (b"\x00" * 32)
    jvm_file_bytes = bytes.fromhex(jvm_file_hex) if len(jvm_file_hex) == 64 else (b"\x00" * 32)

    combined_64 = dll_code_bytes + jvm_file_bytes
    vm_digest = compute_code_binding_vm_digest(combined_64)

    # info = hwid || selfCodeSha256(32) || jvmFileSha256(32) || vmDigest(8 LE)
    hkdf_info = hwid.encode("utf-8") + dll_code_bytes + jvm_file_bytes + struct.pack("<Q", vm_digest)

    wrap_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=nonce_hex.encode("utf-8"),
        info=hkdf_info,
    ).derive(shared_secret)

    iv = os.urandom(12)
    ct_and_tag = AESGCM(wrap_key).encrypt(iv, session_key, nonce_hex.encode("utf-8"))
    ct, tag = ct_and_tag[:-16], ct_and_tag[-16:]

    envelope = iv + tag + ct + server_pub_bytes
    return base64.b64encode(envelope).decode("ascii")


def build_launcher_success(u, hwid: str, nonce_hex: str, client_pub_b64: str, host: str, rem: str, chk: str) -> dict:
    session_key = os.urandom(32)
    pak_token = secrets.token_urlsafe(32)
    verifier = hmac.new(session_key, f"verify:{hwid}:{nonce_hex}".encode("utf-8"), hashlib.sha256).hexdigest()

    _store_session_pak(pak_token, session_key, hwid, verifier)
    key_envelope = make_key_envelope(client_pub_b64, hwid, nonce_hex, session_key)

    base = _public_base(host)
    pak_url = f"{base}/api/launcher/pak/{pak_token}" if base else (os.environ.get("PAK_URL") or DEFAULT_PAK_URL)
    return {
        "status": "ok",
        "username": u["username"],
        "role": u["role"],
        "avatar": launcher_avatar(u),
        **subscription_info(u),
        "remember_token": rem,
        "check_token": chk,
        "key_envelope": key_envelope,
        "session_verifier": verifier,
        "stub_sha256": os.environ.get("STUB_SHA256", "").strip(),
        "pak_sha256": "",
        "dll_sha256": os.environ.get("DLL_SHA256", "").strip(),
        "jvm_sha256": os.environ.get("JVM_SHA256", "").strip(),
        "urls": {
            "archive": os.environ.get("ARCHIVE_URL", "https://github.com/VertoxPaster/gfdsgfdgfdgffdg/releases/download/snowclient/snowclient.zip"),
            "stub": os.environ.get("STUB_URL", "https://github.com/VertoxPaster/gfdsgfdgfdgffdg/releases/download/snowclient/SnowBeta_1.21.11.jar"),
            "pak": pak_url,
            "guard": os.environ.get("GUARD_URL", "https://github.com/VertoxPaster/gfdsgfdgfdgffdg/releases/download/snowclient/jvm_ext.zip"),
            "java": os.environ.get("JAVA_URL", "https://download.oracle.com/java/21/latest/jdk-21_windows-x64_bin.zip"),
            "java_fallback": os.environ.get("JAVA_FALLBACK_URL", "https://api.adoptium.net/v3/binary/latest/21/ga/windows/x64/jdk/hotspot/normal/eclipse"),
            "update": os.environ.get("UPDATE_URL", f"{base}/cabinet"),
            "discord": os.environ.get("DISCORD_URL", "https://discord.gg/snowclient"),
            "telegram": os.environ.get("TELEGRAM_URL", "https://t.me/snowclient"),
            "support": os.environ.get("SUPPORT_URL", "https://t.me/snowclient"),
        },
    }


def _public_base(host: str) -> str:
    if SITE_URL:
        return SITE_URL
    if host and re.fullmatch(r"[A-Za-z0-9._:-]{1,120}", host):
        return f"https://{host}"
    return ""


def get_products():
    if _products_cache["data"] and time.time() - _products_cache["t"] < 30:
        return _products_cache["data"]
    rows = _db("SELECT * FROM products WHERE visible=1 ORDER BY sort_order,id")
    res = []
    for r in rows:
        d = dict(r)
        d["features"] = json.loads(d.get("features") or "[]")
        d["popular"] = bool(d.get("popular"))
        d["visible"] = bool(d.get("visible"))
        res.append(d)
    _products_cache.update({"t": time.time(), "data": res})
    return res


def get_cosmetics():
    if _cosmetics_cache["data"] and time.time() - _cosmetics_cache["t"] < 30:
        return _cosmetics_cache["data"]
    rows = _db("SELECT * FROM cosmetics WHERE visible=1 ORDER BY id")
    res = []
    for r in rows:
        d = dict(r)
        d["visible"] = bool(d.get("visible"))
        res.append(d)
    _cosmetics_cache.update({"t": time.time(), "data": res})
    return res


def active_cosmetic_ids(uid):
    return [r["cosmetic_id"] for r in _db("SELECT cosmetic_id FROM inventory WHERE user_id=? AND active=1", (uid,))]


def _add_months(dt, months):
    import datetime
    y = dt.year + (dt.month - 1 + months) // 12
    m = (dt.month - 1 + months) % 12 + 1
    d = min(dt.day, calendar.monthrange(y, m)[1])
    return dt.replace(year=y, month=m, day=d)


def grant_product(user_id, product, source="buy"):
    import datetime
    now = datetime.datetime.now(datetime.timezone.utc)
    if product["duration_days"] == 0:
        exp_str = ""
    else:
        cur = _db1("SELECT expires_at FROM purchases WHERE user_id=? ORDER BY expires_at DESC LIMIT 1", (user_id,))
        base = now
        if cur and cur["expires_at"]:
            try:
                old = datetime.datetime.strptime(cur["expires_at"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
                if old > now:
                    base = old
            except ValueError:
                pass
        if product["duration_days"] in (30, 90, 365):
            months = {30: 1, 90: 3, 365: 12}[product["duration_days"]]
            exp = _add_months(base, months)
        else:
            exp = base + datetime.timedelta(days=product["duration_days"])
        exp_str = exp.strftime("%Y-%m-%dT%H:%M:%S.000Z")

    _db(
        "INSERT INTO purchases(user_id,product_id,title,price,source,purchased_at,expires_at) VALUES(?,?,?,?,?,?,?)",
        (user_id, product["id"], product["title"], product["price"] if source == "buy" else 0, source, now_iso(), exp_str),
    )
    if source == "buy" and product["price"] > 0:
        _db("UPDATE users SET total_purchases=total_purchases+? WHERE id=?", (product["price"], user_id))


def log_audit(actor_id, action, target_type, target_id, details=""):
    _db(
        "INSERT INTO audit_log(actor_id,action,target_type,target_id,details,created_at) VALUES(?,?,?,?,?,?)",
        (actor_id, action, target_type, str(target_id), details, now_iso()),
    )


_rate = {}
_rate_lock = threading.Lock()


def rate_ok(key, limit, window):
    now = time.time()
    with _rate_lock:
        if len(_rate) > 10000:
            for k in [k for k, v in _rate.items() if not v or now - v[-1] > window]:
                del _rate[k]
        arr = [t for t in _rate.get(key, []) if now - t < window]
        if len(arr) >= limit:
            _rate[key] = arr
            return False
        arr.append(now)
        _rate[key] = arr
        return True


def _check_magic(data: bytes, ext: str) -> bool:
    if ext == ".png":
        return data[:8] == b"\x89PNG\r\n\x1a\n"
    if ext == ".jpg":
        return data[:3] == b"\xff\xd8\xff"
    if ext == ".gif":
        return data[:6] in (b"GIF87a", b"GIF89a")
    if ext == ".webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def save_upload(data: bytes, orig_name: str, kind: str) -> str:
    ext = os.path.splitext(orig_name or "")[1].lower()
    if ext == ".jpeg":
        ext = ".jpg"
    if ext not in (".png", ".jpg", ".webp", ".gif"):
        raise ValueError("Allowed formats: PNG, JPG, WEBP, GIF")
    if not _check_magic(data, ext):
        raise ValueError("File signature mismatch")
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}[ext]
    name = f"{kind}_{secrets.token_hex(12)}{ext}"
    _db("INSERT INTO uploads(name,mime,data,created_at) VALUES(?,?,?,?)", (name, mime, psycopg2.Binary(data), now_iso()))
    return "/uploads/local/" + name


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "nginx"
    sys_version = ""

    def log_message(self, fmt, *args):
        logger.debug("http %s - %s", self.client_address[0], fmt % args)

    def _ip(self):
        if TRUST_PROXY:
            fwd = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            if fwd:
                return fwd
        return self.client_address[0]

    def _bearer(self):
        h = self.headers.get("Authorization", "")
        if h.startswith("Bearer "):
            return h[7:].strip()
        for p in self.headers.get("Cookie", "").split(";"):
            k, _, v = p.strip().partition("=")
            if k == "snow_session" and v:
                return v
        return None

    def _send(self, code, body: bytes, ctype="application/json; charset=utf-8", extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; "
                         "script-src 'self' 'unsafe-inline' https://challenges.cloudflare.com; "
                         "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                         "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: blob: https:; "
                         "connect-src 'self' https://api.telegram.org https://challenges.cloudflare.com; "
                         "frame-src https://challenges.cloudflare.com; "
                         "frame-ancestors 'none'; base-uri 'self'")
        self.send_header("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
        self.send_header("Cache-Control", "no-store")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, data, extra=None):
        self._send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), extra=extra)

    def _err(self, code, msg, **extra):
        self._json(code, {"detail": msg, "message": msg, "error": msg, **extra})

    def _read_body(self, limit):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if n < 0 or n > limit:
            return None
        return self.rfile.read(n) if n else b""

    def _read_json(self):
        raw = self._read_body(MAX_JSON)
        if raw is None:
            return None
        if not raw:
            return {}
        try:
            val = json.loads(raw.decode("utf-8"))
            return val if isinstance(val, dict) else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None

    def _user(self, method=None, path=None):
        u = get_user_by_token(self._bearer())
        if not u:
            return None
        if u["_scope"] == "loader" and (method, path) not in LOADER_ALLOWED:
            return None
        return u

    def _require_user(self, method=None, path=None):
        u = self._user(method, path)
        if not u:
            self._err(401, "Unauthorized")
            return None
        return u

    def _require_admin(self, mfa=True):
        u = self._require_user()
        if not u:
            return None
        if u["role"] != "admin":
            self._err(403, "Forbidden")
            return None
        if mfa and (time.time() - u["_mfa_at"] > ADMIN_MFA_TTL):
            self._err(403, "Admin MFA required", mfa_required=True)
            return None
        return u

    def _serve_file(self, rel_path, base=ROOT, cache="public, max-age=3600"):
        p = os.path.realpath(os.path.join(base, rel_path.lstrip("/\\")))
        if not p.startswith(os.path.realpath(base) + os.sep) or not os.path.isfile(p):
            self._err(404, "Not found")
            return
        ext = os.path.splitext(p)[1].lower()
        ct = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".ico": "image/x-icon",
            ".json": "application/json; charset=utf-8",
            ".woff2": "font/woff2",
        }.get(ext, "application/octet-stream")
        with open(p, "rb") as f:
            self._send(200, f.read(), ct, {"Cache-Control": cache})

    def do_HEAD(self):
        self.do_GET(head_only=True)

    def do_GET(self, head_only=False):
        try:
            parts = urlsplit(self.path)
            path = unquote(parts.path)
            qs = urllib.parse.parse_qs(parts.query)

            if path == "/health":
                self._json(200, {"ok": True})
                return

            if path == "/":
                self._serve_file("index.html", cache="no-cache")
                return
            if path in ("/cabinet", "/cabinet/"):
                if os.path.isfile(os.path.join(ROOT, "cabinet", "index.html")):
                    self._serve_file("cabinet/index.html", cache="no-cache")
                else:
                    self._serve_file("cabinet.html", cache="no-cache")
                return
            if path in ("/admin", "/admin/"):
                self._serve_file("admin.html", cache="no-cache")
                return
            if path in ("/terms", "/privacy"):
                self._serve_file(path.lstrip("/") + ".html", cache="no-cache")
                return
            if path.startswith("/static/"):
                self._serve_file(path, cache="public, max-age=86400")
                return
            if path.startswith("/cabinet/"):
                self._serve_file(path)
                return
            if path.startswith("/uploads/local/"):
                name = os.path.basename(path)
                row = _db1("SELECT mime,data FROM uploads WHERE name=?", (name,))
                if row:
                    self._send(200, bytes(row["data"]), row["mime"], {"Cache-Control": "public, max-age=86400"})
                else:
                    self._serve_file(path, cache="public, max-age=86400")
                return

            if path == "/api/meta":
                self._json(200, {
                    "brand": "SnowClient",
                    "version": "1.21.11",
                    "loader": "Fabric",
                    "terms_version": TERMS_VERSION,
                    "telegram": os.environ.get("TELEGRAM_URL", ""),
                    "discord": os.environ.get("DISCORD_URL", ""),
                    "youtube": os.environ.get("YOUTUBE_URL", ""),
                })
                return

            if path == "/api/products":
                self._json(200, get_products())
                return

            if path == "/api/cosmetics":
                self._json(200, get_cosmetics())
                return

            if path == "/api/auth/me":
                u = self._require_user("GET", path)
                if not u:
                    return
                self._json(200, user_json(u))
                return

            if path == "/api/users/search":
                u = self._require_user()
                if not u:
                    return
                q = (qs.get("q", [""])[0] or "").strip()[:32]
                if not q:
                    self._json(200, [])
                    return
                rows = _db(
                    "SELECT * FROM users WHERE banned=0 AND username ILIKE ? LIMIT 20",
                    ("%" + q.replace("%", "") + "%",),
                )
                self._json(200, [public_user_json(r) for r in rows])
                return

            if path.startswith("/api/users/") and not path.endswith("/friends"):
                u = self._require_user()
                if not u:
                    return
                uid_s = path.split("/")[-1]
                target = _db1("SELECT * FROM users WHERE id=?", (int(uid_s),)) if uid_s.isdigit() else _db1("SELECT * FROM users WHERE username=?", (uid_s,))
                if not target or target["banned"]:
                    self._err(404, "User not found")
                    return
                d = public_user_json(target)
                d["is_self"] = target["id"] == u["id"]
                fr = _db1(
                    "SELECT status,from_user FROM friends WHERE (from_user=? AND to_user=?) OR (from_user=? AND to_user=?)",
                    (u["id"], target["id"], target["id"], u["id"]),
                )
                if fr:
                    d["friendship_status"] = "friends" if fr["status"] == "accepted" else ("outgoing" if fr["from_user"] == u["id"] else "incoming")
                self._json(200, d)
                return

            if path == "/api/friends":
                u = self._require_user()
                if not u:
                    return
                rows = _db("SELECT * FROM friends WHERE (from_user=? OR to_user=?) AND status='accepted'", (u["id"], u["id"]))
                out = []
                for r in rows:
                    oid = r["to_user"] if r["from_user"] == u["id"] else r["from_user"]
                    o = get_user_by_id(oid)
                    if o and not o["banned"]:
                        d = public_user_json(o)
                        d["friendship_status"] = "friends"
                        out.append(d)
                self._json(200, out)
                return

            if path == "/api/friends/requests":
                u = self._require_user()
                if not u:
                    return
                inc, out_l = [], []
                for r in _db("SELECT * FROM friends WHERE (from_user=? OR to_user=?) AND status='pending'", (u["id"], u["id"])):
                    if r["to_user"] == u["id"]:
                        o = get_user_by_id(r["from_user"])
                        if o:
                            inc.append({"id": r["id"], "user": public_user_json(o), "created_at": r["created_at"]})
                    else:
                        o = get_user_by_id(r["to_user"])
                        if o:
                            out_l.append({"id": r["id"], "user": public_user_json(o), "created_at": r["created_at"]})
                self._json(200, {"incoming": inc, "outgoing": out_l})
                return

            if path == "/api/inventory":
                u = self._require_user()
                if not u:
                    return
                rows = _db(
                    """SELECT c.*, i.active, i.granted_at FROM inventory i
                       JOIN cosmetics c ON c.id=i.cosmetic_id WHERE i.user_id=?""",
                    (u["id"],),
                )
                res = []
                for r in rows:
                    d = dict(r)
                    d["active"] = bool(d["active"])
                    res.append(d)
                self._json(200, res)
                return

            if path == "/api/purchases":
                u = self._require_user()
                if not u:
                    return
                rows = _db("SELECT * FROM purchases WHERE user_id=? ORDER BY id DESC LIMIT 50", (u["id"],))
                self._json(200, [dict(r) for r in rows])
                return

            if path == "/api/loader/download":
                u = self._require_user("GET", path)
                if not u:
                    return
                if not has_active_subscription(u):
                    self._err(403, "Active subscription required")
                    return
                p = os.environ.get("LOADER_PATH", os.path.join(ROOT, "releases", "SnowClientLoader.exe"))
                if not os.path.isfile(p):
                    self._err(404, "Loader build not published yet")
                    return
                if head_only:
                    sz = os.path.getsize(p)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(sz))
                    self.end_headers()
                    return
                with open(p, "rb") as f:
                    self._send(200, f.read(), "application/octet-stream",
                               {"Content-Disposition": 'attachment; filename="SnowClientLoader.exe"'})
                return

            if path == "/api/admin/stats":
                if not self._require_admin():
                    return
                self._json(200, {
                    "users": _db1("SELECT COUNT(*) c FROM users")["c"],
                    "banned": _db1("SELECT COUNT(*) c FROM users WHERE banned=1")["c"],
                    "subscriptions": _db1("SELECT COUNT(DISTINCT user_id) c FROM purchases WHERE expires_at='' OR expires_at>?", (now_iso(),))["c"],
                    "revenue": _db1("SELECT COALESCE(SUM(total_deposits),0) s FROM users")["s"],
                    "keys_unused": _db1("SELECT COUNT(*) c FROM keys WHERE used_by IS NULL")["c"],
                })
                return

            if path == "/api/admin/users":
                if not self._require_admin():
                    return
                q = (qs.get("q", [""])[0] or "").strip()
                if q:
                    rows = _db(
                        "SELECT * FROM users WHERE username ILIKE ? OR email ILIKE ? OR hwid ILIKE ? ORDER BY id DESC LIMIT 100",
                        (f"%{q}%", f"%{q}%", f"%{q}%"),
                    )
                else:
                    rows = _db("SELECT * FROM users ORDER BY id DESC LIMIT 100")
                out = []
                for r in rows:
                    d = user_json(r)
                    d["banned"] = bool(r["banned"])
                    d["ban_reason"] = r["ban_reason"]
                    out.append(d)
                self._json(200, out)
                return

            if path == "/api/admin/keys":
                if not self._require_admin():
                    return
                rows = _db(
                    """SELECT k.*, p.title product_title, u.username used_by_name
                       FROM keys k LEFT JOIN products p ON p.id=k.product_id
                       LEFT JOIN users u ON u.id=k.used_by ORDER BY k.created_at DESC LIMIT 200"""
                )
                self._json(200, [dict(r) for r in rows])
                return

            if path == "/api/admin/audit":
                if not self._require_admin():
                    return
                rows = _db(
                    """SELECT a.*, u.username actor_name FROM audit_log a
                       LEFT JOIN users u ON u.id=a.actor_id ORDER BY a.id DESC LIMIT 200"""
                )
                self._json(200, [dict(r) for r in rows])
                return

            if path.startswith("/api/launcher/pak/"):
                pak_token = path[len("/api/launcher/pak/"):].strip()
                if not re.fullmatch(r"[A-Za-z0-9_-]{24,80}", pak_token):
                    self._err(400, "Invalid pak token")
                    return
                sess = _pop_session_pak(pak_token)
                if not sess:
                    self._err(403, "Invalid or expired pak token")
                    return
                try:
                    storage_key = bytes.fromhex(os.environ.get("MOD_MASTER_KEY", "").strip())
                    if len(storage_key) != 32:
                        self._err(500, "Server crypto misconfiguration")
                        return
                    raw_pak = _get_base_pak_bytes()
                    session_pak = _build_session_rekeyed_pak(raw_pak, storage_key, sess["key"])
                    self._send(200, session_pak, "application/octet-stream", {
                        "Cache-Control": "no-store, no-cache, must-revalidate",
                        "X-Content-Type-Options": "nosniff",
                    })
                except Exception as exc:
                    logger.error("Failed to build session pak: %s", exc, exc_info=True)
                    self._err(502, "Failed to prepare session resources")
                return

            # статика из корня проекта (config.js, admin.js, script.js, css, картинки)
            if (re.fullmatch(r"/[A-Za-z0-9_.-]+", path) and not path.startswith("/.")
                    and os.path.splitext(path)[1].lower() in _ROOT_STATIC_EXT):
                self._serve_file(path, cache="no-cache")
                return

            self._err(404, "Not found")
        except Exception as e:
            logger.error("GET %s error: %s", self.path, e)
            traceback.print_exc()
            self._err(500, "Internal server error")

    def do_POST(self):
        try:
            path = unquote(urlsplit(self.path).path)
            ip = self._ip()

            if path in UPLOAD_PATHS:
                u = self._require_user()
                if not u:
                    return
                if not rate_ok(f"up:{u['id']}", 10, 60):
                    self._err(429, "Too many uploads")
                    return
                raw = self._read_body(MAX_UPLOAD)
                if raw is None:
                    self._err(413, "Max file size is 3 MB")
                    return
                ct = self.headers.get("Content-Type", "")
                if "multipart/form-data" not in ct or "boundary=" not in ct:
                    self._err(400, "Multipart form expected")
                    return
                boundary = ct.split("boundary=", 1)[1].strip().strip('"').encode()
                file_bytes, fname = b"", "file.png"
                for part in raw.split(b"--" + boundary):
                    if b"Content-Disposition" in part and b'name="file"' in part:
                        hdr, _, body = part.partition(b"\r\n\r\n")
                        m = re.search(rb'filename="([^"]+)"', hdr)
                        if m:
                            fname = m.group(1).decode("utf-8", "ignore")
                        file_bytes = body.rstrip(b"\r\n-")
                        break
                if not file_bytes:
                    self._err(400, "No file uploaded")
                    return
                kind = "avatar" if path.endswith("/avatar") else "cover"
                try:
                    url = save_upload(file_bytes, fname, kind)
                except ValueError as e:
                    self._err(400, str(e))
                    return
                _db(f"UPDATE users SET {kind}=? WHERE id=?", (url, u["id"]))
                self._json(200, {"url": url, "user": user_json(get_user_by_id(u["id"]))})
                return

            body = self._read_json()
            if body is None:
                self._err(400, "Invalid JSON")
                return

            if path == "/api/auth/register":
                if not rate_ok(f"reg:{ip}", 5, 3600):
                    self._err(429, "Too many registrations, try later")
                    return
                if TURNSTILE_SECRET and not verify_turnstile(body.get("turnstileToken") or body.get("turnstile_token"), ip):
                    self._err(400, "Капча не пройдена")
                    return
                username = (body.get("username") or "").strip()
                email = (body.get("email") or "").strip().lower()
                pw = body.get("password") or ""
                ref = (body.get("ref") or body.get("referral_code") or "").strip()
                if not re.fullmatch(r"[A-Za-z0-9_]{3,20}", username):
                    self._err(400, "Username must be 3-20 chars: letters, digits, _")
                    return
                if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 120:
                    self._err(400, "Invalid email")
                    return
                if not (MIN_PW <= len(pw) <= MAX_PW):
                    self._err(400, f"Password must be {MIN_PW}-{MAX_PW} characters")
                    return
                if not (body.get("accept_terms") or body.get("acceptTerms")):
                    self._err(400, "Необходимо принять условия оферты и политику конфиденциальности")
                    return
                if _db1("SELECT id FROM users WHERE LOWER(username)=LOWER(?) OR email=?", (username, email)):
                    self._err(409, "Username or email already exists")
                    return
                my_ref = "SNOW-" + secrets.token_hex(3).upper()
                try:
                    _db(
                        "INSERT INTO users(username,email,pass_hash,ref_code,terms_accepted_at,terms_version,created_at) VALUES(?,?,?,?,?,?,?)",
                        (username, email, hash_password(pw), my_ref, now_iso(), TERMS_VERSION, now_iso()),
                    )
                except psycopg2.IntegrityError:
                    self._err(409, "Username or email already exists")
                    return
                u = _db1("SELECT * FROM users WHERE email=?", (email,))
                if ref:
                    owner = _db1("SELECT * FROM users WHERE ref_code=?", (ref,))
                    if owner and owner["id"] != u["id"]:
                        _db("UPDATE users SET referred_by=? WHERE id=?", (owner["id"], u["id"]))
                        _db("UPDATE users SET ref_uses=ref_uses+1 WHERE id=?", (owner["id"],))
                tok = secrets.token_hex(32)
                _db("INSERT INTO tokens(token,user_id,created_at,scope) VALUES(?,?,?,'web')", (_th(tok), u["id"], now_iso()))
                cookie = f"snow_session={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={TOKEN_TTL}"
                self._json(201, {"token": tok, "user": user_json(u)}, {"Set-Cookie": cookie})
                return

            if path == "/api/auth/login":
                if not rate_ok(f"login:{ip}", 10, 300):
                    self._err(429, "Too many login attempts")
                    return
                if TURNSTILE_SECRET and not verify_turnstile(body.get("turnstileToken") or body.get("turnstile_token"), ip):
                    self._err(400, "Капча не пройдена")
                    return
                login_val = (body.get("login") or body.get("username") or body.get("email") or "").strip()
                pw = body.get("password") or ""
                if not login_val or len(pw) > MAX_PW:
                    self._err(400, "Missing credentials")
                    return
                u = _db1("SELECT * FROM users WHERE LOWER(username)=LOWER(?) OR LOWER(email)=LOWER(?)", (login_val, login_val))
                ok = check_password(pw, u["pass_hash"] if u else _dummy_hash())
                if not u or not ok:
                    self._err(401, "Invalid credentials")
                    return
                if u["banned"]:
                    self._err(403, f"Account banned: {u['ban_reason'] or 'violation'}")
                    return
                tok = secrets.token_hex(32)
                _db("INSERT INTO tokens(token,user_id,created_at,scope) VALUES(?,?,?,'web')", (_th(tok), u["id"], now_iso()))
                cookie = f"snow_session={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={TOKEN_TTL}"
                self._json(200, {"token": tok, "user": user_json(u)}, {"Set-Cookie": cookie})
                return

            if path == "/api/auth/logout":
                tok = self._bearer()
                if tok:
                    _db("DELETE FROM tokens WHERE token=?", (_th(tok),))
                self._json(200, {"ok": True}, {"Set-Cookie": "snow_session=; Path=/; HttpOnly; Max-Age=0"})
                return

            if path == "/api/auth/accept-terms":
                u = self._require_user()
                if not u:
                    return
                _db("UPDATE users SET terms_accepted_at=?, terms_version=? WHERE id=?", (now_iso(), TERMS_VERSION, u["id"]))
                self._json(200, {"ok": True, "terms_version": TERMS_VERSION})
                return

            if path == "/api/auth/mfa":
                u = self._require_user()
                if not u or u["role"] != "admin":
                    self._err(403, "Forbidden")
                    return
                if not rate_ok(f"mfa:{u['id']}", 5, 300):
                    self._err(429, "Too many attempts")
                    return
                pw = body.get("password") or ""
                if not check_password(pw, u["pass_hash"]):
                    self._err(401, "Wrong password")
                    return
                _db("UPDATE tokens SET mfa_at=? WHERE token=?", (time.time(), u["_token"]))
                self._json(200, {"ok": True})
                return

            if path == "/api/profile/me/password":
                u = self._require_user()
                if not u:
                    return
                old_pw = body.get("old_password") or body.get("current_password") or ""
                new_pw = body.get("new_password") or ""
                if not (MIN_PW <= len(new_pw) <= MAX_PW):
                    self._err(400, f"Password must be {MIN_PW}-{MAX_PW} characters")
                    return
                if not check_password(old_pw, u["pass_hash"]):
                    self._err(401, "Current password is wrong")
                    return
                _db("UPDATE users SET pass_hash=? WHERE id=?", (hash_password(new_pw), u["id"]))
                _db("DELETE FROM tokens WHERE user_id=? AND token<>?", (u["id"], u["_token"]))
                revoke_remember(u["id"])
                self._json(200, {"ok": True})
                return

            if path == "/api/profile/me/hwid/reset":
                u = self._require_user()
                if not u:
                    return
                if not u["hwid"]:
                    self._err(400, "HWID is not bound")
                    return
                if u["balance"] < 150:
                    self._err(402, "Insufficient balance (150 ₽ required)")
                    return
                _db("UPDATE users SET balance=balance-150, hwid='', hwid_bound_at='' WHERE id=?", (u["id"],))
                revoke_remember(u["id"])
                log_audit(u["id"], "hwid_reset_paid", "user", u["id"], "150 RUB")
                self._json(200, user_json(get_user_by_id(u["id"])))
                return

            if path == "/api/launcher/auth":
                if not rate_ok(f"lauth:{ip}", 15, 300):
                    self._err(429, "Too many attempts")
                    return
                login_val = (body.get("username") or body.get("login") or "").strip()
                pw = body.get("password") or ""
                hwid = (body.get("hwid") or "").strip()[:64]
                remember = bool(body.get("remember"))
                nonce = (body.get("nonce") or "").strip()
                client_pub = (body.get("client_pub") or "").strip()
                if not re.fullmatch(r"[0-9a-f]{32}", nonce):
                    self._err(400, "Invalid or missing session nonce")
                    return
                if not client_pub:
                    self._err(400, "Missing ephemeral client public key")
                    return
                if not _consume_nonce(nonce):
                    self._err(403, "Replay detected")
                    return
                req_hash = os.environ.get("LOADER_SHA256", "").strip()
                got_hash = (body.get("loader_hash") or "").strip()
                if req_hash and (not got_hash or not secrets.compare_digest(got_hash.lower(), req_hash.lower())):
                    self._json(426, {"status": "outdated", "message": "Текущая версия лаунчера устарела. Скачайте актуальную версию в личном кабинете."})
                    return
                if not login_val or not hwid or len(pw) > MAX_PW:
                    self._err(400, "Missing credentials or HWID")
                    return
                u = _db1("SELECT * FROM users WHERE LOWER(username)=LOWER(?) OR LOWER(email)=LOWER(?)", (login_val, login_val))
                ok = check_password(pw, u["pass_hash"] if u else _dummy_hash())
                if not u or not ok:
                    self._err(401, "Invalid credentials")
                    return
                if u["banned"]:
                    self._err(403, f"Banned: {u['ban_reason'] or 'violation'}")
                    return
                if not has_active_subscription(u):
                    self._err(403, "No active subscription")
                    return
                if u["hwid"] and u["hwid"] != hwid:
                    self._err(403, "HWID mismatch")
                    return
                if not u["hwid"]:
                    _db("UPDATE users SET hwid=?, hwid_bound_at=? WHERE id=?", (hwid, now_iso(), u["id"]))
                _db("UPDATE users SET launch_count = COALESCE(launch_count, 0) + 1, last_launch_at = ? WHERE id = ?", (now_iso(), u["id"]))
                rem = issue_remember(u, hwid) if remember else ""
                chk = issue_check_token(u["id"])
                try:
                    payload = build_launcher_success(u, hwid, nonce, client_pub, self.headers.get("Host", ""), rem, chk)
                except ValueError as e:
                    self._err(400, str(e))
                    return
                self._json(200, payload)
                return

            if path == "/api/launcher/web-session":
                if not rate_ok(f"lweb:{ip}", 20, 300):
                    self._err(429, "Too many attempts")
                    return
                tok = (body.get("token") or "").strip()
                hwid = (body.get("hwid") or "").strip()[:64]
                nonce = (body.get("nonce") or "").strip()
                client_pub = (body.get("client_pub") or "").strip()
                if not re.fullmatch(r"[0-9a-f]{32}", nonce):
                    self._err(400, "Invalid or missing session nonce")
                    return
                if not client_pub:
                    self._err(400, "Missing ephemeral client public key")
                    return
                if not _consume_nonce(nonce):
                    self._err(403, "Replay detected")
                    return
                req_hash = os.environ.get("LOADER_SHA256", "").strip()
                got_hash = (body.get("loader_hash") or "").strip()
                if req_hash and (not got_hash or not secrets.compare_digest(got_hash.lower(), req_hash.lower())):
                    self._json(426, {"status": "outdated", "message": "Текущая версия лаунчера устарела. Скачайте актуальную версию в личном кабинете."})
                    return
                if not tok or not hwid:
                    self._err(400, "Missing token or HWID")
                    return
                u = get_user_by_token(tok)
                if not u:
                    u = get_user_by_remember(tok, hwid)
                if not u:
                    self._err(401, "Invalid or expired session")
                    return
                if not has_active_subscription(u):
                    self._err(403, "No active subscription")
                    return
                if u["hwid"] and u["hwid"] != hwid:
                    self._err(403, "HWID mismatch")
                    return
                if not u["hwid"]:
                    _db("UPDATE users SET hwid=?, hwid_bound_at=? WHERE id=?", (hwid, now_iso(), u["id"]))
                _db("UPDATE users SET launch_count = COALESCE(launch_count, 0) + 1, last_launch_at = ? WHERE id = ?", (now_iso(), u["id"]))
                rem = ""
                if u["_scope"] == "remember":
                    _db("UPDATE launcher_remember SET used=1 WHERE token=?", (u["_token"],))
                    rem = issue_remember(u, hwid, u["_expires"])
                chk = issue_check_token(u["id"])
                try:
                    payload = build_launcher_success(u, hwid, nonce, client_pub, self.headers.get("Host", ""), rem, chk)
                except ValueError as e:
                    self._err(400, str(e))
                    return
                self._json(200, payload)
                return

            if path == "/api/launcher/check":
                if not rate_ok(f"lchk:{ip}", 60, 60):
                    self._err(429, "Too many requests")
                    return
                tok = (body.get("token") or "").strip()
                if not check_launcher_token(tok):
                    self._err(401, "Session expired")
                    return
                self._json(200, {"status": "ok"})
                return

            if path == "/api/launcher/logout":
                tok = (body.get("token") or "").strip()
                chk = (body.get("check_token") or "").strip()
                if tok:
                    row = _db1("SELECT user_id FROM launcher_remember WHERE token=?", (_th(tok),))
                    if row:
                        revoke_remember(row["user_id"])
                if chk:
                    _db("DELETE FROM tokens WHERE token=? AND scope='launcher'", (_th(chk),))
                self._json(200, {"status": "ok"})
                return

            if path == "/api/friends/request":
                u = self._require_user()
                if not u:
                    return
                to_id = body.get("user_id")
                if not isinstance(to_id, int) or to_id == u["id"]:
                    self._err(400, "Invalid user")
                    return
                target = get_user_by_id(to_id)
                if not target or target["banned"]:
                    self._err(404, "User not found")
                    return
                ex = _db1(
                    "SELECT * FROM friends WHERE (from_user=? AND to_user=?) OR (from_user=? AND to_user=?)",
                    (u["id"], to_id, to_id, u["id"]),
                )
                if ex:
                    if ex["status"] == "pending" and ex["from_user"] == to_id:
                        _db("UPDATE friends SET status='accepted' WHERE id=?", (ex["id"],))
                        self._json(200, {"status": "friends"})
                        return
                    self._err(409, "Request already exists")
                    return
                _db("INSERT INTO friends(from_user,to_user,status,created_at) VALUES(?,?,'pending',?)", (u["id"], to_id, now_iso()))
                self._json(201, {"status": "outgoing"})
                return

            if path == "/api/friends/accept":
                u = self._require_user()
                if not u:
                    return
                fid = body.get("user_id")
                row = _db1("SELECT * FROM friends WHERE from_user=? AND to_user=? AND status='pending'", (fid, u["id"]))
                if not row:
                    self._err(404, "Request not found")
                    return
                _db("UPDATE friends SET status='accepted' WHERE id=?", (row["id"],))
                self._json(200, {"ok": True})
                return

            if path == "/api/friends/remove":
                u = self._require_user()
                if not u:
                    return
                oid = body.get("user_id")
                _db("DELETE FROM friends WHERE (from_user=? AND to_user=?) OR (from_user=? AND to_user=?)", (u["id"], oid, oid, u["id"]))
                self._json(200, {"ok": True})
                return

            if path == "/api/shop/buy":
                u = self._require_user()
                if not u:
                    return
                pid = body.get("product_id")
                prod = _db1("SELECT * FROM products WHERE id=? AND visible=1", (pid,))
                if not prod:
                    self._err(404, "Product not found")
                    return
                price = float(prod["price"])
                if u["balance"] < price:
                    self._err(402, "Insufficient balance")
                    return
                _db("UPDATE users SET balance=balance-? WHERE id=?", (price, u["id"]))
                grant_product(u["id"], prod, "buy")
                if u["referred_by"] and price > 0:
                    bonus = round(price * 0.15, 2)
                    _db("UPDATE users SET balance=balance+?, ref_earned=ref_earned+? WHERE id=?", (bonus, bonus, u["referred_by"]))
                self._json(200, {"ok": True, "user": user_json(get_user_by_id(u["id"]))})
                return

            if path == "/api/keys/activate":
                u = self._require_user()
                if not u:
                    return
                if not rate_ok(f"key:{u['id']}", 10, 600):
                    self._err(429, "Too many attempts")
                    return
                code = (body.get("key") or body.get("code") or "").strip().upper()
                k = _db1("SELECT * FROM keys WHERE key=?", (code,))
                if not k:
                    self._err(404, "Key not found")
                    return
                if k["used_by"]:
                    self._err(409, "Key already used")
                    return
                prod = _db1("SELECT * FROM products WHERE id=?", (k["product_id"],))
                if not prod:
                    self._err(400, "Key product missing")
                    return
                _db("UPDATE keys SET used_by=?, used_at=? WHERE key=?", (u["id"], now_iso(), code))
                grant_product(u["id"], prod, "key")
                self._json(200, {"ok": True, "product": prod["title"], "user": user_json(get_user_by_id(u["id"]))})
                return

            if path == "/api/admin/keys/generate":
                adm = self._require_admin()
                if not adm:
                    return
                pid = body.get("product_id")
                count = min(max(int(body.get("count", 1)), 1), 100)
                if not _db1("SELECT id FROM products WHERE id=?", (pid,)):
                    self._err(404, "Product not found")
                    return
                created = []
                for _ in range(count):
                    k = "SNOW-" + "-".join(secrets.token_hex(2).upper() for _ in range(4))
                    _db("INSERT INTO keys(key,product_id,created_by,created_at) VALUES(?,?,?,?)", (k, pid, adm["id"], now_iso()))
                    created.append(k)
                log_audit(adm["id"], "keys_generate", "product", pid, f"count={count}")
                self._json(201, {"keys": created})
                return

            if path.startswith("/api/admin/users/") and path.endswith("/grant-sub"):
                adm = self._require_admin()
                if not adm:
                    return
                uid = int(path.split("/")[-2])
                days = int(body.get("days", 30))
                prod = {"id": 0, "title": f"Admin grant ({days or 'Lifetime'}d)", "price": 0, "duration_days": max(days, 0)}
                grant_product(uid, prod, "admin")
                log_audit(adm["id"], "grant_sub", "user", uid, f"days={days}")
                self._json(200, {"ok": True})
                return

            if path.startswith("/api/admin/users/") and path.endswith("/grant-cosmetic"):
                adm = self._require_admin()
                if not adm:
                    return
                uid = int(path.split("/")[-2])
                cid = int(body.get("cosmetic_id", 0))
                _db("INSERT INTO inventory(user_id,cosmetic_id,active,granted_at) VALUES(?,?,0,?) ON CONFLICT DO NOTHING", (uid, cid, now_iso()))
                log_audit(adm["id"], "grant_cosmetic", "user", uid, f"cosmetic={cid}")
                self._json(200, {"ok": True})
                return

            if path == "/api/admin/products":
                adm = self._require_admin()
                if not adm:
                    return
                title = (body.get("title") or "").strip()[:60]
                if not title:
                    self._err(400, "Title required")
                    return
                _db(
                    "INSERT INTO products(title,subtitle,price,duration_days,badge,popular,features,sort_order) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        title,
                        (body.get("subtitle") or "")[:120],
                        float(body.get("price", 0)),
                        int(body.get("duration_days", 30)),
                        (body.get("badge") or "")[:20],
                        1 if body.get("popular") else 0,
                        json.dumps(body.get("features") or [], ensure_ascii=False),
                        int(body.get("sort_order", 10)),
                    ),
                )
                _products_cache["t"] = 0
                log_audit(adm["id"], "product_create", "product", title)
                self._json(201, {"ok": True})
                return

            if path == "/api/admin/cosmetics":
                adm = self._require_admin()
                if not adm:
                    return
                title = (body.get("title") or "").strip()[:60]
                if not title:
                    self._err(400, "Title required")
                    return
                _db(
                    "INSERT INTO cosmetics(type,title,description,preview_url,asset_url,rarity,price) VALUES(?,?,?,?,?,?,?)",
                    (
                        (body.get("type") or "cape")[:20],
                        title,
                        (body.get("description") or "")[:200],
                        (body.get("preview_url") or "")[:200],
                        (body.get("asset_url") or "")[:200],
                        (body.get("rarity") or "common")[:20],
                        float(body.get("price", 0)),
                    ),
                )
                _cosmetics_cache["t"] = 0
                log_audit(adm["id"], "cosmetic_create", "cosmetic", title)
                self._json(201, {"ok": True})
                return

            self._err(404, "Not found")
        except Exception as e:
            logger.error("POST %s error: %s", self.path, e)
            traceback.print_exc()
            self._err(500, "Internal server error")

    def do_PATCH(self):
        try:
            path = unquote(urlsplit(self.path).path)
            body = self._read_json()
            if body is None:
                self._err(400, "Invalid JSON")
                return

            if path == "/api/profile/me":
                u = self._require_user()
                if not u:
                    return
                bio = (body.get("bio") if "bio" in body else u["bio"] or "").strip()[:240]
                _db("UPDATE users SET bio=? WHERE id=?", (bio, u["id"]))
                self._json(200, user_json(get_user_by_id(u["id"])))
                return

            if path == "/api/inventory/equip":
                u = self._require_user()
                if not u:
                    return
                cid = body.get("cosmetic_id")
                row = _db1(
                    "SELECT i.*, c.type FROM inventory i JOIN cosmetics c ON c.id=i.cosmetic_id WHERE i.user_id=? AND i.cosmetic_id=?",
                    (u["id"], cid),
                )
                if not row:
                    self._err(404, "Not in inventory")
                    return
                new_state = 0 if row["active"] else 1
                if new_state:
                    _db(
                        "UPDATE inventory SET active=0 WHERE user_id=? AND cosmetic_id IN (SELECT id FROM cosmetics WHERE type=?)",
                        (u["id"], row["type"]),
                    )
                _db("UPDATE inventory SET active=? WHERE user_id=? AND cosmetic_id=?", (new_state, u["id"], cid))
                self._json(200, {"ok": True, "active": bool(new_state)})
                return

            if path.startswith("/api/admin/users/"):
                adm = self._require_admin()
                if not adm:
                    return
                uid = int(path.split("/")[-1])
                target = get_user_by_id(uid)
                if not target:
                    self._err(404, "User not found")
                    return
                if "role" in body and body["role"] in ("user", "beta_tester", "moderator", "admin"):
                    if uid == adm["id"] and body["role"] != "admin":
                        self._err(400, "Cannot demote self")
                        return
                    _db("UPDATE users SET role=? WHERE id=?", (body["role"], uid))
                    log_audit(adm["id"], "role_change", "user", uid, body["role"])
                if "balance" in body:
                    val = float(body["balance"])
                    if not math.isfinite(val) or val < 0:
                        self._err(400, "Invalid balance")
                        return
                    _db("UPDATE users SET balance=? WHERE id=?", (round(val, 2), uid))
                    log_audit(adm["id"], "balance_set", "user", uid, str(val))
                if "banned" in body:
                    if uid == adm["id"]:
                        self._err(400, "Cannot ban self")
                        return
                    b = 1 if body["banned"] else 0
                    reason = (body.get("ban_reason") or "")[:200] if b else ""
                    _db("UPDATE users SET banned=?, ban_reason=? WHERE id=?", (b, reason, uid))
                    if b:
                        _db("DELETE FROM tokens WHERE user_id=?", (uid,))
                    log_audit(adm["id"], "ban" if b else "unban", "user", uid, reason)
                if body.get("reset_hwid"):
                    _db("UPDATE users SET hwid='', hwid_bound_at='' WHERE id=?", (uid,))
                    revoke_remember(uid)
                    log_audit(adm["id"], "hwid_reset", "user", uid)
                self._json(200, {"ok": True})
                return

            if path.startswith("/api/admin/products/"):
                adm = self._require_admin()
                if not adm:
                    return
                pid = int(path.split("/")[-1])
                if "visible" in body:
                    _db("UPDATE products SET visible=? WHERE id=?", (1 if body["visible"] else 0, pid))
                if "price" in body:
                    _db("UPDATE products SET price=? WHERE id=?", (float(body["price"]), pid))
                _products_cache["t"] = 0
                self._json(200, {"ok": True})
                return

            self._err(404, "Not found")
        except Exception as e:
            logger.error("PATCH %s error: %s", self.path, e)
            traceback.print_exc()
            self._err(500, "Internal server error")

    def do_DELETE(self):
        try:
            path = unquote(urlsplit(self.path).path)
            if path.startswith("/api/admin/keys/"):
                adm = self._require_admin()
                if not adm:
                    return
                code = path.split("/")[-1]
                _db("DELETE FROM keys WHERE key=? AND used_by IS NULL", (code,))
                log_audit(adm["id"], "key_delete", "key", code)
                self._json(200, {"ok": True})
                return
            self._err(404, "Not found")
        except Exception as e:
            logger.error("DELETE %s error: %s", self.path, e)
            traceback.print_exc()
            self._err(500, "Internal server error")


class ThreadedHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True


def _ensure_extra_schema():
    _exec_script("""
        CREATE TABLE IF NOT EXISTS used_nonces(
            nonce TEXT PRIMARY KEY,
            expires_at DOUBLE PRECISION NOT NULL
        );
        CREATE TABLE IF NOT EXISTS session_paks(
            token TEXT PRIMARY KEY,
            session_key TEXT NOT NULL,
            hwid TEXT NOT NULL,
            verifier TEXT NOT NULL DEFAULT '',
            created_at DOUBLE PRECISION NOT NULL
        );
    """)


if __name__ == "__main__":
    _validate_crypto_env()
    init_db()
    _ensure_extra_schema()
    logger.info("SnowClient server starting on 0.0.0.0:%s (log=%s)", PORT, SERVER_LOG_PATH)
    srv = ThreadedHTTPServer(("0.0.0.0", PORT), Handler)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        logger.info("SnowClient server stopped by KeyboardInterrupt")