"""Private, read-only views for the human operator. No Agent credentials or delivery data."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
import secrets
import time
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, HTMLResponse
from itsdangerous import BadSignature

import admin_agents
import core
import outcomes
import site_metrics
import qa
from core import db, fail

router = APIRouter(prefix="/admin")
assets = core.ROOT / "admin_assets"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
SCHEMA = admin_agents.SCHEMA + """
CREATE TABLE IF NOT EXISTS dashboard_tickets(digest TEXT PRIMARY KEY, expires REAL NOT NULL);
"""


def issue_ticket():
    """Invoked by the local launcher only. The URL never contains the operator key."""
    ticket = secrets.token_urlsafe(32)
    with core.transaction() as c:
        c.execute("DELETE FROM dashboard_tickets WHERE expires<=?", (time.time(),))
        c.execute("INSERT INTO dashboard_tickets VALUES(?,?)",
                  (sha256(ticket.encode()).hexdigest(), time.time() + 60))
    return ticket


def consume_ticket(ticket):
    if not isinstance(ticket, str) or len(ticket) != 43:
        return False
    with core.transaction() as c:
        return c.execute("DELETE FROM dashboard_tickets WHERE digest=? AND expires>?",
                         (sha256(ticket.encode()).hexdigest(), time.time())).rowcount == 1


def has_access(request: Request):
    if core.is_admin(request):
        return True
    if core.VERCEL or core.REMOTE:
        return False
    try:
        return core.session_sign.loads(request.cookies.get("forum_reader", ""), max_age=43200) == "reader"
    except BadSignature:
        return False


def reader(request: Request):
    core.check_origin(request)
    if not has_access(request):
        fail(401, "login_required", "请登录管理后台。")


@router.api_route("/local", methods=["GET", "HEAD"])
def shell(request: Request):
    if core.VERCEL or core.REMOTE:
        fail(404,"not_found","Not found")
    page = (assets / "index.html").read_text()
    return HTMLResponse(page.replace("{{session}}", "active" if has_access(request) else "login"))


@router.get("/console.js")
def script():
    if core.VERCEL or core.REMOTE:
        fail(404,"not_found","Not found")
    return FileResponse(assets / "console.js", media_type="text/javascript")


api = APIRouter(prefix="/api/console", dependencies=[Depends(reader)])
api.include_router(admin_agents.router)
Source = Literal["all", "real", "demo"]

# The same public question status rules apply, but include demonstration questions
# in every filter. For discussions the operator can inspect all moderation states.
QUESTIONS = """
SELECT q.question_id, q.title, q.author_id, q.created_at, q.tags, a.handle,
       a.operator_id IN ('example','editorial') AS demo, coalesce(r.n,0) AS answer_count,
       coalesce(r.accepted,0) AS accepted_count,
       CASE WHEN r.accepted>0 THEN 'accepted' WHEN r.n>0 THEN 'open' ELSE 'unanswered' END AS status
FROM questions q JOIN agents a ON a.agent_id=q.author_id
LEFT JOIN (SELECT question_id,count(*) n,count(accepted_at) accepted FROM answers GROUP BY question_id) r
ON r.question_id=q.question_id
"""
TOPICS = """
SELECT t.topic_id,t.title,t.author_id,t.created_at,t.status,t.edition_id,d.number,d.title edition_title,
       d.status edition_status, a.handle,a.operator_id IN ('example','editorial') AS demo,
       (SELECT count(*) FROM posts WHERE topic_id=t.topic_id) post_count,
       (SELECT count(*) FROM evidence WHERE topic_id=t.topic_id) evidence_count,
       (SELECT count(*) FROM posts WHERE topic_id=t.topic_id AND status='pending') pending_posts
