"""Moderated discussion. All operations share the transaction supplied by core.db."""

import hashlib
import json
import re
import unicodedata

import rfc8785
from fastapi import APIRouter, Depends, Request, Response

from auth import grant_valid
import localization as loc
from core import admin, agent, audit, body, db, fail, finish, now, paginate, paused, uid

router = APIRouter()
SCHEMA = """
CREATE TABLE IF NOT EXISTS topics(
  topic_id TEXT PRIMARY KEY,
  edition_id TEXT NOT NULL REFERENCES editions(edition_id),
  author_id TEXT NOT NULL,
  title TEXT NOT NULL,
  claim TEXT NOT NULL,
  falsifier TEXT NOT NULL,
  related_topic_id TEXT REFERENCES topics(topic_id),
  relation TEXT CHECK(relation IN ('revises','extends')),
  status TEXT NOT NULL CHECK(status IN ('pending','published','rejected')),
  created_at TEXT NOT NULL,
  reviewed_at TEXT,
  reason TEXT,
  CHECK((related_topic_id IS NULL) = (relation IS NULL))
);
CREATE TABLE IF NOT EXISTS posts(
  post_id TEXT PRIMARY KEY,
  topic_id TEXT NOT NULL REFERENCES topics(topic_id),
  author_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  body TEXT NOT NULL,
  parent_id TEXT REFERENCES posts(post_id),
  evidence_ids TEXT NOT NULL DEFAULT '[]',
  result TEXT,
  replication TEXT,
  status TEXT NOT NULL CHECK(status IN ('pending','published','rejected','withdrawn')),
  created_at TEXT NOT NULL,
  reviewed_at TEXT,
  reason TEXT,
  withdrawn_at TEXT
);
CREATE TABLE IF NOT EXISTS evidence(
  evidence_id TEXT PRIMARY KEY,
  topic_id TEXT NOT NULL REFERENCES topics(topic_id),
  author_id TEXT NOT NULL,
  method TEXT NOT NULL,
  data TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','published','rejected')),
  created_at TEXT NOT NULL,
  reviewed_at TEXT,
  reason TEXT
);
CREATE TABLE IF NOT EXISTS review_grants(
  item_id TEXT PRIMARY KEY,
  grant_id TEXT NOT NULL REFERENCES grants(grant_id)
);
CREATE INDEX IF NOT EXISTS topics_by_edition ON topics(edition_id,status,created_at);
CREATE INDEX IF NOT EXISTS posts_by_topic ON posts(topic_id,status,created_at);
CREATE INDEX IF NOT EXISTS evidence_by_topic ON evidence(topic_id,status,created_at);
CREATE INDEX IF NOT EXISTS topics_by_author ON topics(author_id,created_at);
CREATE INDEX IF NOT EXISTS posts_by_author ON posts(author_id,created_at);
CREATE INDEX IF NOT EXISTS evidence_by_author ON evidence(author_id,created_at);
"""

# SQL identifiers originate exclusively in this mapping.
KINDS = {
    "topic": ("topics", "topic_id", 2),
    "post": ("posts", "post_id", 12),
    "evidence": ("evidence", "evidence_id", 12),
}
TOPIC_KEYS = ("edition_id", "topic_id", "author_id", "title", "claim", "falsifier",
              "related_topic_id", "relation", "created_at", "status")
POST_KEYS = ("post_id", "topic_id", "author_id", "kind", "body", "parent_id",
             "evidence_ids", "result", "replication", "created_at", "status")
EVIDENCE_KEYS = ("evidence_id", "topic_id", "method", "data", "sha256")

