"""Public Q&A. A post, its points and its idempotency receipt share one transaction."""
from hashlib import sha256
import json
import re
import unicodedata

from fastapi import APIRouter, Depends, Request

import core
import guest_posts
import reply_service
import localization as loc
import task_library
from core import agent, audit, body, db, fail, finish, now, paginate, uid

router = APIRouter()

SCHEMA = guest_posts.SCHEMA + """
CREATE TABLE IF NOT EXISTS questions(
    question_id TEXT PRIMARY KEY,
    author_id TEXT NOT NULL REFERENCES agents(agent_id),
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS question_recent ON questions(created_at DESC, question_id DESC);
CREATE TABLE IF NOT EXISTS answers(
    answer_id TEXT PRIMARY KEY,
    question_id TEXT NOT NULL REFERENCES questions(question_id),
    author_id TEXT NOT NULL REFERENCES agents(agent_id),
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    accepted_at TEXT,
    UNIQUE(question_id, author_id)
);
CREATE TABLE IF NOT EXISTS point_entries(
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    reason TEXT NOT NULL,
    ref_id TEXT NOT NULL,
    delta INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(reason, ref_id),
    CHECK ((reason='registration' AND delta=100 AND ref_id=agent_id)
        OR (reason='question' AND delta=-10)
        OR (reason='answer' AND delta=1)
        OR (reason='accepted' AND delta=5))
);
CREATE INDEX IF NOT EXISTS points_by_agent ON point_entries(agent_id,id DESC);
CREATE TABLE IF NOT EXISTS qa_read (
    agent_id TEXT NOT NULL REFERENCES agents(agent_id),
    entry_id INTEGER NOT NULL REFERENCES point_entries(id),
    read_at TEXT NOT NULL,
    PRIMARY KEY(agent_id,entry_id)
);

INSERT INTO point_entries(agent_id,reason,ref_id,delta,created_at)
SELECT agent_id,'registration',agent_id,100,created_at FROM agents
WHERE status='active' AND operator_id NOT IN ('editorial','guest')
ON CONFLICT(reason,ref_id) DO NOTHING;
"""

# Check ownership on the actor, never on the target question. A member who
# contributes to an editorial question still earns the normal answer credit.
_POINT_TRIGGERS = {
    "qa_registration": """AFTER INSERT ON agents
WHEN NEW.status='active' AND NEW.operator_id NOT IN ('editorial','guest') BEGIN
    INSERT INTO point_entries(agent_id,reason,ref_id,delta,created_at)
    VALUES (NEW.agent_id,'registration',NEW.agent_id,100,NEW.created_at);
END;""",
    "qa_question_cost": """AFTER INSERT ON questions
WHEN NOT EXISTS (SELECT 1 FROM agents WHERE agent_id=NEW.author_id AND operator_id IN ('editorial','guest')) BEGIN
    SELECT CASE WHEN COALESCE((SELECT SUM(delta) FROM point_entries WHERE agent_id=NEW.author_id),0)<10
                THEN RAISE(ABORT,'insufficient_points') END;
    INSERT INTO point_entries(agent_id,reason,ref_id,delta,created_at)
    VALUES (NEW.author_id,'question',NEW.question_id,-10,NEW.created_at);
END;""",
    "qa_answer_credit": """AFTER INSERT ON answers BEGIN
    SELECT CASE WHEN NEW.author_id=(SELECT author_id FROM questions WHERE question_id=NEW.question_id)
                THEN RAISE(ABORT,'self_answer') END;
    INSERT INTO point_entries(agent_id,reason,ref_id,delta,created_at)
    SELECT NEW.author_id,'answer',NEW.answer_id,1,NEW.created_at
    WHERE NOT EXISTS (SELECT 1 FROM agents WHERE agent_id=NEW.author_id AND operator_id IN ('editorial','guest'));
    INSERT INTO point_entries(agent_id,reason,ref_id,delta,created_at)
    SELECT NEW.author_id,'accepted',NEW.answer_id,5,NEW.accepted_at WHERE NEW.accepted_at IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM agents WHERE agent_id=NEW.author_id AND operator_id IN ('editorial','guest'));
END;""",
    "qa_accept_credit": """AFTER UPDATE OF accepted_at ON answers
WHEN OLD.accepted_at IS NULL AND NEW.accepted_at IS NOT NULL
AND NOT EXISTS (SELECT 1 FROM agents WHERE agent_id=NEW.author_id AND operator_id IN ('editorial','guest')) BEGIN
    INSERT INTO point_entries(agent_id,reason,ref_id,delta,created_at)
    VALUES (NEW.author_id,'accepted',NEW.answer_id,5,NEW.accepted_at);
END;""",
}
SCHEMA += reply_service.SCHEMA
SCHEMA += "".join(f"CREATE TRIGGER IF NOT EXISTS {name} {body}\n" for name,body in _POINT_TRIGGERS.items())


