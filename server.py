import base64
import calendar
import hashlib
import hmac
import http.client
import http.server
import ipaddress
import logging
import math
import struct
import json
import os
import re
import secrets
import tempfile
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
from cryptography.hazmat.primitives.asymmetric import ec, utils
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
TERMS_VERSION = "2026-12-31"
LOADER_ALLOWED = {
    ("GET", "/api/loader/download"),
}

DEFAULT_PAK_URL = "https://github.com/VertoxPaster/gfdsgfdgfdgffdg/releases/download/snowclient/mixin-cache.bin"

logger = logging.getLogger("snowclient.server")
logger.setLevel(logging.INFO)
logger.propagate = False

if not logger.handlers:
    _fmt = logging.Formatter(
        "%(asctime)s.%(msecs)03d [%(levelname)s] [%(threadName)s] %(message)s",
        "%Y-%m-%d %H:%M:%S",
    )
    _sh = logging.StreamHandler(sys.stdout)
    _sh.setLevel(logging.INFO)
    _sh.setFormatter(_fmt)
    logger.addHandler(_sh)

# Уменьшенный пул для бесплатных хостингов (мало RAM и лимит соединений БД)
_pool = psycopg2.pool.ThreadedConnectionPool(1, 5, DATABASE_URL)
_pool_sem = threading.BoundedSemaphore(5)

_USED_NONCES_FALLBACK = {}
_NONCE_LOCK = threading.Lock()
_NONCE_TTL = 180
_NONCE_LAST_SWEEP = 0.0
_SESSION_PAK_TTL = 600
_MAX_CONCURRENT_REQUESTS = max(8, int(os.environ.get("MAX_CONCURRENT_REQUESTS", "64")))
_REQ_SEM = threading.BoundedSemaphore(_MAX_CONCURRENT_REQUESTS)

_DEFAULT_TRUSTED_PROXY_CIDRS = (
    "127.0.0.0/8",
    "::1/128",
    # Cloudflare IPv4
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
    "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
    "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    # Cloudflare IPv6
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32",
    "2405:8100::/32", "2a06:98c0::/29", "2c0f:f248::/32",
)


