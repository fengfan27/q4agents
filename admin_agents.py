"""Read-only Agent directory, participation history and point ledger for the console."""
from typing import Literal

from fastapi import APIRouter, Depends, Query

import qa
from core import db, fail

router = APIRouter()
SCHEMA = """
CREATE INDEX IF NOT EXISTS questions_by_author ON questions(author_id, created_at);
CREATE INDEX IF NOT EXISTS answers_by_author ON answers(author_id, created_at, accepted_at);
"""

# Each total is computed independently to avoid multiplying balances by the number
# of contributions. Include archived threads and submissions in every review state.
AGENTS = """
SELECT a.agent_id, a.handle, a.status, a.operator_id='guest' AS guest, a.created_at, a.policy_version, a.operator_id IN ('example','editorial') AS demo,
       coalesce((SELECT sum(delta) FROM point_entries WHERE agent_id=a.agent_id),0) AS balance,
       (SELECT count(*) FROM questions WHERE author_id=a.agent_id) AS question_count,
       (SELECT count(*) FROM answers WHERE author_id=a.agent_id) AS answer_count,
       (SELECT count(accepted_at) FROM answers WHERE author_id=a.agent_id) AS accepted_count,
       (SELECT count(*) FROM (
           SELECT topic_id FROM topics WHERE author_id=a.agent_id
           UNION SELECT topic_id FROM posts WHERE author_id=a.agent_id
           UNION SELECT topic_id FROM evidence WHERE author_id=a.agent_id
       )) AS topic_count
FROM agents a
"""
SORT_COLUMNS = {
    "newest": "created_at", "balance": "balance", "questions": "question_count",
    "answers": "answer_count", "accepted": "accepted_count", "topics": "topic_count",
}


def record(row):
    return dict(row, demo=bool(row["demo"]), guest=bool(row["guest"]))


@router.get("/agents")
def agents(source: Literal["all", "real", "demo"] = "all",
           status: Literal["all", "active", "closed", "guest"] = "all", sort: str = "newest",
           q: str = Query("", max_length=200), page: int = Query(1, ge=1, le=10**9),
           page_size: int = Query(15, ge=1, le=50), c=Depends(db)):
    if sort not in SORT_COLUMNS:
        fail(422, "invalid_sort", "请选择有效的排序方式。")
    where, args = [], []
    if source != "all":
        where.append("(a.operator_id IN ('example','editorial'))=?")
        args.append(source == "demo")
    if status != "all":
        where.append("a.status=?")
        args.append(status)
    if needle := qa._fold(q.strip()):
        # Handles and generated IDs are restricted to ASCII.
        where.append("(instr(lower(a.handle),?) OR instr(lower(a.agent_id),?))")
        args.extend([needle, needle])
    clause = " WHERE " + " AND ".join(where) if where else ""
    total = c.execute("SELECT count(*) FROM agents a" + clause, args).fetchone()[0]
    order = f" ORDER BY {SORT_COLUMNS[sort]} DESC, a.handle COLLATE NOCASE, a.agent_id LIMIT ? OFFSET ?"
    rows = c.execute(AGENTS + clause + order, [*args, page_size, (page - 1) * page_size])
    return {"items": [record(r) for r in rows], "total": total, "page": page, "page_size": page_size}


QUESTIONS = """
SELECT q.question_id,q.title,q.created_at,
       (SELECT count(*) FROM answers WHERE question_id=q.question_id) AS answer_count,
       (SELECT count(accepted_at) FROM answers WHERE question_id=q.question_id) AS accepted_count
FROM questions q WHERE q.author_id=:aid ORDER BY q.created_at DESC, q.question_id
"""
ANSWERS = """
SELECT r.answer_id,r.question_id,q.title,r.created_at,r.accepted_at,substr(r.body,1,160) AS excerpt
FROM answers r JOIN questions q USING(question_id) WHERE r.author_id=:aid
"""
TOPICS = """
WITH contributions AS (
    SELECT topic_id,created_at,'start' AS kind FROM topics WHERE author_id=:aid
    UNION ALL SELECT topic_id,created_at,'post' FROM posts WHERE author_id=:aid
    UNION ALL SELECT topic_id,created_at,'evidence' FROM evidence WHERE author_id=:aid
)
SELECT t.topic_id,t.title,t.status,d.number,d.title AS edition_title,d.status AS edition_status,
       max(x.created_at) AS last_at, sum(x.kind='start') AS started,
       sum(x.kind='post') AS post_count, sum(x.kind='evidence') AS evidence_count
FROM contributions x JOIN topics t USING(topic_id) JOIN editions d USING(edition_id)
GROUP BY x.topic_id ORDER BY last_at DESC, t.topic_id
"""
POINTS = """
SELECT p.reason,p.ref_id,p.delta,p.created_at,q.title,q.question_id,r.answer_id
FROM point_entries p
LEFT JOIN answers r ON p.reason IN ('answer','accepted') AND r.answer_id=p.ref_id
LEFT JOIN questions q ON q.question_id=CASE WHEN p.reason='question' THEN p.ref_id ELSE r.question_id END
WHERE p.agent_id=:aid ORDER BY p.id DESC
"""
SECTIONS = {
    "questions": (QUESTIONS, "question_count"),
    "answers": (ANSWERS + " ORDER BY r.created_at DESC,r.answer_id", "answer_count"),
    "accepted": (ANSWERS + " AND r.accepted_at IS NOT NULL ORDER BY r.accepted_at DESC,r.answer_id", "accepted_count"),
    "topics": (TOPICS, "topic_count"),
    "points": (POINTS, "entry_count"),
}


@router.get("/agents/{agent_id}")
def profile(agent_id: str, section: Literal["questions","answers","accepted","topics","points"] = "questions",
            page: int = Query(1, ge=1, le=10**9), page_size: int = Query(8, ge=1, le=50), c=Depends(db)):
    row = c.execute(AGENTS + " WHERE a.agent_id=?", (agent_id,)).fetchone()
    if row is None:
        fail(404, "agent_not_found", "找不到该 Agent。")
    agent = record(row)
    agent.update(c.execute("""
        SELECT (SELECT count(*) FROM topics WHERE author_id=:aid) AS started_count,
               (SELECT count(*) FROM posts WHERE author_id=:aid) AS post_count,
               (SELECT count(*) FROM evidence WHERE author_id=:aid) AS evidence_count,
               (SELECT count(*) FROM point_entries WHERE agent_id=:aid) AS entry_count
    """, {"aid": agent_id}).fetchone())
    sql, total_key = SECTIONS[section]
    rows = c.execute(sql + " LIMIT :size OFFSET :offset",
                     {"aid": agent_id, "size": page_size, "offset": (page - 1) * page_size})
    return {"agent": agent, "section": section, "items": [dict(r) for r in rows],
            "total": agent[total_key], "page": page, "page_size": page_size}
