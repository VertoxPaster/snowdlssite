import base64
import calendar
import hashlib
import hmac
import http.server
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

_db_lock = threading.RLock()
_pool = psycopg2.pool.ThreadedConnectionPool(1, 8, DATABASE_URL)
_pool_sem = threading.BoundedSemaphore(8)

_USED_NONCES = {}
_NONCE_LOCK = threading.Lock()
_NONCE_TTL = 180

_SESSION_PAK_TTL = 600

_BASE_PAK_CACHE_LOCK = threading.Lock()
_BASE_PAK_MEM_CACHE = {"key": None, "data": None}


def _rotl64(v: int, s: int) -> int:
    s &= 63
    v &= 0xFFFFFFFFFFFFFFFF
    return (((v << s) | (v >> (64 - s))) & 0xFFFFFFFFFFFFFFFF) if s else v


def compute_code_binding_vm_digest(combined_hashes_64: bytes) -> int:
    if len(combined_hashes_64) != 64:
        raise ValueError("combined_hashes_64 must be 64 bytes")
    r1 = 0x9E3779B97F4A7C15
    r2 = 0xCBF29CE484222325
    for idx in range(64):
        b = combined_hashes_64[idx]
        r2 = ((r2 ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
        x = _rotl64(r2 ^ idx, 13)
        r2 = (x + r1) & 0xFFFFFFFFFFFFFFFF
        prod = (r2 * r1) & 0xFFFFFFFFFFFFFFFF
        r2 = (prod ^ (prod >> 32)) & 0xFFFFFFFFFFFFFFFF
    return (r2 ^ r1) & 0xFFFFFFFFFFFFFFFF


def _get_code_binding_bytes() -> tuple[bytes, bytes, bytes]:
    dll_code_hex = os.environ.get("DLL_CODE_SHA256", "").strip().lower()
    jvm_hex = os.environ.get("JVM_SHA256", "").strip().lower()
    if len(dll_code_hex) != 64:
        raise RuntimeError("DLL_CODE_SHA256 must be set to a 64-hex-char SHA-256 string")
    if len(jvm_hex) != 64:
        raise RuntimeError("JVM_SHA256 must be set to a 64-hex-char SHA-256 string")
    dll_code_b = bytes.fromhex(dll_code_hex)
    jvm_b = bytes.fromhex(jvm_hex)
    vm_digest = compute_code_binding_vm_digest(dll_code_b + jvm_b)
    return dll_code_b, jvm_b, struct.pack("<Q", vm_digest)


def _check_loader_hash(body: dict) -> bool:
    expected = os.environ.get("LOADER_SHA256", "").strip().lower()
    if not expected:
        return True
    got = str(body.get("loader_hash") or body.get("loaderHash") or "").strip().lower()
    return bool(got) and secrets.compare_digest(got, expected)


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
    _db("DELETE FROM session_paks WHERE token=?", (pak_token,))
    if not row or (now - float(row["created_at"]) > _SESSION_PAK_TTL):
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

    pak_url = os.environ.get("PAK_URL", "").strip() or DEFAULT_PAK_URL
    expected_sha = os.environ.get("PAK_SHA256", "").strip().lower()
    cache_key = expected_sha if expected_sha else hashlib.sha256(pak_url.encode("utf-8")).hexdigest()[:16]

    with _BASE_PAK_CACHE_LOCK:
        if _BASE_PAK_MEM_CACHE["key"] == cache_key and _BASE_PAK_MEM_CACHE["data"]:
            return _BASE_PAK_MEM_CACHE["data"]

        headers = {"User-Agent": "Mozilla/5.0 SnowClient-Server/2.0"}
        gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
        if gh_token and "github.com" in pak_url:
            headers["Authorization"] = f"Bearer {gh_token}"

        req = urllib.request.Request(pak_url, headers=headers)
        with urllib.request.urlopen(req, timeout=90) as resp:
            data = resp.read()

        if len(data) < 12 or data[:8] != b"SNOWENC2":
            raise ValueError("Invalid SNOWENC2 base pak")

        if expected_sha:
            actual_sha = hashlib.sha256(data).hexdigest()
            if actual_sha != expected_sha:
                raise ValueError("Base pak SHA256 mismatch")

        _BASE_PAK_MEM_CACHE["key"] = cache_key
        _BASE_PAK_MEM_CACHE["data"] = data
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
    for _ in range(2):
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
            expires INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_plans(
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            plan_id TEXT NOT NULL,
            plan_name TEXT NOT NULL,
            expires INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS promo_codes(
            code TEXT PRIMARY KEY,
            discount INTEGER NOT NULL DEFAULT 0,
            bonus DOUBLE PRECISION NOT NULL DEFAULT 0,
            max_uses INTEGER NOT NULL DEFAULT 100,
            used INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS promo_uses(
            code TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            PRIMARY KEY(code, user_id)
        );
        CREATE TABLE IF NOT EXISTS transactions(
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            type TEXT NOT NULL,
            amount DOUBLE PRECISION NOT NULL,
            description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'completed',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS tickets(
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            subject TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT 'general',
            status TEXT NOT NULL DEFAULT 'open',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ticket_messages(
            id SERIAL PRIMARY KEY,
            ticket_id INTEGER NOT NULL,
            sender_id INTEGER NOT NULL,
            sender_name TEXT NOT NULL,
            is_staff INTEGER NOT NULL DEFAULT 0,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS config_files(
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            name TEXT NOT NULL,
            content TEXT NOT NULL,
            is_public INTEGER NOT NULL DEFAULT 0,
            downloads INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS config_likes(
            config_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            PRIMARY KEY(config_id, user_id)
        );
        CREATE TABLE IF NOT EXISTS media_posts(
            id SERIAL PRIMARY KEY,
            user_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            platform TEXT NOT NULL DEFAULT 'youtube',
            status TEXT NOT NULL DEFAULT 'approved',
            views INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS site_settings(
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS session_paks(
            token TEXT PRIMARY KEY,
            session_key TEXT NOT NULL,
            hwid TEXT NOT NULL,
            created_at DOUBLE PRECISION NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tokens_user ON tokens(user_id);
        CREATE INDEX IF NOT EXISTS idx_plans_user ON user_plans(user_id);
        CREATE INDEX IF NOT EXISTS idx_tx_user ON transactions(user_id);
        CREATE INDEX IF NOT EXISTS idx_tmsg_ticket ON ticket_messages(ticket_id);
        """
    )

    for col_sql in [
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS hwid TEXT DEFAULT ''",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS hwid_bound_at TEXT DEFAULT ''",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS hwid_resets INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS launcher_ver TEXT DEFAULT ''",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS launcher_seen INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS banned INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS ban_reason TEXT DEFAULT ''",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS agreed_terms TEXT DEFAULT ''",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS agreed_at TEXT DEFAULT ''",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS loader_token TEXT DEFAULT ''",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS loader_exp INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen INTEGER NOT NULL DEFAULT 0",
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'tokens' AND column_name = 'expires_ts'
            ) AND NOT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'tokens' AND column_name = 'expires'
            ) THEN
                ALTER TABLE tokens RENAME COLUMN expires_ts TO expires;
            END IF;
        END $$;
        """,
        "ALTER TABLE tokens ADD COLUMN IF NOT EXISTS expires INTEGER NOT NULL DEFAULT 0",
    ]:
        try:
            _run(col_sql, (), False)
        except Exception:
            pass

    if not _db1("SELECT 1 FROM users LIMIT 1"):
        now = time.strftime("%Y-%m-%d %H:%M")
        _db(
            "INSERT INTO users(username,email,pass_hash,role,balance,display_name,bio,ref_code,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            ("Admin", "admin@snowclient.su", hash_pw("Admin12345"), "admin", 9999.0, "Administrator", "", "SNOW-ADMIN", now),
        )
    if not _db1("SELECT 1 FROM promo_codes LIMIT 1"):
        _db("INSERT INTO promo_codes(code,discount,bonus,max_uses) VALUES(?,?,?,?)", ("SNOW10", 10, 0, 500))
        _db("INSERT INTO promo_codes(code,discount,bonus,max_uses) VALUES(?,?,?,?)", ("WELCOME", 0, 100, 1000))
    for k, v in [("discord_url", "https://discord.gg/snowclient"), ("telegram_url", "https://t.me/snowclient")]:
        if not _db1("SELECT 1 FROM site_settings WHERE k=?", (k,)):
            _db("INSERT INTO site_settings(k,v) VALUES(?,?)", (k, v))
    os.makedirs(UPLOADS_LOCAL, exist_ok=True)
    _clean_tokens()


def _clean_tokens():
    _db("DELETE FROM tokens WHERE expires < ?", (int(time.time()),))


def _setting(k, default=""):
    r = _db1("SELECT v FROM site_settings WHERE k=?", (k,))
    return r["v"] if r else default


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt.encode(), 210000).hex()
    return f"{salt}${dk}"


def check_pw(pw, stored):
    try:
        salt, _ = stored.split("$", 1)
        return hmac.compare_digest(hash_pw(pw, salt), stored)
    except Exception:
        return False


def _now():
    return time.strftime("%Y-%m-%d %H:%M")


def _new_token(user_id, ttl=60 * 60 * 24 * 30):
    tok = secrets.token_urlsafe(32)
    _db("INSERT INTO tokens(token,user_id,expires) VALUES(?,?,?)", (tok, user_id, int(time.time()) + ttl))
    return tok


def _sub_days(user_id):
    rows = _db("SELECT expires FROM user_plans WHERE user_id=? AND expires > ?", (user_id, int(time.time())))
    if not rows:
        return -1
    mx = max(r["expires"] for r in rows)
    if mx > 2500000000:
        return -3
    return max(1, math.ceil((mx - time.time()) / 86400))


def _is_online(u):
    now = int(time.time())
    return (now - int(u.get("last_seen") or 0) < 300) or (now - int(u.get("launcher_seen") or 0) < 120)


def _user_dict(u, full=False):
    days = _sub_days(u["id"])
    plans = _db("SELECT id,plan_id,plan_name,expires FROM user_plans WHERE user_id=? AND expires > ?", (u["id"], int(time.time())))
    d = {
        "id": u["id"],
        "username": u["username"],
        "role": u["role"],
        "display_name": u["display_name"] or u["username"],
        "bio": u["bio"] or "",
        "avatar": u["avatar"] or "",
        "cover": u["cover"] or "",
        "created_at": u["created_at"],
        "sub_days": days,
        "sub_active": days != -1,
        "sub_lifetime": days == -3,
        "banned": bool(u.get("banned")),
        "online": _is_online(u),
    }
    if full:
        d.update(
            {
                "email": u["email"],
                "balance": round(float(u["balance"]), 2),
                "total_deposits": round(float(u["total_deposits"]), 2),
                "total_purchases": round(float(u["total_purchases"]), 2),
                "ref_code": u["ref_code"] or f"SNOW-{u['id']}",
                "ref_uses": u["ref_uses"],
                "ref_earned": round(float(u["ref_earned"]), 2),
                "hwid_bound": bool(u["hwid"]),
                "hwid_mask": (u["hwid"][:4] + "****" + u["hwid"][-4:]) if len(u["hwid"] or "") >= 8 else ("привязан" if u["hwid"] else ""),
                "hwid_bound_at": u["hwid_bound_at"] or "",
                "hwid_resets": int(u.get("hwid_resets") or 0),
                "ban_reason": u.get("ban_reason") or "",
                "plans": [dict(p) for p in plans],
            }
        )
    return d


def _add_tx(user_id, t, amount, desc, status="completed"):
    _db(
        "INSERT INTO transactions(user_id,type,amount,description,status,created_at) VALUES(?,?,?,?,?,?)",
        (user_id, t, amount, desc, status, _now()),
    )


def _add_plan(user_id, plan_id, plan_name, days):
    now = int(time.time())
    cur = _db1("SELECT id,expires FROM user_plans WHERE user_id=? AND plan_id=? AND expires > ?", (user_id, plan_id, now))
    if days == -3:
        exp = 32503680000
    else:
        base = cur["expires"] if cur else now
        exp = base + days * 86400
    if cur:
        _db("UPDATE user_plans SET expires=? WHERE id=?", (exp, cur["id"]))
    else:
        _db("INSERT INTO user_plans(user_id,plan_id,plan_name,expires) VALUES(?,?,?,?)", (user_id, plan_id, plan_name, exp))


def _check_hwid(user, hwid):
    hwid = (hwid or "").strip()[:128]
    if not hwid:
        return False, "HWID устройства не передан"
    bound = (user["hwid"] or "").strip()
    if not bound:
        _db("UPDATE users SET hwid=?, hwid_bound_at=? WHERE id=?", (hwid, _now(), user["id"]))
        return True, ""
    if not hmac.compare_digest(bound, hwid):
        return False, "Аккаунт привязан к другому ПК. Сбросьте HWID в личном кабинете на сайте."
    return True, ""


def _parse_client_ecdh_pub(pub_b64: str) -> ec.EllipticCurvePublicKey:
    raw = base64.b64decode(pub_b64.encode("ascii"))
    if len(raw) != 65 or raw[0] != 0x04:
        raise ValueError("Invalid uncompressed P-256 public key")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)


def _wrap_session_key_ecdh(
    session_key: bytes, hwid: str, nonce_hex: str, client_pub_b64: str
) -> tuple[str, str]:
    client_pub = _parse_client_ecdh_pub(client_pub_b64)
    server_priv = ec.generate_private_key(ec.SECP256R1())
    server_pub_bytes = server_priv.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    shared_secret = server_priv.exchange(ec.ECDH(), client_pub)

    dll_code_b, jvm_b, vm_digest_le = _get_code_binding_bytes()
    hkdf_info = hwid.encode("utf-8") + dll_code_b + jvm_b + vm_digest_le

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
    verifier = hmac.new(session_key, f"verify:{hwid}:{nonce_hex}".encode("utf-8"), hashlib.sha256).hexdigest()
    return base64.b64encode(envelope).decode("ascii"), verifier


def _client_manifest(user, remember_token, hwid, nonce_hex, client_pub_b64):
    days = _sub_days(user["id"])
    rows = _db("SELECT expires FROM user_plans WHERE user_id=? AND expires > ?", (user["id"], int(time.time())))
    exp_ts = max((r["expires"] for r in rows), default=0)
    exp_str = ""
    if exp_ts > 0 and exp_ts <= 2500000000:
        exp_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(exp_ts))

    master_hex = os.environ.get("MOD_MASTER_KEY", "").strip()
    storage_key = bytes.fromhex(master_hex)
    session_key = os.urandom(32)
    pak_token = secrets.token_urlsafe(32)
    _store_session_pak(pak_token, session_key, hwid)

    key_envelope_b64, session_verifier = _wrap_session_key_ecdh(
        session_key, hwid, nonce_hex, client_pub_b64
    )

    if SITE_URL:
        pak_url = f"{SITE_URL}/api/launcher/pak?token={urllib.parse.quote(pak_token)}"
    else:
        pak_url = f"/api/launcher/pak?token={urllib.parse.quote(pak_token)}"

    base_pak_bytes = _get_base_pak_bytes()
    rekeyed_pak_bytes = _build_session_rekeyed_pak(base_pak_bytes, storage_key, session_key)
    session_pak_sha256 = hashlib.sha256(rekeyed_pak_bytes).hexdigest()

    stub_url = os.environ.get("STUB_URL", "").strip()
    guard_url = os.environ.get("GUARD_URL", "").strip()
    archive_url = os.environ.get("ARCHIVE_URL", "").strip()
    java_url = os.environ.get("JAVA_URL", "").strip()
    java_fb = os.environ.get("JAVA_FALLBACK_URL", "").strip()
    update_url = os.environ.get("UPDATE_URL", "").strip() or (f"{SITE_URL}/cabinet" if SITE_URL else "")
    stub_sha = os.environ.get("STUB_SHA256", "").strip().lower()
    dll_sha = os.environ.get("DLL_SHA256", "").strip().lower()
    jvm_sha = os.environ.get("JVM_SHA256", "").strip().lower()

    urls = {
        "pak": pak_url,
        "discord": _setting("discord_url", "https://discord.gg/snowclient"),
        "telegram": _setting("telegram_url", "https://t.me/snowclient"),
        "support": f"{SITE_URL}/cabinet" if SITE_URL else "",
        "update": update_url,
    }
    if stub_url:
        urls["stub"] = stub_url
    if guard_url:
        urls["guard"] = guard_url
    if archive_url:
        urls["archive"] = archive_url
    if java_url:
        urls["java"] = java_url
    if java_fb:
        urls["java_fallback"] = java_fb

    check_token = _new_token(user["id"], ttl=60 * 60 * 24)
    return {
        "status": "ok",
        "username": user["username"],
        "display_name": user["display_name"] or user["username"],
        "avatar": user["avatar"] or "",
        "role": user["role"],
        "sub_left": days,
        "sub_total": days,
        "sub_lifetime": days == -3,
        "sub_expires_at": exp_str,
        "remember_token": remember_token,
        "check_token": check_token,
        "key_envelope": key_envelope_b64,
        "session_verifier": session_verifier,
        "stub_sha256": stub_sha,
        "pak_sha256": session_pak_sha256,
        "dll_sha256": dll_sha,
        "jvm_sha256": jvm_sha,
        "urls": urls,
    }


PLANS = {
    "month": {"name": "Подписка 30 дней", "price": 299.0, "days": 30},
    "quarter": {"name": "Подписка 90 дней", "price": 699.0, "days": 90},
    "lifetime": {"name": "Навсегда", "price": 1799.0, "days": -3},
    "hwid_reset": {"name": "Сброс HWID", "price": 149.0, "days": 0},
}

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".exe": "application/octet-stream",
    ".zip": "application/zip",
}

IMG_EXT = {".png": ".png", ".jpg": ".jpg", ".jpeg": ".jpg", ".webp": ".webp", ".gif": ".gif"}

_rate = {}
_rate_lock = threading.Lock()


def _rate_ok(key, limit, window):
    now = time.time()
    with _rate_lock:
        arr = [t for t in _rate.get(key, []) if now - t < window]
        if len(arr) >= limit:
            _rate[key] = arr
            return False
        arr.append(now)
        _rate[key] = arr
        return True


def _clean_str(v, maxlen=200):
    return str(v or "").strip()[:maxlen]


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _ip(self):
        if TRUST_PROXY:
            xff = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            if xff:
                return xff
        return self.client_address[0]

    def _security_headers(self, is_html=False):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if is_html:
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; "
                "img-src 'self' data: https:; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
                "font-src 'self' data: https://fonts.gstatic.com; "
                "script-src 'self' 'unsafe-inline'; "
                "connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
            )

    def _send(self, code, data, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self._security_headers(ctype.startswith("text/html"))
        if ctype.startswith("application/json"):
            self.send_header("Cache-Control", "no-store")
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, code, obj, extra=None):
        self._send(code, json.dumps(obj, ensure_ascii=False), extra=extra)

    def _body(self, limit=MAX_JSON):
        try:
            ln = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            ln = 0
        if ln <= 0 or ln > limit:
            return None
        return self.rfile.read(ln)

    def _json_body(self):
        raw = self._body(MAX_JSON)
        if not raw:
            return {}
        try:
            v = json.loads(raw.decode("utf-8"))
            return v if isinstance(v, dict) else {}
        except Exception:
            return {}

    def _token_from_req(self):
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "snow_token":
                return v
        return ""

    def _user(self):
        tok = self._token_from_req()
        if not tok:
            return None
        r = _db1("SELECT user_id, expires FROM tokens WHERE token=?", (tok,))
        if not r or r["expires"] < int(time.time()):
            if r:
                _db("DELETE FROM tokens WHERE token=?", (tok,))
            return None
        u = _db1("SELECT * FROM users WHERE id=?", (r["user_id"],))
        if u and u.get("banned"):
            return None
        if u:
            now = int(time.time())
            if now - int(u.get("last_seen") or 0) > 60:
                _db("UPDATE users SET last_seen=? WHERE id=?", (now, u["id"]))
        return u

    def _require_user(self):
        u = self._user()
        if not u:
            self._json(401, {"error": "Требуется авторизация"})
        return u

    def _require_staff(self, admin_only=False):
        u = self._require_user()
        if not u:
            return None
        ok = u["role"] == "admin" if admin_only else u["role"] in ("admin", "support")
        if not ok:
            self._json(403, {"error": "Недостаточно прав"})
            return None
        return u

    def do_OPTIONS(self):
        self._send(204, b"")

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        sp = urlsplit(self.path)
        path = sp.path
        qs = dict(urllib.parse.parse_qsl(sp.query))

        if path.startswith("/api/"):
            with _db_lock:
                self._api_get(path, qs)
            return

        if path.startswith("/uploads/"):
            self._serve_upload(path[len("/uploads/"):])
            return

        if path in ("/", "/index.html"):
            self._serve_file(os.path.join(ROOT, "index.html"))
            return
        if path in ("/cabinet", "/cabinet/", "/cabinet.html"):
            self._serve_file(os.path.join(ROOT, "cabinet.html"))
            return

        rel = os.path.normpath(unquote(path).lstrip("/")).replace("\\", "/")
        if rel.startswith("..") or "/." in "/" + rel or rel.endswith(".py") or rel.endswith(".db"):
            self._send(404, "Not found", "text/plain")
            return
        fp = os.path.join(ROOT, rel)
        if os.path.isfile(fp):
            self._serve_file(fp)
        else:
            self._send(404, "Not found", "text/plain")

    def _serve_upload(self, sub):
        rel = os.path.normpath(unquote(sub)).replace("\\", "/")
        if rel.startswith("..") or "/" in rel:
            self._send(404, "Not found", "text/plain")
            return
        fp = os.path.join(UPLOADS_LOCAL, rel)
        if os.path.isfile(fp):
            self._serve_file(fp, cache=True)
        else:
            self._send(404, "Not found", "text/plain")

    def _serve_file(self, fp, cache=False):
        ext = os.path.splitext(fp)[1].lower()
        ctype = MIME.get(ext, "application/octet-stream")
        with open(fp, "rb") as f:
            data = f.read()
        extra = {"Cache-Control": "public, max-age=86400" if cache else "no-cache"}
        self._send(200, data, ctype, extra=extra)

    def _api_get(self, path, qs):
        if path == "/api/health":
            self._json(200, {"ok": True, "ts": int(time.time())})
            return

        if path == "/api/stats":
            users = _db1("SELECT COUNT(*) c FROM users")["c"]
            subs = _db1("SELECT COUNT(DISTINCT user_id) c FROM user_plans WHERE expires > ?", (int(time.time()),))["c"]
            cfgs = _db1("SELECT COUNT(*) c FROM config_files WHERE is_public=1")["c"]
            now = int(time.time())
            online_site = _db1("SELECT COUNT(*) c FROM users WHERE last_seen > ?", (now - 300,))["c"]
            online_game = _db1("SELECT COUNT(*) c FROM users WHERE launcher_seen > ?", (now - 120,))["c"]
            self._json(
                200,
                {
                    "users": users,
                    "subscribers": subs,
                    "configs": cfgs,
                    "online_site": online_site,
                    "online_game": online_game,
                    "online": online_site + online_game,
                    "discord_url": _setting("discord_url", "https://discord.gg/snowclient"),
                    "telegram_url": _setting("telegram_url", "https://t.me/snowclient"),
                },
            )
            return

        if path == "/api/auth/me":
            u = self._require_user()
            if not u:
                return
            self._json(200, {"user": _user_dict(u, full=True)})
            return

        if path == "/api/launcher/pak":
            pak_token = _clean_str(qs.get("token"), 128)
            if not pak_token:
                self._json(400, {"error": "Missing token"})
                return

            if not _rate_ok(f"pak:{self._ip()}", 20, 60):
                self._json(429, {"error": "Too many requests"})
                return

            sess = _pop_session_pak(pak_token)
            if not sess:
                self._json(403, {"error": "Invalid or expired pak token"})
                return

            try:
                master_hex = os.environ.get("MOD_MASTER_KEY", "").strip()
                storage_key = bytes.fromhex(master_hex)
                raw = _get_base_pak_bytes()
                rekeyed = _build_session_rekeyed_pak(raw, storage_key, sess["key"])
            except Exception:
                self._json(500, {"error": "Pak container generation error"})
                return

            self._send(
                200,
                rekeyed,
                "application/octet-stream",
                extra={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"},
            )
            return

        if path == "/api/loader/download":
            u = self._require_user()
            if not u:
                return
            if _sub_days(u["id"]) == -1 and u["role"] != "admin":
                self._json(403, {"error": "Для скачивания лоадера нужна активная подписка"})
                return
            if (u.get("agreed_terms") or "") != TERMS_VERSION:
                self._json(403, {"error": "Необходимо принять условия лицензионного соглашения"})
                return
            tok = _clean_str(qs.get("token"), 128)
            if not tok or not hmac.compare_digest(tok, u.get("loader_token") or "") or int(u.get("loader_exp") or 0) < int(time.time()):
                self._json(403, {"error": "Ссылка на скачивание устарела. Нажмите «Скачать» ещё раз."})
                return
            _db("UPDATE users SET loader_token='', loader_exp=0 WHERE id=?", (u["id"],))
            loader_url = os.environ.get("LOADER_URL", "").strip()
            if loader_url:
                self._send(302, b"", "text/plain", extra={"Location": loader_url, "Cache-Control": "no-store"})
                return
            fp = os.path.join(ROOT, "SnowClient-Loader.exe")
            if os.path.isfile(fp):
                self._serve_file(fp, cache=False)
                return
            self._json(404, {"error": "Файл лоадера не настроен (LOADER_URL)"})
            return

        if path.startswith("/api/users/"):
            uname = unquote(path[len("/api/users/"):]).strip()
            u = _db1("SELECT * FROM users WHERE LOWER(username)=LOWER(?)", (uname,))
            if not u:
                self._json(404, {"error": "Пользователь не найден"})
                return
            cfgs = _db(
                "SELECT id,name,downloads,created_at FROM config_files WHERE user_id=? AND is_public=1 ORDER BY id DESC",
                (u["id"],),
            )
            media = _db(
                "SELECT id,title,url,platform,views,created_at FROM media_posts WHERE user_id=? AND status='approved' ORDER BY id DESC",
                (u["id"],),
            )
            self._json(200, {"user": _user_dict(u, full=False), "configs": [dict(c) for c in cfgs], "media": [dict(m) for m in media]})
            return

        if path == "/api/plans":
            self._json(200, {"plans": PLANS})
            return

        if path == "/api/transactions":
            u = self._require_user()
            if not u:
                return
            rows = _db("SELECT * FROM transactions WHERE user_id=? ORDER BY id DESC LIMIT 50", (u["id"],))
            self._json(200, {"items": [dict(r) for r in rows]})
            return

        if path == "/api/tickets":
            u = self._require_user()
            if not u:
                return
            if u["role"] in ("admin", "support"):
                rows = _db("SELECT * FROM tickets ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, id DESC LIMIT 100")
            else:
                rows = _db("SELECT * FROM tickets WHERE user_id=? ORDER BY id DESC", (u["id"],))
            self._json(200, {"items": [dict(r) for r in rows]})
            return

        if path.startswith("/api/tickets/"):
            u = self._require_user()
            if not u:
                return
            tid = int(path.split("/")[-1])
            t = _db1("SELECT * FROM tickets WHERE id=?", (tid,))
            if not t or (t["user_id"] != u["id"] and u["role"] not in ("admin", "support")):
                self._json(404, {"error": "Тикет не найден"})
                return
            msgs = _db("SELECT * FROM ticket_messages WHERE ticket_id=? ORDER BY id ASC", (tid,))
            self._json(200, {"ticket": dict(t), "messages": [dict(m) for m in msgs]})
            return

        if path == "/api/configs":
            u = self._user()
            uid = u["id"] if u else -1
            tab = qs.get("tab", "public")
            q = _clean_str(qs.get("q", ""), 80).lower()
            if tab == "mine" and u:
                rows = _db("SELECT * FROM config_files WHERE user_id=? ORDER BY id DESC", (uid,))
            else:
                rows = _db("SELECT * FROM config_files WHERE is_public=1 ORDER BY downloads DESC, id DESC LIMIT 100")
            out = []
            for r in rows:
                if q and q not in r["name"].lower() and q not in r["username"].lower():
                    continue
                d = dict(r)
                d["likes"] = _db1("SELECT COUNT(*) c FROM config_likes WHERE config_id=?", (r["id"],))["c"]
                d["liked"] = bool(uid != -1 and _db1("SELECT 1 FROM config_likes WHERE config_id=? AND user_id=?", (r["id"], uid)))
                out.append(d)
            self._json(200, {"items": out})
            return

        if path == "/api/media":
            u = self._user()
            if u and u["role"] in ("admin", "support") and qs.get("all") == "1":
                rows = _db("SELECT * FROM media_posts ORDER BY id DESC LIMIT 100")
            else:
                rows = _db("SELECT * FROM media_posts WHERE status='approved' ORDER BY id DESC LIMIT 60")
            self._json(200, {"items": [dict(r) for r in rows]})
            return

        if path == "/api/admin/overview":
            u = self._require_staff(admin_only=False)
            if not u:
                return
            users = _db("SELECT id,username,email,role,balance,hwid,hwid_resets,banned,ban_reason,created_at FROM users ORDER BY id DESC LIMIT 100")
            promos = _db("SELECT * FROM promo_codes ORDER BY code ASC")
            self._json(
                200,
                {
                    "users": [_user_dict(x, full=True) for x in users],
                    "promos": [dict(p) for p in promos],
                    "settings": {
                        "discord_url": _setting("discord_url", ""),
                        "telegram_url": _setting("telegram_url", ""),
                    },
                },
            )
            return

        self._json(404, {"error": "Неизвестный маршрут"})

    def do_POST(self):
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            self._json(404, {"error": "Неизвестный маршрут"})
            return

        if path in UPLOAD_PATHS:
            raw = self._body(MAX_UPLOAD)
            if raw is None:
                self._json(413, {"error": "Файл слишком большой (макс. 3 МБ)"})
                return
            with _db_lock:
                self._api_upload(path, raw)
            return

        body = self._json_body()
        with _db_lock:
            self._api_post(path, body)

    def _api_upload(self, path, raw):
        u = self._require_user()
        if not u:
            return
        ct = self.headers.get("Content-Type", "")
        m = re.search(r"boundary=([^;]+)", ct)
        if not m:
            self._json(400, {"error": "Неверный формат загрузки"})
            return
        boundary = ("--" + m.group(1).strip().strip('"')).encode()
        parts = raw.split(boundary)
        file_bytes, filename = None, ""
        for p in parts:
            if b"Content-Disposition" not in p:
                continue
            head, _, content = p.partition(b"\r\n\r\n")
            if not content:
                continue
            if content.endswith(b"\r\n"):
                content = content[:-2]
            hs = head.decode("utf-8", errors="ignore")
            fn = re.search(r'filename="([^"]+)"', hs)
            if fn and content:
                filename = fn.group(1)
                file_bytes = content
                break
        if not file_bytes:
            self._json(400, {"error": "Файл не найден"})
            return
        ext = os.path.splitext(filename)[1].lower()
        if ext not in IMG_EXT:
            self._json(400, {"error": "Допустимы только PNG, JPG, WEBP, GIF"})
            return
        is_gif = file_bytes[:6] in (b"GIF87a", b"GIF89a")
        is_png = file_bytes[:8] == b"\x89PNG\r\n\x1a\n"
        is_jpg = file_bytes[:3] == b"\xff\xd8\xff"
        is_webp = file_bytes[:4] == b"RIFF" and file_bytes[8:12] == b"WEBP"
        if not (is_gif or is_png or is_jpg or is_webp):
            self._json(400, {"error": "Повреждённое изображение"})
            return

        kind = "avatar" if path.endswith("/avatar") else "cover"
        fname = f"{kind}_{u['id']}_{secrets.token_hex(6)}{IMG_EXT[ext]}"
        old = u[kind] or ""
        if old.startswith("/uploads/"):
            old_fp = os.path.join(UPLOADS_LOCAL, os.path.basename(old))
            if os.path.isfile(old_fp):
                try:
                    os.remove(old_fp)
                except OSError:
                    pass
        with open(os.path.join(UPLOADS_LOCAL, fname), "wb") as f:
            f.write(file_bytes)
        url = f"/uploads/{fname}"
        _db(f"UPDATE users SET {kind}=? WHERE id=?", (url, u["id"]))
        self._json(200, {"url": url})

    def _api_post(self, path, body):
        ip = self._ip()

        if path == "/api/auth/register":
            if not _rate_ok(f"reg:{ip}", 5, 3600):
                self._json(429, {"error": "Слишком много регистраций, попробуйте позже"})
                return
            username = _clean_str(body.get("username"), 24)
            email = _clean_str(body.get("email"), 120).lower()
            pw = str(body.get("password") or "")
            ref = _clean_str(body.get("ref"), 32).upper()
            if not re.match(r"^[A-Za-z0-9_]{3,20}$", username):
                self._json(400, {"error": "Логин: 3-20 символов (латиница, цифры, _)"})
                return
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
                self._json(400, {"error": "Некорректный email"})
                return
            if len(pw) < MIN_PW or len(pw) > MAX_PW:
                self._json(400, {"error": f"Пароль должен быть от {MIN_PW} до {MAX_PW} символов"})
                return
            if _db1("SELECT 1 FROM users WHERE LOWER(username)=LOWER(?) OR LOWER(email)=LOWER(?)", (username, email)):
                self._json(409, {"error": "Логин или email уже заняты"})
                return
            code = f"SNOW-{username.upper()[:6]}-{secrets.token_hex(2).upper()}"
            bonus = 0.0
            if ref:
                owner = _db1("SELECT id FROM users WHERE UPPER(ref_code)=?", (ref,))
                if owner:
                    bonus = 50.0
                    _db("UPDATE users SET ref_uses=ref_uses+1 WHERE id=?", (owner["id"],))
            _db(
                "INSERT INTO users(username,email,pass_hash,balance,display_name,ref_code,created_at) VALUES(?,?,?,?,?,?,?)",
                (username, email, hash_pw(pw), bonus, username, code, _now()),
            )
            u = _db1("SELECT * FROM users WHERE LOWER(username)=LOWER(?)", (username,))
            if bonus > 0:
                _add_tx(u["id"], "bonus", bonus, f"Бонус по реферальному коду {ref}")
            tok = _new_token(u["id"])
            cookie = f"snow_token={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={60 * 60 * 24 * 30}"
            self._json(200, {"token": tok, "user": _user_dict(u, full=True)}, extra={"Set-Cookie": cookie})
            return

        if path == "/api/auth/login":
            if not _rate_ok(f"login:{ip}", 10, 300):
                self._json(429, {"error": "Слишком много попыток входа. Подождите 5 минут."})
                return
            login = _clean_str(body.get("login"), 120)
            pw = str(body.get("password") or "")
            u = _db1("SELECT * FROM users WHERE LOWER(username)=LOWER(?) OR LOWER(email)=LOWER(?)", (login, login))
            if not u or not check_pw(pw, u["pass_hash"]):
                self._json(401, {"error": "Неверный логин или пароль"})
                return
            if u.get("banned"):
                reason = f": {u['ban_reason']}" if u.get("ban_reason") else ""
                self._json(403, {"error": f"Аккаунт заблокирован{reason}"})
                return
            tok = _new_token(u["id"])
            cookie = f"snow_token={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={60 * 60 * 24 * 30}"
            self._json(200, {"token": tok, "user": _user_dict(u, full=True)}, extra={"Set-Cookie": cookie})
            return

        if path == "/api/auth/logout":
            tok = self._token_from_req()
            if tok:
                _db("DELETE FROM tokens WHERE token=?", (tok,))
            self._json(200, {"ok": True}, extra={"Set-Cookie": "snow_token=; Path=/; HttpOnly; Max-Age=0"})
            return

        if path == "/api/launcher/check":
            tok = _clean_str(body.get("token"), 128)
            if not tok:
                self._json(401, {"ok": False})
                return
            r = _db1("SELECT user_id, expires FROM tokens WHERE token=?", (tok,))
            if not r or r["expires"] < int(time.time()):
                if r:
                    _db("DELETE FROM tokens WHERE token=?", (tok,))
                self._json(401, {"ok": False})
                return
            u = _db1("SELECT id, banned FROM users WHERE id=?", (r["user_id"],))
            if not u or u.get("banned") or _sub_days(u["id"]) == -1:
                _db("DELETE FROM tokens WHERE token=?", (tok,))
                self._json(403, {"ok": False})
                return
            _db("UPDATE users SET launcher_seen=? WHERE id=?", (int(time.time()), u["id"]))
            self._json(200, {"ok": True})
            return

        if path == "/api/launcher/logout":
            tok = _clean_str(body.get("token"), 128)
            chk = _clean_str(body.get("check_token"), 128)
            if tok:
                _db("DELETE FROM tokens WHERE token=?", (tok,))
            if chk:
                _db("DELETE FROM tokens WHERE token=?", (chk,))
            self._json(200, {"ok": True})
            return

        if path == "/api/launcher/auth":
            if not _rate_ok(f"lauth:{ip}", 15, 300):
                self._json(429, {"status": "error", "message": "Слишком много попыток входа"})
                return
            if not _check_loader_hash(body):
                self._json(426, {"status": "outdated", "message": "Текущая версия лаунчера устарела. Скачайте актуальную версию в личном кабинете."})
                return
            login = _clean_str(body.get("username") or body.get("login"), 120)
            pw = str(body.get("password") or "")
            hwid = _clean_str(body.get("hwid"), 128)
            nonce = _clean_str(body.get("nonce"), 64).lower()
            client_pub = _clean_str(body.get("client_pub"), 256)
            if len(nonce) != 32 or not all(c in "0123456789abcdef" for c in nonce):
                self._json(400, {"status": "error", "message": "Некорректный крипто-nonce сессии"})
                return
            if not _consume_nonce(nonce):
                self._json(403, {"status": "error", "message": "Повторное использование nonce (replay)"})
                return
            if not client_pub:
                self._json(400, {"status": "error", "message": "Отсутствует публичный ключ сессии"})
                return

            u = _db1("SELECT * FROM users WHERE LOWER(username)=LOWER(?) OR LOWER(email)=LOWER(?)", (login, login))
            if not u or not check_pw(pw, u["pass_hash"]):
                self._json(401, {"status": "error", "message": "Неверный логин или пароль"})
                return
            if u.get("banned"):
                reason = f": {u['ban_reason']}" if u.get("ban_reason") else ""
                self._json(403, {"status": "error", "message": f"Аккаунт заблокирован{reason}"})
                return
            ok, msg = _check_hwid(u, hwid)
            if not ok:
                self._json(403, {"status": "error", "message": msg})
                return
            if _sub_days(u["id"]) == -1 and u["role"] != "admin":
                self._json(403, {"status": "error", "message": "Нет активной подписки. Оформите её на сайте."})
                return
            _db("UPDATE users SET launcher_seen=? WHERE id=?", (int(time.time()), u["id"]))
            rem = _new_token(u["id"]) if body.get("remember") else ""
            try:
                manifest = _client_manifest(u, rem, hwid, nonce, client_pub)
            except Exception:
                self._json(500, {"status": "error", "message": "Ошибка крипто-инициализации сессии"})
                return
            self._json(200, manifest)
            return

        if path == "/api/launcher/web-session":
            if not _check_loader_hash(body):
                self._json(426, {"status": "outdated", "message": "Текущая версия лаунчера устарела. Скачайте актуальную версию в личном кабинете."})
                return
            tok = _clean_str(body.get("token"), 128)
            hwid = _clean_str(body.get("hwid"), 128)
            nonce = _clean_str(body.get("nonce"), 64).lower()
            client_pub = _clean_str(body.get("client_pub"), 256)
            if len(nonce) != 32 or not all(c in "0123456789abcdef" for c in nonce):
                self._json(400, {"status": "error", "message": "Некорректный крипто-nonce сессии"})
                return
            if not _consume_nonce(nonce):
                self._json(403, {"status": "error", "message": "Повторное использование nonce (replay)"})
                return
            if not client_pub:
                self._json(400, {"status": "error", "message": "Отсутствует публичный ключ сессии"})
                return

            r = _db1("SELECT user_id, expires FROM tokens WHERE token=?", (tok,))
            if not r or r["expires"] < int(time.time()):
                self._json(401, {"status": "error", "message": "Сессия недействительна или истекла"})
                return
            u = _db1("SELECT * FROM users WHERE id=?", (r["user_id"],))
            if not u:
                self._json(401, {"status": "error", "message": "Пользователь не найден"})
                return
            if u.get("banned"):
                reason = f": {u['ban_reason']}" if u.get("ban_reason") else ""
                self._json(403, {"status": "error", "message": f"Аккаунт заблокирован{reason}"})
                return
            ok, msg = _check_hwid(u, hwid)
            if not ok:
                self._json(403, {"status": "error", "message": msg})
                return
            if _sub_days(u["id"]) == -1 and u["role"] != "admin":
                self._json(403, {"status": "error", "message": "Нет активной подписки"})
                return
            _db("UPDATE users SET launcher_seen=? WHERE id=?", (int(time.time()), u["id"]))
            try:
                manifest = _client_manifest(u, tok, hwid, nonce, client_pub)
            except Exception:
                self._json(500, {"status": "error", "message": "Ошибка крипто-инициализации сессии"})
                return
            self._json(200, manifest)
            return

        if path == "/api/profile/me":
            u = self._require_user()
            if not u:
                return
            dn = _clean_str(body.get("display_name"), 32)
            bio = _clean_str(body.get("bio"), 240)
            _db("UPDATE users SET display_name=?, bio=? WHERE id=?", (dn or u["username"], bio, u["id"]))
            self._json(200, {"user": _user_dict(_db1("SELECT * FROM users WHERE id=?", (u["id"],)), full=True)})
            return

        if path == "/api/profile/me/password":
            u = self._require_user()
            if not u:
                return
            old = str(body.get("old_password") or "")
            new = str(body.get("new_password") or "")
            if not check_pw(old, u["pass_hash"]):
                self._json(400, {"error": "Текущий пароль неверен"})
                return
            if len(new) < MIN_PW or len(new) > MAX_PW:
                self._json(400, {"error": f"Новый пароль: от {MIN_PW} до {MAX_PW} символов"})
                return
            _db("UPDATE users SET pass_hash=? WHERE id=?", (hash_pw(new), u["id"]))
            self._json(200, {"ok": True})
            return

        if path == "/api/loader/prepare":
            u = self._require_user()
            if not u:
                return
            if _sub_days(u["id"]) == -1 and u["role"] != "admin":
                self._json(403, {"error": "Для скачивания лоадера нужна активная подписка"})
                return
            if not body.get("agree"):
                self._json(400, {"error": "Необходимо принять условия лицензионного соглашения"})
                return
            tok = secrets.token_urlsafe(32)
            exp = int(time.time()) + LOADER_TTL
            _db(
                "UPDATE users SET agreed_terms=?, agreed_at=?, loader_token=?, loader_exp=? WHERE id=?",
                (TERMS_VERSION, _now(), tok, exp, u["id"]),
            )
            self._json(200, {"url": f"/api/loader/download?token={tok}", "expires_in": LOADER_TTL})
            return

        if path == "/api/launcher/session-token":
            u = self._require_user()
            if not u:
                return
            if _sub_days(u["id"]) == -1 and u["role"] != "admin":
                self._json(403, {"error": "Нет активной подписки"})
                return
            tok = _new_token(u["id"], ttl=60 * 60 * 24 * 30)
            self._json(200, {"token": tok, "uri": f"snowclient://auth?token={tok}"})
            return

        if path == "/api/balance/topup":
            u = self._require_user()
            if not u:
                return
            try:
                amount = round(float(body.get("amount", 0)), 2)
            except (TypeError, ValueError):
                amount = 0.0
            if amount < 10 or amount > 50000:
                self._json(400, {"error": "Сумма пополнения: от 10 до 50 000 ₽"})
                return
            promo = _clean_str(body.get("promo"), 32).upper()
            bonus = 0.0
            if promo:
                p = _db1("SELECT * FROM promo_codes WHERE code=?", (promo,))
                if not p or p["used"] >= p["max_uses"]:
                    self._json(400, {"error": "Промокод недействителен или исчерпан"})
                    return
                if _db1("SELECT 1 FROM promo_uses WHERE code=? AND user_id=?", (promo, u["id"])):
                    self._json(400, {"error": "Вы уже использовали этот промокод"})
                    return
                bonus = float(p["bonus"])
                _db("UPDATE promo_codes SET used=used+1 WHERE code=?", (promo,))
                _db("INSERT INTO promo_uses(code,user_id) VALUES(?,?)", (promo, u["id"]))
            total = round(amount + bonus, 2)
            _db("UPDATE users SET balance=balance+?, total_deposits=total_deposits+? WHERE id=?", (total, amount, u["id"]))
            desc = f"Пополнение баланса +{amount:.0f} ₽" + (f" (+{bonus:.0f} ₽ бонус по {promo})" if bonus else "")
            _add_tx(u["id"], "deposit", total, desc)
            self._json(200, {"user": _user_dict(_db1("SELECT * FROM users WHERE id=?", (u["id"],)), full=True)})
            return

        if path == "/api/shop/buy":
            u = self._require_user()
            if not u:
                return
            plan_id = _clean_str(body.get("plan_id"), 32)
            plan = PLANS.get(plan_id)
            if not plan:
                self._json(400, {"error": "Неизвестный товар"})
                return
            promo = _clean_str(body.get("promo"), 32).upper()
            discount = 0
            if promo:
                p = _db1("SELECT * FROM promo_codes WHERE code=?", (promo,))
                if not p or p["used"] >= p["max_uses"]:
                    self._json(400, {"error": "Промокод недействителен или исчерпан"})
                    return
                if _db1("SELECT 1 FROM promo_uses WHERE code=? AND user_id=?", (promo, u["id"])):
                    self._json(400, {"error": "Вы уже использовали этот промокод"})
                    return
                discount = int(p["discount"])
            price = round(plan["price"] * (100 - discount) / 100.0, 2)
            if float(u["balance"]) < price:
                self._json(400, {"error": f"Недостаточно средств (нужно {price:.0f} ₽)"})
                return
            if plan_id == "hwid_reset" and not u["hwid"]:
                self._json(400, {"error": "HWID ещё не привязан к аккаунту"})
                return
            if promo:
                _db("UPDATE promo_codes SET used=used+1 WHERE code=?", (promo,))
                _db("INSERT INTO promo_uses(code,user_id) VALUES(?,?)", (promo, u["id"]))
            _db("UPDATE users SET balance=balance-?, total_purchases=total_purchases+? WHERE id=?", (price, price, u["id"]))
            if plan_id == "hwid_reset":
                _db("UPDATE users SET hwid='', hwid_bound_at='', hwid_resets=hwid_resets+1 WHERE id=?", (u["id"],))
            else:
                _add_plan(u["id"], plan_id, plan["name"], plan["days"])
            _add_tx(u["id"], "purchase", -price, f"Покупка: {plan['name']}" + (f" (скидка {discount}%)" if discount else ""))
            self._json(200, {"user": _user_dict(_db1("SELECT * FROM users WHERE id=?", (u["id"],)), full=True)})
            return

        if path == "/api/promo/check":
            code = _clean_str(body.get("code"), 32).upper()
            p = _db1("SELECT * FROM promo_codes WHERE code=?", (code,))
            if not p or p["used"] >= p["max_uses"]:
                self._json(404, {"error": "Промокод не найден или исчерпан"})
                return
            self._json(200, {"code": p["code"], "discount": p["discount"], "bonus": p["bonus"]})
            return

        if path == "/api/tickets":
            u = self._require_user()
            if not u:
                return
            subj = _clean_str(body.get("subject"), 100)
            cat = _clean_str(body.get("category"), 32) or "general"
            text = _clean_str(body.get("text"), 2000)
            if len(subj) < 3 or len(text) < 3:
                self._json(400, {"error": "Заполните тему и сообщение"})
                return
            _db(
                "INSERT INTO tickets(user_id,username,subject,category,status,created_at) VALUES(?,?,?,?,?,?)",
                (u["id"], u["username"], subj, cat, "open", _now()),
            )
            tid = _db1("SELECT id FROM tickets WHERE user_id=? ORDER BY id DESC LIMIT 1", (u["id"],))["id"]
            _db(
                "INSERT INTO ticket_messages(ticket_id,sender_id,sender_name,is_staff,text,created_at) VALUES(?,?,?,?,?,?)",
                (tid, u["id"], u["username"], 0, text, _now()),
            )
            self._json(200, {"id": tid})
            return

        if path.startswith("/api/tickets/") and path.endswith("/reply"):
            u = self._require_user()
            if not u:
                return
            tid = int(path.split("/")[-2])
            t = _db1("SELECT * FROM tickets WHERE id=?", (tid,))
            staff = u["role"] in ("admin", "support")
            if not t or (t["user_id"] != u["id"] and not staff):
                self._json(404, {"error": "Тикет не найден"})
                return
            text = _clean_str(body.get("text"), 2000)
            if not text:
                self._json(400, {"error": "Пустое сообщение"})
                return
            _db(
                "INSERT INTO ticket_messages(ticket_id,sender_id,sender_name,is_staff,text,created_at) VALUES(?,?,?,?,?,?)",
                (tid, u["id"], u["username"], 1 if staff else 0, text, _now()),
            )
            _db("UPDATE tickets SET status='open' WHERE id=?", (tid,))
            self._json(200, {"ok": True})
            return

        if path.startswith("/api/tickets/") and path.endswith("/close"):
            u = self._require_user()
            if not u:
                return
            tid = int(path.split("/")[-2])
            t = _db1("SELECT * FROM tickets WHERE id=?", (tid,))
            if not t or (t["user_id"] != u["id"] and u["role"] not in ("admin", "support")):
                self._json(404, {"error": "Тикет не найден"})
                return
            _db("UPDATE tickets SET status='closed' WHERE id=?", (tid,))
            self._json(200, {"ok": True})
            return

        if path == "/api/configs":
            u = self._require_user()
            if not u:
                return
            name = _clean_str(body.get("name"), 48)
            content = str(body.get("content") or "")[:32768]
            pub = 1 if body.get("is_public") else 0
            if len(name) < 2 or not content.strip():
                self._json(400, {"error": "Укажите название и содержимое конфига"})
                return
            _db(
                "INSERT INTO config_files(user_id,username,name,content,is_public,created_at) VALUES(?,?,?,?,?,?)",
                (u["id"], u["username"], name, content, pub, _now()),
            )
            self._json(200, {"ok": True})
            return

        if path.startswith("/api/configs/") and path.endswith("/like"):
            u = self._require_user()
            if not u:
                return
            cid = int(path.split("/")[-2])
            if _db1("SELECT 1 FROM config_likes WHERE config_id=? AND user_id=?", (cid, u["id"])):
                _db("DELETE FROM config_likes WHERE config_id=? AND user_id=?", (cid, u["id"]))
            else:
                _db("INSERT INTO config_likes(config_id,user_id) VALUES(?,?)", (cid, u["id"]))
            self._json(200, {"ok": True})
            return

        if path.startswith("/api/configs/") and path.endswith("/download"):
            cid = int(path.split("/")[-2])
            _db("UPDATE config_files SET downloads=downloads+1 WHERE id=?", (cid,))
            self._json(200, {"ok": True})
            return

        if path.startswith("/api/configs/") and path.endswith("/delete"):
            u = self._require_user()
            if not u:
                return
            cid = int(path.split("/")[-2])
            c = _db1("SELECT * FROM config_files WHERE id=?", (cid,))
            if not c or (c["user_id"] != u["id"] and u["role"] != "admin"):
                self._json(403, {"error": "Недостаточно прав"})
                return
            _db("DELETE FROM config_files WHERE id=?", (cid,))
            _db("DELETE FROM config_likes WHERE config_id=?", (cid,))
            self._json(200, {"ok": True})
            return

        if path == "/api/media":
            u = self._require_user()
            if not u:
                return
            title = _clean_str(body.get("title"), 80)
            url = _clean_str(body.get("url"), 300)
            plat = _clean_str(body.get("platform"), 24) or "youtube"
            if len(title) < 3 or not re.match(r"^https://(www\.)?(youtube\.com|youtu\.be|tiktok\.com|twitch\.tv)/", url):
                self._json(400, {"error": "Укажите заголовок и ссылку (YouTube / TikTok / Twitch)"})
                return
            status = "approved" if u["role"] in ("admin", "media", "support") else "pending"
            _db(
                "INSERT INTO media_posts(user_id,username,title,url,platform,status,created_at) VALUES(?,?,?,?,?,?,?)",
                (u["id"], u["username"], title, url, plat, status, _now()),
            )
            self._json(200, {"status": status})
            return

        if path.startswith("/api/media/") and path.endswith("/moderate"):
            u = self._require_staff(admin_only=False)
            if not u:
                return
            mid = int(path.split("/")[-2])
            st = body.get("status")
            if st == "delete":
                _db("DELETE FROM media_posts WHERE id=?", (mid,))
            elif st in ("approved", "rejected"):
                _db("UPDATE media_posts SET status=? WHERE id=?", (st, mid))
            self._json(200, {"ok": True})
            return

        if path == "/api/admin/user/update":
            u = self._require_staff(admin_only=True)
            if not u:
                return
            uid = int(body.get("user_id", 0))
            target = _db1("SELECT * FROM users WHERE id=?", (uid,))
            if not target:
                self._json(404, {"error": "Пользователь не найден"})
                return
            role = body.get("role", target["role"])
            if role not in ("user", "media", "support", "admin"):
                role = target["role"]
            try:
                bal = round(float(body.get("balance", target["balance"])), 2)
            except (TypeError, ValueError):
                bal = target["balance"]
            banned = 1 if body.get("banned", target.get("banned")) else 0
            ban_reason = _clean_str(body.get("ban_reason", target.get("ban_reason") or ""), 200) if banned else ""
            _db("UPDATE users SET role=?, balance=?, banned=?, ban_reason=? WHERE id=?", (role, bal, banned, ban_reason, uid))
            if banned:
                _db("DELETE FROM tokens WHERE user_id=?", (uid,))
            if body.get("reset_hwid"):
                _db("UPDATE users SET hwid='', hwid_bound_at='', hwid_resets=hwid_resets+1 WHERE id=?", (uid,))
            add_days = int(body.get("add_days", 0))
            if add_days != 0:
                _add_plan(uid, "admin_grant", "Выдано администратором", add_days)
            self._json(200, {"ok": True})
            return

        if path == "/api/admin/promo":
            u = self._require_staff(admin_only=True)
            if not u:
                return
            code = _clean_str(body.get("code"), 32).upper()
            if not re.match(r"^[A-Z0-9_-]{2,24}$", code):
                self._json(400, {"error": "Код: 2-24 символа (A-Z, 0-9)"})
                return
            disc = max(0, min(95, int(body.get("discount", 0))))
            bonus = max(0.0, min(10000.0, float(body.get("bonus", 0))))
            uses = max(1, min(100000, int(body.get("max_uses", 100))))
            _db(
                "INSERT INTO promo_codes(code,discount,bonus,max_uses,used) VALUES(?,?,?,?,0)"
                " ON CONFLICT (code) DO UPDATE SET discount=EXCLUDED.discount, bonus=EXCLUDED.bonus, max_uses=EXCLUDED.max_uses",
                (code, disc, bonus, uses),
            )
            self._json(200, {"ok": True})
            return

        if path == "/api/admin/settings":
            u = self._require_staff(admin_only=True)
            if not u:
                return
            for k in ("discord_url", "telegram_url"):
                if k in body:
                    val = _clean_str(body[k], 200)
                    _db(
                        "INSERT INTO site_settings(k,v) VALUES(?,?) ON CONFLICT (k) DO UPDATE SET v=EXCLUDED.v",
                        (k, val),
                    )
            self._json(200, {"ok": True})
            return

        self._json(404, {"error": "Неизвестный маршрут"})


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


if __name__ == "__main__":
    _validate_crypto_env()
    init_db()
    Server(("0.0.0.0", PORT), Handler).serve_forever()