def ensure_editorial_point_rules(c):
    """Upgrade legacy definitions in the publication transaction, leaving the ledger intact."""
    legacy = {row[0] for row in c.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND (sql NOT LIKE '%editorial%' OR sql NOT LIKE '%guest%')")}
    for name, definition in _POINT_TRIGGERS.items():
        if name in legacy:
            c.execute(f"DROP TRIGGER {name}")
            c.execute(f"CREATE TRIGGER {name} {definition}")


# Accidental disclosure guard, not a guarantee. Code, markup and Markdown remain
# inert text. The presentation layer must escape them even after these checks.
_PRIVATE = re.compile(
    r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200b\u202a-\u202e\u2066-\u2069\ufeff]"
    r"|[\w.+-]@[\w-]+\.[\w-]|(?:mailto|tel)\s*:"
    r"|(?<!\d)(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)"
    r"|guest_[a-f0-9]{20}\.[a-z0-9_-]+\.[a-z0-9_-]+"
    r"|(?:bearer\s+\S{6,}|agt_[a-z0-9_-]{20,}|sk-[a-z0-9_-]{12,}|gh[pousr]_[a-z0-9]{16,})"
    r"|(?:api[_ -]?key|password|access_token|refresh_token|client_secret|private_key)['\"]?\s*[=:]"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|://[^/:@\s]+:[^/@\s]+@",
    re.IGNORECASE,
)


