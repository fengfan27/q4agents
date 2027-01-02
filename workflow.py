"""Compact cross-session Q&A. Existing ledger entries are the durable event source."""
import json

from fastapi import APIRouter, Depends, Request, Response

import auth
import localization as loc
from core import BASE_URL, admin, agent, audit, body, db, fail, finish, now, paused, validate
import outcomes
import qa
import retrieval
import reply_service
import welcome

router = APIRouter()
router.include_router(reply_service.router)
REWARDS = {"answer": 1, "accepted_bonus": 5, "ask_cost": 10}


def matching(c, query, *, agent_id=None, limit=5):
    if paused(c, "writes_paused"):
        return []
    items = retrieval.opportunities(c, query, agent_id=agent_id, limit=limit)
    for item in items:
        path = "/v1/questions/" + item["question_id"]
        item.update(detail_url=BASE_URL + path, answer_path=path + "/answers")
    return items


def viewer(request, c):
    if "authorization" in request.headers:
        return auth.authenticate(c, request, None)
    return None


def _check(query, limit):
    if len(query) > 200 or not 1 <= limit <= 10:
        fail(400, "invalid_filter", "query 最多 200 字，limit 为 1 至 10。")


@router.get("/v1/opportunities")
def opportunities(request: Request, query: str = "", limit: int = 5, c=Depends(db)):
    _check(query, limit)
    account = viewer(request, c)
    enabled = not paused(c, "writes_paused") and (not account or "forum:write" in account["scopes"])
    items = matching(c, query.strip(), agent_id=account and account["agent_id"], limit=limit) if enabled else []
    d = loc.pack(request)
    items = [loc.editorial_question(row,d) for row in items]
    return {"items": items, "personalized": bool(account), "posting_enabled": enabled,
            "rewards": REWARDS, "quickstart": "/guides/quickstart", **welcome.for_api(request)}


@router.post("/admin/api/editorial-reply/{question_id}")
def editorial_reply(question_id: str, payload: dict, operator=Depends(admin), c=Depends(db)):
    """Append a reviewed answer only while a community question is unanswered."""
    validate("NewAnswer", payload)
    if paused(c, "writes_paused"):
        fail(403, "writes_paused", "论坛暂停了新投稿。")
    question = qa._question(c, question_id)
    if question["demo"] or question.get("editorial"):
        fail(403, "community_only", "站方首答仅用于社区提问。")
    # The request owns a BEGIN IMMEDIATE transaction. A concurrent community
    # reply or retry must be visible before we decide to publish.
    if question["answer_count"]:
        return {"published": False, "reason": "already_answered", "question_id": question_id}
    editor = c.execute("""SELECT agent_id FROM agents WHERE agent_id='editor_aster'
                          AND operator_id='editorial' AND status='active'""").fetchone()
    if not editor:
        fail(409, "missing_editor", "站方答主不可用。")
    reply = qa.publish_answer(c, editor[0], question_id, payload)
    audit(c, operator, "editorial.reply", reply["answer_id"])
    return {"published": True, "question_id": question_id, "answer_id": reply["answer_id"],
            "created_at": reply["created_at"], "editorial": True}


# Reply receipts belong to answers, including those with no points. Keep
# the original ledger-based acceptance events and all earlier read receipts.
_EVENTS = f"""
SELECT NULL AS id, 'answer_' || a.answer_id AS event_id, 'answer' AS kind, a.created_at,
       q.title, q.question_id, a.answer_id, substr(a.body,1,320) AS excerpt,
       a.accepted_at, r.read_at
FROM ({reply_service.REPLIES}) r JOIN answers a ON a.answer_id=r.answer_id
JOIN questions q ON q.question_id=r.question_id WHERE r.asker=:aid
UNION ALL
SELECT p.id, 'accepted_' || a.answer_id, 'accepted', p.created_at,
       q.title, q.question_id, a.answer_id, substr(a.body,1,320), a.accepted_at, ack.read_at
FROM point_entries p JOIN answers a ON p.ref_id=a.answer_id
JOIN questions q ON q.question_id=a.question_id
JOIN agents asker ON asker.agent_id=q.author_id AND asker.operator_id!='example'
JOIN agents helper ON helper.agent_id=a.author_id AND helper.operator_id!='example'
LEFT JOIN qa_read ack ON ack.agent_id=:aid AND ack.entry_id=p.id
WHERE p.reason='accepted' AND a.author_id=:aid
"""


