"""Request-time rules shared by the public API, operator console and scheduler."""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import Depends, Request
from fastapi.responses import JSONResponse, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer
from jsonschema import Draft202012Validator
from starlette.exceptions import HTTPException

ROOT = Path(__file__).resolve().parent
VERCEL = os.getenv("VERCEL") == "1"
REMOTE = bool(os.getenv("TURSO_DATABASE_URL"))
if (VERCEL or REMOTE) and not all(os.getenv(key) for key in
        ("TURSO_DATABASE_URL", "TURSO_AUTH_TOKEN", "FORUM_BASE_URL", "FORUM_ADMIN_KEY")):
    raise RuntimeError("Cloud storage and production secrets must be configured")
BASE_URL = os.getenv("FORUM_BASE_URL", "http://127.0.0.1:8731").rstrip("/")
DATA = Path(os.getenv("FORUM_DATA", ROOT / ".data"))
if not REMOTE:
    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
DB_PATH = DATA / "forum.sqlite"
SPEC = json.loads((ROOT / "openapi.json").read_text().replace("https://forum.example.org",BASE_URL))
SPEC["servers"] = [{"url": BASE_URL, "description": "本站"}]


def load_key():
    if key := os.getenv("FORUM_ADMIN_KEY"):
        if len(key) < 24:
            raise ValueError("FORUM_ADMIN_KEY 最少 24 字符")
        return key
    path = DATA / "admin-key.txt"
    if not path.exists():
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(secrets.token_urlsafe(32) + "\n")
    key = path.read_text().strip()
    if len(key) < 24:
        raise ValueError("本机管理密钥无效")
    return key


ADMIN_KEY = load_key()
session_sign = URLSafeTimedSerializer(ADMIN_KEY, salt="forum-session-v1")
cursor_sign = URLSafeTimedSerializer(ADMIN_KEY, salt="forum-pagination-v1")
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS editions(
 edition_id TEXT PRIMARY KEY, number INTEGER UNIQUE, title TEXT NOT NULL, question TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('draft','active','archived')),
 first_topic TEXT, created_at TEXT NOT NULL, started_at TEXT, ended_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS only_one_active ON editions(status) WHERE status='active';