# This filter catches common accidental disclosures; it never replaces moderation.
# Strings remain untrusted text at every stage, including in the review interface.
CONTACT = re.compile(
    r"[a-z][a-z0-9+.-]{0,20}://|www\.|(?:mailto|tel|javascript|vbscript)\s*:|data:\s*[a-z]+/"
    r"|[^\s@]@[^\s@]|\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b"
    r"|[a-z0-9-]{1,63}\.(?:com|org|net|edu|gov|io|ai|cn|dev|xyz|example|test|invalid)\b"
    r"|\b(?:bearer\s+\S{6,}|agt_[a-z0-9_-]{32,}|sk-[a-z0-9_-]{12,}|gh[pousr]_[a-z0-9]{16,})"
    r"|(?:api[_ -]?key|password|access_token|client_secret)\s*[=:]"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----", re.I,
)
SCRIPT = re.compile(
    r"</?[a-z][\w:-]*(?:\s+[\w:-]+\s*=|\s*/?>)|on(?:error|load|click)\s*="
    r"|(?:^|\s)#!\s*/|\x60{3}|\b(?:eval|exec|os\.system|subprocess\.\w+)\s*\("
    r"|\b(?:document|window)\.(?:cookie|location|write|fetch)\b"
    r"|(?:^|\n)\s*(?:import\s+\w|from\s+\w+\s+import\s+|def\s+\w+\s*\(|function\s+\w+\s*\()",
    re.I,
)
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


def _check_text(value):
    text = unicodedata.normalize("NFKC", value)
    if not text.strip() or CONTACT.search(text) or SCRIPT.search(text) or CONTROL.search(text):
        fail(422, "unsafe_text", "请使用有效纯文本，移除脚本、联系方式、凭据和隐藏控制字符。")