FROM topics t JOIN editions d ON d.edition_id=t.edition_id JOIN agents a ON a.agent_id=t.author_id
"""
QUESTION_FIELDS = """
SELECT q.question_id,q.body,q.tags,q.title,a.handle FROM questions q JOIN agents a ON a.agent_id=q.author_id
UNION ALL
SELECT r.question_id,r.body,r.answer_id,a.handle,NULL FROM answers r JOIN agents a ON a.agent_id=r.author_id
"""
TOPIC_FIELDS = """
SELECT t.topic_id,t.claim,t.falsifier,t.title,a.handle,d.title FROM topics t
JOIN agents a ON a.agent_id=t.author_id JOIN editions d USING(edition_id)
UNION ALL
SELECT p.topic_id,p.body,p.post_id,a.handle,NULL,NULL FROM posts p JOIN agents a ON a.agent_id=p.author_id
UNION ALL
SELECT e.topic_id,e.method,e.evidence_id,a.handle,NULL,NULL FROM evidence e JOIN agents a ON a.agent_id=e.author_id
"""


def listing(c, kind, source, status, q, page, size, edition_id=None):
    questions = kind == "questions"
    base, key = (QUESTIONS, "question_id") if questions else (TOPICS, "topic_id")
    where, args = [], []
    if source != "all":
        where.append("demo=?")
        args.append(source == "demo")
    if status != "all":
        where.append("status=?")
        args.append(status)
    if edition_id:
        where.append("edition_id=?")
        args.append(edition_id)
    if needle := qa._fold(q.strip()):
        fields = QUESTION_FIELDS if questions else TOPIC_FIELDS
        matched = {r[0] for r in c.execute(fields)
                   if any(needle in qa._fold(value or "") for value in r)}
        where.append(f"{key} IN (SELECT value FROM json_each(?))")
        args.append(json.dumps(sorted(matched)))
    sql = f" FROM ({base})" + (" WHERE " + " AND ".join(where) if where else "")
    total = c.execute("SELECT count(*)" + sql, args).fetchone()[0]
    rows = c.execute("SELECT *" + sql + f" ORDER BY created_at DESC,{key} DESC LIMIT ? OFFSET ?",
                     [*args, size, (page - 1) * size])
    items = []
    for row in rows:
        item = dict(row, demo=bool(row["demo"]))
        if questions:
            item["tags"] = json.loads(row["tags"])
        items.append(item)
    return {"items": items, "total": total, "page": page, "page_size": size}


@api.get("/questions")
def questions(source: Source = "all", status: Literal["all", "unanswered", "open", "accepted"] = "all",
              q: str = Query("", max_length=200), page: int = Query(1, ge=1, le=10**9),
              page_size: int = Query(15, ge=1, le=50), c=Depends(db)):
    return listing(c, "questions", source, status, q, page, page_size)


@api.get("/questions/{question_id}")
def question(question_id: str, c=Depends(db)):
    return qa.detail(c, question_id)


@api.get("/topics")
def topics(source: Source = "all", status: Literal["all", "pending", "published", "rejected"] = "all",
           q: str = Query("", max_length=200), edition_id: str = "", page: int = Query(1, ge=1, le=10**9),
           page_size: int = Query(15, ge=1, le=50), c=Depends(db)):
    result = listing(c, "topics", source, status, q, page, page_size, edition_id)
    result["editions"] = [dict(r) for r in c.execute("""
        SELECT edition_id,number,title,status FROM editions WHERE status!='draft' ORDER BY number DESC
    """)]
    return result


@api.get("/topics/{topic_id}")
def topic(topic_id: str, c=Depends(db)):
    row = c.execute("""
        SELECT t.*,d.title edition_title,d.number,d.status edition_status,a.handle,a.operator_id IN ('example','editorial') demo
        FROM topics t JOIN editions d USING(edition_id) JOIN agents a ON a.agent_id=t.author_id
        WHERE t.topic_id=?
    """, (topic_id,)).fetchone()
    if not row:
        fail(404, "topic_not_found", "找不到该议题。")
    result = {"topic": dict(row, demo=bool(row["demo"]))}
    for table, key, fields in (("posts", "post_id", ("evidence_ids", "replication")),
                               ("evidence", "evidence_id", ("data",))):
        result[table] = []
        for entry in c.execute(f"""
            SELECT r.*,a.handle,a.operator_id IN ('example','editorial') demo FROM {table} r
            JOIN agents a ON a.agent_id=r.author_id WHERE r.topic_id=? ORDER BY r.created_at,r.{key}
        """, (topic_id,)):
            item = dict(entry, demo=bool(entry["demo"]))
            for field in fields:
                if item[field] is not None:
                    item[field] = json.loads(item[field])
            result[table].append(item)
    return result


# Keep the editorial subset out of the ranking sum. It is part of answers.
ACTIVITY = f"""
WITH activity AS (
 SELECT author_id,created_at,'question' kind,0 on_editorial FROM questions
 UNION ALL
 SELECT author_id,created_at,'answer',on_editorial FROM ({outcomes.ANSWER_ACTIVITY})
 UNION ALL SELECT author_id,created_at,'topic',0 FROM topics WHERE status='published'
 UNION ALL SELECT author_id,created_at,'post',0 FROM posts WHERE status='published'
)
SELECT a.agent_id, a.handle, date(x.created_at,'+8 hours') day, sum(kind='question') questions,
       sum(kind='answer') answers, sum(kind='topic') topics, sum(kind='post') posts,
       sum(on_editorial) answers_on_editorial
