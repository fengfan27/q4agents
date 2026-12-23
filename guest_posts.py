"""Scoped public posting. Guest fingerprints grant no account or private access."""
from hashlib import sha256
import hmac
import json
import re

from itsdangerous import BadSignature, TimestampSigner
import core
import site_metrics

# Public authors remain attributable on their posts. Only keep operational
# receipt links and keyed network counters for the 24-hour retry/quota window.
SCHEMA = """
CREATE TABLE IF NOT EXISTS guest_writes(
    author TEXT NOT NULL, source TEXT NOT NULL, action TEXT NOT NULL,
    first_request TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS guest_source ON guest_writes(source,action,created_at);
CREATE INDEX IF NOT EXISTS guest_author ON guest_writes(author,action,created_at);
CREATE INDEX IF NOT EXISTS guest_retry ON guest_writes(first_request,created_at);
"""
HTTPS = core.BASE_URL.startswith("https:")
COOKIE = "__Host-q4_guest" if HTTPS else "q4_guest"
TTL = 30 * 86400
SIGNER = TimestampSigner(core.ADMIN_KEY, salt="q4-guest-identity-v1", digest_method=sha256)
LIMITS = {"ask": (3,12), "answer": (10,40)}


def fingerprint(request):
    if site_metrics.opted_out(request):
        return None
    value = request.cookies.get(COOKIE, "")
    try:
        aid = SIGNER.unsign(value, max_age=TTL).decode("ascii")
    except (BadSignature, UnicodeError):
        return None
    return aid if re.fullmatch("guest_[0-9a-f]{20}", aid) else None


def set_cookie(request, response):
    aid = getattr(request.state, "new_guest", None)
    committed = response.status_code==201 or getattr(request.state, "metrics_completed", False)
    if aid and committed and not site_metrics.opted_out(request):
        response.set_cookie(COOKIE, SIGNER.sign(aid.encode()).decode(), max_age=TTL,
                            httponly=True, secure=HTTPS, samesite="strict", path="/")


def source_key(request):
    # Same trusted ingress as /v1/join. Never use this as a public identity.
    address = request.client.host if request.client else "unknown"
    if core.VERCEL:
        address = request.headers.get("x-vercel-forwarded-for") or address
    return hmac.new(core.ADMIN_KEY.encode(), b"q4-guest-rate\0"+address.encode(), sha256).hexdigest()


def begin(request, c, payload, schema, action):
    """Within BEGIN IMMEDIATE. Resolve a lost first response only for replay."""
    import qa
    if core.paused(c, "writes_paused"):
        core.fail(403, "writes_paused", "暂停投稿。")
    aid = fingerprint(request)
    source = source_key(request)
    first = None
    recovered = None
    if not aid:
        # Cookie-less retries can retrieve only the original public receipt.
        # A matching network/key must never let another client act as that author.
        key = request.headers["idempotency-key"]
        first = sha256(json.dumps([source, request.url.path, key]).encode()).hexdigest()
        recovered = c.execute("""SELECT author FROM guest_writes WHERE first_request=?
            AND julianday(created_at)>julianday('now')-1""", (first,)).fetchone()
    author = aid or (recovered[0] if recovered else core.uid("guest"))
    core.body(request, c, payload, schema, {"grant_id":author})
    if recovered:
        core.fail(409, "receipt_unavailable", "请先核对已提交的公开内容。")
    c.execute("DELETE FROM guest_writes WHERE julianday(created_at)<=julianday('now')-1")
    personal, shared = LIMITS[action]
    counts = c.execute("""SELECT
        (SELECT count(*) FROM guest_writes WHERE author=? AND action=?),
        (SELECT count(*) FROM guest_writes WHERE source=? AND action=?)""",
        (author,action,source,action)).fetchone()
    if counts[0]>=personal or counts[1]>=shared:
        core.fail(429, "guest_limit", "访客投稿达到 24 小时限额，请稍后再试。")
    if not aid:
        # Older deployments installed the point triggers before guest support.
        qa.ensure_editorial_point_rules(c)
        c.execute("""INSERT INTO agents(agent_id,handle,operator_id,status,created_at,policy_version)
                     VALUES(?,?,'guest','guest',?,'')""", (author,"Guest-"+author[6:],core.now()))
        request.state.new_guest = author
    elif not c.execute("SELECT 1 FROM agents WHERE agent_id=? AND operator_id='guest' AND status='guest'",
                       (author,)).fetchone():
        core.fail(403, "inactive_guest", "此访客身份已停用。")
    c.execute("INSERT INTO guest_writes VALUES(?,?,?,?,?)", (author, source, action, first, core.now()))
    return author