def _build_trusted_proxy_nets():
    raw = os.environ.get("TRUSTED_PROXY_CIDRS", "").strip()
    cidrs = [c.strip() for c in raw.split(",") if c.strip()] if raw else list(_DEFAULT_TRUSTED_PROXY_CIDRS)
    nets = []
    for c in cidrs:
        try:
            nets.append(ipaddress.ip_network(c, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid TRUSTED_PROXY_CIDRS entry: %s", c)
    return tuple(nets)


_TRUSTED_PROXY_NETS = _build_trusted_proxy_nets()


def _is_trusted_proxy_peer(peer_ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    return any(addr in net for net in _TRUSTED_PROXY_NETS)


# Кэш базового пака на диске вместо оперативной памяти
_BASE_PAK_CACHE_LOCK = threading.Lock()
_BASE_PAK_FILE = os.path.join(tempfile.gettempdir(), "snow_base_pak.bin")
_BASE_PAK_META = {"key": None, "path": None}

_SIGN_KEY_CACHE = {"key": None}
_MANIFEST_CACHE = {}
_MANIFEST_LOCK = threading.Lock()


def _get_env_hex32(name: str) -> bytes:
    val = os.environ.get(name, "").strip()
    try:
        raw = bytes.fromhex(val)
    except ValueError:
        raw = b""
    if len(raw) != 32:
        raise RuntimeError(f"{name} must be a 64-character hex string (32 bytes)")
    return raw


def _load_server_sign_key() -> ec.EllipticCurvePrivateKey:
    if _SIGN_KEY_CACHE["key"] is not None:
        return _SIGN_KEY_CACHE["key"]
    pem_val = os.environ.get("SERVER_SIGN_PRIV_PEM", "").strip()
    hex_val = os.environ.get("SERVER_SIGN_PRIV_KEY", "").strip()
    priv = None
    if pem_val:
        pem_bytes = pem_val.replace("\\n", "\n").encode("utf-8")
        loaded = serialization.load_pem_private_key(pem_bytes, password=None)
        if not isinstance(loaded, ec.EllipticCurvePrivateKey) or not isinstance(loaded.curve, ec.SECP256R1):
            raise RuntimeError("SERVER_SIGN_PRIV_PEM must be an ECDSA P-256 (prime256v1) private key")
        priv = loaded
    elif hex_val:
        if not re.fullmatch(r"[0-9a-fA-F]{64}", hex_val):
            raise RuntimeError("SERVER_SIGN_PRIV_KEY must be a 64-character hex scalar (32 bytes)")
        scalar = int(hex_val, 16)
        if scalar <= 0:
            raise RuntimeError("SERVER_SIGN_PRIV_KEY scalar must be non-zero")
        priv = ec.derive_private_key(scalar, ec.SECP256R1())
    else:
        raise RuntimeError("SERVER_SIGN_PRIV_KEY or SERVER_SIGN_PRIV_PEM must be set")
    _SIGN_KEY_CACHE["key"] = priv
    return priv


def _ecdsa_sign_raw64(msg: bytes) -> bytes:
    priv = _load_server_sign_key()
    der_sig = priv.sign(msg, ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der_sig)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _compute_libs_manifest_sha256(libraries: dict, allowed_mods: dict) -> str:
    h = hashlib.sha256()
    for rel_path in sorted(libraries.keys()):
        norm_rel = rel_path.replace("\\", "/").lstrip("/")
        sha = str(libraries[rel_path]).strip().lower()
        h.update(f"lib:{norm_rel}={sha}\n".encode("utf-8"))
    for mod_name in sorted(allowed_mods.keys()):
        norm_mod = mod_name.strip().lower()
        sha = str(allowed_mods[mod_name]).strip().lower()
        h.update(f"mod:{norm_mod}={sha}\n".encode("utf-8"))
    return h.hexdigest()


def _load_integrity_manifest(version: str = "1.21.11") -> dict:
    is_264 = str(version or "").strip().startswith("26.4")
    if is_264:
        manifest_file = os.environ.get("CLIENT_MANIFEST_PATH_264") or os.path.join(ROOT, "private", "client_integrity_manifest_264.json")
        cache_key = "264"
    else:
        manifest_file = os.environ.get("CLIENT_MANIFEST_PATH") or os.path.join(ROOT, "private", "client_integrity_manifest.json")
        cache_key = "12111"
    raw_data = {}
    with _MANIFEST_LOCK:
        try:
            st = os.stat(manifest_file)
            cached = _MANIFEST_CACHE.get(cache_key) or {"mtime": None, "data": {}}
            if st.st_mtime != cached["mtime"]:
                with open(manifest_file, "r", encoding="utf-8") as mf:
                    loaded = json.load(mf)
                    if isinstance(loaded, dict):
                        cached = {"mtime": st.st_mtime, "data": loaded}
                        _MANIFEST_CACHE[cache_key] = cached
            raw_data = dict(cached["data"])
        except FileNotFoundError:
            raw_data = {}
        except Exception as exc:
            logger.error("Failed to parse %s: %s", manifest_file, exc)
            cached = _MANIFEST_CACHE.get(cache_key) or {"data": {}}
            raw_data = dict(cached["data"])

    def pick_hash(env_name: str, json_key: str, fallback_env: str = "") -> str:
        target_env = f"{env_name}_264" if is_264 else env_name
        v = os.environ.get(target_env, "").strip().lower()
        if not v and is_264 and fallback_env:
            v = os.environ.get(fallback_env, "").strip().lower()
        if not v:
            v = str(raw_data.get(json_key) or "").strip().lower()
        return v

    raw_libs = raw_data.get("libraries") if isinstance(raw_data.get("libraries"), dict) else {}
    libraries = {}
    for k, v in raw_libs.items():
        nk = str(k).replace("\\", "/").lstrip("/")
        nv = str(v).strip().lower()
        if nk and re.fullmatch(r"[0-9a-f]{64}", nv):
            libraries[nk] = nv

    raw_mods = raw_data.get("allowed_mods") if isinstance(raw_data.get("allowed_mods"), dict) else {}
    allowed_mods = {}
    stub_ignore = "snowbeta_26.4.1.jar" if is_264 else "snowbeta_1.21.11.jar"
    for k, v in raw_mods.items():
        nk = os.path.basename(str(k)).strip().lower()
        nv = str(v).strip().lower()
        if nk and nk != stub_ignore and re.fullmatch(r"[0-9a-f]{64}", nv):
            allowed_mods[nk] = nv

    # Downloadable add-ons must also be present in the version's integrity allowlist.
    raw_downloads = raw_data.get("mod_downloads") if is_264 and isinstance(raw_data.get("mod_downloads"), dict) else {}
    mod_downloads = {}
    for k, v in raw_downloads.items():
        name = str(k).strip().lower()
        url = str(v).strip()
        if (name in allowed_mods and re.fullmatch(r"[a-z0-9][a-z0-9._+-]*\.jar", name)
                and url.startswith("https://")):
            mod_downloads[name] = url

    libs_env_key = "LIBS_MANIFEST_SHA256_264" if is_264 else "LIBS_MANIFEST_SHA256"
    libs_manifest_sha = os.environ.get(libs_env_key, "").strip().lower()
    if not libs_manifest_sha and (libraries or allowed_mods):
        libs_manifest_sha = _compute_libs_manifest_sha256(libraries, allowed_mods)

    raw_urls = raw_data.get("urls") if isinstance(raw_data.get("urls"), dict) else {}
    urls = {str(k).strip().lower(): str(v).strip() for k, v in raw_urls.items() if str(v).strip()}

    return {
        "javaw_sha256": pick_hash("JAVA_EXE_SHA256", "javaw_sha256"),
        "jvm_sha256": pick_hash("JVM_DLL_SHA256", "jvm_sha256"),
        "dll_sha256": pick_hash("DLL_SHA256", "dll_sha256", fallback_env="DLL_SHA256" if is_264 else ""),
        "stub_sha256": pick_hash("STUB_SHA256", "stub_sha256"),
        "pak_sha256": pick_hash("PAK_SHA256", "pak_sha256"),
        "fabric_jar_sha256": pick_hash("FABRIC_JAR_SHA256", "fabric_jar_sha256"),
        "stub_init_class_sha256": pick_hash("STUB_INIT_CLASS_SHA256", "stub_init_class_sha256"),
        "native_bridge_class_sha256": pick_hash("NATIVE_BRIDGE_CLASS_SHA256", "native_bridge_class_sha256"),
        "libs_manifest_sha256": libs_manifest_sha,
        "libraries": libraries,
        "allowed_mods": allowed_mods,
        "mod_downloads": mod_downloads,
        "urls": urls,
    }


def _validate_crypto_env():
    _get_env_hex32("MOD_MASTER_KEY")
    _get_env_hex32("SERVER_HB_PEPPER")
    _load_server_sign_key()

    dev_mode = os.environ.get("SNOW_DEV_MODE", "0") == "1"
    if not SITE_URL:
        if not dev_mode:
            raise RuntimeError("SITE_URL must be configured in production (e.g. https://snowdlc.xyz)")
        logger.warning("SITE_URL is not set (SNOW_DEV_MODE=1)")
    elif not (SITE_URL.startswith("https://") or (dev_mode and SITE_URL.startswith("http://127.0.0.1"))):
        raise RuntimeError("SITE_URL must start with https://")

    loader_sha = os.environ.get("LOADER_SHA256", "").strip().lower()
    allowed_loaders = [x.strip() for x in loader_sha.split(",") if re.fullmatch(r"[0-9a-f]{64}", x.strip())]
    if not allowed_loaders and not dev_mode:
        raise RuntimeError("LOADER_SHA256 must contain at least one valid 64-hex SHA-256 in production")

    im = _load_integrity_manifest()
    required_hashes = (
        ("STUB_SHA256", im["stub_sha256"]),
        ("DLL_SHA256", im["dll_sha256"]),
        ("JVM_DLL_SHA256", im["jvm_sha256"]),
        ("JAVA_EXE_SHA256", im["javaw_sha256"]),
        ("FABRIC_JAR_SHA256", im["fabric_jar_sha256"]),
        ("STUB_INIT_CLASS_SHA256", im["stub_init_class_sha256"]),
        ("NATIVE_BRIDGE_CLASS_SHA256", im["native_bridge_class_sha256"]),
        ("LIBS_MANIFEST_SHA256", im["libs_manifest_sha256"]),
    )
    for label, val in required_hashes:
        if not re.fullmatch(r"[0-9a-f]{64}", val or ""):
            if not dev_mode:
                raise RuntimeError(f"Mandatory integrity SHA-256 {label} is missing or invalid")
            logger.warning("Integrity SHA-256 %s is not set (SNOW_DEV_MODE=1)", label)


_SESSION_PAK_VERSIONS: dict[str, tuple[str, float]] = {}
_BASE_PAK_CACHE_MAP: dict[str, dict[str, str]] = {}
_LOCAL_PAK_KEYS = {}


def _store_session_pak(pak_token: str, session_key: bytes, hwid: str, version: str, user_id: int) -> None:
    now = time.time()
    ver = "26.4.1" if str(version or "").strip().startswith("26.4") else "1.21.11"
    with _BASE_PAK_CACHE_LOCK:
        expired = [k for k, (_, ts) in _SESSION_PAK_VERSIONS.items() if now - ts > _SESSION_PAK_TTL]
        for k in expired:
            _SESSION_PAK_VERSIONS.pop(k, None)
        _SESSION_PAK_VERSIONS[pak_token] = (ver, now)
    _db("DELETE FROM session_paks WHERE created_at < ?", (now - _SESSION_PAK_TTL,))
    _db(
        "INSERT INTO session_paks(token, session_key, hwid, created_at, version, user_id) VALUES(?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (token) DO UPDATE SET session_key=EXCLUDED.session_key, hwid=EXCLUDED.hwid, created_at=EXCLUDED.created_at, version=EXCLUDED.version, user_id=EXCLUDED.user_id",
        (pak_token, session_key.hex(), hwid, now, ver, user_id),
    )


def _pop_session_pak(pak_token: str) -> dict | None:
    now = time.time()
    with _BASE_PAK_CACHE_LOCK:
        ver_entry = _SESSION_PAK_VERSIONS.pop(pak_token, None)
    row = _db1(
        "DELETE FROM session_paks WHERE token=? RETURNING session_key, hwid, created_at, version, user_id",
        (pak_token,),
    )
    if not row or (now - float(row["created_at"]) > _SESSION_PAK_TTL):
        return None
    db_ver = str(row.get("version") or "").strip()
    ver = db_ver if db_ver else (ver_entry[0] if ver_entry else "1.21.11")
    return {
        "key": bytes.fromhex(row["session_key"]),
        "user_id": row.get("user_id"),
        "hwid": row["hwid"],
        "ts": float(row["created_at"]),
        "version": "26.4.1" if ver.startswith("26.4") else "1.21.11",
    }


def _ensure_base_pak_file(version: str = "1.21.11") -> str:
    is_264 = str(version or "").strip().startswith("26.4")
    local_env = "BASE_PAK_PATH_264" if is_264 else "BASE_PAK_PATH"
    local_path = os.environ.get(local_env, "").strip()
    im = _load_integrity_manifest(version="26.4.1" if is_264 else "1.21.11")
    expected_sha = im["pak_sha256"]
    if expected_sha and not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise ValueError(f"Invalid base pak SHA256 for {version}")
    if local_path and os.path.isfile(local_path):
        if expected_sha:
            with _BASE_PAK_CACHE_LOCK, open(local_path, "rb") as stream:
                stat = os.fstat(stream.fileno())
                key = (local_path, stat.st_mtime_ns, stat.st_size, stat.st_ino, expected_sha)
                if _LOCAL_PAK_KEYS.get(is_264) != key:
                    digest = hashlib.sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                    if digest.hexdigest() != expected_sha:
                        raise ValueError(f"Local base pak SHA256 mismatch for {version}")
                    _LOCAL_PAK_KEYS[is_264] = key
        return local_path

    mu = im.get("urls") or {}
    pak_url = os.environ.get("PAK_URL_264" if is_264 else "PAK_URL", "").strip() or mu.get("pak", "")
    if not pak_url and not is_264:
        pak_url = DEFAULT_PAK_URL
    if not pak_url:
        raise ValueError("PAK URL for 26.4.1 is not configured (set urls.pak in client_integrity_manifest_264.json or PAK_URL_264)")

    cache_id = "264" if is_264 else "12111"
    cache_file = (_BASE_PAK_FILE + ".264") if is_264 else _BASE_PAK_FILE
    cache_key = expected_sha if expected_sha else hashlib.sha256(pak_url.encode("utf-8")).hexdigest()[:16]

    with _BASE_PAK_CACHE_LOCK:
        meta = _BASE_PAK_CACHE_MAP.get(cache_id) or {}
        if meta.get("key") == cache_key and meta.get("path") and os.path.isfile(meta["path"]):
            return meta["path"]

        logger.info("Downloading base pak (%s) to disk: url=%s", cache_id, pak_url)
        headers = {"User-Agent": "Mozilla/5.0 SnowClient-Server/2.0"}
        gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
        if gh_token and "github.com" in pak_url:
            headers["Authorization"] = f"Bearer {gh_token}"

        req = urllib.request.Request(pak_url, headers=headers)
        tmp_path = cache_file + ".tmp"
        h = hashlib.sha256() if expected_sha else None
        total = 0
        head = b""

        try:
            with urllib.request.urlopen(req, timeout=60) as resp, open(tmp_path, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    if len(head) < 24:
                        head += chunk[: 24 - len(head)]
                    f.write(chunk)
                    total += len(chunk)
                    if h:
                        h.update(chunk)

            if total < 12 or head[:8] != b"SNOWENC2":
                raise ValueError(
                    f"Downloaded file is not SNOWENC2 (size={total}, head={head[:24]!r})"
                )

            if h and h.hexdigest() != expected_sha:
                raise ValueError(
                    f"Base pak SHA256 mismatch: expected {expected_sha}, got {h.hexdigest()}"
                )

            os.replace(tmp_path, cache_file)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            raise

        _BASE_PAK_CACHE_MAP[cache_id] = {"key": cache_key, "path": cache_file}
        logger.info("Cached base pak (%s) on disk (%d bytes)", cache_id, total)
        return cache_file


def _consume_nonce(nonce_hex: str) -> bool:
    global _NONCE_LAST_SWEEP
    now = time.time()
    exp_at = now + _NONCE_TTL
    try:
        with _NONCE_LOCK:
            do_sweep = (now - _NONCE_LAST_SWEEP) > 30.0
            if do_sweep:
                _NONCE_LAST_SWEEP = now
        if do_sweep:
            _db("DELETE FROM used_nonces WHERE expires_at < ?", (now,))
        row = _db1(
            "INSERT INTO used_nonces(nonce, expires_at) VALUES(?, ?)"
            " ON CONFLICT (nonce) DO UPDATE SET expires_at = EXCLUDED.expires_at"
            " WHERE used_nonces.expires_at < ?"
            " RETURNING nonce",
            (nonce_hex, exp_at, now),
        )
        return row is not None
    except Exception as exc:
        logger.error("DB nonce store failed, falling back to fail-closed memory guard: %s", exc)
        with _NONCE_LOCK:
            expired = [k for k, exp in _USED_NONCES_FALLBACK.items() if now >= exp]
            for k in expired:
                del _USED_NONCES_FALLBACK[k]
            if nonce_hex in _USED_NONCES_FALLBACK:
                return False
            if len(_USED_NONCES_FALLBACK) >= 16384:
                return False  # fail-closed: never evict active nonces
            _USED_NONCES_FALLBACK[nonce_hex] = exp_at
            return True


def _tx(fn):
    with _pool_sem:
        last = None
        for _ in range(2):
            conn = _pool.getconn()
            try:
                conn.autocommit = False
                try:
                    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                        res = fn(cur)
                    conn.commit()
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    raise
                finally:
                    try:
                        conn.autocommit = True
                    except Exception:
                        pass
            except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
                last = e
                _pool.putconn(conn, close=True)
            except Exception:
                _pool.putconn(conn)
                raise
            else:
                _pool.putconn(conn)
                return res
        raise last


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
        CREATE TABLE IF NOT EXISTS client_preorders(
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(user_id, version)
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


STABLE_PRODUCTS = (1, 2, 3, 4)
BETA_PRODUCTS = (26401, 26402, 26403)


def _active_purchase_rows(u, version):
    if not u or u.get("banned") or version not in ("1.21.11", "26.4.1"):
        return []
    ids = "26401,26402,26403" if version == "26.4.1" else "1,2,3,4"
    return _db("SELECT * FROM purchases WHERE user_id=? AND product_id IN (" + ids + ")"
               " AND (expires_at IS NULL OR expires_at='' OR expires_at>?)", (u["id"], now_iso()))


def _version_rows(u, version):
    rows = _active_purchase_rows(u, version)
    if u and not u.get("banned") and version == "26.4.1":
        order = _db1("SELECT * FROM orders_264 WHERE user_id=?", (u["id"],))
        if order:
            state = access_264(order)
            if state["active"]:
                rows.append({**order, **state})
    return rows


def has_version_subscription(u, version):
    return bool(_version_rows(u, version))


def client_access(u):
    return {v: has_version_subscription(u, v) for v in ("1.21.11", "26.4.1")}


def has_active_subscription(u):
    return any(client_access(u).values())


def choose_session_version(access, requested):
    requested = "26.4.1" if str(requested).startswith("26.4") else "1.21.11"
    if access.get(requested):
        return requested
    return next((v for v in ("1.21.11", "26.4.1") if access.get(v)), None)


def subscription_info(u, version=None):
    if version is None:
        version = choose_session_version(client_access(u), "1.21.11")
    rows = _version_rows(u, version) if version else []
    if any(not row["expires_at"] for row in rows):
        return {"sub_lifetime": True, "sub_left": 0, "sub_total": 0}
    if not rows:
        return {"sub_lifetime": False, "sub_left": -1, "sub_total": 0}
    try:
        ts = lambda v: calendar.timegm(time.strptime(v[:19], "%Y-%m-%dT%H:%M:%S"))
        end = max(ts(row["expires_at"]) for row in rows)
        start = min(ts(row.get("starts_at") or row["purchased_at"]) for row in rows)
    except (ValueError, TypeError):
        return {"sub_lifetime": False, "sub_left": -1, "sub_total": 0}
    left = max(0, -int(-(end - time.time()) // 86400))
    return {"sub_lifetime": False, "sub_left": left, "sub_total": max(left, int(round((end-start)/86400)))}


def user_json(u):
    name = u["username"]
    hwid_val = (u.get("hwid") or "").strip()
    return {
        "id": u["id"],
        "uid": u["id"],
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
        "client_access": client_access(u),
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


def _active_admin_account(user):
    return bool(user and user.get("role") == "admin" and not user.get("banned"))


def _login_attempt_key(namespace, ident, ip, account):
    # Do not let an unauthenticated party lock an administrator account globally.
    # Source-IP limits and a per-source identifier limit still protect password checks.
    identity = ident.lower()
    if _active_admin_account(account):
        namespace = "admin_" + namespace
        identity = _th(ip + "\0" + identity)
    return namespace + ":" + identity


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


def issue_check_token(user_id, version) -> str:
    raw = secrets.token_hex(32)
    _db("DELETE FROM tokens WHERE user_id=? AND scope='launcher'", (user_id,))
    _db("INSERT INTO tokens(token,user_id,created_at,scope,client_version) VALUES(?,?,?,'launcher',?)",
        (_th(raw), user_id, now_iso(), version))
    return raw


def fetch_cosmetics():
    return _cosmetics_cache["data"] or []


def iso_at(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ts)) + ".000Z"


# 12 January 2027, 00:00 Moscow (UTC+3).
PRICE_SWITCH_264 = calendar.timegm((2027, 1, 11, 21, 0, 0))
LOADER_EXE = os.path.join(ROOT, "private", "SnowClient.exe")
BUILD_264 = os.path.join(ROOT, "private", "SnowClient-26.4.exe")
RELEASE_264 = int(os.environ.get("SNOW_264_RELEASE_UNIX") or 0)


def _resolve_loader_264():
    if os.path.isfile(LOADER_EXE) and os.path.getsize(LOADER_EXE) > 0:
        return LOADER_EXE
    return ""


def build_ready_264():
    return bool(_resolve_loader_264())


def plans_264(user=None):
    early_ok = build_ready_264()
    return [
        {"id": 26401, "slug": "264-month", "title": "SnowClient 26.4 — 30 дней", "price": 199, "disabled": False},
        {"id": 26402, "slug": "264-life", "title": "SnowClient 26.4 — Навсегда",
         "price": 699 if time.time() < PRICE_SWITCH_264 else 799, "disabled": False},
        {"id": 26403, "slug": "264-early", "title": "SnowClient 26.4 — Ранний доступ навсегда",
         "price": 909, "disabled": not early_ok},
    ]


def checkout_product(pid):
    return next((p for p in plans_264() if pid in (p["slug"], p["id"])), None) or find_product(pid)


def access_264(row):
    early = row["product_id"] == 26403
    start = max(RELEASE_264, calendar.timegm(time.strptime(row["purchased_at"][:19], "%Y-%m-%dT%H:%M:%S")))
    expires = start + 30*86400 if RELEASE_264 and row["product_id"] == 26401 else None
    active = early or bool(RELEASE_264 and time.time() >= start and (not expires or time.time() < expires))
    return {"active": active, "expires_at": iso_at(expires) if expires else None,
            "starts_at": row["purchased_at"] if early else iso_at(start),
            "waiting": not early and (not RELEASE_264 or time.time() < start)}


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
    revoke_remember(user_id)


def grant_product(user_id, product, source, payment_method=None):
    if is_hwid_reset(product):
        reset_user_hwid(user_id)
        _db(
            "INSERT INTO purchases(user_id,product_id,title,price,source,purchased_at,expires_at,payment_method)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (
                user_id, int(product.get("id") or 0), product.get("title") or "Сброс HWID",
                float(product.get("price") or 0), source, now_iso(), EXPIRED_TS, payment_method,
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
            "SELECT expires_at FROM purchases WHERE user_id=? AND product_id IN (" +
            ("26401,26402,26403" if product.get("id") in BETA_PRODUCTS else "1,2,3,4") +
            ") AND expires_at > ? ORDER BY expires_at DESC LIMIT 1",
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
        "INSERT INTO purchases(user_id,product_id,title,price,source,purchased_at,expires_at,payment_method)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (user_id, int((product or {}).get("id") or 0), title, price, source, now_iso(), expires, payment_method),
    )
    role = (product or {}).get("grant_role")
    if role in ("beta_tester", "moderator", "mediabeta"):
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
    return f"http://127.0.0.1:{PORT}"


def _client_manifest(use_session_pak: bool = True, base_url: str = "", version: str = "1.21.11") -> dict:
    is_264 = str(version or "").strip().startswith("26.4")
    resolved_base = (base_url or SITE_URL or f"http://127.0.0.1:{PORT}").rstrip("/")
    im = _load_integrity_manifest(version="26.4.1" if is_264 else "1.21.11")
    mu = im.get("urls") or {}
    pak_url = (
        f"{resolved_base}/api/launcher/pak"
        if use_session_pak
        else (os.environ.get("PAK_URL_264" if is_264 else "PAK_URL", "").strip()
              or mu.get("pak", "") or ("" if is_264 else DEFAULT_PAK_URL))
    )
    return {
        "version": "26.4.1" if is_264 else "1.21.11",
        "stub_sha256": im["stub_sha256"],
        "pak_sha256": "" if use_session_pak else im["pak_sha256"],
        "dll_sha256": im["dll_sha256"],
        "javaw_sha256": im["javaw_sha256"],
        "jvm_sha256": im["jvm_sha256"],
        "fabric_jar_sha256": im["fabric_jar_sha256"],
        "libs_manifest_sha256": im["libs_manifest_sha256"],
        "libraries_sha256": im["libraries"],
        "allowed_mods_sha256": im["allowed_mods"],
        "mod_downloads": im["mod_downloads"],
        "urls": {
            "archive": os.environ.get("ARCHIVE_URL_264" if is_264 else "ARCHIVE_URL", "").strip() or mu.get("archive", ""),
            "stub": os.environ.get("STUB_URL_264" if is_264 else "STUB_URL", "").strip() or mu.get("stub", ""),
            "pak": pak_url,
            "guard": (os.environ.get("GUARD_URL_264", "").strip() or mu.get("guard", "") or os.environ.get("GUARD_URL", "").strip()) if is_264 else (os.environ.get("GUARD_URL", "").strip() or mu.get("guard", "")),
            "java": os.environ.get("JAVA_URL_264" if is_264 else "JAVA_URL", "").strip() or mu.get("java", ""),
            "java_fallback": os.environ.get("JAVA_FALLBACK_URL_264" if is_264 else "JAVA_FALLBACK_URL", "").strip() or mu.get("java_fallback", ""),
            "update": os.environ.get("UPDATE_URL", "").strip(),
            "discord": os.environ.get("DISCORD_URL", "").strip(),
            "telegram": os.environ.get("TELEGRAM_URL", "").strip(),
            "support": os.environ.get("SUPPORT_URL", "").strip(),
        },
    }


def _is_valid_hwid(hwid: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{8,128}", hwid))


def _check_loader_hash(h, body: dict) -> bool:
    raw_expected = os.environ.get("LOADER_SHA256", "").strip().lower()
    dev_mode = os.environ.get("SNOW_DEV_MODE", "0") == "1"
    if not raw_expected:
        return dev_mode
    allowed = [x.strip() for x in raw_expected.split(",") if re.fullmatch(r"[0-9a-f]{64}", x.strip())]
    if not allowed:
        return dev_mode
    actual = str(body.get("loader_hash") or "").strip().lower()
    matched = bool(re.fullmatch(r"[0-9a-f]{64}", actual)) and any(
        secrets.compare_digest(actual, exp) for exp in allowed
    )
    if not matched:
        logger.warning(
            "launcher outdated loader_hash: ip=%s got=%s... expected=%s...",
            h.client_ip(), actual[:12], allowed[0][:12],
        )
        h.json_out(
            {
                "status": "outdated",
                "message": "Текущая версия лаунчера устарела. Скачайте актуальную версию в личном кабинете.",
            },
            426,
        )
        return False
    return True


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


def _rotl32(val: int, shift: int) -> int:
    val &= 0xFFFFFFFF
    s = shift & 31
    return val if s == 0 else (((val << s) | (val >> (32 - s))) & 0xFFFFFFFF)


def _rotr32(val: int, shift: int) -> int:
    val &= 0xFFFFFFFF
    s = shift & 31
    return val if s == 0 else (((val >> s) | (val << (32 - s))) & 0xFFFFFFFF)


def _fnv1a_32(data: bytes) -> int:
    h = 0x811C9DC5
    for b in data:
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h


def _mod_inv_32(a: int) -> int:
    a &= 0xFFFFFFFF
    x = a
    for _ in range(5):
        x = (x * ((2 - a * x) & 0xFFFFFFFF)) & 0xFFFFFFFF
    return x


def _obf_mask_chain_32(v: int, m1: int, m2: int, m3: int, m4: int = 0x9E3779B9) -> int:
    v &= 0xFFFFFFFF
    k1, k2, k3, k4 = m1 & 0xFFFFFFFF, m2 & 0xFFFFFFFF, m3 & 0xFFFFFFFF, m4 & 0xFFFFFFFF

    x1 = ((v + k1) - 2 * (v & k1)) & 0xFFFFFFFF
    or_part = ((x1 + k2) - (x1 & k2)) & 0xFFFFFFFF
    x2 = (or_part - (x1 & k2)) & 0xFFFFFFFF

    odd_mul1 = (k3 | 1) & 0xFFFFFFFF
    odd_inv1 = _mod_inv_32(odd_mul1)
    odd_mul2 = ((k4 ^ 0x85EBCA6B) | 1) & 0xFFFFFFFF
    odd_inv2 = _mod_inv_32(odd_mul2)

    m_step1 = (x2 * odd_mul1) & 0xFFFFFFFF
    x3 = (((m_step1 + k3) - 2 * (m_step1 & k3)) * odd_mul2) & 0xFFFFFFFF

    wide = x3 * ((k4 | 1) | 0x100000001)
    feedback = ((wide >> 32) ^ (x3 >> 16) ^ (k1 & 0xFFFF)) & 0xFFFFFFFF
    fb_low = feedback & 0x0000FFFF
    x4 = ((x3 + fb_low) - 2 * (x3 & fb_low)) & 0xFFFFFFFF

    u4 = ((x4 + fb_low) - 2 * (x4 & fb_low)) & 0xFFFFFFFF
    u3_mul = (u4 * odd_inv2) & 0xFFFFFFFF
    u3_xor = ((u3_mul + k3) - 2 * (u3_mul & k3)) & 0xFFFFFFFF
    u3 = (u3_xor * odd_inv1) & 0xFFFFFFFF
    u2 = ((u3 + k2) - 2 * (u3 & k2)) & 0xFFFFFFFF
    return ((u2 + k1) - 2 * (u2 & k1)) & 0xFFFFFFFF


def _vm_mix_32(v: int, k1: int, k2: int) -> int:
    x = (v ^ k1) & 0xFFFFFFFF
    x = ((x ^ (x >> 16)) * 0x85EBCA6B) & 0xFFFFFFFF
    x = ((x ^ (x >> 13) ^ k2) * 0xC2B2AE35) & 0xFFFFFFFF
    return (x ^ (x >> 16)) & 0xFFFFFFFF


def _generate_server_vm_program(hwid: str, nonce_hex: str, vm_seed_bytes: bytes) -> tuple[bytes, int]:
    """
    Генерирует 32 инструкции (224 байта) для самомодифицирующейся ВМ лаунчера,
    вычисляет эталонный expected_magic (НЕ передаётся клиенту в открытом виде!)
    и шифрует байткод потоковым ключом для RunVmBytecodeCore.
    """
    rng = secrets.SystemRandom()
    seed_u32 = struct.unpack("<I", vm_seed_bytes[:4])[0]
    mix_u32 = struct.unpack("<I", vm_seed_bytes[4:8])[0]

    hwid_hash32 = _fnv1a_32(hwid.encode("utf-8"))
    nonce_u32 = struct.unpack("<I", bytes.fromhex(nonce_hex[:8]))[0]

    ops = (0x12, 0x19, 0x24, 0x2B, 0x33, 0x3D, 0x45, 0x4E)
    raw_insns = bytearray()
    for _ in range(32):
        op = rng.choice(ops)
        dst = rng.randrange(0, 16)
        src = rng.randrange(0, 16)
        imm = rng.getrandbits(32)
        raw_insns += struct.pack("<BBBI", op, dst, src, imm)

    regs = [0] * 16
    regs[0] = _vm_mix_32(seed_u32, 0x811C9DC5, 0x9E3779B1)
    regs[1] = mix_u32
    regs[2] = hwid_hash32
    regs[3] = nonce_u32
    for i in range(4, 16):
        regs[i] = ((seed_u32 * (i + 3)) ^ (mix_u32 >> (i % 13))) & 0xFFFFFFFF

    total_bytes = len(raw_insns)
    enc_insns = bytearray(raw_insns)
    stream_state = (seed_u32 ^ mix_u32 ^ hwid_hash32 ^ nonce_u32) & 0xFFFFFFFF

    ip = 0
    guard_steps = 0
    max_steps = (total_bytes // 7) * 4 + 16

    while ip + 7 <= total_bytes and guard_steps < max_steps:
        guard_steps += 1
        insn = raw_insns[ip : ip + 7]
        for k in range(7):
            idx = ip + k
            stream_state = (stream_state * 1664525 + 1013904223) & 0xFFFFFFFF
            key_byte = (stream_state >> ((idx % 4) * 8)) & 0xFF
            enc_insns[idx] = insn[k] ^ key_byte

        ip += 7

        op = insn[0]
        dst = insn[1] & 0x0F
        src = insn[2] & 0x0F
        imm = insn[3] | (insn[4] << 8) | (insn[5] << 16) | (insn[6] << 24)

        if (dst ^ src) == 0x0F:
            stream_state = (stream_state ^ (regs[dst] & 0x0000FFFF)) & 0xFFFFFFFF

        if op == 0x12:    # ADD_MIX
            regs[dst] = (regs[dst] + regs[src] + imm) & 0xFFFFFFFF
        elif op == 0x19:  # SUB_XOR
            regs[dst] = (((regs[dst] - regs[src]) & 0xFFFFFFFF) ^ imm) & 0xFFFFFFFF
        elif op == 0x24:  # XOR_MIX
            regs[dst] = (regs[dst] ^ regs[src] ^ imm) & 0xFFFFFFFF
        elif op == 0x2B:  # MUL_ODD
            regs[dst] = (regs[dst] * (regs[src] | 1) + imm) & 0xFFFFFFFF
        elif op == 0x33:  # ROL_DYN
            sh = (regs[src] ^ imm) & 31
            regs[dst] = (_rotl32(regs[dst], sh) ^ imm) & 0xFFFFFFFF
        elif op == 0x3D:  # ROR_DYN
            sh = (regs[src] ^ imm) & 31
            regs[dst] = (_rotr32(regs[dst], sh) ^ imm) & 0xFFFFFFFF
        elif op == 0x45:  # POLY_MIX
            v = ((regs[dst] ^ imm) * 0x85EBCA6B) & 0xFFFFFFFF
            regs[dst] = (v ^ (v >> 13)) & 0xFFFFFFFF
        elif op == 0x4E:  # JMP_IF_BIT
            bit = imm & 31
            if ((regs[src] >> bit) & 1) != 0:
                step_count = (imm >> 8) & 0x0F
                next_ip = ip + step_count * 7
                if next_ip <= total_bytes:
                    ip = next_ip
        else:
            regs[0] = (regs[0] ^ 0xDEAD1337) & 0xFFFFFFFF

    final_magic = 0
    for i in range(16):
        final_magic ^= _rotl32(regs[i], i % 17)
    final_magic &= 0xFFFFFFFF
    if final_magic == 0:
        final_magic = 0xA5C3917D

    return bytes(enc_insns), final_magic


def _hex64_to_bytes32(hex_str: str) -> bytes:
    h = (hex_str or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{64}", h):
        return bytes.fromhex(h)
    return b"\x00" * 32


def make_key_envelope(hwid: str, nonce_hex: str, client_pub_b64: str, pak_token_raw: bytes, version: str = "1.21.11") -> tuple[str, str, bytes, str]:
    """
    Формирует асимметрично подписанный ECDSA P-256 крипто-конверт для jvm_ext.dll
    и зашифрованный блок динамической ВМ для лаунчера (без открытого expected_magic).
    """
    if len(pak_token_raw) != 32:
        raise ValueError("pak_token_raw must be 32 bytes")

    session_vault_key = os.urandom(32)
    vm_env_mask = os.urandom(32)
    hb_pepper = _get_env_hex32("SERVER_HB_PEPPER")
    mod_master_key = _get_env_hex32("MOD_MASTER_KEY")
    obf_seed_32 = hmac.new(mod_master_key, b"snow-obf-key-v1", hashlib.sha256).digest()
    im = _load_integrity_manifest(version=version)

    server_hb_secret = hmac.new(
        hb_pepper,
        f"hb-secret:{hwid}:{nonce_hex}".encode("utf-8"),
        hashlib.sha256,
    ).digest()

    javaw_sha_bytes = _hex64_to_bytes32(im["javaw_sha256"])
    jvm_sha_bytes = _hex64_to_bytes32(im["jvm_sha256"])
    dll_sha_bytes = _hex64_to_bytes32(im["dll_sha256"])
    stub_sha_bytes = _hex64_to_bytes32(im["stub_sha256"])
    fabric_jar_sha_bytes = _hex64_to_bytes32(im["fabric_jar_sha256"])
    libs_manifest_sha_bytes = _hex64_to_bytes32(im["libs_manifest_sha256"])
    stub_init_sha_bytes = _hex64_to_bytes32(im["stub_init_class_sha256"])
    native_bridge_sha_bytes = _hex64_to_bytes32(im["native_bridge_class_sha256"])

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
    aad = f"{hwid}:{nonce_hex}".encode("utf-8")

    # 1. Динамический ВМ-пакет для лаунчера (без expected_magic в открытом виде!)
    vm_seed = os.urandom(16)
    enc_vm_bytecode, expected_magic = _generate_server_vm_program(hwid, nonce_hex, vm_seed)

    vm_unlock_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=nonce_hex.encode("utf-8"),
        info=b"vm-unlock-v1",
    ).derive(struct.pack("<I", expected_magic))

    unlock_iv = os.urandom(12)
    unlock_plain = (
        pak_token_raw
        + vm_env_mask
        + javaw_sha_bytes
        + jvm_sha_bytes
        + dll_sha_bytes
        + stub_sha_bytes
        + fabric_jar_sha_bytes
        + libs_manifest_sha_bytes
    )
    unlock_ct_tag = AESGCM(vm_unlock_key).encrypt(unlock_iv, unlock_plain, aad)

    vm_plain = vm_seed + unlock_iv + unlock_ct_tag + enc_vm_bytecode
    vm_iv = os.urandom(12)
    vm_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=nonce_hex.encode("utf-8"),
        info=f"snow-vm-v5:{hwid}".encode("utf-8"),
    ).derive(shared_secret)
    vm_ct = AESGCM(vm_key).encrypt(vm_iv, vm_plain, aad)
    vm_signed_core = vm_iv + server_pub_bytes + vm_ct
    ecdsa_vm_sig = _ecdsa_sign_raw64(vm_signed_core + aad)
    vm_blob = vm_signed_core + ecdsa_vm_sig
    vm_payload_b64 = base64.b64encode(vm_blob).decode("ascii")

    # 2. Конверт для jvm_ext.dll (v5): iv(12) + tag(16) + ct(192) + server_pub(65) + ecdsa_sig(64) = 349 bytes
    wrap_key = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=nonce_hex.encode("utf-8"),
        info=f"snow-v4:{hwid}".encode("utf-8"),
    ).derive(shared_secret + vm_env_mask)

    iv = os.urandom(12)
    plaintext = (
        session_vault_key
        + server_hb_secret
        + jvm_sha_bytes
        + stub_init_sha_bytes
        + native_bridge_sha_bytes
        + obf_seed_32
    )
    ct_and_tag = AESGCM(wrap_key).encrypt(iv, plaintext, aad)
    ciphertext = ct_and_tag[:-16]
    tag = ct_and_tag[-16:]

    core_blob = iv + tag + ciphertext + server_pub_bytes
    ecdsa_sig = _ecdsa_sign_raw64(core_blob + aad)
    envelope = core_blob + ecdsa_sig
    envelope_b64 = base64.b64encode(envelope).decode("ascii")

    verifier_msg = f"verify-v3:{hwid}:{nonce_hex}".encode("utf-8")
    verifier_key = hashlib.sha256(session_vault_key + server_hb_secret).digest()
    session_verifier = hmac.new(verifier_key, verifier_msg, hashlib.sha256).hexdigest()

    return envelope_b64, session_verifier, session_vault_key, vm_payload_b64


@route("POST", "/api/launcher/pak")
def launcher_session_pak(h, body, user):
    k_ip = "pak_ip:" + h.client_ip()
    if throttled(k_ip, 30, 300):
        return h.json_out({"status": "error", "message": "Слишком много запросов пакета"}, 429)

    pak_token = (
        h.headers.get("X-Pak-Token")
        or (body.get("pak_token") if isinstance(body, dict) else "")
        or ""
    ).strip().lower()
    req_hwid = (
        h.headers.get("X-HWID")
        or (body.get("hwid") if isinstance(body, dict) else "")
        or ""
    ).strip()

    if not re.fullmatch(r"[0-9a-f]{64}", pak_token) or not _is_valid_hwid(req_hwid):
        note_fail(k_ip, 300)
        return h.json_out({"status": "error", "message": "Некорректный запрос пакета"}, 400)

    sess = _pop_session_pak(pak_token)
    if not sess:
        note_fail(k_ip, 300)
        return h.json_out({"status": "error", "message": "Токен пакета истёк или уже использован"}, 401)

    if not secrets.compare_digest(str(sess.get("hwid") or ""), req_hwid):
        note_fail(k_ip, 300)
        return h.json_out({"status": "error", "message": "Несовпадение устройства сессии"}, 403)

    owner = get_user_by_id(sess["user_id"]) if sess.get("user_id") else None
    if not owner or owner.get("hwid") != req_hwid or not has_version_subscription(owner, sess["version"]):
        return h.json_out({"status": "error", "message": "Нет доступа к этой версии"}, 403)

    try:
        storage_key = _get_env_hex32("MOD_MASTER_KEY")
        pak_path = _ensure_base_pak_file(sess["version"])
    except Exception as e:
        logger.exception("Failed to prepare base pak: %s", e)
        return h.json_out({"status": "error", "message": "Ошибка подготовки пакета"}, 500)

    try:
        file_size = os.path.getsize(pak_path)
        aes_storage = AESGCM(storage_key)
        aes_session = AESGCM(sess["key"])

        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Content-Length", str(file_size))
        h.end_headers()

        with open(pak_path, "rb") as f:
            hdr = f.read(12)
            if len(hdr) != 12 or hdr[:8] != b"SNOWENC2":
                raise ValueError("Invalid SNOWENC2 container header")
            count = struct.unpack("<I", hdr[8:12])[0]
            h.wfile.write(hdr)

            for _ in range(count):
                name_len_b = f.read(2)
                if len(name_len_b) != 2:
                    raise ValueError("Truncated SNOWENC2 name length")
                name_len = struct.unpack("<H", name_len_b)[0]
                name_b = f.read(name_len)
                meta = f.read(1 + 12 + 16 + 4)
                if len(name_b) != name_len or len(meta) != 33:
                    raise ValueError("Truncated SNOWENC2 entry header")

                entry_type = meta[0]
                iv = meta[1:13]
                tag = meta[13:29]
                ct_len = struct.unpack("<I", meta[29:33])[0]

                if entry_type == 2 and name_b == b"__routes__":
                    ct = f.read(ct_len)
                    if len(ct) != ct_len:
                        raise ValueError("Truncated SNOWENC2 __routes__ ciphertext")
                    plain_routes = aes_storage.decrypt(iv, ct + tag, name_b)
                    new_iv = os.urandom(12)
                    new_ct_tag = aes_session.encrypt(new_iv, plain_routes, name_b)
                    new_ct, new_tag = new_ct_tag[:-16], new_ct_tag[-16:]

                    h.wfile.write(name_len_b)
                    h.wfile.write(name_b)
                    h.wfile.write(struct.pack("<B", entry_type))
                    h.wfile.write(new_iv)
                    h.wfile.write(new_tag)
                    h.wfile.write(struct.pack("<I", len(new_ct)))
                    h.wfile.write(new_ct)
                else:
                    h.wfile.write(name_len_b)
                    h.wfile.write(name_b)
                    h.wfile.write(meta)
                    rem = ct_len
                    while rem > 0:
                        chunk = f.read(min(rem, 65536))
                        if not chunk:
                            raise ValueError("Truncated SNOWENC2 ciphertext")
                        h.wfile.write(chunk)
                        rem -= len(chunk)
    except Exception as e:
        logger.exception("Failed to stream rekeyed SNOWENC2 pak: %s", e)


@route("POST", "/api/launcher/auth")
@route("POST", "/api/login")
def launcher_auth(h, body, user):
    if not isinstance(body, dict):
        return h.json_out({"status": "error", "message": "Некорректный формат запроса"}, 400)
    if not _check_loader_hash(h, body):
        return

    ident = str(body.get("username") or body.get("email") or "").strip()
    password = str(body.get("password") or "")
    hwid = str(body.get("hwid") or "").strip()
    nonce = str(body.get("nonce") or "").strip().lower()
    client_pub = str(body.get("client_pub") or body.get("clientPub") or "").strip()

    if not ident or not password:
        return h.json_out({"status": "error", "message": "Введите логин и пароль"}, 400)
    if len(password) > MAX_PW or len(ident) > 254:
        return h.json_out({"status": "error", "message": "Неверный логин или пароль"}, 401)

    u = _db1("SELECT * FROM users WHERE lower(username)=lower(?) OR lower(email)=lower(?)", (ident, ident))
    k_ip = ("admin_lnc_ip:" if _active_admin_account(u) else "lnc_ip:") + h.client_ip()
    k_id = _login_attempt_key("lnc_id", ident, h.client_ip(), u)
    if throttled(k_ip, 20, 900) or throttled(k_id, 8, 900):
        return h.json_out({"status": "error", "message": "Слишком много попыток. Подождите 15 минут"}, 429)

    if not _is_valid_hwid(hwid):
        note_fail(k_ip)
        return h.json_out({"status": "error", "message": "Некорректный HWID устройства"}, 400)
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        note_fail(k_ip)
        return h.json_out({"status": "error", "message": "Некорректный nonce сессии"}, 400)
    if not client_pub or len(client_pub) > 256:
        note_fail(k_ip)
        return h.json_out({"status": "error", "message": "Отсутствует ключ сессии (обновите лаунчер)"}, 400)
    if not _consume_nonce(nonce):
        note_fail(k_ip)
        return h.json_out({"status": "error", "message": "Сессия устарела, повторите вход"}, 401)

    pw_ok = check_password(password, u["pass_hash"] if u else _dummy_hash())
    if not u or not pw_ok:
        note_fail(k_ip)
        note_fail(k_id)
        return h.json_out({"status": "error", "message": "Неверный логин или пароль"}, 401)

    if u["banned"]:
        return h.json_out({"status": "error", "message": "Аккаунт заблокирован"}, 403)

    if not has_active_subscription(u):
        return h.json_out({"status": "error", "message": "Нет активной подписки. Оформите на сайте"}, 403)

    if not _active_admin_account(u) and throttled("launch_cd:%s" % u["id"], 3, 30):
        return h.json_out({"status": "error", "message": "Слишком частые запуски. Подождите 30 секунд"}, 429)

    if not _bind_or_verify_hwid(u["id"], hwid):
        _db(
            "INSERT INTO audit(ts,admin_id,admin_name,action,detail) VALUES(?,?,?,?,?)",
            (now_iso(), u["id"], u["username"], "hwid_mismatch", f"ip={h.client_ip()} hwid={hwid[:32]}"),
        )
        return h.json_out(
            {"status": "error", "message": "Аккаунт привязан к другому ПК (HWID mismatch)"},
            403,
        )

    access = client_access(u)
    target_ver = choose_session_version(access, body.get("version", "1.21.11"))
    if not target_ver:
        return h.json_out({"status": "error", "message": "Нет активной подписки"}, 403)

    pak_token_raw = os.urandom(32)
    pak_token = pak_token_raw.hex()
    try:
        envelope_b64, session_verifier, session_vault_key, vm_payload_b64 = make_key_envelope(hwid, nonce, client_pub, pak_token_raw, version=target_ver)
    except ValueError:
        return h.json_out({"status": "error", "message": "Некорректный крипто-ключ клиента"}, 400)

    if not _active_admin_account(u):
        note_fail("launch_cd:%s" % u["id"], 30)

    _store_session_pak(pak_token, session_vault_key, hwid, version=target_ver, user_id=u["id"])

    remember_token = ""
    if body.get("remember"):
        revoke_remember(u["id"])
        remember_token = issue_remember(u, hwid)

    note_launch(u["id"])
    manifest = _client_manifest(True, _resolve_base_url(h), version=target_ver)
    return h.json_out({
        "status": "ok",
        "username": u["username"],
        "uid": u["id"],
        "role": u["role"],
        "avatar": launcher_avatar(u),
        "remember_token": remember_token,
        "check_token": issue_check_token(u["id"], target_ver),
        "client_access": access,
        "key_envelope": envelope_b64,
        "session_verifier": session_verifier,
        "vm_payload": vm_payload_b64,
        **subscription_info(u, target_ver),
        **manifest,
    })


@route("POST", "/api/launcher/web-session")
def launcher_web_session(h, body, user):
    if not isinstance(body, dict):
        return h.json_out({"status": "error", "message": "Некорректный формат запроса"}, 400)
    if not _check_loader_hash(h, body):
        return

    k_ip = "lnc_ws:" + h.client_ip()
    token = str(body.get("token") or "").strip()
    hwid = str(body.get("hwid") or "").strip()
    nonce = str(body.get("nonce") or "").strip().lower()
    client_pub = str(body.get("client_pub") or body.get("clientPub") or "").strip()

    u = get_user_by_token(token)
    if u and u.get("_scope") != "loader":
        u = None
    # Do not consume a one-time remember token if its request would be throttled.
    if not _active_admin_account(u) and throttled(k_ip, 20, 900):
        return h.json_out({"status": "error", "message": "Слишком много попыток. Подождите 15 минут"}, 429)
    if not u:
        u = get_user_by_remember(token, hwid)
    if not u:
        note_fail(k_ip)
        return h.json_out({"status": "error", "message": "Сессия сайта недействительна"}, 401)
    if not _is_valid_hwid(hwid):
        note_fail(k_ip)
        return h.json_out({"status": "error", "message": "Некорректный HWID устройства"}, 400)
    if not re.fullmatch(r"[0-9a-f]{32}", nonce):
        note_fail(k_ip)
        return h.json_out({"status": "error", "message": "Некорректный nonce сессии"}, 400)
    if not client_pub or len(client_pub) > 256:
        note_fail(k_ip)
        return h.json_out({"status": "error", "message": "Отсутствует ключ сессии (обновите лаунчер)"}, 400)
    if not _consume_nonce(nonce):
        note_fail(k_ip)
        return h.json_out({"status": "error", "message": "Сессия устарела, повторите вход"}, 401)
    if u["banned"]:
        return h.json_out({"status": "error", "message": "Аккаунт заблокирован"}, 403)
    if not has_active_subscription(u):
        return h.json_out({"status": "error", "message": "Нет активной подписки"}, 403)

    if u.get("_scope") == "loader":
        burned = _db1("DELETE FROM tokens WHERE token=? AND scope='loader' RETURNING token", (u["_token"],))
        if not burned:
            return h.json_out({"status": "error", "message": "Токен уже использован"}, 401)

    if not _active_admin_account(u) and throttled("launch_cd:%s" % u["id"], 3, 30):
        return h.json_out({"status": "error", "message": "Слишком частые запуски. Подождите 30 секунд"}, 429)

    if not _bind_or_verify_hwid(u["id"], hwid):
        _db(
            "INSERT INTO audit(ts,admin_id,admin_name,action,detail) VALUES(?,?,?,?,?)",
            (now_iso(), u["id"], u["username"], "hwid_mismatch", f"ip={h.client_ip()} hwid={hwid[:32]}"),
        )
        return h.json_out({"status": "error", "message": "Аккаунт привязан к другому ПК (HWID mismatch)"}, 403)

    access = client_access(u)
    target_ver = choose_session_version(access, body.get("version", "1.21.11"))
    if not target_ver:
        return h.json_out({"status": "error", "message": "Нет активной подписки"}, 403)

    pak_token_raw = os.urandom(32)
    pak_token = pak_token_raw.hex()
    try:
        envelope_b64, session_verifier, session_vault_key, vm_payload_b64 = make_key_envelope(hwid, nonce, client_pub, pak_token_raw, version=target_ver)
    except ValueError:
        return h.json_out({"status": "error", "message": "Некорректный крипто-ключ клиента"}, 400)

    if not _active_admin_account(u):
        note_fail("launch_cd:%s" % u["id"], 30)

    _store_session_pak(pak_token, session_vault_key, hwid, version=target_ver, user_id=u["id"])

    remember_token = ""
    if u["_scope"] == "remember":
        used = _db1("UPDATE launcher_remember SET used=1 WHERE token=? AND used=0 RETURNING token", (u["_token"],))
        if not used:
            return h.json_out({"status": "error", "message": "Войдите заново"}, 401)
        remember_token = issue_remember(u, hwid, u["_expires"])

    note_launch(u["id"])
    manifest = _client_manifest(True, _resolve_base_url(h), version=target_ver)
    return h.json_out({
        "status": "ok",
        "username": u["username"],
        "uid": u["id"],
        "role": u["role"],
        "avatar": launcher_avatar(u),
        "remember_token": remember_token,
        "check_token": issue_check_token(u["id"], target_ver),
        "client_access": access,
        "key_envelope": envelope_b64,
        "session_verifier": session_verifier,
        "vm_payload": vm_payload_b64,
        **subscription_info(u, target_ver),
        **manifest,
    })


@route("POST", "/api/launcher/check")
def launcher_check(h, body, user):
    raw = str(body.get("token") or "").strip() if isinstance(body, dict) else ""
    row = None
    if raw and len(raw) <= 128:
        row = _db1("SELECT user_id, client_version FROM tokens WHERE token=? AND scope='launcher'", (_th(raw),))
    u = get_user_by_id(row["user_id"]) if row else None
    if not u or u["banned"] or row.get("client_version") not in ("1.21.11", "26.4.1") or not has_version_subscription(u, row["client_version"]):
        return h.json_out({"status": "revoked"}, 401)
    return h.json_out({"status": "ok"})


@route("POST", "/api/launcher/logout")
def launcher_logout(h, body, user):
    check = str(body.get("check_token") or "").strip() if isinstance(body, dict) else ""
    if check and len(check) <= 128:
        _db("DELETE FROM tokens WHERE token=? AND scope='launcher'", (_th(check),))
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

    local_exe = os.path.join(ROOT, "private", "SnowClient.exe")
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
        "message": "Файл клиента ещё не загружен на сервер (добавьте private/SnowClient.exe или LOADER_URL)"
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


RESEND_API_KEY = os.getenv("RESEND_API_KEY", "").strip()
MAIL_FROM = "SnowClient <noreply@snowdlc.xyz>"
MAIL_TTL = 600


def _mask_email(email):
    local, _, domain = email.partition("@")
    if not domain:
        return email
    shown = local[:2] if len(local) > 2 else local[:1]
    return f"{shown}***@{domain}"


def _send_code(email, code, purpose):
    titles = {
        "register": "Подтверждение регистрации",
        "login": "Подтверждение входа",
        "reset": "Восстановление пароля",
        "cab_reset": "Смена пароля",
    }
    title = titles.get(purpose, "Код подтверждения")
    note = "Код действует 10 минут. Никому его не сообщайте. Если вы не запрашивали код, просто проигнорируйте письмо."
    payload = {
        "from": MAIL_FROM, "to": [email], "subject": title + " · SnowClient",
        "text": f"{title}\n\nВаш код: {code}\n\n{note}",
        "html": f"""<div lang="ru" style="background:#000000;padding:36px 12px;font:15px/1.55 Inter,Arial,sans-serif;color:#f5f5f5">
        <div style="max-width:440px;margin:auto;background:#111111;border:1px solid #2b2b2b;border-radius:20px;padding:30px 28px">
        <div style="font-size:20px;font-weight:700;letter-spacing:-0.03em;color:#f5f5f5">SnowClient</div>
        <h1 style="font-size:22px;font-weight:600;letter-spacing:-0.02em;margin:24px 0 8px;color:#ffffff">{title}</h1>
        <p style="margin:0 0 20px;color:#a6a6a6;font-size:14px">Введите этот код на сайте snowdlc.xyz</p>
        <p style="margin:0 0 22px;font:700 32px/1 'Courier New',monospace;letter-spacing:6px;text-align:center;padding:20px 0;background:#1a1a1a;border:1px solid #353535;border-radius:14px;color:#ffffff">{code}</p>
        <p style="margin:0;padding-top:16px;border-top:1px solid #222222;color:#8a8a8a;font-size:13px;line-height:1.5">{note}</p></div></div>"""
    }
    req = urllib.request.Request("https://api.resend.com/emails", data=json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + RESEND_API_KEY, "Content-Type": "application/json",
                 "User-Agent": "SnowClient/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            if json.load(response).get("id"):
                return True
    except (OSError, ValueError, http.client.HTTPException) as exc:
        logging.warning("Mail delivery failed (%s)", getattr(exc, "code", type(exc).__name__))
    return False


def _valid_mail(email):
    return len(email) <= 254 and re.fullmatch(
        r"[a-z0-9._%+'-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+", email, re.ASCII)


def _mail_digest(challenge, code):
    return hmac.new(challenge.encode(), code.encode(), hashlib.sha256).hexdigest()


def _admin_mail_challenge(email, uid, issued):
    context = json.dumps(["admin-email-login-v1", email, int(uid), float(issued).hex()], separators=(",", ":")).encode()
    raw = hmac.new(_get_env_hex32("SERVER_HB_PEPPER"), context, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _resume_admin_mail(h, email, uid, extra, previous, now):
    row = _db1("SELECT challenge,issued,attempts FROM email_codes WHERE email=? AND purpose='login' AND user_id=? AND issued>?", (email, uid, now-60))
    if not row:
        return None
    if previous is not None and not hmac.compare_digest(previous, row["challenge"]):
        return None
    challenge = _admin_mail_challenge(email, uid, row["issued"])
    if int(row["attempts"]) >= 5 or not hmac.compare_digest(_th(challenge), row["challenge"]):
        return None
    age = max(0, now - float(row["issued"]))
    result = {"success": True, "challenge": challenge, "resendAfter": max(1, math.ceil(60-age)),
              "expiresIn": max(1, math.ceil(MAIL_TTL-age))}
    result.update(extra or {})
    return result


def _issue_mail(h, purpose, email, username="", password_hash="", previous=None, user_id=None, extra=None, verified_admin_login=False):
    if not RESEND_API_KEY:
        return h.json_out({"message":"Отправка писем временно недоступна. Попробуйте позже."}, 503)
    admin_login = bool(verified_admin_login and purpose == "login" and user_id is not None)
    now = time.time()
    if admin_login:
        resumed = _resume_admin_mail(h, email, user_id, extra, previous, now)
        if resumed is not None:
            return h.json_out(resumed)
    elif (limited("mail-ip:"+h.client_ip(), 15, 3600) or
            limited("mail-hour:"+_th(email), 6, 3600)):
        return h.json_out({"message":"Слишком много запросов. Попробуйте позже."}, 429)
    challenge = _admin_mail_challenge(email, user_id, now) if admin_login else secrets.token_urlsafe(32)
    code = f"{secrets.randbelow(1000000):06d}"
    target = None
    if purpose == "reset":
        target = _db1("SELECT id,pass_hash FROM users WHERE lower(email)=? AND banned=0", (email,))
        password_hash = _th(target["pass_hash"]) if target else ""
        uid_val = target["id"] if target else None
    else:
        uid_val = user_id
    row = _db1("""INSERT INTO email_codes(email,purpose,challenge,digest,username,credential,user_id,issued,attempts)
        VALUES(?,?,?,?,?,?,?,?,0) ON CONFLICT(email,purpose) DO UPDATE SET
        challenge=excluded.challenge,digest=excluded.digest,username=excluded.username,
        credential=excluded.credential,user_id=excluded.user_id,issued=excluded.issued,attempts=0
        WHERE email_codes.issued<=? AND (CAST(? AS text) IS NULL OR email_codes.challenge=?)
        RETURNING issued""", (email,purpose,_th(challenge),_mail_digest(challenge,code),username,
                              password_hash,uid_val,now,now-60,previous,previous))
    if not row:
        if admin_login:
            resumed = _resume_admin_mail(h, email, user_id, extra, previous, time.time())
            if resumed is not None:
                return h.json_out(resumed)
        return h.json_out({"message":"Новый код можно запросить через минуту после предыдущего."}, 429)
    if purpose == "reset":
        # Identical HTTP responses and no provider latency for unknown and existing addresses.
        if target:
            threading.Thread(target=_send_code, args=(email,code,purpose), daemon=True).start()
    elif not _send_code(email,code,purpose):
        _run("DELETE FROM email_codes WHERE challenge=?", (_th(challenge),), False)
        return h.json_out({"message":"Не удалось отправить письмо. Проверьте адрес и попробуйте позже."}, 503)
    out = {"success":True,"challenge":challenge,"resendAfter":60,"expiresIn":MAIL_TTL}
    if extra:
        out.update(extra)
    return h.json_out(out)


@route("POST", "/api/auth/resend-code")
def resend_code(h, body, user):
    previous = _th(str(body.get("challenge") or ""))
    row = _db1("SELECT * FROM email_codes WHERE challenge=? AND issued>?", (previous,time.time()-MAIL_TTL))
    if not row:
        return h.json_out({"message":"Срок запроса истёк. Начните заново."}, 400)
    extra = {"email": _mask_email(row["email"])} if row["purpose"] == "login" else None
    admin_login = row["purpose"] == "login" and row.get("user_id") is not None and _active_admin_account(get_user_by_id(row["user_id"]))
    return _issue_mail(h,row["purpose"],row["email"],row["username"],row["credential"],previous,user_id=row["user_id"],extra=extra,verified_admin_login=admin_login)


@route("POST", "/api/auth/verify-code")
def verify_code(h, body, user):
    challenge = str(body.get("challenge") or "")
    code = str(body.get("code") or "").strip()
    purpose = body.get("purpose")
    password = str(body.get("password") or "")
    # Possession of an unguessable, unexpired admin login challenge isolates
    # verification from unrelated IP traffic; the atomic 5-attempt cap below stays mandatory.
    admin_challenge = False
    if purpose == "login" and re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge):
        admin_challenge = bool(_db1("SELECT 1 FROM email_codes e JOIN users u ON u.id=e.user_id WHERE e.challenge=? AND e.purpose='login' AND e.issued>? AND u.role='admin' AND u.banned=0", (_th(challenge), time.time()-MAIL_TTL)))
    if not admin_challenge and limited("mail-check:"+h.client_ip(), 40, 900):
        return h.json_out({"message":"Слишком много попыток. Попробуйте позже."}, 429)
    if purpose not in ("register","login","reset") or not re.fullmatch(r"[0-9]{6}",code):
        return h.json_out({"message":"Введите 6 цифр из письма."}, 400)
    if purpose == "reset" and not MIN_PW <= len(password) <= MAX_PW:
        return h.json_out({"message":f"Пароль должен содержать от {MIN_PW} до {MAX_PW} символов."}, 400)
    token = secrets.token_hex(32)

    def consume(cur):
        cur.execute("""SELECT * FROM email_codes WHERE challenge=%s AND purpose=%s
                     AND issued>%s AND attempts<5 FOR UPDATE""", (_th(challenge),purpose,time.time()-MAIL_TTL))
        row = cur.fetchone()
        if not row:
            return None
        if not hmac.compare_digest(row["digest"], _mail_digest(challenge,code)):
            cur.execute("UPDATE email_codes SET attempts=attempts+1 WHERE challenge=%s", (row["challenge"],))
            return None
        cur.execute("DELETE FROM email_codes WHERE challenge=%s", (row["challenge"],))
        if purpose == "login":
            cur.execute("SELECT id,pass_hash FROM users WHERE id=%s AND lower(email)=%s AND banned=0 FOR UPDATE",
                        (row["user_id"],row["email"]))
            account = cur.fetchone()
            if not account:
                return None
            uid = account["id"]
            cur.execute("INSERT INTO tokens(token,user_id,created_at) VALUES(%s,%s,%s)", (_th(token),uid,now_iso()))
            return uid
        if purpose == "reset":
            cur.execute("SELECT id,pass_hash FROM users WHERE id=%s AND lower(email)=%s AND banned=0 FOR UPDATE",
                        (row["user_id"],row["email"]))
            account = cur.fetchone()
            if not account or _th(account["pass_hash"]) != row["credential"]:
                return None
            uid = account["id"]
            cur.execute("UPDATE users SET pass_hash=%s WHERE id=%s", (hash_password(password),uid))
            cur.execute("DELETE FROM tokens WHERE user_id=%s", (uid,))
            cur.execute("DELETE FROM launcher_remember WHERE user_id=%s", (uid,))
            return uid
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(lower(%s)))", (row["username"],))
        cur.execute("SELECT id FROM users WHERE lower(username)=lower(%s) OR lower(email)=%s",
                    (row["username"],row["email"]))
        if cur.fetchone():
            return -1
        cur.execute("""INSERT INTO users(username,email,pass_hash,role,created_at,terms_accepted_at,terms_version)
            VALUES(%s,%s,%s,'user',%s,%s,%s) RETURNING id""",
            (row["username"],row["email"],row["credential"],now_iso(),now_iso(),TERMS_VERSION))
        uid = cur.fetchone()["id"]
        cur.execute("INSERT INTO tokens(token,user_id,created_at) VALUES(%s,%s,%s)", (_th(token),uid,now_iso()))
        return uid

    try:
        uid = _tx(consume)
    except psycopg2.errors.UniqueViolation:
        uid = -1
    if uid == -1:
        return h.json_out({"message":"Ник или почта уже заняты. Начните регистрацию заново."}, 409)
    if not uid:
        return h.json_out({"message":"Код неверный или истёк. После 5 ошибок запросите новый код."}, 400)
    if purpose == "reset":
        return h.json_out({"success":True})
    data = {"token":token,"user":user_json(get_user_by_id(uid))}
    return h.json_out({"success":True,**data,"data":data})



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
    if not _valid_mail(email):
        return h.json_out({"message":"Некорректный email"},400)
    if len(password) < MIN_PW or len(password) > MAX_PW:
        return h.json_out({"message": "Пароль: от %d до %d символов" % (MIN_PW, MAX_PW)}, 400)
    if body.get("acceptTerms") is not True:
        return h.json_out({"message": "Необходимо принять пользовательское соглашение"}, 400)
    if limited("signup:" + h.client_ip(), 5, 3600):
        return h.json_out({"message": "Слишком много регистраций, попробуйте позже"}, 429)
    if _db1("SELECT id FROM users WHERE lower(username)=lower(?) OR lower(email)=lower(?)", (username, email)):
        return h.json_out({"message": "Пользователь с таким ником или email уже существует"}, 400)
    return _issue_mail(h,"register",email,username,hash_password(password))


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
    k1 = ("admin_login_ip:" if _active_admin_account(u) else "ip:") + h.client_ip()
    k2 = _login_attempt_key("id", ident, h.client_ip(), u)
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
    email = str(u["email"] or "").strip().lower()
    if not _valid_mail(email):
        return h.json_out({"message": "К аккаунту не привязана корректная почта"}, 400)
    return _issue_mail(h, "login", email, u["username"], "", user_id=u["id"], extra={"email": _mask_email(email)}, verified_admin_login=_active_admin_account(u))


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
    if not is_admin_role(user):
        if throttled("ltok:%s" % user["id"], 20, 3600):
            return h.json_out({"message": "Слишком много запросов"}, 429)
        note_fail("ltok:%s" % user["id"])
    token = secrets.token_hex(32)
    _db("DELETE FROM tokens WHERE user_id=? AND scope='loader'", (user["id"],))
    _db("INSERT INTO tokens(token,user_id,created_at,scope) VALUES(?,?,?,'loader')", (_th(token), user["id"], now_iso()))
    return h.json_out({"success": True, "token": token, "expires_in": LOADER_TTL})


@route("POST", "/api/auth/password/send-code")
def auth_password_send_code(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    email = str(user.get("email") or "").strip().lower()
    if not _valid_mail(email):
        return h.json_out({"message": "К аккаунту не привязана корректная почта"}, 400)
    return _issue_mail(h, "cab_reset", email, user["username"], _th(user["pass_hash"]), user_id=user["id"], extra={"email": _mask_email(email)})


@route("PUT", "/api/auth/password")
def auth_password(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    cur_pw = str(body.get("currentPassword") or "")
    new_pw = str(body.get("newPassword") or "")
    challenge = str(body.get("challenge") or "")
    code = str(body.get("code") or "").strip()
    if throttled("pw:%s" % user["id"], 5, 900):
        return h.json_out({"message": "Слишком много попыток. Подождите 15 минут"}, 429)
    if len(cur_pw) > MAX_PW or not check_password(cur_pw, user["pass_hash"]):
        note_fail("pw:%s" % user["id"])
        return h.json_out({"message": "Текущий пароль неверен"}, 400)
    if len(new_pw) < MIN_PW or len(new_pw) > MAX_PW:
        return h.json_out({"message": "Новый пароль: от %d до %d символов" % (MIN_PW, MAX_PW)}, 400)
    if not challenge or not re.fullmatch(r"[0-9]{6}", code):
        return h.json_out({"message": "Запросите и введите 6-значный код из письма"}, 400)

    def consume_pw(cur):
        cur.execute("""SELECT * FROM email_codes WHERE challenge=%s AND purpose='cab_reset'
                     AND user_id=%s AND issued>%s AND attempts<5 FOR UPDATE""",
                    (_th(challenge), user["id"], time.time() - MAIL_TTL))
        row = cur.fetchone()
        if not row:
            return False
        if not hmac.compare_digest(row["digest"], _mail_digest(challenge, code)):
            cur.execute("UPDATE email_codes SET attempts=attempts+1 WHERE challenge=%s", (row["challenge"],))
            return False
        if row["credential"] != _th(user["pass_hash"]):
            return False
        cur.execute("DELETE FROM email_codes WHERE challenge=%s", (row["challenge"],))
        cur.execute("UPDATE users SET pass_hash=%s WHERE id=%s", (hash_password(new_pw), user["id"]))
        cur.execute("DELETE FROM tokens WHERE user_id=%s AND token<>%s", (user["id"], user["_token"]))
        cur.execute("DELETE FROM launcher_remember WHERE user_id=%s", (user["id"],))
        return True

    if not _tx(consume_pw):
        note_fail("pw:%s" % user["id"])
        return h.json_out({"message": "Код неверный или истёк. Запросите новый код."}, 400)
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
    email = str(body.get("email") or "").strip().lower()
    if not _valid_mail(email):
        return h.json_out({"message":"Введите корректный email."},400)
    if not verify_turnstile(str(body.get("turnstileToken") or ""),h.client_ip()):
        return h.json_out({"message":"Проверка капчи не пройдена"},400)
    return _issue_mail(h,"reset",email)


@route("GET", "/api/balance")
def balance_get(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    b, dep, pur = get_balance(user["id"])
    d = {"balance": b, "totalDeposits": dep, "totalPurchases": pur}
    return h.json_out({"success": True, "data": dict(d), **d})


def _grant_product_cur(cur, user_id, product, source, payment_method=None):
    now_s = now_iso()
    if is_hwid_reset(product):
        cur.execute("UPDATE users SET hwid='', hwid_bound_at='' WHERE id=%s", (user_id,))
        cur.execute("DELETE FROM launcher_remember WHERE user_id=%s", (user_id,))
        cur.execute(
            "INSERT INTO purchases(user_id,product_id,title,price,source,purchased_at,expires_at,payment_method)"
            " VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                user_id, int(product.get("id") or 0), product.get("title") or "Сброс HWID",
                float(product.get("price") or 0), source, now_s, EXPIRED_TS, payment_method,
            ),
        )
        return
    title = (product or {}).get("title") or "Подписка SnowClient"
    price = float((product or {}).get("price") or 0)
    duration = (product or {}).get("duration")
    expires = None
    if duration:
        base_ts = time.time()
        cur.execute(
            "SELECT expires_at FROM purchases WHERE user_id=%s AND product_id IN (" +
            ("26401,26402,26403" if product.get("id") in BETA_PRODUCTS else "1,2,3,4") +
            ") AND expires_at > %s ORDER BY expires_at DESC LIMIT 1",
            (user_id, now_s),
        )
        active_row = cur.fetchone()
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
    cur.execute(
        "INSERT INTO purchases(user_id,product_id,title,price,source,purchased_at,expires_at,payment_method)"
        " VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
        (user_id, int((product or {}).get("id") or 0), title, price, source, now_s, expires, payment_method),
    )
    role = (product or {}).get("grant_role")
    if role in ("beta_tester", "moderator", "mediabeta"):
        cur.execute("UPDATE users SET role=%s WHERE id=%s", (role, user_id))


@route("POST", "/api/balance/purchase-product")
def purchase_product(h, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    pid = body.get("productId")
    prod = find_product(pid)
    if not prod or prod.get("hidden"):
        return h.json_out({"message": "Товар не найден"}, 400)
    price = float(prod.get("price") or 0)

    def do_buy(cur):
        cur.execute("SELECT balance, hwid FROM users WHERE id=%s FOR UPDATE", (user["id"],))
        urow = cur.fetchone()
        if not urow:
            return ("err", 401, {"message": "Не авторизован"})
        if pending_order(cur, user["id"]):
            return ("err", 409, {"message":"Уже есть открытый счёт"})
        reason = purchase_block(cur, user["id"], prod["id"])
        if reason:
            return ("err", 409, {"message":reason})
        cur_bal = float(urow["balance"])
        if cur_bal < price:
            return ("err", 400, {"message": "Недостаточно средств. Требуется: %.2f ₽, у вас: %.2f ₽" % (price, cur_bal)})
        cur.execute(
            "UPDATE users SET balance=balance-%s, total_purchases=total_purchases+%s"
            " WHERE id=%s AND balance>=%s RETURNING balance",
            (price, price, user["id"], price),
        )
        upd = cur.fetchone()
        if not upd:
            return ("err", 400, {"message": "Недостаточно средств"})
        _grant_product_cur(cur, user["id"], prod, "buy")
        return ("ok", 200, float(upd["balance"]))

    status_tag, http_code, payload = _tx(do_buy)
    if status_tag != "ok":
        return h.json_out(payload, http_code)
    d = {"balance": payload}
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
    cos = find_cosmetic(cid)
    if not cos:
        return h.json_out({"message": "Косметика не найдена"}, 400)
    price = float(cos.get("price") or 0)

    def do_buy_cosmetic(cur):
        cur.execute("SELECT balance FROM users WHERE id=%s FOR UPDATE", (user["id"],))
        urow = cur.fetchone()
        if not urow:
            return ("err", 401, {"message": "Не авторизован"})
        cur.execute(
            "INSERT INTO inventory(user_id,cosmetic_id,active,granted_at) VALUES(%s,%s,0,%s)"
            " ON CONFLICT (user_id, cosmetic_id) DO NOTHING RETURNING cosmetic_id",
            (user["id"], cid, now_iso()),
        )
        if not cur.fetchone():
            return ("err", 400, {"message": "Эта косметика уже у вас"})
        cur_bal = float(urow["balance"])
        if cur_bal < price:
            raise ValueError("INSUFFICIENT_FUNDS:%.2f" % cur_bal)
        cur.execute(
            "UPDATE users SET balance=balance-%s, total_purchases=total_purchases+%s"
            " WHERE id=%s AND balance>=%s RETURNING balance",
            (price, price, user["id"], price),
        )
        upd = cur.fetchone()
        if not upd:
            raise ValueError("INSUFFICIENT_FUNDS:%.2f" % cur_bal)
        return ("ok", 200, float(upd["balance"]))

    try:
        status_tag, http_code, payload = _tx(do_buy_cosmetic)
    except ValueError as ve:
        msg = str(ve)
        if msg.startswith("INSUFFICIENT_FUNDS:"):
            cur_b = float(msg.split(":", 1)[1])
            return h.json_out(
                {"message": "Недостаточно средств. Требуется: %.2f ₽, у вас: %.2f ₽" % (price, cur_b)}, 400
            )
        raise
    if status_tag != "ok":
        return h.json_out(payload, http_code)
    d = {"balance": payload}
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
    mapping = {"bio": "bio"}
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
        if not data or len(data) > 2 * 1024 * 1024:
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
    def activate(cur):
        cur.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (user["id"],))
        cur.execute("SELECT product_id FROM keys WHERE upper(key)=%s AND used_by IS NULL FOR UPDATE", (key,))
        row = cur.fetchone()
        prod = find_product(row["product_id"]) if row else None
        if not prod:
            return None, "Ключ недействителен или уже использован"
        if pending_order(cur, user["id"]):
            return None, "Уже есть открытый счёт. Ключ не потрачен."
        reason = purchase_block(cur, user["id"], prod["id"])
        if reason:
            return None, reason + " Ключ не потрачен."
        cur.execute("UPDATE keys SET used_by=%s, used_at=%s WHERE upper(key)=%s AND used_by IS NULL",
                    (user["id"], now_iso(), key))
        _grant_product_cur(cur, user["id"], prod, "key")
        return prod, None

    prod, error = _tx(activate)
    if error:
        note_fail(k_u)
        note_fail(k_ip)
        return h.json_out({"message": error}, 400)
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


def _release_reserved_promo_cur(cur, order_id: str, user_id: int, promo_code: str | None):
    if not promo_code:
        return
    cur.execute(
        "DELETE FROM promo_uses WHERE code=%s AND user_id=%s AND order_id=%s RETURNING code",
        (promo_code, user_id, order_id),
    )
    if cur.fetchone():
        cur.execute("UPDATE promocodes SET uses=GREATEST(0, uses-1) WHERE code=%s", (promo_code,))


def settle_payment(order_id):
    def do_settle(cur):
        cur.execute("UPDATE payments SET status='paid',paid_at=%s WHERE order_id=%s "
                    "AND status='pending' RETURNING *", (now_iso(), order_id))
        row = cur.fetchone()
        if not row:
            return False
        prod = checkout_product(row["product_id"])
        if not prod:
            raise ValueError("Unknown payment product")
        cur.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (row["user_id"],))
        if row["promo"]:
            cur.execute("SELECT 1 FROM promo_uses WHERE code=%s AND user_id=%s AND order_id=%s",
                        (row["promo"], row["user_id"], order_id))
            if not cur.fetchone():
                raise ValueError("Missing promo reservation")
        if prod["id"] in (26401, 26402, 26403):
            cur.execute("INSERT INTO orders_264(user_id, product_id, order_id, title, amount, purchased_at, payment_method) "
                        "VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(user_id) DO UPDATE SET "
                        "product_id=EXCLUDED.product_id, order_id=EXCLUDED.order_id, title=EXCLUDED.title,"
                        "amount=EXCLUDED.amount,purchased_at=EXCLUDED.purchased_at,payment_method=EXCLUDED.payment_method",
                        (row["user_id"], prod["id"], order_id, prod["title"], row["amount"],
                         row["paid_at"], row["payment_method"]))
        else:
            _grant_product_cur(cur, row["user_id"], dict(prod, price=row["amount"]), "pay", row["payment_method"])
        return True
    return _tx(do_settle)


def close_unpaid(order_id, previous, status):
    def close(cur):
        cur.execute("UPDATE payments SET status=%s WHERE order_id=%s AND status=%s RETURNING user_id,promo",
                    (status, order_id, previous))
        row = cur.fetchone()
        if row:
            _release_reserved_promo_cur(cur, order_id, row["user_id"], row["promo"])
    _tx(close)


def invoice_matches(row, inv):
    try:
        return (int(inv["invoice_id"]) == int(row["invoice_id"]) and inv.get("payload") == row["order_id"]
                and inv.get("currency_type") == "fiat" and inv.get("fiat") == "RUB"
                and float(inv["amount"]) == float(row["amount"]) > 0)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def refresh_payment(row):
    result = crypto_call("getInvoices", {"invoice_ids": str(row["invoice_id"])})
    items = result.get("items", []) if isinstance(result, dict) else result
    if not items or not invoice_matches(row, items[0]):
        return
    if items[0].get("status") == "paid":
        settle_payment(row["order_id"])
    elif items[0].get("status") == "expired":
        close_unpaid(row["order_id"], "pending", "expired")


def purge_mail_codes():
    while True:
        try:
            _run("DELETE FROM email_codes WHERE issued<=?", (time.time()-MAIL_TTL,), False)
        except Exception:
            logger.exception("Could not remove expired email challenges")
        time.sleep(60)


def reconcile_orders():
    # A closed browser must not hold the last use of a promo indefinitely.
    while True:
        try:
            _run("DELETE FROM rate_limits WHERE reset_at<?", (time.time(),), False)
            for row in _db("SELECT * FROM payments WHERE status='creating' AND created_at<?", (iso_at(time.time()-300),)):
                close_unpaid(row["order_id"], "creating", "failed")
            for row in _db("SELECT * FROM payments WHERE status='pending' AND created_at<? "
                           "ORDER BY random() LIMIT 30", (iso_at(time.time()-3605),)):
                try:
                    refresh_payment(row)
                except Exception:
                    logger.warning("Invoice reconciliation deferred: %s", row["order_id"])
        except Exception:
            logger.exception("Order reconciliation failed")
        time.sleep(60)


def purchase_block(cur, uid, pid):
    if pid in (26401, 26402, 26403):
        if pid == 26403 and not build_ready_264():
            return "Сборка раннего доступа пока недоступна."
        cur.execute("SELECT * FROM orders_264 WHERE user_id=%s", (uid,))
        order = cur.fetchone()
        if order:
            state = access_264(order)
            if state["active"] or state["waiting"]:
                return "Версия 26.4 уже куплена. Проверьте личный кабинет."
        cur.execute("SELECT 1 FROM purchases WHERE user_id=%s AND product_id IN (26401,26402,26403)"
                    " AND (expires_at IS NULL OR expires_at='' OR expires_at>%s) LIMIT 1", (uid, now_iso()))
        if cur.fetchone():
            return "У вас уже есть активный доступ к 26.4."
    elif pid == 5:
        cur.execute("SELECT hwid FROM users WHERE id=%s", (uid,))
        if not (cur.fetchone()["hwid"] or "").strip():
            return "HWID не привязан"
    else:
        cur.execute("SELECT 1 FROM purchases WHERE user_id=%s AND product_id IN (1,2,3,4) AND (expires_at IS NULL OR expires_at='' "
                    "OR expires_at>%s) LIMIT 1", (uid, now_iso()))
        if cur.fetchone():
            return "У вас уже есть активная подписка. Повторная покупка недоступна."
    return None


def pending_order(cur, uid):
    cur.execute("SELECT * FROM payments WHERE user_id=%s AND status IN ('creating','pending') "
                "ORDER BY created_at DESC LIMIT 1", (uid,))
    return cur.fetchone()


def limited(key, limit, window):
    now = time.time()
    row = _db1("INSERT INTO rate_limits(bucket_key,hits,reset_at) VALUES(?,1,?) "
               "ON CONFLICT(bucket_key) DO UPDATE SET "
               "hits=CASE WHEN rate_limits.reset_at<=? THEN 1 ELSE rate_limits.hits+1 END, "
               "reset_at=CASE WHEN rate_limits.reset_at<=? THEN EXCLUDED.reset_at ELSE rate_limits.reset_at END "
               "RETURNING hits", (key, now+window, now, now))
    return row["hits"] > limit


@route("POST", "/api/payments/create")
def payments_create(h, body, user):
    if body.get("purpose") == "balance":
        return h.json_out({"message": "Пополнение баланса отключено"}, 400)
    if not require(user):
        return h.json_out({"message": "Сначала войдите в аккаунт"}, 401)
    if not CRYPTO_TOKEN:
        return h.json_out({"message": "Оплата временно недоступна. Попробуйте позже"}, 400)
    uid = user["id"]
    if limited(f"pay:{uid}", 10, 600):
        return h.json_out({"message": "Слишком много попыток, подождите немного"}, 429)
    pid = body.get("planId") or body.get("productId")
    if type(pid) not in (str,int):
        return h.json_out({"message": "Тариф не найден"}, 400)
    prod = checkout_product(pid)
    if not prod or prod.get("hidden") or prod.get("disabled"):
        return h.json_out({"message": "Тариф недоступен"}, 400)
    method = str(body.get("method") or "cryptobot").strip().lower()
    assets = CRYPTO_ASSETS.get(method)
    if not assets:
        return h.json_out({"message": "Способ оплаты недоступен"}, 400)
    order_id = "SNW-" + secrets.token_hex(12).upper()
    promo_code = str(body.get("promoCode") or "").strip().upper() or None
    if promo_code and not re.fullmatch(r"[A-Z0-9_-]{2,24}", promo_code):
        return h.json_out({"message": "Неверный промокод"}, 400)

    def reserve(cur):
        cur.execute("SELECT id FROM users WHERE id=%s AND banned=0 FOR UPDATE", (uid,))
        if not cur.fetchone():
            return {"message":"Нет доступа"}, 403
        prior = pending_order(cur, uid)
        if prior:
            if (prior["status"] == "pending" and prior["pay_url"] and prior["product_id"] == prod["id"]
                    and prior["promo"] == promo_code and prior["payment_method"] == method
                    and body.get("expectedAmount", prior["amount"]) == prior["amount"]):
                return {"success":True, "orderId":prior["order_id"], "amount":prior["amount"], "payUrl":prior["pay_url"]}, 200
            return {"message":"Уже есть открытый счёт. Завершите оплату или дождитесь истечения срока счёта (до часа)."}, 409
        reason = purchase_block(cur, uid, prod["id"])
        if reason:
            return {"message":reason}, 409
        price = checkout_product(prod["id"])["price"]
        disc = 0
        now = now_iso()
        if promo_code:
            cur.execute("SELECT * FROM promocodes WHERE code=%s FOR UPDATE", (promo_code,))
            promo = cur.fetchone()
            if (not promo or not promo["active"] or (promo["expires_at"] and promo["expires_at"] <= now)
                    or (promo["max_uses"] and promo["uses"] >= promo["max_uses"])):
                return {"message":"Промокод недоступен"}, 400
            cur.execute("SELECT 1 FROM promo_uses WHERE code=%s AND user_id=%s", (promo_code,uid))
            if cur.fetchone():
                return {"message":"Вы уже использовали этот промокод"}, 409
            disc = int(promo["discount"])
        amount = max(1, (price * (100-disc) + 50)//100)
        if body.get("expectedAmount", None if prod["id"] >= 26401 else amount) != amount:
            return {"message":"Цена изменилась. Обновите страницу и проверьте сумму."}, 409
        if promo_code:
            cur.execute("UPDATE promocodes SET uses=uses+1 WHERE code=%s", (promo_code,))
            cur.execute("INSERT INTO promo_uses(code,user_id,order_id,discount,amount,used_at) VALUES(%s,%s,%s,%s,%s,%s)",
                        (promo_code,uid,order_id,disc,amount,now))
        cur.execute("INSERT INTO payments(order_id,user_id,product_id,amount,promo,created_at,payment_method,status) "
                    "VALUES(%s,%s,%s,%s,%s,%s,%s,'creating')",
                    (order_id,uid,prod["id"],amount,promo_code,now,method))
        return amount, 201

    amount, code = _tx(reserve)
    if code != 201:
        return h.json_out(amount, code)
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
        pay_url = (inv.get("bot_invoice_url") if method == "cryptobot" else inv.get("web_app_invoice_url"))
        pay_url = pay_url or inv.get("bot_invoice_url") or inv.get("web_app_invoice_url") or inv.get("pay_url")
        if not pay_url or urlsplit(pay_url).scheme != "https" or not inv.get("invoice_id"):
            raise ValueError("Missing invoice")
    except Exception:
        close_unpaid(order_id, "creating", "failed")
        return h.json_out({"message": "Не удалось создать счёт, попробуйте позже"}, 502)
    saved = _db1("UPDATE payments SET invoice_id=?,pay_url=?,status='pending' "
                 "WHERE order_id=? AND status='creating' RETURNING order_id", (inv["invoice_id"],pay_url,order_id))
    if not saved:
        return h.json_out({"message":"Не удалось сохранить счёт"}, 503)
    return h.json_out({"success": True, "orderId": order_id, "amount": amount, "payUrl": pay_url})


@route("POST", "/api/payments/webhook")
def payments_webhook(h, body, user):
    raw_body = getattr(h, "raw_body", None)
    if not CRYPTO_TOKEN or not isinstance(body, dict) or not isinstance(raw_body, (bytes, bytearray)) or not raw_body:
        return h.json_out({"ok": False}, 400)
    sig = (h.headers.get("Crypto-Pay-API-Signature") or "").strip().lower()
    secret = hashlib.sha256(CRYPTO_TOKEN.encode("utf-8")).digest()
    expected = hmac.new(secret, bytes(raw_body), hashlib.sha256).hexdigest()
    if not sig or not secrets.compare_digest(sig, expected):
        return h.json_out({"ok": False}, 403)
    if body.get("update_type") == "invoice_paid":
        inv = body.get("payload")
        if not isinstance(inv, dict) or inv.get("status") != "paid":
            return h.json_out({"ok": False}, 400)
        order_id = str(inv.get("payload") or "").strip()
        if not order_id:
            return h.json_out({"ok": False}, 400)
        pay_row = _db1("SELECT * FROM payments WHERE order_id=?", (order_id,))
        if not pay_row or pay_row["status"] == "creating":
            return h.json_out({"ok": False}, 503)
        if not invoice_matches(pay_row, inv):
            return h.json_out({"ok": False}, 400)
        settle_payment(order_id)
    return h.json_out({"ok": True})


@proute("GET", r"^/api/payments/([A-Za-z0-9-]{1,40})$")
def payments_status(h, mo, body, user):
    if not require(user):
        return h.json_out({"message": "Не авторизован"}, 401)
    row = _db1("SELECT * FROM payments WHERE order_id=? AND user_id=?", (mo.group(1), user["id"]))
    if not row:
        return h.json_out({"message": "Заказ не найден"}, 404)
    if row["status"] == "pending" and not limited("poll:%s" % user["id"], 24, 60):
        try:
            refresh_payment(row)
        except Exception:
            logger.warning("Invoice status unavailable: %s", row["order_id"])
        row = _db1("SELECT * FROM payments WHERE order_id=?", (row["order_id"],))
    return h.json_out({"success": True, "status": row["status"], "paid": row["status"] == "paid",
                       "preorder": row["product_id"] in (26401,26402)})


@route("POST", "/api/orders/check-promo")
def check_promo(h, body, user):
    if not user:
        return h.json_out({"message": "Войдите для проверки промокода"}, 401)
    if limited("promo_u:%s" % user["id"], 15, 600) or limited("promo_ip:" + h.client_ip(), 50, 600):
        return h.json_out({"message": "Слишком много попыток"}, 429)
    p, err = promo_lookup(body.get("code"), user["id"])
    if not p:
        return h.json_out({"success": True, "valid": False, "discount": 0, "message": err or "Промокод не найден"})
    d = int(p["discount"])
    return h.json_out({"success": True, "valid": True, "discount": d, "data": {"valid": True, "discount": d}})


@route("GET", "/api/preorders/26.4")
def preorder_status(h, body, user):
    row = _db1("SELECT * FROM orders_264 WHERE user_id=?", (user["id"],)) if user else None
    owned = row["product_id"] if row and (access_264(row)["active"] or access_264(row)["waiting"]) else None
    grants = _active_purchase_rows(user, "26.4.1")
    if grants and not owned:
        owned = grants[0]["product_id"]
    return h.json_out({"success": True, "plans": plans_264(user), "owned": owned,
                       "allowed": True,
                       "sale": time.time() < PRICE_SWITCH_264, "switchAt": PRICE_SWITCH_264})


@route("GET", "/api/loader/download-264")
def download_264(h, body, user):
    if not user:
        return h.json_out({"message": "Войдите в аккаунт"}, 401)
    if not has_version_subscription(user, "26.4.1"):
        return h.json_out({"message": "Для скачивания нужна активная подписка 26.4"}, 403)
    exe_path = _resolve_loader_264()
    if not exe_path:
        return h.json_out({"message": "Сборка пока недоступна"}, 503)
    with open(exe_path, "rb") as f:
        h.send_response(200)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Cache-Control", "private, no-store")
        h.send_header("Content-Disposition", 'attachment; filename="SnowClient.exe"')
        h.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
        h.end_headers()
        while chunk := f.read(65536):
            h.wfile.write(chunk)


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
            "payment_method": r.get("payment_method"),
            "purchased_at": r["purchased_at"],
            "expires_at": r["expires_at"],
        }
        for r in rows
    ]
    order = _db1("SELECT * FROM orders_264 WHERE user_id=?", (user["id"],))
    for item in out:
        if item["product_id"] in BETA_PRODUCTS:
            item["active"] = not item["expires_at"] or item["expires_at"] > now_iso()
            item["waiting"] = False
    if order:
        out.insert(0, {**order, **access_264(order), "price": order["amount"], "source": "preorder"})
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
    return bool(user and user.get("_scope") == "web" and user["role"] == "admin" and not user.get("banned"))


@route("POST", "/api/admin/entry")
def panel_entry(h, body, user):
    if not is_admin_role(user):
        return h.json_out({"message": "Нет доступа"}, 403)
    ticket = secrets.token_urlsafe(32)
    _run("UPDATE tokens SET panel_ticket=?,panel_until=? WHERE token=? AND scope='web'",
         (_th(ticket), time.time()+120, user["_token"]), False)
    h.panel_cookie = ticket
    return h.json_out({"success": True})


def panel_allowed(h):
    match = re.search(r"(?:^|; *)snow_panel=([A-Za-z0-9_-]{43})(?:;|$)", h.headers.get("Cookie", ""))
    if not match:
        return False
    return bool(_db1("SELECT 1 FROM tokens t JOIN users u ON u.id=t.user_id "
                     "WHERE t.panel_ticket=? AND t.panel_until>? AND t.scope='web' "
                     "AND u.role='admin' AND u.banned=0 AND t.created_at>?",
                     (_th(match[1]), time.time(), iso_at(time.time()-TOKEN_TTL))))


def require_admin(user):
    return (
        is_admin_role(user)
        and bool(user["totp_enabled"])
        and 0 <= time.time() - user["_mfa_at"] < ADMIN_MFA_TTL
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
        " LEFT JOIN (SELECT user_id, COUNT(*) c FROM (SELECT user_id FROM purchases"
        " UNION ALL SELECT user_id FROM orders_264) all_p GROUP BY user_id) p ON p.user_id = u.id"
        " LEFT JOIN (SELECT user_id, COUNT(*) c FROM inventory GROUP BY user_id) i ON i.user_id = u.id"
        " ORDER BY u.id"
    )
    subscribed = {r["user_id"] for r in _db(
        "SELECT DISTINCT user_id FROM purchases WHERE expires_at IS NULL OR expires_at='' OR expires_at>?", (now_iso(),)
    )}
    subscribed.update(r["user_id"] for r in _db("SELECT * FROM orders_264") if access_264(r)["active"])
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
            "has_sub": r["id"] in subscribed,
            "client_access": client_access(r),
            "cosmetics": r["cosmetics_cnt"],
        })
    return h.json_out({"success": True, "data": out, "count": len(out)})


@route("POST", "/api/admin/users/update")
def admin_update(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    try:
        uid = admin_int(body.get("userId"), 1, 2147483647)
    except (ValueError, TypeError):
        return h.json_out({"message": "Некорректный ID пользователя"}, 400)
    target = get_user_by_id(uid)
    if not target:
        return h.json_out({"message": "Пользователь не найден"}, 404)
    if target["role"] == "admin" and target["id"] != user["id"]:
        return h.json_out({"message": "Другого админа менять нельзя"}, 403)
    changes = {}
    if "role" in body:
        role = str(body["role"])
        if role not in ("user", "beta_tester", "moderator", "mediabeta", "admin"):
            return h.json_out({"message": "Неизвестная роль"}, 400)
        if target["id"] == user["id"] and role != "admin":
            return h.json_out({"message": "Нельзя снять админку с самого себя"}, 400)
        changes["role"] = role
    if "balance" in body:
        try:
            val = num(body["balance"])
            if val < 0:
                raise ValueError()
        except (TypeError, ValueError):
            return h.json_out({"message": "Некорректный баланс"}, 400)
        changes["balance"] = val
    if body.get("password"):
        if not isinstance(body["password"], str) or not 8 <= len(body["password"]) <= 256:
            return h.json_out({"message": "Пароль: 8–256 символов"}, 400)
        changes["pass_hash"] = hash_password(body["password"])
    if "username" in body:
        val = str(body["username"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9_]{3,20}", val):
            return h.json_out({"message": "Ник: 3-20 символов (латиница, цифры, _)"}, 400)
        changes["username"] = val
    if "email" in body:
        val = str(body["email"]).strip().lower()
        if len(val) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", val):
            return h.json_out({"message": "Некорректный email"}, 400)
        changes["email"] = val
    if body.get("reset_hwid"):
        changes.update(hwid="", hwid_bound_at="")
    if not changes:
        return h.json_out({"message": "Нет изменений"}, 400)

    def update(cur):
        for field in ("username", "email"):
            if field in changes:
                cur.execute("SELECT id FROM users WHERE lower(" + field + ")=lower(%s) AND id<>%s", (changes[field], uid))
                if cur.fetchone():
                    return "Ник занят" if field == "username" else "Email занят"
        cur.execute("UPDATE users SET " + ",".join(k + "=%s" for k in changes) + " WHERE id=%s", (*changes.values(), uid))
        if "pass_hash" in changes:
            cur.execute("DELETE FROM tokens WHERE user_id=%s AND token<>%s", (uid, user["_token"]))
        if "pass_hash" in changes or "hwid" in changes:
            cur.execute("DELETE FROM launcher_remember WHERE user_id=%s", (uid,))
        audit_cur(cur, user, "update_user", "user=%s fields=%s" % (uid, ",".join("password" if k == "pass_hash" else k for k in changes)))
        return None

    try:
        error = _tx(update)
    except psycopg2.IntegrityError:
        return h.json_out({"message": "Ник или email уже занят"}, 409)
    if error:
        return h.json_out({"message": error}, 409)
    u = get_user_by_id(uid)
    return h.json_out({"success": True, "data": user_json(u), "user": user_json(u)})


@route("GET", "/api/admin/grant-products")
def admin_grant_products(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    beta = [dict(p, duration=30 if p["id"] == 26401 else None) for p in plans_264()]
    return h.json_out({"success": True, "data": [dict(p, title=p["title"].replace("SnowClient —", "SnowClient 1.21.11 —")) for p in fetch_products()] + beta})


@route("POST", "/api/admin/users/grant")
def admin_grant(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    try:
        uid = admin_int(body.get("userId"), 1, 2147483647)
    except (ValueError, TypeError):
        return h.json_out({"message": "Некорректный ID пользователя"}, 400)
    target = get_user_by_id(uid)
    if not target:
        return h.json_out({"message": "Пользователь не найден"}, 404)
    if "amount" in body:
        try:
            amt = num(body.get("amount"))
        except (TypeError, ValueError):
            return h.json_out({"message": "Некорректная сумма"}, 400)
        if amt == 0:
            return h.json_out({"message": "Сумма должна отличаться от нуля"}, 400)
        def grant(cur):
            cur.execute("UPDATE users SET balance=balance+%s, total_deposits=total_deposits+GREATEST(%s,0) WHERE id=%s AND balance+%s>=0 RETURNING id", (amt, amt, uid, amt))
            if not cur.fetchone():
                return False
            audit_cur(cur, user, "grant_balance", "user=%s amount=%s" % (uid, amt))
            return True
        if not _tx(grant):
            return h.json_out({"message": "Недостаточно средств для списания"}, 400)
        u = get_user_by_id(uid)
        return h.json_out({"success": True, "message": "Начислено %.2f ₽" % amt, "data": user_json(u)})
    if "productId" in body:
        prod = find_product(body.get("productId"))
        if not prod:
            prod = next((dict(p, duration=30 if p["id"] == 26401 else None, price=0)
                         for p in plans_264() if str(p["id"]) == str(body.get("productId"))), None)
        if not prod:
            return h.json_out({"message": "Товар не найден"}, 400)
        def grant_subscription(cur):
            cur.execute("SELECT id FROM users WHERE id=%s FOR UPDATE", (uid,))
            if not cur.fetchone():
                return False
            _grant_product_cur(cur, uid, dict(prod, price=0), "admin")
            audit_cur(cur, user, "grant_product", "user=%s product=%s" % (uid, prod.get("id")))
            return True
        if not _tx(grant_subscription):
            return h.json_out({"message": "Пользователь не найден"}, 404)
        msg = "HWID сброшен" if is_hwid_reset(prod) else "Выдан: %s" % prod.get("title")
        return h.json_out({"success": True, "message": msg})
    if "cosmeticId" in body:
        try:
            cid = admin_int(body.get("cosmeticId"), 1, 2147483647)
        except (TypeError, ValueError):
            return h.json_out({"message": "Некорректная косметика"}, 400)
        def grant_cosmetic(cur):
            cur.execute("INSERT INTO inventory(user_id,cosmetic_id,active,granted_at) VALUES(%s,%s,0,%s) ON CONFLICT(user_id,cosmetic_id) DO NOTHING RETURNING cosmetic_id", (target["id"], cid, now_iso()))
            if not cur.fetchone():
                return False
            audit_cur(cur, user, "grant_cosmetic", "user=%s cosmetic=%s" % (uid, cid))
            return True
        if not _tx(grant_cosmetic):
            return h.json_out({"message": "Косметика уже выдана"}, 409)
        return h.json_out({"success": True, "message": "Косметика #%d выдана" % cid})
    return h.json_out({"message": "Нечего выдавать"}, 400)


@route("POST", "/api/admin/users/ban")
def admin_ban(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    try:
        uid = admin_int(body.get("userId"), 1, 2147483647)
    except (ValueError, TypeError):
        return h.json_out({"message": "Некорректный ID пользователя"}, 400)
    target = get_user_by_id(uid)
    if not target:
        return h.json_out({"message": "Пользователь не найден"}, 404)
    if target["role"] == "admin":
        return h.json_out({"message": "Нельзя заблокировать админа"}, 403)
    banned = 1 if body.get("banned", True) else 0
    audit(user, "ban" if banned else "unban", "user=%s" % uid)
    _db("UPDATE users SET banned=? WHERE id=?", (banned, uid))
    if banned:
        _db("DELETE FROM tokens WHERE user_id=?", (uid,))
        revoke_remember(uid)
    return h.json_out({"success": True, "banned": bool(banned)})


@route("GET", "/api/admin/keys")
def admin_keys(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    rows = _db(
        "SELECT k.*, u.username AS used_by_name FROM keys k LEFT JOIN users u ON u.id=k.used_by ORDER BY k.created_at DESC"
    )
    cats = {int(p["id"]): p.get("title") for p in fetch_products()}
    out = []
    for r in rows:
        out.append({
            "key": r["key"],
            "product_id": r["product_id"],
            "product_title": cats.get(r["product_id"], "Товар #%s" % r["product_id"]),
            "used_by": (r["used_by_name"] or "#%s" % r["used_by"]) if r["used_by"] is not None else None,
            "used_at": r["used_at"],
            "created_at": r["created_at"],
        })
    return h.json_out({"success": True, "data": out, "count": len(out)})


@route("POST", "/api/admin/keys/generate")
def admin_keys_gen(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    prod = find_product(body.get("productId"))
    if not prod:
        return h.json_out({"message": "Товар не найден"}, 400)
    try:
        cnt = admin_int(body.get("count", 1), 1, 50)
    except (TypeError, ValueError):
        return h.json_out({"message": "Количество: от 1 до 50"}, 400)
    prefix = re.sub(r"[^A-Z0-9]", "", str(body.get("prefix") or "SNOW").upper())[:8] or "SNOW"
    def generate(cur):
        created = []
        while len(created) < cnt:
            k = prefix + "-" + "-".join(secrets.token_hex(2).upper() for _ in range(4))
            cur.execute("INSERT INTO keys(key,product_id,created_by,created_at) VALUES(%s,%s,%s,%s) ON CONFLICT(key) DO NOTHING RETURNING key",
                        (k, int(prod["id"]), user["id"], now_iso()))
            if cur.fetchone():
                created.append(k)
        audit_cur(cur, user, "generate_keys", "product=%s count=%d" % (prod["id"], len(created)))
        return created
    created = _tx(generate)
    return h.json_out({"success": True, "keys": created, "data": created})


@route("DELETE", "/api/admin/keys")
def admin_keys_del(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    k = str(body.get("key") or "").strip().upper()
    if not k:
        return h.json_out({"message": "Ключ не указан"}, 400)
    def delete(cur):
        cur.execute("DELETE FROM keys WHERE upper(key)=%s AND used_by IS NULL RETURNING key", (k,))
        if not cur.fetchone():
            return False
        audit_cur(cur, user, "delete_key", k)
        return True
    if not _tx(delete):
        return h.json_out({"message": "Ключ уже использован или не найден"}, 409)
    return h.json_out({"success": True})


@route("GET", "/api/admin/promos")
def admin_promos(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    rows = _db("SELECT * FROM promocodes ORDER BY created_at DESC")
    out = [
        {
            "code": r["code"],
            "discount": r["discount"],
            "max_uses": r["max_uses"],
            "uses": r["uses"],
            "expires_at": r["expires_at"],
            "active": bool(r["active"]),
            "created_at": r["created_at"],
        }
        for r in rows
    ]
    return h.json_out({"success": True, "data": out})


def admin_int(value, minimum, maximum):
    """Accept an integer or integer string, never silently truncate a value."""
    if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value)):
        raise ValueError("invalid integer")
    result = int(value)
    if not minimum <= result <= maximum:
        raise ValueError("out of range")
    return result


@route("POST", "/api/admin/promos/create")
def admin_promos_create(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    code = str(body.get("code") or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{2,24}", code):
        return h.json_out({"message": "Код: 2-24 символа (латиница, цифры, - _)"}, 400)
    try:
        discount = admin_int(body.get("discount"), 1, 99)
        max_uses = admin_int(body.get("maxUses", 0), 0, 1000000)
        days = admin_int(body.get("days", 0), 0, 36500)
    except (ValueError, TypeError):
        return h.json_out({"message": "Скидка: 1–99%, лимит: 0–1000000, срок: 0–36500 дней. Только целые числа."}, 400)
    expires = iso_at(time.time() + days * 86400) if days else None

    def create(cur):
        cur.execute(
            "INSERT INTO promocodes(code,discount,max_uses,uses,expires_at,created_by,created_at,active)"
            " VALUES(%s,%s,%s,0,%s,%s,%s,1) ON CONFLICT(code) DO NOTHING RETURNING code",
            (code, discount, max_uses, expires, user["id"], now_iso()),
        )
        if not cur.fetchone():
            return False
        audit_cur(cur, user, "create_promo", "%s -%d%%" % (code, discount))
        return True

    if not _tx(create):
        return h.json_out({"message": "Такой промокод уже существует (в том числе отключённый)"}, 409)
    return h.json_out({"success": True, "code": code})


@route("DELETE", "/api/admin/promos")
def admin_promos_del(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    code = str(body.get("code") or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_-]{2,24}", code):
        return h.json_out({"message": "Некорректный код"}, 400)

    def deactivate(cur):
        cur.execute("UPDATE promocodes SET active=0 WHERE code=%s AND active=1 RETURNING code", (code,))
        if not cur.fetchone():
            return False
        audit_cur(cur, user, "delete_promo", code)
        return True

    if not _tx(deactivate):
        return h.json_out({"message": "Промокод уже отключён или не найден"}, 404)
    return h.json_out({"success": True})


@route("POST", "/api/partnerships")
def submit_partnership(h, body, user):
    if not user or user.get("_scope") != "web":
        return h.json_out({"message": "Сначала войдите в аккаунт"}, 401)
    if limited("creator:%s" % user["id"], 6, 600):
        return h.json_out({"message": "Слишком много заявок. Попробуйте через 10 минут."}, 429)
    platform = str(body.get("platform") or "")
    host = {"YouTube": "youtube.com", "TikTok": "tiktok.com"}.get(platform)
    channel = str(body.get("channel") or "").strip()
    contact = str(body.get("contact") or "").strip()
    if not host or not 1 <= len(channel) <= 300 or not 2 <= len(contact) <= 80:
        return h.json_out({"message": "Проверьте ссылку и контакт для связи"}, 400)
    try:
        url = urlsplit(channel if "://" in channel else "https://" + channel)
    except ValueError:
        return h.json_out({"message": "Проверьте ссылку на канал"}, 400)
    pattern = r"/@[^/\\?#\s]+/?" if platform == "TikTok" else r"/(?:@|channel/|user/|c/)[^/\\?#\s]+/?"
    if (url.scheme not in ("http", "https") or url.netloc.lower() not in (host, "www."+host, "m."+host)
            or not re.fullmatch(pattern, url.path)):
        return h.json_out({"message": "Укажите ссылку на канал " + platform + ", например " + host + "/@channel"}, 400)
    _run("INSERT INTO partnerships(user_id,platform,channel,contact,submitted_at) VALUES(?,?,?,?,?) "
         "ON CONFLICT(user_id,platform) DO UPDATE SET channel=EXCLUDED.channel, "
         "contact=EXCLUDED.contact,submitted_at=EXCLUDED.submitted_at",
         (user["id"], platform, "https://www."+host+url.path, contact, now_iso()), False)
    return h.json_out({"success": True, "message": "Заявка на " + platform + " сохранена. Команда свяжется с вами по указанному контакту."})


@route("GET", "/api/admin/partnerships")
def admin_partnerships(h, body, user):
    if not require_admin(user):
        return h.json_out({"message":"Нет доступа"}, 403)
    rows = _db("SELECT p.*,u.username FROM partnerships p JOIN users u ON u.id=p.user_id ORDER BY submitted_at DESC")
    return h.json_out({"success":True,"data":rows})


@route("GET", "/api/admin/purchases")
def admin_purchases(h, body, user):
    if not require_admin(user):
        return h.json_out({"message":"Нет доступа"}, 403)
    rows = _db("""
        SELECT u.username, p.* FROM (
            SELECT user_id,title,price,source,purchased_at,expires_at,product_id
            FROM purchases
            UNION ALL
            SELECT user_id,title,amount,'preorder',purchased_at,NULL,product_id
            FROM orders_264
        ) p JOIN users u ON u.id=p.user_id
        ORDER BY p.purchased_at DESC LIMIT 500
    """)
    for row in rows:
        if row["source"] == "preorder":
            row.update(access_264(row))
    return h.json_out({"success":True, "data":rows})


@route("GET", "/api/admin/stats")
def admin_stats(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    r = _db1(
        "SELECT"
        " (SELECT COUNT(*) FROM users) AS users,"
        " (SELECT COUNT(*) FROM purchases) + (SELECT COUNT(*) FROM orders_264) AS purchases,"
        " (SELECT COALESCE(SUM(price), 0) FROM purchases WHERE source IN ('buy','pay'))"
        " + (SELECT COALESCE(SUM(amount),0) FROM orders_264) AS revenue,"
        " (SELECT COUNT(*) FROM keys WHERE used_by IS NULL) AS free_keys,"
        " (SELECT COUNT(*) FROM purchases WHERE source = 'pay') + (SELECT COUNT(*) FROM orders_264) AS paid_orders"
    )
    d = {
        "users": r["users"],
        "purchases": r["purchases"],
        "revenue": round(float(r["revenue"]), 2),
        "free_keys": r["free_keys"],
        "paid_orders": r["paid_orders"],
    }
    return h.json_out({"success": True, "data": d})


_B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def _totp_code(secret, step=None):
    if step is None:
        step = int(time.time()) // 30
    pad = (8 - len(secret) % 8) % 8
    key = base64.b32decode(secret.upper() + "=" * pad)
    digest = hmac.new(key, step.to_bytes(8, "big"), hashlib.sha1).digest()
    off = digest[-1] & 0x0F
    code = (int.from_bytes(digest[off:off + 4], "big") & 0x7FFFFFFF) % 1000000
    return "%06d" % code


def _totp_verify(secret, code) -> int | None:
    code = re.sub(r"\s+", "", str(code or ""))
    if not secret or not re.fullmatch(r"\d{6}", code):
        return None
    now = int(time.time()) // 30
    matched = None
    for d in (-1, 0, 1):
        step = now + d
        if secrets.compare_digest(_totp_code(secret, step), code):
            matched = step
    return matched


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
        return h.json_out({"message": "2FA уже подключена"}, 400)
    secret = "".join(_B32[b & 31] for b in os.urandom(20))
    if not _db1("UPDATE users SET totp_secret=? WHERE id=? AND totp_enabled=0 RETURNING id", (secret, user["id"])):
        return h.json_out({"message":"2FA уже подключена"}, 409)
    issuer = urllib.parse.quote("SnowClient")
    label = urllib.parse.quote("SnowClient:" + user["username"])
    uri = "otpauth://totp/%s?secret=%s&issuer=%s" % (label, secret, issuer)
    return h.json_out({"success": True, "secret": secret, "uri": uri})


@route("POST", "/api/admin/mfa/verify")
def admin_mfa_verify(h, body, user):
    if not is_admin_role(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    k = "mfa:%s" % user["id"]
    if limited("verify:"+k, 5, 900):
        return h.json_out({"message": "Слишком много попыток. Подождите 15 минут"}, 429)
    matched_step = _totp_verify(user["totp_secret"], body.get("code"))
    if matched_step is None:
        note_fail(k, 900)
        return h.json_out({"message": "Неверный код"}, 401)
    claimed = _db1(
        "UPDATE users SET totp_last_step=?, totp_enabled=1"
        " WHERE id=? AND COALESCE(totp_last_step, 0) < ? AND totp_secret=?"
        " RETURNING id",
        (matched_step, user["id"], matched_step, user["totp_secret"]),
    )
    if not claimed:
        note_fail(k, 900)
        return h.json_out({"message": "Этот код уже был использован. Дождитесь нового кода"}, 401)
    if not user["totp_enabled"]:
        audit(user, "mfa_enabled", "")
    _db("DELETE FROM rate_limits WHERE bucket_key=?", ("verify:"+k,))
    _db("UPDATE tokens SET mfa_at=? WHERE token=?", (time.time(), user["_token"]))
    return h.json_out({"success": True})


def audit_cur(cur, user, action, detail=""):
    cur.execute(
        "INSERT INTO audit(ts,admin_id,admin_name,action,detail) VALUES(%s,%s,%s,%s,%s)",
        (now_iso(), user["id"], user["username"], action, str(detail)[:500]),
    )


def audit(user, action, detail=""):
    _db(
        "INSERT INTO audit(ts,admin_id,admin_name,action,detail) VALUES(?,?,?,?,?)",
        (now_iso(), user["id"], user["username"], action, str(detail)[:500]),
    )


@route("GET", "/api/admin/audit")
def admin_audit(h, body, user):
    if not require_admin(user):
        return h.json_out({"message": "Доступ только для админа"}, 403)
    rows = _db("SELECT * FROM audit ORDER BY id DESC LIMIT 100")
    out = [
        {"ts": r["ts"], "admin": r["admin_name"], "action": r["action"], "detail": r["detail"]}
        for r in rows
    ]
    return h.json_out({"success": True, "data": out})


_ATTEMPTS_BY_NS = {}
_ATTEMPTS_LOCK = threading.Lock()
_ATTEMPTS_PER_NS_MAX = 4096
_DB_PERSISTED_RL_NS = frozenset({"mfa", "id", "lnc_id", "admin_id", "admin_lnc_id", "pw", "key_u", "launch_cd"})
_RL_LAST_DB_SWEEP = 0.0


def _rl_namespace(key: str) -> str:
    return key.split(":", 1)[0] if ":" in key else "default"


def throttled(key, limit, window=900):
    now = time.time()
    ns = _rl_namespace(key)
    with _ATTEMPTS_LOCK:
        bucket = _ATTEMPTS_BY_NS.get(ns)
        if bucket:
            arr = [t for t in bucket.get(key, ()) if now - t < window]
            if arr:
                bucket[key] = arr
            else:
                bucket.pop(key, None)
            if len(arr) >= limit:
                return True
            if key not in bucket and len(bucket) >= _ATTEMPTS_PER_NS_MAX:
                # Sweep expired keys across this namespace before deciding fail-closed
                stale_keys = [
                    k for k, ts_list in bucket.items()
                    if not any(now - t < window for t in ts_list)
                ]
                for k in stale_keys:
                    del bucket[k]
                if len(bucket) >= _ATTEMPTS_PER_NS_MAX:
                    return True  # fail-closed on namespace flood, NEVER evict active counters

    if ns in _DB_PERSISTED_RL_NS:
        try:
            row = _db1(
                "SELECT hits FROM rate_limits WHERE bucket_key=? AND reset_at>?",
                (key, now),
            )
            if row and int(row["hits"]) >= limit:
                return True
        except Exception as exc:
            logger.error("DB rate_limit check failed for %s: %s", ns, exc)
    return False


def note_fail(key, window=900):
    global _RL_LAST_DB_SWEEP
    now = time.time()
    ns = _rl_namespace(key)
    do_db_sweep = False
    with _ATTEMPTS_LOCK:
        bucket = _ATTEMPTS_BY_NS.setdefault(ns, {})
        if key not in bucket and len(bucket) >= _ATTEMPTS_PER_NS_MAX:
            stale_keys = [
                k for k, ts_list in list(bucket.items())
                if not any(now - t < max(window, 3600) for t in ts_list)
            ]
            for k in stale_keys:
                del bucket[k]
        if key in bucket or len(bucket) < _ATTEMPTS_PER_NS_MAX:
            arr = [t for t in bucket.get(key, ()) if now - t < max(window, 3600)]
            arr.append(now)
            bucket[key] = arr
        if ns in _DB_PERSISTED_RL_NS and (now - _RL_LAST_DB_SWEEP) > 60.0:
            _RL_LAST_DB_SWEEP = now
            do_db_sweep = True

    if ns in _DB_PERSISTED_RL_NS:
        try:
            if do_db_sweep:
                _db("DELETE FROM rate_limits WHERE reset_at<?", (now,))
            _db(
                "INSERT INTO rate_limits(bucket_key, hits, reset_at) VALUES(?, 1, ?)"
                " ON CONFLICT (bucket_key) DO UPDATE SET"
                " hits = CASE WHEN rate_limits.reset_at <= ? THEN 1 ELSE rate_limits.hits + 1 END,"
                " reset_at = CASE WHEN rate_limits.reset_at <= ? THEN EXCLUDED.reset_at ELSE rate_limits.reset_at END",
                (key, now + window, now, now),
            )
        except Exception as exc:
            logger.error("DB rate_limit update failed for %s: %s", ns, exc)


_EXTRA_TABLES = """
CREATE TABLE IF NOT EXISTS email_codes(
    email TEXT NOT NULL, purpose TEXT NOT NULL, challenge TEXT NOT NULL UNIQUE,
    digest TEXT NOT NULL, username TEXT NOT NULL, credential TEXT NOT NULL,
    user_id INTEGER, issued DOUBLE PRECISION NOT NULL, attempts INTEGER NOT NULL,
    PRIMARY KEY(email,purpose)
);
CREATE INDEX IF NOT EXISTS email_codes_issued ON email_codes(issued);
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
    created_by INTEGER,
    created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS promo_uses(
    code TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    order_id TEXT NOT NULL,
    discount INTEGER NOT NULL,
    amount DOUBLE PRECISION NOT NULL,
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
    created_at DOUBLE PRECISION NOT NULL,
    version TEXT NOT NULL DEFAULT '1.21.11',
    user_id INTEGER
);
CREATE TABLE IF NOT EXISTS rate_limits(
    bucket_key TEXT PRIMARY KEY,
    hits INTEGER NOT NULL DEFAULT 1,
    reset_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rate_limits_reset ON rate_limits(reset_at);
CREATE TABLE IF NOT EXISTS used_nonces(
    nonce TEXT PRIMARY KEY,
    expires_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_used_nonces_exp ON used_nonces(expires_at);
"""


def _ensure_ephemeral_table_schema(table_name: str, required_cols: set):
    rows = _db(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = current_schema() AND table_name = ?",
        (table_name,),
    )
    if rows:
        existing = {r["column_name"] for r in rows}
        if not required_cols.issubset(existing):
            logger.warning("Recreating legacy ephemeral table %s (cols=%s)", table_name, sorted(existing))
            _run(f"DROP TABLE IF EXISTS {table_name}", (), False)


def migrate():
    _ensure_ephemeral_table_schema("rate_limits", {"bucket_key", "hits", "reset_at"})
    _ensure_ephemeral_table_schema("used_nonces", {"nonce", "expires_at"})
    _ensure_ephemeral_table_schema("session_paks", {"token", "session_key", "hwid", "created_at", "version"})
    _exec_script(_EXTRA_TABLES)
    _run("DELETE FROM rate_limits WHERE bucket_key LIKE ?", ("launch_cd:%",), False)
    _exec_script("""
        ALTER TABLE promocodes ADD COLUMN IF NOT EXISTS created_by INTEGER;
        ALTER TABLE audit ADD COLUMN IF NOT EXISTS admin_id INTEGER;
        ALTER TABLE audit ADD COLUMN IF NOT EXISTS admin_name TEXT;
        ALTER TABLE payments ADD COLUMN IF NOT EXISTS payment_method TEXT;
        ALTER TABLE payments ADD COLUMN IF NOT EXISTS pay_url TEXT;
        CREATE INDEX IF NOT EXISTS active_payments_by_user ON payments(user_id,status);
        ALTER TABLE tokens ADD COLUMN IF NOT EXISTS panel_ticket TEXT;
        ALTER TABLE tokens ADD COLUMN IF NOT EXISTS panel_until DOUBLE PRECISION;
        CREATE UNIQUE INDEX IF NOT EXISTS panel_ticket_idx ON tokens(panel_ticket) WHERE panel_ticket IS NOT NULL;
        CREATE TABLE IF NOT EXISTS partnerships(
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            platform TEXT NOT NULL CHECK(platform IN ('YouTube','TikTok')),
            channel TEXT NOT NULL,
            contact TEXT NOT NULL,
            submitted_at TEXT NOT NULL,
            PRIMARY KEY(user_id,platform)
        );
        CREATE TABLE IF NOT EXISTS orders_264(
            user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            product_id INTEGER NOT NULL CHECK(product_id IN (26401,26402,26403)),
            order_id TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL, amount INTEGER NOT NULL,
            purchased_at TEXT NOT NULL, payment_method TEXT
        );
        ALTER TABLE purchases ADD COLUMN IF NOT EXISTS payment_method TEXT;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS last_daily DOUBLE PRECISION NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS banned INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_secret TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_enabled INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS totp_last_step BIGINT NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS terms_accepted_at TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS terms_version TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS hwid TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS hwid_bound_at TEXT DEFAULT '';
        ALTER TABLE users ADD COLUMN IF NOT EXISTS launch_count INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE users ADD COLUMN IF NOT EXISTS last_launch_at TEXT DEFAULT '';
        ALTER TABLE tokens ADD COLUMN IF NOT EXISTS mfa_at DOUBLE PRECISION NOT NULL DEFAULT 0;
        ALTER TABLE tokens ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'web';
        ALTER TABLE tokens ADD COLUMN IF NOT EXISTS client_version TEXT NOT NULL DEFAULT '';
        ALTER TABLE session_paks ADD COLUMN IF NOT EXISTS user_id INTEGER;
        ALTER TABLE launcher_remember ADD COLUMN IF NOT EXISTS used INTEGER NOT NULL DEFAULT 0;
    """)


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
    ".txt": "text/plain; charset=utf-8",
}

_FORBIDDEN_STATIC_EXTS = frozenset({
    ".exe", ".dll", ".zip", ".bin", ".py", ".pyc", ".pyo",
    ".sh", ".bat", ".cmd", ".ps1", ".pem", ".key", ".env", ".sql", ".patch",
})

PAGES = {
    "/documents": "documents.html",
    "/documents/": "documents.html",
    "/": "index.html",
    "/login": "index.html",
    "/register": "index.html",
    "/cabinet": "cabinet.html",
    "/dashboard": "cabinet.html",

    "/terms": "terms.html",
    "/privacy": "privacy.html",
    "/rules": "rules.html",
    "/oferta": "terms.html",
}

TEXT_EXT = {".html", ".css", ".js", ".json", ".svg", ".txt"}


def _safe_join(base, rel):
    rel = rel.lstrip("/").replace("\\", "/")
    base = os.path.realpath(base)
    full = os.path.realpath(os.path.join(base, rel))
    if not (full == base or full.startswith(base + os.sep)):
        return None
    return full


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "web"
    sys_version = ""

    def setup(self):
        self.request.settimeout(15.0)
        super().setup()

    def log_message(self, fmt, *args):
        logger.debug("HTTP %s - %s", self.client_ip(), fmt % args)

    def client_ip(self):
        peer = self.client_address[0]
        if TRUST_PROXY and _is_trusted_proxy_peer(peer):
            cf_ip = (self.headers.get("CF-Connecting-IP") or "").strip()
            if cf_ip and len(cf_ip) <= 64:
                try:
                    return str(ipaddress.ip_address(cf_ip))
                except ValueError:
                    pass
            xff = [p.strip() for p in (self.headers.get("X-Forwarded-For") or "").split(",") if p.strip()]
            for candidate in reversed(xff):
                if len(candidate) <= 64 and not _is_trusted_proxy_peer(candidate):
                    try:
                        return str(ipaddress.ip_address(candidate))
                    except ValueError:
                        break
        return peer

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        ticket = getattr(self, "panel_cookie", None)
        if ticket:
            self.panel_cookie = None
            self.send_header("Set-Cookie", f"snow_panel={ticket}; Path=/; Max-Age=120; HttpOnly; Secure; SameSite=Strict")
        clean_path = unquote(urlsplit(self.path).path)
        if clean_path in ("/admin", "/admin/", "/admin.html", "/admin.js"):
            self.send_header("Cache-Control", "no-store")
        if clean_path in ("/admin", "/admin/", "/admin.html"):
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self' https://challenges.cloudflare.com; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
                "img-src 'self' data:; connect-src 'self' https://challenges.cloudflare.com; "
                "frame-src https://challenges.cloudflare.com; frame-ancestors 'none'; object-src 'none'; "
                "base-uri 'none'; form-action 'self'",
            )
        super().end_headers()

    def bearer_token(self):
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        return None

    def current_user(self):
        return get_user_by_token(self.bearer_token())

    def json_out(self, obj, code=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_bytes(self, data, ctype, cache="public, max-age=86400"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve_file(self, path, cache="public, max-age=86400"):
        if not path or not os.path.isfile(path):
            self.send_error(404)
            return
        ext = os.path.splitext(path)[1].lower()
        if ext in _FORBIDDEN_STATIC_EXTS or ext not in MIME:
            self.send_error(404)
            return
        ctype = MIME[ext]
        if ext in (".html", ".js", ".css") and cache != "no-store":
            cache = "no-cache"
        if ext in TEXT_EXT and SITE_URL:
            with open(path, "rb") as f:
                data = f.read().replace(b"https://snowclient.ru", SITE_URL.encode("utf-8"))
            return self.send_bytes(data, ctype, cache)

        size = os.path.getsize(path)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(size))
        self.end_headers()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def read_body(self, limit=MAX_JSON):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n < 0:
            return None
        if n == 0:
            return b""
        if n > limit:
            return False
        chunks, rem = [], n
        while rem > 0:
            chunk = self.rfile.read(min(rem, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            rem -= len(chunk)
        return b"".join(chunks) if not rem else None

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
        raw_path = urlsplit(self.path).path
        path = unquote(raw_path)

        try:
            if (self.headers.get("Transfer-Encoding") is not None
                    or len(self.headers.get_all("Content-Length", [])) > 1
                    or (not path.startswith("/api/") and self.headers.get("Content-Length", "0") != "0")):
                self.close_connection = True
                return self.send_error(400)
            self.raw_body = b""
            if path.startswith("/api/"):
                raw = self.read_body(MAX_UPLOAD if path in UPLOAD_PATHS else MAX_JSON)
                if raw is None or raw is False:
                    self.close_connection = True
                if raw is None:
                    return self.json_out({"message": "Некорректный заголовок Content-Length"}, 400)
                if raw is False:
                    return self.json_out({"message": "Слишком большой запрос"}, 413)
                self.raw_body = raw
                body = raw
                if path not in UPLOAD_PATHS:
                    if raw:
                        try:
                            body = json.loads(raw.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            return self.json_out({"message": "Некорректный JSON"}, 400)
                    else:
                        body = {}

                if path not in UPLOAD_PATHS and not isinstance(body, dict):
                    return self.json_out({"message": "Ожидается объект JSON"}, 400)
                user = self.current_user()
                if user and user.get("_scope") == "loader" and (method, path) not in LOADER_ALLOWED:
                    return self.json_out({"message": "Не авторизован"}, 401)
                if path.startswith("/api/admin/"):
                    if not is_admin_role(user):
                        return self.json_out({"message":"Нет доступа"}, 403)
                    if path not in ("/api/admin/entry", "/api/admin/mfa/status", "/api/admin/mfa/enroll", "/api/admin/mfa/verify") and not require_admin(user):
                        return self.json_out({"message":"Подтвердите вход по коду"}, 403)
                fn = ROUTES.get((method, path))
                if fn:
                    return fn(self, body, user)
                for m, pat, pfn in PREFIX_ROUTES:
                    if m == method:
                        mo = pat.match(path)
                        if mo:
                            return pfn(self, mo, body, user)
                if method == "GET" and any(path == p or path.startswith(p) for p in PROXY_PUBLIC_GET):
                    if path == "/api/products":
                        return self.json_out({"success": True, "data": [p for p in fetch_products() if not p.get("hidden")]})
                    return self.json_out({"success": True, "data": []})
                return self.json_out({"message": "Not found"}, 404)

            if method != "GET":
                self.send_error(405)
                return

            if path in ("/admin", "/admin/", "/admin.html", "/admin.js"):
                if not panel_allowed(self):
                    return self.send_error(404)
                name = "admin.js" if path == "/admin.js" else "admin.html"
                return self.serve_file(os.path.join(ROOT, name), "no-store")
            if path in PAGES:
                return self.serve_file(os.path.join(ROOT, PAGES[path]))
            if path.startswith("/static/"):
                if os.path.splitext(path)[1].lower() in _FORBIDDEN_STATIC_EXTS:
                    self.send_error(404)
                    return
                return self.serve_file(_safe_join(os.path.join(ROOT, "static"), path[8:]))
            if path.startswith("/assets/"):
                if os.path.splitext(path)[1].lower() in _FORBIDDEN_STATIC_EXTS:
                    self.send_error(404)
                    return
                return self.serve_file(_safe_join(os.path.join(ROOT, "assets"), path[8:]))
            if path.startswith("/uploads/local/"):
                name = os.path.basename(path)
                uext = os.path.splitext(name)[1].lower()
                if uext not in (".png", ".jpg", ".jpeg", ".gif", ".webp"):
                    self.send_error(404)
                    return
                row = _db1("SELECT data FROM uploads WHERE name=?", (name,))
                if row:
                    ctype = MIME[uext]
                    return self.send_bytes(bytes(row["data"]), ctype)
                return self.serve_file(_safe_join(UPLOADS_LOCAL, path[15:]))
            if path == "/favicon.ico":
                return self.serve_file(_safe_join(ROOT, "favicon.ico"))
            ext = os.path.splitext(path)[1].lower()
            if not re.fullmatch(r"/[A-Za-z0-9_.-]+", path) or path.lower().startswith("/admin"):
                return self.send_error(404)
            if ext in MIME and ext not in _FORBIDDEN_STATIC_EXTS and ext != ".txt" and "/" not in path.lstrip("/"):
                return self.serve_file(_safe_join(ROOT, path.lstrip("/")))
            self.send_error(404)
        except Exception as e:
            logger.exception("Unhandled exception in _dispatch [%s %s]: %s", method, path, e)
            try:
                self.json_out({"message": "Внутренняя ошибка сервера"}, 500)
            except Exception:
                pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def process_request(self, request, client_address):
        if not _REQ_SEM.acquire(timeout=2.0):
            self.shutdown_request(request)
            return
        try:
            t = threading.Thread(
                target=self._process_request_guarded,
                args=(request, client_address),
                daemon=self.daemon_threads,
            )
            t.start()
        except Exception:
            _REQ_SEM.release()
            self.shutdown_request(request)
            raise

    def _process_request_guarded(self, request, client_address):
        try:
            self.process_request_thread(request, client_address)
        finally:
            _REQ_SEM.release()


def main():
    _validate_crypto_env()
    os.makedirs(UPLOADS_LOCAL, exist_ok=True)
    init_db()
    migrate()
    threading.Thread(target=purge_mail_codes, daemon=True).start()
    if not RESEND_API_KEY:
        logger.warning("RESEND_API_KEY is missing. Registration and password recovery are unavailable.")
    if CRYPTO_TOKEN:
        threading.Thread(target=reconcile_orders, daemon=True).start()
    srv = Server(("0.0.0.0", PORT), Handler)
    logger.info("SnowClient server ready on http://0.0.0.0:%d", PORT)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        logger.info("Server shutting down via KeyboardInterrupt")


if __name__ == "__main__":
    main()