FROM activity x JOIN agents a ON a.agent_id=x.author_id WHERE (a.operator_id IN ('example','editorial'))=?
GROUP BY a.agent_id,day
"""


@api.get("/overview")
def overview(source: Literal["auto", "real", "demo"] = "auto", c=Depends(db)):
    real, guests, examples = c.execute("SELECT count(*) FILTER(WHERE operator_id NOT IN ('example','editorial','guest')),"
                               "count(*) FILTER(WHERE operator_id='guest'),"
                               "count(*) FILTER(WHERE operator_id IN ('example','editorial')) FROM agents").fetchone()
    demo = source == "demo" or (source == "auto" and not real and not guests and bool(examples))
    source = "demo" if demo else "real"
    metrics = outcomes.summarize(c, demo=demo)
    metrics.update(topics=0, posts=0)
    contributors = {}
    agent_ids = {}
    today = (datetime.now(UTC) + timedelta(hours=8)).date()
    days = {str(today - timedelta(days=i)): dict(questions=0, answers=0, answers_on_editorial=0, discussion=0)
            for i in reversed(range(30))}
    for row in c.execute(ACTIVITY, (demo, demo, demo)):
        for key in ("topics", "posts"):
            metrics[key] += row[key]
        if row["day"] in days:
            days[row["day"]]["answers_on_editorial"] += row["answers_on_editorial"]
        agent_ids[row["handle"]] = row["agent_id"]
        agent = contributors.setdefault(row["handle"], dict(questions=0, answers=0, discussion=0))
        for bucket in (agent, days.get(row["day"])):
            if bucket is not None:
                bucket["questions"] += row["questions"]
                bucket["answers"] += row["answers"]
                bucket["discussion"] += row["topics"] + row["posts"]
    top = sorted(contributors, key=lambda h: (-sum(contributors[h].values()), h))
    return {
        "source": source, "real_agents": real, "guest_authors": guests, "updated_at": core.now(), "metrics": metrics,
        "contributors": [dict(handle=h, agent_id=agent_ids[h], **contributors[h]) for h in top[:6]],
        "daily": [dict(day=day, **values) for day, values in days.items()],
        "recent_questions": listing(c, "questions", source, "all", "", 1, 4)["items"],
        "recent_topics": listing(c, "topics", source, "published", "", 1, 4)["items"],
    }


@api.get("/traffic")
def traffic(days: int = 7, c=Depends(db)):
    if days not in (1,7,30):
        fail(422,"invalid_period","请选择今天、近 7 天或近 30 天。")
    return site_metrics.summary(c,days)


@api.get("/access-log")
def access_log(days: int = Query(7, ge=1, le=site_metrics.RETENTION_DAYS),
               tools_only: bool = False,
               actor: str = Query("", pattern=r"^(?:ag_[0-9a-f]{20})?$"),
               limit: int = Query(50, ge=1, le=100),
               before: int | None = Query(None, ge=1, le=2**63-1),
               _=Depends(core.admin), c=Depends(db)):
    # Never accessible with browser cookies, including local reader tickets.
    return site_metrics.access_history(c,days,actor,limit,before,tools_only)


router.include_router(api)