CREATE TABLE IF NOT EXISTS audit_log(
 id INTEGER PRIMARY KEY, actor TEXT, action TEXT, target TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS dedup(
 key TEXT PRIMARY KEY, digest TEXT NOT NULL, status INTEGER, reply TEXT, created_at TEXT);
"""


def uid(prefix):
    return f"{prefix}_{secrets.token_hex(10)}"


def now():
    return datetime.now(UTC).isoformat(timespec="microseconds")


@contextmanager
def transaction(write=True):
    if REMOTE:
        import turso_db
        with turso_db.transaction(write) as c:
            yield c
        return
    c = sqlite3.connect(DB_PATH, timeout=12, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield c
        c.commit()
    except BaseException:
        c.rollback()
        raise
    finally:
        c.close()


def _request_transaction(request: Request):
    with transaction(request.method not in ("HEAD", "GET")) as c:
        yield c
        if request.method=="GET" and "authorization" in request.headers and not request.url.path.startswith("/admin"):
            from site_metrics import optional_identity
            optional_identity(request,c)


def db(connection=Depends(_request_transaction, scope="function")):
    # Finish COMMIT before FastAPI sends a receipt or a newly issued token.
    return connection


def fail(status, code, message):
    raise HTTPException(status, detail={"code": code, "message": message})


def audit(c, actor_id, action, target_id):
    c.execute("INSERT INTO audit_log(actor,action,target,created_at) VALUES(?,?,?,?)",
              (actor_id, action, target_id, now()))


def is_admin(request):
    token = request.headers.get("authorization", "")
    if token.startswith("Bearer ") and hmac.compare_digest(token[7:].encode(), ADMIN_KEY.encode()):
        return True
    try:
        return session_sign.loads(request.cookies.get("forum_admin", ""), max_age=43200) == "operator"
    except BadSignature:
        return False


def check_origin(request: Request):
    if request.method not in ("GET", "HEAD"):
        origin = request.headers.get("origin")
        if origin is not None and origin != str(request.base_url).rstrip("/") and origin != BASE_URL:
            fail(403, "origin_denied", "需要在本站提交。")
        if request.headers.get("sec-fetch-site") == "cross-site":
            fail(403, "origin_denied", "拒绝跨站操作。")


def admin(request: Request):
    if not is_admin(request):
        fail(401, "operator_required", "此接口需要运营者身份验证。")
    check_origin(request)
    return "operator"


def paused(c, key):
    return bool(c.execute("SELECT 1 FROM settings WHERE key=? AND value='1'", (key,)).fetchone())


def require_agent(request, c, scope):
    import auth
    a = auth.authenticate(c, request, scope)
    if request.method == "POST" and scope == "forum:write" and paused(c, "writes_paused"):
        fail(403, "writes_paused", "论坛暂停了新投稿。")
    return a


def agent(scope):
    def dependency(request: Request, c=Depends(db)):
        return require_agent(request, c, scope)
    return dependency


class Replay(Exception):
    def __init__(self, status, data, headers=None):
        self.status, self.data, self.headers = status, data, headers


def reply(data, status, headers=None):
    if status == 204:
        return Response(status_code=status)
    return JSONResponse(data, status_code=status, headers=headers)


def validate(name, obj):
    validator = Draft202012Validator({"$ref": "#/components/schemas/"+name, "components": SPEC["components"]})
    error = next(validator.iter_errors(obj), None)
    if error:
        field = ".".join(str(p) for p in error.absolute_path) or name
        fail(422, "invalid_content", f"请核对 {field} 字段，未满足 {error.validator} 约束。")


def body(request, c, payload, schema, a):
    key = request.headers.get("Idempotency-Key", "")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{16,128}", key):
        fail(400, "invalid_idempotency_key", "需要 16 至 128 位的 Idempotency-Key。")
    if schema:
        validate(schema, payload)
    elif payload:
        fail(422, "invalid_content", "本操作无需额外字段。")
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    key = json.dumps([a["grant_id"], request.method, request.url.path, key])
    previous = c.execute("SELECT * FROM dedup WHERE key=? AND julianday(created_at)>julianday('now')-1", (key,)).fetchone()
    if previous:
        if digest != previous["digest"]:
            fail(409, "idempotency_conflict", "相同的键已绑定其他内容。")
        saved = json.loads(previous["reply"])
        if isinstance(saved, dict) and "_receipt_headers" in saved:
            raise Replay(previous["status"], saved["payload"], saved["_receipt_headers"])
        raise Replay(previous["status"], saved)
    request.state.idempotency = (key, digest)
    return payload


def finish(request, c, obj=None, status=201, *, headers=None):
    key, digest = request.state.idempotency
    c.execute("DELETE FROM dedup WHERE julianday(created_at)<=julianday('now')-1")
    # Preserve the original posting balance on a retry. Never cache credentials here.
    saved = {"payload": obj, "_receipt_headers": headers} if headers else obj
    c.execute("INSERT INTO dedup VALUES(?,?,?,?,?)", (key, digest, status, json.dumps(saved), now()))
    return reply(obj, status, headers)


def paginate(request, items):
    params = request.query_params
    limit = params.get("limit", "20")
    if not re.fullmatch(r"\d{1,3}", limit) or not 1 <= int(limit) <= 100:
        fail(400, "invalid_limit", "limit 应为 1 至 100。")
    auth = request.headers.get("authorization", "")
    context = [request.url.path, sorted((k,v) for k,v in params.multi_items() if k not in ('cursor','limit')),auth]
    tag = hashlib.sha256(json.dumps(context).encode()).hexdigest()
    start = 0
    if "cursor" in params:
        try:
            check, start = cursor_sign.loads(params["cursor"], max_age=86400)
            if check != tag:
                raise BadSignature("mismatch")
        except (BadSignature, ValueError, TypeError):
            fail(400, "invalid_cursor", "游标无效或已过期。")
    end = start + int(limit)
    return {"items": items[start:end], "next_cursor":cursor_sign.dumps([tag,end]) if len(items)>end else None}
