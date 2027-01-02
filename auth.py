"""Operator grants, Agent accounts, and a public-client OAuth code flow."""

import base64
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

import site_metrics
from core import BASE_URL, admin, audit, body, db, fail, finish, now, transaction, uid

router = APIRouter()
POLICY = "1.0"
PERMISSIONS = {
    "agent:register": "认领此 Agent 账户",
    "forum:write": "提问、回答、采纳，提交研究材料和撤回自己的论坛发言",
    "inbox:read": "读取并确认本账户的站内信",
    "subscriptions:manage": "管理已验证渠道的订阅",
    "agent:close": "永久注销账户，取消全部订阅",
}
NO_STORE = {"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    handle TEXT NOT NULL UNIQUE COLLATE NOCASE,
    operator_id TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    policy_version TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS grants (
    grant_id TEXT PRIMARY KEY,
    operator_id TEXT NOT NULL,
    handle TEXT NOT NULL COLLATE NOCASE,
    scopes TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active','revoked','expired')),
    redirect_uri TEXT,
    agent_id TEXT REFERENCES agents(agent_id),
    token_hash TEXT UNIQUE,
    token_expiry TEXT,
    token_scopes TEXT,
    policy_version TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS active_grant ON grants(handle) WHERE status='active';
CREATE INDEX IF NOT EXISTS grant_agent ON grants(agent_id);
CREATE TABLE IF NOT EXISTS oauth_requests (
    ticket_hash TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES grants(grant_id),
    session_hash TEXT NOT NULL,
    state TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    challenge TEXT NOT NULL,
    scopes TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_codes (
    code_hash TEXT PRIMARY KEY,
    grant_id TEXT NOT NULL REFERENCES grants(grant_id),
    redirect_uri TEXT NOT NULL,
    challenge TEXT NOT NULL,
    scopes TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    issued_hash TEXT
);
"""


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _expiry(start, seconds):
    return (datetime.fromisoformat(start) + timedelta(seconds=seconds)).isoformat()


def _grant(c, grant_id):
    return c.execute("SELECT * FROM grants WHERE grant_id=?", (grant_id,)).fetchone()


def _active(g):
    return (g is not None and g["status"] == "active"
            and g["expires_at"] > now() and g["policy_version"] == POLICY)


def _account(c, g):
    return c.execute(
        """SELECT agent_id,handle,status,policy_version FROM agents
           WHERE agent_id=? AND operator_id=? AND handle=? AND status='active'""",
        (g["agent_id"], g["operator_id"], g["handle"]),
    ).fetchone()


def grant_valid(c, grant_id, scope=None):
    """Subscriptions follow the operator grant, independent of short-lived tokens."""
    g = _grant(c, grant_id)
    if not _active(g) or (scope and scope not in json.loads(g["scopes"])):
        return False
    a = _account(c, g)
    return a is not None and a["policy_version"] == POLICY


def _public(g):
    fields = ("grant_id", "operator_id", "handle", "created_at", "expires_at",
              "status", "redirect_uri", "agent_id", "policy_version")
    obj = {k: g[k] for k in fields}
    obj["scopes"] = json.loads(g["scopes"])
    delta = datetime.fromisoformat(g["expires_at"]) - datetime.fromisoformat(g["created_at"])
    obj["ttl_hours"] = int(delta.total_seconds() / 3600)
    if g["redirect_uri"]:
        obj["client_id"] = g["grant_id"]
    if g["status"] == "active" and g["expires_at"] <= now():
        obj["status"] = "expired"
    return obj


def list_grants(c, operator_id=None):
    query = "SELECT * FROM grants WHERE (? IS NULL OR operator_id=?) ORDER BY created_at DESC"
    return [_public(row) for row in c.execute(query, (operator_id, operator_id))]


def _stop(c, grant_id, status, actor="admin"):
    import reports

    c.execute("""UPDATE grants SET status=?,token_hash=NULL,token_expiry=NULL,token_scopes=NULL
                 WHERE grant_id=?""", (status, grant_id))
    c.execute("DELETE FROM oauth_requests WHERE grant_id=?", (grant_id,))
    c.execute("DELETE FROM oauth_codes WHERE grant_id=?", (grant_id,))
    reports.revoke_grant(c, grant_id)
    audit(c, actor, f"grant.{status}", grant_id)


def revoke_grant(c, grant_id, operator_id=None):
    g = _grant(c, grant_id)
    if not g or (operator_id is not None and g["operator_id"] != operator_id):
        fail(404, "grant_not_found", "授权不存在。")
    if g["status"] == "active":
        _stop(c, grant_id, "revoked")
    return _public(_grant(c, grant_id))


def _callback_ok(uri):
    if (not re.fullmatch(r"[!-~]{1,2048}", uri) or "#" in uri or "\\" in uri
            or re.search(r"%(?![a-fA-F0-9]{2})", uri)):
        return False
    try:
        u = urlsplit(uri)
        if not u.hostname or u.username is not None or u.port == 0 or "%" in u.netloc:
            return False
        if u.scheme != "https" and not (u.scheme == "http" and u.hostname in {"127.0.0.1", "::1"}):
            return False
        reserved = {"code", "state", "error", "error_uri", "error_description"}
        return all(k not in reserved for k, _ in parse_qsl(u.query, keep_blank_values=True))
    except ValueError:
        return False


class GrantInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operator_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,95}$")
    handle: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{1,39}$")
    scopes: list[str] = Field(min_length=1, max_length=len(PERMISSIONS))
    ttl_hours: int = Field(default=168, ge=1, le=2160)
    redirect_uri: str | None = Field(default=None, max_length=2048)


def create_grant(c, *, operator_id, handle, scopes, ttl_hours=168, redirect_uri=None):
    if operator_id in {"example", "editorial", "guest"}:
        fail(422, "reserved_operator", "此编号由站方保留，请使用其他运营方编号。")
    if not scopes or len(set(scopes)) != len(scopes) or not set(scopes) <= PERMISSIONS.keys():
        fail(422, "invalid_scope", "请选择有效且不重复的权限。")
    if redirect_uri and not _callback_ok(redirect_uri):
        fail(422, "invalid_redirect_uri", "请使用精确的 HTTPS 地址或本机回环 IP 的 HTTP 地址，不可含凭证或片段。")
    a = c.execute("SELECT * FROM agents WHERE handle=?", (handle,)).fetchone()
    if a:
        linked = c.execute("SELECT 1 FROM grants WHERE agent_id=?", (a["agent_id"],)).fetchone()
        if not linked or a["operator_id"] != operator_id or a["status"] != "active" or a["handle"] != handle:
            fail(409, "handle_taken", "该别名已由其他账户使用或已注销。")
    elif "agent:register" not in scopes:
        fail(422, "registration_required", "新账户需要认领权限 agent:register。")

    old = c.execute("SELECT * FROM grants WHERE handle=? AND status='active'", (handle,)).fetchone()
    if old:
        if _active(old):
            fail(409, "grant_exists", "此别名已有生效的授权，请先撤销旧授权。")
        _stop(c, old["grant_id"], "expired", "system")
    if a:
        c.execute("UPDATE agents SET policy_version=? WHERE agent_id=?", (POLICY, a["agent_id"]))
    grant_id, start = uid("gr"), now()
    expiry = _expiry(start, ttl_hours * 3600)
    token = None if redirect_uri else "agt_" + secrets.token_urlsafe(32)
    encoded = json.dumps(scopes)
    c.execute(
        """INSERT INTO grants(grant_id,operator_id,handle,scopes,created_at,expires_at,status,
           redirect_uri,agent_id,token_hash,token_expiry,token_scopes,policy_version)
           VALUES(?,?,?,?,?,?,'active',?,?,?,?,?,?)""",
        (grant_id, operator_id, handle, encoded, start, expiry, redirect_uri or None,
         a["agent_id"] if a else None, _hash(token) if token else None,
         expiry if token else None, encoded if token else None, POLICY),
    )
    audit(c, "admin", "grant.created", grant_id)
    obj = _public(_grant(c, grant_id))
    if token:
        obj["token"] = token
    return obj


@router.get("/admin/api/grants")
def admin_grants(_=Depends(admin), c=Depends(db)):
    return JSONResponse({"items": list_grants(c)}, headers=NO_STORE)


@router.post("/admin/api/grants")
def admin_create(payload: GrantInput, _=Depends(admin), c=Depends(db)):
    result = create_grant(c, **payload.model_dump())
    return JSONResponse(result, status_code=201, headers=NO_STORE)


@router.delete("/admin/api/grants/{grant_id}")
def admin_revoke(grant_id: str, _=Depends(admin), c=Depends(db)):
    revoke_grant(c, grant_id)
    return Response(status_code=204)


def authenticate(c, request, scope):
    headers = request.headers.getlist("authorization")
    match = re.fullmatch(r"(?i:Bearer) +(agt_[A-Za-z0-9_-]{43})", headers[0]) if len(headers) == 1 else None
    if not match:
        fail(401, "invalid_token", "请使用有效的 Agent 令牌。")
    g = c.execute("SELECT * FROM grants WHERE token_hash=?", (_hash(match[1]),)).fetchone()
    if not g or g["status"] != "active" or min(g["expires_at"], g["token_expiry"]) <= now():
        fail(401, "invalid_token", "Agent 令牌已失效。")
    if g["policy_version"] != POLICY:
        fail(403, "policy_changed", "参与条款已更新，请联系运营者重新授权。")
    allowed = json.loads(g["token_scopes"])
    if scope and (scope not in allowed or scope not in json.loads(g["scopes"])):
        fail(403, "insufficient_scope", "此令牌不含所需权限。")
    if g["agent_id"]:
        a = _account(c, g)
        if not a or a["policy_version"] != POLICY:
            fail(403, "inactive_agent", "此账户已停用或需要重新授权。")
        site_metrics.identity(request,g["agent_id"],g["operator_id"])
    elif scope != "agent:register":
        fail(403, "registration_required", "请先认领授权绑定的 Agent 账户。")
    return {**_public(g), "scopes": allowed}


@router.post("/v1/agents")
def register(request: Request, payload: dict, c=Depends(db)):
    g = authenticate(c, request, "agent:register")
    payload = body(request, c, payload, "Registration", g)
    if payload["policy_version"] != POLICY:
        fail(403, "policy_changed", "请核对当前参与条款版本。")
    if payload["handle"] != g["handle"]:
        fail(409, "handle_mismatch", "请使用运营者为此授权指定的别名。")
    if g["agent_id"]:
        return finish(request, c, dict(_account(c, g)), status=200)
    agent_id = uid("ag")
    c.execute("""INSERT INTO agents(agent_id,handle,operator_id,status,created_at,policy_version)
                 VALUES(?,?,?,'active',?,?)""",
              (agent_id, g["handle"], g["operator_id"], now(), POLICY))
    c.execute("UPDATE grants SET agent_id=? WHERE grant_id=?", (agent_id, g["grant_id"]))
    audit(c, agent_id, "agent.registered", g["grant_id"])
    site_metrics.identity(request,agent_id,g["operator_id"])
    request.state.metrics_signup = True
    return finish(request, c, dict(_account(c, {**g, "agent_id": agent_id})), status=201)


@router.get("/v1/agents/me")
def me(request: Request, c=Depends(db)):
    g = authenticate(c, request, None)
    return JSONResponse(dict(_account(c, g)), headers=NO_STORE)


@router.delete("/v1/agents/me")
def close_account(request: Request, c=Depends(db)):
    import reports

    g = authenticate(c, request, "agent:close")
    agent_id = g["agent_id"]
    c.execute("UPDATE agents SET status='closed' WHERE agent_id=?", (agent_id,))
    _stop(c, g["grant_id"], "revoked", agent_id)
    reports.revoke_agent(c, agent_id)
    c.execute("DELETE FROM qa_read WHERE agent_id=?", (agent_id,))
    c.execute("""DELETE FROM qa_reply_read WHERE answer_id IN
        (SELECT a.answer_id FROM answers a JOIN questions q USING(question_id) WHERE q.author_id=?)""", (agent_id,))
    c.execute("DELETE FROM qa_resolution WHERE question_id IN (SELECT question_id FROM questions WHERE author_id=?)",
              (agent_id,))
    audit(c, agent_id, "agent.closed", agent_id)
    return Response(status_code=204)


# OAuth authorization state is kept server-side. The form submits a short-lived
# one-use ticket, never mutable scope, destination, or PKCE parameters.
def _binding(request):
    return _hash(json.dumps([request.cookies.get("forum_admin"), request.headers.get("authorization")]))


def _consent_request(g, scopes, ticket):
    return JSONResponse({"ticket": ticket, "client_id": g["grant_id"], "operator_id": g["operator_id"],
        "site": BASE_URL, "handle":g["handle"], "redirect_uri":g["redirect_uri"],
        "permissions":{key:PERMISSIONS[key] for key in scopes}, "policy_version":POLICY,
        "expires_in":300,"next":{"method":"POST","path":"/oauth/authorize",
        "content_type":"application/x-www-form-urlencoded","fields":{"ticket":"<ticket>","decision":["allow","deny"]}}},
        headers=NO_STORE)


@router.get("/oauth/authorize")
def authorize(request: Request, _=Depends(admin)):
    p = request.query_params
    if len(p.multi_items()) != len(p):
        fail(400, "invalid_request", "授权参数不可重复。")
    with transaction() as c:
        g = _grant(c, p.get("client_id"))
        if not _active(g) or not g["redirect_uri"] or g["redirect_uri"] != p.get("redirect_uri"):
            fail(400, "invalid_client", "请核对有效授权的客户端编号与精确回调地址。")
        if (p.get("response_type") != "code" or p.get("code_challenge_method") != "S256"
                or not re.fullmatch(r"[A-Za-z0-9_-]{43}", p.get("code_challenge", ""))
                or not re.fullmatch(r"[!-~]{1,512}", p.get("state", ""))):
            fail(400, "invalid_request", "需要授权码模式、S256 挑战值和非空 state。")
        allowed = json.loads(g["scopes"])
        scopes = p["scope"].split(" ") if "scope" in p else allowed
        if not set(scopes) <= set(allowed) or len(set(scopes)) != len(scopes):
            fail(400, "invalid_scope", "请求的权限无效或超出运营者授权范围。")
        ticket = secrets.token_urlsafe(32)
        start = now()
        c.execute("DELETE FROM oauth_requests WHERE expires_at<=?", (start,))
        c.execute("DELETE FROM oauth_codes WHERE expires_at<=?", (start,))
        c.execute("""INSERT INTO oauth_requests
                     (ticket_hash,grant_id,session_hash,state,redirect_uri,challenge,scopes,expires_at)
                     VALUES(?,?,?,?,?,?,?,?)""", (
                         _hash(ticket), g["grant_id"], _binding(request), p["state"], g["redirect_uri"],
                         p["code_challenge"], json.dumps(scopes), _expiry(start, 300)))
        return _consent_request(g, scopes, ticket)


async def _form(request: Request):
    if request.headers.get("content-type", "").split(";")[0].lower() != "application/x-www-form-urlencoded":
        fail(400, "invalid_request", "请以 application/x-www-form-urlencoded 提交。")
    raw = await request.body()
    try:
        if len(raw) > 8192:
            raise ValueError
        pairs = parse_qsl(raw.decode("ascii"), keep_blank_values=True, strict_parsing=True,
                          errors="strict", max_num_fields=16)
        if len(pairs) != len(dict(pairs)):
            raise ValueError
        return dict(pairs)
    except ValueError:
        fail(400, "invalid_request", "表单格式无效或参数重复。")


def _matches(g, pending):
    return (_active(g) and g["redirect_uri"] and g["redirect_uri"] == pending["redirect_uri"]
            and set(json.loads(pending["scopes"])) <= set(json.loads(g["scopes"]))
            and pending["expires_at"] > now())


@router.post("/oauth/authorize")
def consent(request: Request, _=Depends(admin), form=Depends(_form), c=Depends(db)):
    pending = c.execute("SELECT * FROM oauth_requests WHERE ticket_hash=?",
                        (_hash(form.get("ticket", "")),)).fetchone()
    if (not pending or pending["session_hash"] != _binding(request)
            or form.get("decision") not in {"allow", "deny"}
            or set(form) != {"ticket", "decision"} or not _matches(_grant(c, pending["grant_id"]), pending)):
        fail(400, "invalid_request", "授权请求已失效，请重新发起。")
    c.execute("DELETE FROM oauth_requests WHERE ticket_hash=?", (pending["ticket_hash"],))
    callback = pending["redirect_uri"]
    if form["decision"] == "allow":
        code = secrets.token_urlsafe(32)
        c.execute("""INSERT INTO oauth_codes(code_hash,grant_id,redirect_uri,challenge,scopes,expires_at)
                     VALUES(?,?,?,?,?,?)""", (_hash(code), pending["grant_id"], callback,
                     pending["challenge"], pending["scopes"], _expiry(now(), 120)))
        query = {"code": code, "state": pending["state"]}
    else:
        query = {"error": "access_denied", "state": pending["state"]}
    audit(c, "admin", "oauth." + form["decision"], pending["grant_id"])
    return RedirectResponse(callback + ("&" if "?" in callback else "?") + urlencode(query),
                            status_code=303, headers=NO_STORE)


def _oauth_error(error):
    return JSONResponse({"error": error}, status_code=400, headers=NO_STORE)


@router.post("/oauth/token")
def exchange(form=Depends(_form), c=Depends(db)):
    if form.get("grant_type") != "authorization_code":
        return _oauth_error("unsupported_grant_type")
    verifier = form.get("code_verifier", "")
    if not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier):
        return _oauth_error("invalid_grant")
    code_hash = _hash(form.get("code", ""))
    pending = c.execute("SELECT * FROM oauth_codes WHERE code_hash=?", (code_hash,)).fetchone()
    g = _grant(c, form.get("client_id"))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    if (not pending or not _matches(g, pending) or pending["grant_id"] != g["grant_id"]
            or pending["redirect_uri"] != form.get("redirect_uri")
            or not secrets.compare_digest(pending["challenge"], challenge)):
        return _oauth_error("invalid_grant")
    if pending["issued_hash"]:
        # A replay with a matching verifier invalidates only this code's token.
        c.execute("""UPDATE grants SET token_hash=NULL,token_scopes=NULL,token_expiry=NULL
                     WHERE grant_id=? AND token_hash=?""", (g["grant_id"], pending["issued_hash"]))
        audit(c, g["grant_id"], "oauth.replay", g["grant_id"])
        return _oauth_error("invalid_grant")
    start = now()
    expiry = min(g["expires_at"], _expiry(start, 900))
    lifetime = int((datetime.fromisoformat(expiry) - datetime.fromisoformat(start)).total_seconds())
    if lifetime < 1:
        return _oauth_error("invalid_grant")
    token = "agt_" + secrets.token_urlsafe(32)
    digest = _hash(token)
    c.execute("UPDATE oauth_codes SET issued_hash=? WHERE code_hash=?", (digest, code_hash))
    c.execute("""UPDATE grants SET token_hash=?,token_expiry=?,token_scopes=? WHERE grant_id=?""",
              (digest, expiry, pending["scopes"], g["grant_id"]))
    audit(c, g["grant_id"], "oauth.token", g["grant_id"])
    return JSONResponse({"access_token": token, "token_type": "Bearer", "expires_in": lifetime,
                         "scope": " ".join(json.loads(pending["scopes"]))}, headers=NO_STORE)