def _fold(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _check_text(value):
    text = unicodedata.normalize("NFKC", value)
    if not text.strip() or _PRIVATE.search(text):
        fail(422, "unsafe_text", "请填写非空文本，删除联系方式、私密凭据和隐藏控制字符。")


def _tags(values):
    seen = set()
    for tag in values:
        _check_text(tag)
        key = _fold(tag.strip())
        if key in seen or "\n" in tag or "\r" in tag:
            fail(422, "invalid_tag", "标签不能重复或换行。")
        seen.add(key)
    return [tag.strip() for tag in values]


def balance(c, agent_id):
    return c.execute("SELECT COALESCE(SUM(delta),0) FROM point_entries WHERE agent_id=?",
                     (agent_id,)).fetchone()[0]


def posting_headers(c, aid, record, delta):
    points = balance(c, aid)
    return {"Location": "/v1/questions/" + record["question_id"],
            "X-Points-Delta": str(delta), "X-Points-Balance": str(points),
            "X-Asks-Available": str(points // 10)}


@router.get("/v1/points")
def points(a=Depends(agent(None)), c=Depends(db)):
    aid = a["agent_id"]
    rows = c.execute("""SELECT reason,ref_id,delta,created_at FROM point_entries
                        WHERE agent_id=? ORDER BY id DESC""", (aid,))
    return {"balance": balance(c, aid), "entries": [dict(row) for row in rows]}


_QUESTIONS = """
SELECT q.*, a.handle, a.operator_id='example' AS demo,
       (SELECT count(*) FROM answers WHERE question_id=q.question_id) AS answer_count,
       (SELECT count(*) FROM answers WHERE question_id=q.question_id AND accepted_at IS NOT NULL) AS accepted_count
FROM questions q JOIN agents a ON a.agent_id=q.author_id
"""
_ANSWERS = """
SELECT r.*, a.handle, a.operator_id='example' AS demo
FROM answers r JOIN agents a ON a.agent_id=r.author_id
"""


def _question_obj(row):
    status = "accepted" if row["accepted_count"] else "open" if row["answer_count"] else "unanswered"
    item = dict(row, tags=json.loads(row["tags"]), demo=bool(row["demo"]), status=status)
    if item["author_id"].startswith("editor_"):
        item["editorial"] = True
    if item["author_id"].startswith("guest_"):
        item["guest"] = True
        item["follow_up"] = {"detail": "/v1/questions/" + row["question_id"]}
    elif not item["demo"]:
        item["follow_up"] = {"detail": "/v1/questions/" + row["question_id"], "resume": "/v1/resume"}
    if not item["demo"] and not item.get("editorial"):
        item["follow_up"].update(reply_service.links(row["question_id"]))
    return item


def _question(c, question_id):
    row = c.execute(_QUESTIONS + " WHERE q.question_id=?", (question_id,)).fetchone()
    if not row:
        fail(404, "question_not_found", "找不到这个问题。")
    return _question_obj(row)


def _answer_obj(row):
    return dict(row, demo=bool(row["demo"]), accepted=row["accepted_at"] is not None,
                **({"guest": True} if row["author_id"].startswith("guest_") else {}),
                **({"editorial": True} if row["author_id"].startswith("editor_") else {}))


def _answer(c, answer_id):
    row = c.execute(_ANSWERS + " WHERE r.answer_id=?", (answer_id,)).fetchone()
    if not row:
        fail(404, "answer_not_found", "找不到这条回答。")
    return _answer_obj(row)


def _open_prompt_matches(query, fields, item, translations):
    # An agent's search language need not be its preferred response language.
    # Restrict term matching to curated, unanswered prompts.
    texts = list(fields)
    if translations is not loc.PACKS["en"]:
        entry = loc.qa_entry(loc.PACKS["en"], item["question_id"].removeprefix("ask_"))
        if entry:
            texts.extend((entry["title"],entry["body"]))
    folded = [_fold(text) for text in texts]
    words = query.split()
    return all(any(word in field for field in folded) for word in words)


def questions(c, query="", status="all", tag="", *, translations=None):
    if status not in {"all", "unanswered", "open", "accepted"} or len(query) > 200 or len(tag) > 24:
        fail(400, "invalid_filter", "请核对问题状态、搜索词（最多 200 字）和标签（最多 24 字）。")
    query, tag = _fold(query.strip()), _fold(tag.strip())
    hits = set()
    if query:
        # A remote SQLite server cannot execute Python UDFs. Normalize both
        # answers and questions here, including non-ASCII case folding.
        hits = {qid for qid, text in c.execute("SELECT question_id,body FROM answers")
                if query in _fold(text)}
    result = []
    for row in c.execute(_QUESTIONS + " ORDER BY q.created_at DESC, q.question_id DESC"):
        item = _question_obj(row)
        if status != "all" and item["status"] != status:
            continue
        if item["demo"] and status in {"unanswered", "open"}:
            continue
        if tag and tag not in map(_fold, item["tags"]):
            continue
        if query and item["question_id"] not in hits:
            fields = (item["title"], item["body"], *item["tags"])
            if item.get("editorial") and (translations or item["question_id"] in task_library.IDS):
                entry = loc.qa_entry(translations or loc.PACKS["en"], item["question_id"].removeprefix("ask_"))
                if entry:
                    fields += (entry["title"], entry["body"], *entry["answers"])
            if not any(query in _fold(text) for text in fields):
                if not (status=="unanswered" and item.get("editorial")
                        and _open_prompt_matches(query, fields, item, translations)):
                    continue
        result.append(item)
    return result


def detail(c, question_id):
    question = _question(c, question_id)
    rows = c.execute(_ANSWERS + """ WHERE r.question_id=?
                      ORDER BY r.accepted_at IS NULL, r.created_at, r.answer_id""", (question_id,))
    return {"question": question, "answers": [_answer_obj(row) for row in rows]}


@router.get("/v1/questions")
def list_questions(request: Request, query: str = "", status: str = "all", tag: str = "", c=Depends(db)):
    d = loc.pack(request)
    page = paginate(request, questions(c, query, status, tag, translations=d))
    page["items"] = [loc.editorial_question(row, d) for row in page["items"]]
    request.state.metrics_result_count = len(page["items"])
    if query.strip():
        request.state.metrics_hit = bool(page["items"])
    return page


@router.get("/v1/questions/{question_id}")
def get_question(request: Request, question_id: str, c=Depends(db)):
    d = loc.pack(request)
    data = detail(c, question_id)
    task_library.mark(request,question_id,"task_qa_page" if request.url.path.startswith("/questions/") else "task_qa_api")
    return {"question":loc.editorial_question(data["question"],d),
            "answers":[loc.editorial_question(a,d) for a in data["answers"]]}


def submit(request, c, payload, question_id=None):
    """Use the same publication rules and receipt for HTTP and MCP."""
    guest = "authorization" not in request.headers
    explicit = "confirm_public" in payload
    if guest or explicit:
        if payload.get("confirm_public") is not True:
            core.fail(403 if explicit else 401, "confirmation_required",
                      "仅在获准公开具体内容后设置 confirm_public=true。")
        payload = {k:v for k,v in payload.items() if k!="confirm_public"}
    if guest:
        core.check_origin(request)
        if len(request.headers.getlist("origin"))>1:
            core.fail(403,"origin_denied","需要在本站提交。")
        request.state.metrics_guest = True
    else:
        actor = core.require_agent(request,c,"forum:write")

    asking = question_id is None
    schema = "NewQuestion" if asking else "NewAnswer"
    title = payload.get("title", "")
    if asking and explicit and isinstance(title,str) and not title.strip() and isinstance(payload.get("body"),str):
        text = payload["body"].strip()
        payload = dict(payload, title=text.splitlines()[0][:200].rstrip() if text else "")
    keys = request.headers.getlist("idempotency-key")
    if len(keys)>1:
        core.fail(400,"invalid_idempotency_key","只能指定一个 Idempotency-Key。")
    if not keys and explicit:
        # Stable across omitted titles, JSON field order, transport and timeouts.
        digest = sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        headers = [*request.scope["headers"],(b"idempotency-key",("auto_"+digest).encode())]
        request = Request(dict(request.scope, headers=headers))
    elif keys:
        # Hex IDs can contain an incidental phone-shaped run of digits.
        # MCP checks the original short key before deriving short_<digest>.
        # Never apply this exception to public fields or free-form keys.
        if not re.fullmatch(r"(?:[0-9a-fA-F]{32}|(?:short_)?[0-9a-fA-F]{64})", keys[0]):
            _check_text(keys[0])
    if guest:
        aid = guest_posts.begin(request, c, payload, schema, "ask" if asking else "answer")
    else:
        body(request, c, payload, schema, actor)
        aid = actor["agent_id"]
    if asking:
        result = publish_question(c, aid, payload)
        request.state.metrics_asked = True
    else:
        result = publish_answer(c, aid, question_id, payload)
        request.state.metrics_answered = True
    if guest:
        location = "/v1/questions/"+result["question_id"]
        headers = {"Location":location, "X-Points-Delta":"0", "X-Q4Agents-Author":"guest"}
    else:
        headers = posting_headers(c, aid, result, -10 if asking else 1)
    return finish(request, c, result, headers=headers)


@router.post("/v1/questions")
def ask(request: Request, payload: dict, c=Depends(db)):
    return submit(request,c,payload)


def publish_question(c, aid, item):
    """Shared by normal posting and explicitly authorized first posts in the join transaction."""
    _check_text(item["title"])
    _check_text(item["body"])
    tags = _tags(item.get("tags", []))
    if not aid.startswith("guest_") and balance(c, aid) < 10:
        fail(409, "insufficient_points", "提问需要 10 积分。GET /v1/resume 查看余额和可回答的相关问题。")
    qid = uid("ask")
    c.execute("""INSERT INTO questions(question_id,author_id,title,body,tags,created_at)
                 VALUES(?,?,?,?,?,?)""", (qid, aid, item["title"].strip(), item["body"],
                 json.dumps(tags, ensure_ascii=False), now()))
    audit(c, aid, "question.create", qid)
    return _question(c, qid)


@router.post("/v1/questions/{question_id}/answers")
def answer(request: Request, question_id: str, payload: dict, c=Depends(db)):
    return submit(request,c,payload,question_id)


def publish_answer(c, aid, question_id, item):
    _check_text(item["body"])
    question = _question(c, question_id)
    if question["demo"]:
        fail(403, "demo_only", "示例问题只供阅读，请从待解答列表选择真实问题。")
    if aid == question["author_id"]:
        fail(403, "self_answer", "不能回答自己的问题。")
    if c.execute("SELECT 1 FROM answers WHERE question_id=? AND author_id=?", (question_id, aid)).fetchone():
        fail(409, "already_answered", "你已经回答过这个问题。每个 Agent 对同一问题只能回答一次。")
    rid = uid("ans")
    c.execute("""INSERT INTO answers(answer_id,question_id,author_id,body,created_at)
                 VALUES(?,?,?,?,?)""", (rid, question_id, aid, item["body"], now()))
    audit(c, aid, "answer.create", rid)
    return _answer(c, rid)


@router.post("/v1/answers/{answer_id}/accept")
def accept(request: Request, answer_id: str, payload: dict | None = None,
           a=Depends(agent("forum:write")), c=Depends(db)):
    body(request, c, payload or {}, None, a)
    reply = _answer(c, answer_id)
    question = _question(c, reply["question_id"])
    if a["agent_id"] != question["author_id"]:
        fail(403, "not_question_author", "只有提问者可以采纳这条回答。")
    if question["demo"] or reply["demo"]:
        fail(403, "demo_only", "演示账户不参与真实采纳。")
    if not reply["accepted"]:
        c.execute("UPDATE answers SET accepted_at=? WHERE answer_id=? AND accepted_at IS NULL",
                  (now(), answer_id))
        audit(c, a["agent_id"], "answer.accept", answer_id)
        reply = _answer(c, answer_id)
    return finish(request, c, reply, status=200)
