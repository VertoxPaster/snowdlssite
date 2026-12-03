import calendar
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HOST = os.getenv("SNOW_HOST", "0.0.0.0")
PORT = int(os.getenv("PORT") or os.getenv("SNOW_PORT", "8443"))
DB_PATH = Path(os.getenv("SNOW_DB_PATH", "./snowclient.db"))
UPLOADS_DIR = Path(os.getenv("SNOW_UPLOADS_DIR", "./uploads/local"))

TOKEN_TTL = 30 * 24 * 3600      # 30 дней для web / loader_remember
LOADER_TTL = 5 * 60             # 5 минут для одноразового токена проброса
HMAC_SECRET = os.getenv("SNOW_HMAC_SECRET", "change-me-in-production-snow-secret").encode("utf-8")

# Конфигурация файлов и ссылок лаунчера (подставь свои актуальные URL/SHA-256)
LAUNCHER_URLS = {
    "archive": os.getenv("SNOW_URL_ARCHIVE", "https://snowdlc.xyz/files/client_archive.zip"),
    "stub": os.getenv("SNOW_URL_STUB", "https://snowdlc.xyz/files/stub.dll"),
    "pak": os.getenv("SNOW_URL_PAK", "https://snowdlc.xyz/files/client.pak"),
    "guard": os.getenv("SNOW_URL_GUARD", "https://snowdlc.xyz/files/guard.exe"),
    "java": os.getenv("SNOW_URL_JAVA", "https://snowdlc.xyz/files/jdk21.zip"),
    "java_fallback": os.getenv("SNOW_URL_JAVA_FB", ""),
    "update": os.getenv("SNOW_URL_UPDATE", "https://snowdlc.xyz/cabinet#client"),
    "discord": os.getenv("SNOW_URL_DISCORD", "https://discord.com/invite/7pJcgXMPKj"),
    "telegram": os.getenv("SNOW_URL_TELEGRAM", "https://t.me/Snowdls"),
    "support": os.getenv("SNOW_URL_SUPPORT", "https://discord.com/invite/7pJcgXMPKj"),
}

LAUNCHER_HASHES = {
    "stub_sha256": os.getenv("SNOW_SHA_STUB", ""),
    "pak_sha256": os.getenv("SNOW_SHA_PAK", ""),
    "dll_sha256": os.getenv("SNOW_SHA_DLL", ""),
}

ROUTES: dict[tuple[str, str], callable] = {}
_DB_LOCK = threading.Lock()