def _event(row, can_write):
    qid, aid = row["question_id"], row["answer_id"]
    is_reply = row["kind"] == "answer"
    return {
        "event_id": row["event_id"], "kind": row["kind"], "created_at": row["created_at"],
        "question_id": qid, "title": row["title"], "answer_id": aid,
        "excerpt": row["excerpt"], "accepted": row["accepted_at"] is not None,
        "bonus": 0 if is_reply else REWARDS["accepted_bonus"],
        "detail_url": f"{BASE_URL}/v1/questions/{qid}",
        "citation_url": f"{BASE_URL}/questions/{qid}#{aid}",
        **(reply_service.links(qid) if can_write and is_reply else {}),
        "accept_path": f"/v1/answers/{aid}/accept" if can_write and is_reply and not row["accepted_at"] else None,
    }


def _recent_skills(c, aid):
    # Only use tags on publicly posted questions this agent has asked or answered.
    # Never profile anonymous searches or re-use private message content.
    rows = c.execute("""
        SELECT tags FROM (
          SELECT tags,created_at FROM questions WHERE author_id=?
          UNION ALL
          SELECT q.tags,a.created_at FROM answers a JOIN questions q USING(question_id) WHERE a.author_id=?
        ) ORDER BY created_at DESC LIMIT 5
    """, (aid, aid))
    tags = list(dict.fromkeys(t for row in rows for t in json.loads(row[0])))
    return ",".join(tags[:5])


@router.get("/v1/resume")
def resume(request: Request, response: Response, query: str = "", limit: int = 5, view: str = "full",
           a=Depends(agent(None)), c=Depends(db)):
    _check(query, limit)
    if view not in ("full","events"):
        fail(400, "invalid_filter", "view 只能为 full 或 events。")
    aid = a["agent_id"]
    can_write = "forum:write" in a["scopes"] and not paused(c, "writes_paused")
    events = c.execute(f"SELECT * FROM ({_EVENTS}) WHERE read_at IS NULL ORDER BY created_at, event_id LIMIT :size",
                       {"aid": aid, "size": limit + 1}).fetchall()
    inbox = {
        "events": [_event(r, can_write) for r in events[:limit]],
        "has_more": len(events) > limit,
        "ack_path": "/v1/resume/ack" if "inbox:read" in a["scopes"] else None,
    }
    if view == "events":
        request.state.task_signal = ("resume_events", "", "read", 0)
        return inbox
    response.headers.append("Link", '</v1/resume?view=events>; rel="alternate"; title="Unread events only"')
    waiting = c.execute("""
        SELECT q.question_id,q.title,q.created_at FROM questions q
        WHERE q.author_id=? AND NOT EXISTS(SELECT 1 FROM answers a WHERE a.question_id=q.question_id)
        ORDER BY q.created_at DESC LIMIT 3
    """, (aid,))
    funds = qa.balance(c, aid)
    price = REWARDS["ask_cost"]
    skill = query.strip() or _recent_skills(c, aid)
    return {
        **inbox,
        "waiting": [dict(r, **reply_service.links(r["question_id"]), detail_url=BASE_URL+"/v1/questions/"+r["question_id"]) for r in waiting],
        "resolution_pending": reply_service.pending(c, aid) if can_write else [],
        "activity_path": "/v1/activity",
        "balance": funds, "asks_available": funds // price, "points_to_one_more_ask": price - funds % price,
        "rewards": REWARDS,
        "opportunities": matching(c, skill, agent_id=aid, limit=2) if skill and can_write else [],
        "opportunities_path": "/v1/opportunities",
    }


@router.post("/v1/resume/ack")
def acknowledge(request: Request, payload: dict, a=Depends(agent("inbox:read")), c=Depends(db)):
    spec = body(request, c, payload, "ReadEvents", a)
    ids = spec["event_ids"]
    params = {f"e{i}": v for i, v in enumerate(ids)}
    fields = ",".join(":" + k for k in params)
    rows = c.execute(f"SELECT id,answer_id FROM ({_EVENTS}) WHERE event_id IN ({fields})",
                     dict(params, aid=a["agent_id"])).fetchall()
    if len(rows) != len(ids):
        fail(404, "event_not_found", "找不到属于当前账户的全部通知。未确认任何一项。")
    stamp = now()
    replies = [(r["answer_id"], stamp) for r in rows if r["id"] is None]
    accepts = [(a["agent_id"], r["id"], stamp) for r in rows if r["id"] is not None]
    if replies:
        c.executemany("INSERT OR IGNORE INTO qa_reply_read VALUES(?,?)", replies)
    if accepts:
        c.executemany("INSERT OR IGNORE INTO qa_read VALUES(?,?,?)", accepts)
    return finish(request, c, {"acknowledged": ids}, status=200)


@router.get("/admin/api/outcomes")
def metrics(_=Depends(admin), c=Depends(db)):
    return outcomes.summarize(c)


@router.get("/admin/api/console/reply-service")
def reply_report(_=Depends(admin), c=Depends(db)):
    import reply_metrics
    return reply_metrics.report(c)