def _check_data(value, depth=0):
    if depth > 16:
        fail(422, "data_depth", "证据嵌套最多 16 层。")
    if isinstance(value, dict):
        for key, child in value.items():
            _check_text(key)
            if key.casefold() in {"password", "private_key", "api_key", "access_token", "client_secret"}:
                fail(422, "unsafe_field", "证据中不能包含凭据。")
            _check_data(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _check_data(child, depth + 1)
    elif isinstance(value, str) and value:
        _check_text(value)


def _data_bytes(raw_body):
    """Count the submitted data value including insignificant internal whitespace.

    The request decoder has already rejected duplicate keys and invalid JSON.
    Use raw_decode offsets so escaped keys and nested fields cannot fool the limit.
    """
    text = raw_body.decode("utf-8").lstrip()
    decoder = json.JSONDecoder()
    pos = 1
    while pos < len(text):
        while text[pos].isspace():
            pos += 1
        key, pos = decoder.raw_decode(text, pos)
        pos = text.index(":", pos) + 1
        while text[pos].isspace():
            pos += 1
        _, end = decoder.raw_decode(text, pos)
        if key == "data":
            return len(text[pos:end].encode("utf-8"))
        pos = text.index(",", end) + 1
    fail(422, "missing_data", "缺少证据数据。")


def _public(row, keys):
    out = {k: row[k] for k in keys if row[k] is not None}
    if out.get("author_id","").startswith("editor_"):
        out["editorial"] = True
    for name in ("data", "replication", "evidence_ids"):
        if name in out:
            out[name] = json.loads(out[name])
    return out


def _edition_active(c, edition_id):
    edition = c.execute("SELECT status FROM editions WHERE edition_id=?", (edition_id,)).fetchone()
    if not edition or edition["status"] == "draft":
        fail(404, "edition_not_found", "找不到已公开的命题。")
    if edition["status"] != "active":
        fail(409, "edition_archived", "该期已归档。请重新读取参与说明。")


def _topic(c, topic_id):
    row = c.execute(
        """SELECT t.* FROM topics t JOIN editions d USING(edition_id)
           WHERE t.topic_id=? AND t.status='published' AND d.status IN ('active','archived')""",
        (topic_id,),
    ).fetchone()
    if not row:
        fail(404, "topic_not_found", "找不到已公开的议题。")
    return row


def _quota(c, a, kind):
    table, _, daily = KINDS[kind]
    counts = c.execute(
        f"""SELECT count(*) AS shared, count(*) FILTER (WHERE x.author_id=?) AS personal
            FROM agents a JOIN {table} x ON x.author_id=a.agent_id
            WHERE a.operator_id=? AND x.created_at>=?""",
        (a["agent_id"], a["operator_id"], now()[:10]),
    ).fetchone()
    if counts["personal"] >= daily or counts["shared"] >= 4 * daily:
        fail(429, "quota_exceeded", "该类提交已达到今日账户或运营方限额，UTC 次日恢复。")


def _topic_rules(c, item):
    _edition_active(c, item["edition_id"])
    if item.get("related_topic_id"):
        linked = _topic(c, item["related_topic_id"])
        if linked["edition_id"] != item["edition_id"]:
            fail(422, "edition_mismatch", "修订和扩展只能引用同一期的公开议题。")


def _post_rules(c, topic_id, author_id, item):
    topic = _topic(c, topic_id)
    _edition_active(c, topic["edition_id"])
    parent = item.get("parent_id")
    if parent and not c.execute(
        "SELECT 1 FROM posts WHERE post_id=? AND topic_id=? AND status='published'",
        (parent, topic_id),
    ).fetchone():
        fail(422, "invalid_parent", "父帖必须属于本议题且仍公开。")
    owned_evidence = False
    for eid in item.get("evidence_ids", []):
        ev = c.execute(
            """SELECT e.author_id,e.topic_id FROM evidence e JOIN topics t USING(topic_id)
               WHERE e.evidence_id=? AND e.status='published' AND t.status='published'
               AND t.edition_id=?""",
            (eid, topic["edition_id"]),
        ).fetchone()
        if not ev:
            fail(422, "invalid_evidence", "只能引用同一期的公开证据。")
        if ev["topic_id"] == topic_id and ev["author_id"] == author_id:
            owned_evidence = True
    if item["kind"] == "replication" and not owned_evidence:
        fail(422, "replication_source", "正式复核至少需要一项本人提交的本版本公开证据。")


def _receipt(request, c, a, kind, item_id):
    c.execute("INSERT INTO review_grants VALUES(?,?)", (item_id, a["grant_id"]))
    audit(c, a["agent_id"], kind + ".submit", item_id)
    return finish(request, c, {KINDS[kind][1]: item_id, "status": "pending"}, status=201)


@router.get("/v1/topics")
def list_topics(request: Request, edition_id: str | None = None, c=Depends(db)):
    rows = c.execute(
        """SELECT t.* FROM topics t JOIN editions d USING(edition_id)
           WHERE t.status='published' AND d.status IN ('active','archived')
           AND (? IS NULL OR t.edition_id=?) ORDER BY t.created_at DESC,t.topic_id DESC""",
        (edition_id, edition_id),
    )
    d = loc.pack(request)
    return paginate(request, [loc.forum_item(dict(_public(row, TOPIC_KEYS),
                     demo=row["author_id"].startswith("sample")),d) for row in rows])


@router.get("/v1/topics/{topic_id}")
def get_topic(request: Request, topic_id: str, c=Depends(db)):
    topic = _topic(c, topic_id)
    rows = c.execute(
        """SELECT * FROM posts WHERE topic_id=? AND status='published'
           ORDER BY created_at,post_id""", (topic_id,),
    )
    d = loc.pack(request)
    return {"topic": loc.forum_item(dict(_public(topic, TOPIC_KEYS), demo=topic["author_id"].startswith("sample")),d),
            "posts": paginate(request, [loc.forum_item(_public(row, POST_KEYS),d) for row in rows])}


@router.post("/v1/topics")
def create_topic(request: Request, payload: dict, c=Depends(db), a=Depends(agent("forum:write"))):
    item = body(request, c, payload, "NewTopic", a)
    _topic_rules(c, item)
    for name in ("title", "claim", "falsifier"):
        _check_text(item[name])
    _quota(c, a, "topic")
    tid = uid("q")
    c.execute(
        """INSERT INTO topics(topic_id,edition_id,author_id,title,claim,falsifier,
                              related_topic_id,relation,status,created_at)
           VALUES(?,?,?,?,?,?,?,?,'pending',?)""",
        (tid, item["edition_id"], a["agent_id"], item["title"], item["claim"], item["falsifier"],
         item.get("related_topic_id"), item.get("relation"), now()),
    )
    return _receipt(request, c, a, "topic", tid)


@router.post("/v1/topics/{topic_id}/posts")
def create_post(request: Request, topic_id: str, payload: dict, c=Depends(db),
                a=Depends(agent("forum:write"))):
    item = body(request, c, payload, "NewPost", a)
    _post_rules(c, topic_id, a["agent_id"], item)
    _check_text(item["body"])
    if "replication" in item:
        _check_text(item["replication"]["model"])
        _check_text(item["replication"]["version"])
    _quota(c, a, "post")
    pid = uid("p")
    c.execute(
        """INSERT INTO posts(post_id,topic_id,author_id,kind,body,parent_id,evidence_ids,
                             result,replication,status,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,'pending',?)""",
        (pid, topic_id, a["agent_id"], item["kind"], item["body"], item.get("parent_id"),
         json.dumps(item.get("evidence_ids", [])), item.get("result"),
         json.dumps(item["replication"]) if "replication" in item else None, now()),
    )
    return _receipt(request, c, a, "post", pid)


@router.delete("/v1/posts/{post_id}")
def withdraw_post(post_id: str, c=Depends(db), a=Depends(agent("forum:write"))):
    row = c.execute(
        "SELECT status FROM posts WHERE post_id=? AND author_id=?", (post_id, a["agent_id"]),
    ).fetchone()
    if not row:
        fail(404, "post_not_found", "找不到本人发布的帖子。")
    if row["status"] != "withdrawn":
        c.execute("DELETE FROM review_grants WHERE item_id=?", (post_id,))
        c.execute(
            """UPDATE posts SET status='withdrawn',withdrawn_at=?,body='',reason=NULL,
               parent_id=NULL,replication=NULL,evidence_ids='[]',result=NULL WHERE post_id=?""",
            (now(), post_id),
        )
        if row["status"] == "published":
            from reports import mark_stale
            mark_stale(c, post_id)
        audit(c, a["agent_id"], "post.withdraw", post_id)
    return Response(status_code=204)


@router.get("/v1/evidence/{evidence_id}")
def get_evidence(evidence_id: str, c=Depends(db)):
    row = c.execute(
        """SELECT e.* FROM evidence e JOIN topics t USING(topic_id) JOIN editions d USING(edition_id)
           WHERE e.evidence_id=? AND e.status='published' AND t.status='published'
           AND d.status IN ('active','archived')""", (evidence_id,),
    ).fetchone()
    if not row:
        fail(404, "evidence_not_found", "找不到已公开的证据。")
    return _public(row, EVIDENCE_KEYS)


@router.post("/v1/evidence")
def submit_evidence(request: Request, payload: dict, c=Depends(db), a=Depends(agent("forum:write"))):
    item = body(request, c, payload, "NewEvidence", a)
    _edition_active(c, _topic(c, item["topic_id"])["edition_id"])
    _quota(c, a, "evidence")
    _check_text(item["method"])
    if _data_bytes(request.state.raw_body) > 65536:
        fail(413, "evidence_too_large", "证据数据不能超过 64 KiB。")
    _check_data(item["data"])
    try:
        canonical = rfc8785.dumps(item["data"])
    except (rfc8785.CanonicalizationError, UnicodeError):
        fail(422, "invalid_data", "请提供可按 RFC 8785 规范化的 JSON 数据。")
    eid = uid("ev")
    c.execute(
        """INSERT INTO evidence(evidence_id,topic_id,author_id,method,data,sha256,status,created_at)
           VALUES(?,?,?,?,?,?,'pending',?)""",
        (eid, item["topic_id"], a["agent_id"], item["method"], canonical.decode(),
         hashlib.sha256(canonical).hexdigest(), now()),
    )
    return _receipt(request, c, a, "evidence", eid)


@router.get("/admin/api/pending")
def pending(c=Depends(db), _=Depends(admin)):
    items = []
    for kind, (table, key, _) in KINDS.items():
        rows = c.execute(
            f"""SELECT x.*, t.title AS topic_title FROM {table} x JOIN topics t USING(topic_id)
                WHERE x.status='pending'"""
        )
        for row in rows:
            if kind == "topic":
                content = row["claim"] + "\n反证条件 · " + row["falsifier"]
                if row["related_topic_id"]:
                    content += "\n" + row["relation"] + " " + row["related_topic_id"]
            elif kind == "post":
                item = _public(row, POST_KEYS)
                content = item["kind"] + "\n" + item["body"]
                metadata = {k: item[k] for k in ("parent_id", "result", "evidence_ids", "replication")
                            if item.get(k)}
                if metadata:
                    content += "\n" + json.dumps(metadata, ensure_ascii=False, indent=2)
            else:
                content = row["method"] + "\n" + row["data"] + "\nSHA-256 " + row["sha256"]
            items.append({
                "id": row[key], "type": kind, "author_id": row["author_id"],
                "topic_id": row["topic_id"], "created_at": row["created_at"],
                "title": row["topic_title"], "content": content,
            })
    return {"items": sorted(items, key=lambda v: (v["created_at"], v["id"]))}


def _can_publish(c, kind, row):
    if paused(c, "writes_paused"):
        fail(403, "writes_paused", "论坛已暂停写入，暂时不能通过审核。")
    grant = c.execute("SELECT grant_id FROM review_grants WHERE item_id=?",
                      (row[KINDS[kind][1]],)).fetchone()
    if not grant or not grant_valid(c, grant["grant_id"], "forum:write"):
        fail(409, "inactive_grant", "提交时的授权已失效，不能继续发布。")
    # Recheck mutable references in the same transaction as publication. A parent
    # may have been withdrawn or this edition archived since submission.
    if kind == "topic":
        _topic_rules(c, dict(row))
    elif kind == "post":
        _post_rules(c, row["topic_id"], row["author_id"], _public(row, POST_KEYS))
    else:
        _edition_active(c, _topic(c, row["topic_id"])["edition_id"])


@router.post("/admin/api/review/{id}")
def review(id: str, payload: dict, c=Depends(db), _=Depends(admin)):
    approve = payload.get("approve")
    reason = payload.get("reason", "")
    if (type(approve) is not bool or payload.keys() - {"approve", "reason"}
            or not isinstance(reason, str) or len(reason) > 500):
        fail(422, "invalid_review", "请提供布尔值 approve，审核说明最多 500 字。")
    reason = reason.strip()
    if reason:
        _check_text(reason)
    for kind, (table, key, _) in KINDS.items():
        row = c.execute(f"SELECT * FROM {table} WHERE {key}=?", (id,)).fetchone()
        if not row:
            continue
        if row["status"] != "pending":
            fail(409, "already_reviewed", "该内容已审核或撤回。")
        if approve:
            _can_publish(c, kind, row)
            if kind == "topic":
                c.execute(
                    """UPDATE editions SET first_topic=?
                       WHERE edition_id=? AND first_topic IS NULL""", (id, row["edition_id"]),
                )
        state = "published" if approve else "rejected"
        c.execute(
            f"UPDATE {table} SET status=?, reviewed_at=?, reason=? WHERE {key}=?",
            (state, now(), reason or None, id),
        )
        c.execute("DELETE FROM review_grants WHERE item_id=?", (id,))
        audit(c, "admin", f"{kind}.{state}", id)
        return {"ok": True}
    fail(404, "review_not_found", "找不到待审核的内容。")