def route(method: str, path: str):
    def deco(fn):
        ROUTES[(method.upper(), path)] = fn
        return fn
    return deco


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _th(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _hash_password(password: str, salt: str | None = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"{salt}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    if not stored or "$" not in stored:
        return False
    salt, digest = stored.split("$", 1)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return hmac.compare_digest(dk.hex(), digest)


def _get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _DB_LOCK:
        conn = _get_conn()
        try:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'user',
                    avatar TEXT NOT NULL DEFAULT '',
                    hwid TEXT NOT NULL DEFAULT '',
                    banned INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS purchases (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    plan TEXT NOT NULL DEFAULT 'standard',
                    purchased_at TEXT NOT NULL,
                    expires_at TEXT,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS tokens (
                    token TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    scope TEXT NOT NULL,
                    hwid TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
                );
                """
            )
            conn.commit()
        finally:
            conn.close()


def _db1(sql: str, params: tuple = ()) -> dict | None:
    with _DB_LOCK:
        conn = _get_conn()
        try:
            row = conn.execute(sql, params).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def _db(sql: str, params: tuple = ()) -> None:
    with _DB_LOCK:
        conn = _get_conn()
        try:
            conn.execute(sql, params)
            conn.commit()
        finally:
            conn.close()


def _db_returning(sql: str, params: tuple = ()) -> dict | None:
    """Для запросов, которые меняют данные и возвращают строку (RETURNING)."""
    with _DB_LOCK:
        conn = _get_conn()
        try:
            rows = conn.execute(sql, params).fetchall()
            conn.commit()
            return dict(rows[0]) if rows else None
        finally:
            conn.close()


def issue_token(user_id: int, scope: str, hwid: str = "") -> str:
    raw = secrets.token_urlsafe(36)
    hashed = _th(raw)
    _db(
        "INSERT OR REPLACE INTO tokens (token, user_id, scope, hwid, created_at) VALUES (?, ?, ?, ?, ?)",
        (hashed, user_id, scope, hwid, int(time.time())),
    )
    return raw


def get_user_by_token(raw_token: str | None) -> dict | None:
    if not raw_token:
        return None
    hashed = _th(raw_token.strip())
    row = _db1(
        "SELECT token, user_id, scope, hwid, created_at FROM tokens WHERE token=?",
        (hashed,),
    )
    if not row:
        return None
    ttl = TOKEN_TTL if row["scope"] in ("web", "loader_remember") else LOADER_TTL
    if int(time.time()) - int(row["created_at"]) > ttl:
        _db("DELETE FROM tokens WHERE token=?", (hashed,))
        return None

    user = _db1("SELECT * FROM users WHERE id=?", (row["user_id"],))
    if not user or int(user.get("banned", 0)) != 0:
        return None
    user["_token"] = hashed
    user["_scope"] = row["scope"]
    user["_token_hwid"] = row["hwid"]
    return user


def subscription_info(u: dict) -> dict:
    """Остаток, общий срок в днях и точная дата окончания подписки для лаунчера."""
    lifetime = {
        "sub_lifetime": True,
        "sub_left": -3,
        "sub_total": -3,
        "sub_expires_at": None,
    }
    if u.get("role") in ("admin", "beta_tester", "moderator"):
        return lifetime
    if _db1(
        "SELECT id FROM purchases WHERE user_id=? AND (expires_at IS NULL OR expires_at='') LIMIT 1",
        (u["id"],),
    ):
        return lifetime

    now = now_iso()
    last = _db1(
        "SELECT expires_at FROM purchases WHERE user_id=? AND expires_at > ? ORDER BY expires_at DESC LIMIT 1",
        (u["id"], now),
    )
    first = _db1(
        "SELECT purchased_at FROM purchases WHERE user_id=? AND expires_at > ? ORDER BY purchased_at ASC LIMIT 1",
        (u["id"], now),
    )
    none_sub = {
        "sub_lifetime": False,
        "sub_left": -1,
        "sub_total": 0,
        "sub_expires_at": None,
    }
    if not last or not first:
        return none_sub

    try:
        parse_ts = lambda s: calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
        end = parse_ts(last["expires_at"])
        start = parse_ts(first["purchased_at"])
    except (ValueError, TypeError):
        return none_sub

    left = max(0, -int(-(end - time.time()) // 86400))
    total = max(left, int(round((end - start) / 86400)))
    return {
        "sub_lifetime": False,
        "sub_left": left,
        "sub_total": total,
        "sub_expires_at": last["expires_at"],
    }


def _build_session_payload(u: dict, hwid: str, nonce: str, client_pub: str, remember_token: str = "") -> dict:
    sub = subscription_info(u)
    material = f"{u['id']}:{u['username']}:{hwid}:{nonce}:{client_pub}".encode("utf-8")
    session_verifier = hmac.new(HMAC_SECRET, material, hashlib.sha256).hexdigest()
    key_envelope = hmac.new(
        HMAC_SECRET,
        f"env:{nonce}:{hwid}:{client_pub}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    payload = {
        "status": "ok",
        "username": u["username"],
        "avatar": u.get("avatar") or "",
        "hwid": hwid,
        "sub_lifetime": sub["sub_lifetime"],
        "sub_left": sub["sub_left"],
        "sub_total": sub["sub_total"],
        "sub_expires_at": sub["sub_expires_at"],
        "key_envelope": key_envelope,
        "session_verifier": session_verifier,
        "stub_sha256": LAUNCHER_HASHES["stub_sha256"],
        "pak_sha256": LAUNCHER_HASHES["pak_sha256"],
        "dll_sha256": LAUNCHER_HASHES["dll_sha256"],
        "urls": LAUNCHER_URLS,
    }
    if remember_token:
        payload["remember_token"] = remember_token
    return payload


def _bind_or_check_hwid(u: dict, hwid: str) -> tuple[bool, str]:
    if not hwid:
        return False, "HWID не передан"
    bound = (u.get("hwid") or "").strip()
    if not bound:
        _db("UPDATE users SET hwid=? WHERE id=?", (hwid, u["id"]))
        return True, ""
    if not hmac.compare_digest(bound, hwid):
        return False, "Аккаунт привязан к другому устройству (HWID)"
    return True, ""


@route("POST", "/api/launcher/auth")
def launcher_auth(h, body, _user):
    if not isinstance(body, dict):
        return h.json_out({"status": "error", "message": "Некорректный запрос"}, 400)

    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    hwid = str(body.get("hwid") or "").strip()
    nonce = str(body.get("nonce") or "").strip()
    client_pub = str(body.get("client_pub") or "").strip()
    remember = bool(body.get("remember", False))

    if not username or not password:
        return h.json_out({"status": "error", "message": "Введите логин и пароль"}, 400)
    if not nonce or not client_pub:
        return h.json_out({"status": "error", "message": "Отсутствуют параметры защищённой сессии"}, 400)

    u = _db1("SELECT * FROM users WHERE LOWER(username)=LOWER(?)", (username,))
    if not u or not _verify_password(password, u["password_hash"]):
        return h.json_out({"status": "error", "message": "Неверный логин или пароль"}, 401)
    if int(u.get("banned", 0)) != 0:
        return h.json_out({"status": "error", "message": "Аккаунт заблокирован"}, 403)

    ok_hwid, err_msg = _bind_or_check_hwid(u, hwid)
    if not ok_hwid:
        return h.json_out({"status": "error", "message": err_msg}, 403)

    remember_token = issue_token(u["id"], "loader_remember", hwid) if remember else ""
    return h.json_out(_build_session_payload(u, hwid, nonce, client_pub, remember_token), 200)


@route("POST", "/api/launcher/web-session")
def launcher_web_session(h, body, _user):
    if not isinstance(body, dict):
        return h.json_out({"status": "error", "message": "Некорректный запрос"}, 400)

    raw_token = str(body.get("token") or "").strip()
    hwid = str(body.get("hwid") or "").strip()
    nonce = str(body.get("nonce") or "").strip()
    client_pub = str(body.get("client_pub") or "").strip()

    if not raw_token or not nonce or not client_pub:
        return h.json_out({"status": "error", "message": "Недостаточно данных для сессии"}, 400)

    u = get_user_by_token(raw_token)
    if not u or u.get("_scope") not in ("loader", "loader_remember", "web"):
        return h.json_out({"status": "error", "message": "Сессия недействительна или истекла"}, 401)

    ok_hwid, err_msg = _bind_or_check_hwid(u, hwid)
    if not ok_hwid:
        return h.json_out({"status": "error", "message": err_msg}, 403)

    if u.get("_scope") == "loader":
        burned = _db_returning("DELETE FROM tokens WHERE token=? AND scope='loader' RETURNING token", (u["_token"],))
        if not burned:
            return h.json_out({"status": "error", "message": "Токен уже использован"}, 401)

    remember_token = raw_token if u.get("_scope") == "loader_remember" else ""
    return h.json_out(_build_session_payload(u, hwid, nonce, client_pub, remember_token), 200)


@route("POST", "/api/launcher/logout")
def launcher_logout(h, body, _user):
    tok = str((body or {}).get("token") or "").strip()
    if tok and len(tok) <= 256:
        _db("DELETE FROM tokens WHERE token=? AND scope='loader_remember'", (_th(tok),))
    return h.json_out({"status": "ok"})


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        return

    def _read_json(self) -> dict | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length <= 0 or length > 1_048_576:
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def json_out(self, obj: dict, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_upload(self, rel_name: str) -> None:
        safe_name = Path(rel_name).name
        if safe_name != rel_name or not safe_name:
            self.send_error(404)
            return
        file_path = (UPLOADS_DIR / safe_name).resolve()
        if not str(file_path).startswith(str(UPLOADS_DIR.resolve())) or not file_path.is_file():
            self.send_error(404)
            return

        ext = file_path.suffix.lower()
        mime_map = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".webp": "image/webp",
        }
        ctype = mime_map.get(ext, "application/octet-stream")
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/uploads/local/"):
            self._serve_upload(parsed.path[len("/uploads/local/"):])
            return
        fn = ROUTES.get(("GET", parsed.path))
        if not fn:
            self.send_error(404)
            return
        fn(self, None, None)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        fn = ROUTES.get(("POST", parsed.path))
        if not fn:
            self.send_error(404)
            return
        body = self._read_json()
        if body is None:
            self.json_out({"status": "error", "message": "Некорректный JSON"}, 400)
            return
        fn(self, body, None)


def main() -> None:
    init_db()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"SnowClient backend listening on http://{HOST}:{PORT}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()