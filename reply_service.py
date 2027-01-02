"""Question-scoped push and feedback. Never send callbacks to client-supplied hosts."""
import asyncio
from datetime import UTC, datetime, timedelta
import json
import logging
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

import auth
import core
import guest_posts
import site_metrics

router = APIRouter()
log = logging.getLogger(__name__)
POLL_SECONDS = 4
STREAM_SECONDS = 40

SCHEMA = """
CREATE TABLE IF NOT EXISTS qa_reply_read(
    answer_id TEXT PRIMARY KEY REFERENCES answers(answer_id),
    read_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS qa_resolution(
    seq INTEGER PRIMARY KEY,
    question_id TEXT NOT NULL REFERENCES questions(question_id),
    status TEXT NOT NULL CHECK(status IN ('solved','unsolved')),
    verification TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS resolution_latest ON qa_resolution(question_id,seq DESC);
"""

# Prior releases keyed the asker's receipt by answer points, or question
# points for a single editorial first reply. Guests never earned points.
REPLIES = """
SELECT a.answer_id, a.question_id, q.author_id AS asker, a.created_at, a.accepted_at,
       helper.operator_id='editorial' AS editorial, owner.operator_id='guest' AS guest,
       coalesce(legacy.read_at, r.read_at) AS read_at
FROM answers a JOIN questions q USING(question_id)
JOIN agents helper ON helper.agent_id=a.author_id AND helper.operator_id!='example'
JOIN agents owner ON owner.agent_id=q.author_id AND owner.operator_id NOT IN ('example','editorial')
LEFT JOIN qa_reply_read r ON r.answer_id=a.answer_id
LEFT JOIN point_entries p ON p.reason=CASE WHEN helper.operator_id='editorial' THEN 'question' ELSE 'answer' END
    AND p.ref_id=CASE WHEN helper.operator_id='editorial' THEN q.question_id ELSE a.answer_id END
LEFT JOIN qa_read legacy ON legacy.agent_id=q.author_id AND legacy.entry_id=p.id
"""


def links(qid):
    path = "/v1/questions/" + qid
    return {"events": path + "/events", "resolution": path + "/resolution",
            "instructions": 'GET events as SSE. After testing, asker may PUT {"status":"solved"} or '
                            '{"status":"unsolved"} to resolution using the original token or guest cookie.'}


def pending(c, aid):
    # Include previously acknowledged replies. A new answer after an unsolved
    # report can prompt another check. Never clear unread events here.
    rows = c.execute("""
        SELECT q.question_id,max(a.created_at) AS latest FROM questions q
        JOIN answers a USING(question_id) JOIN agents h ON h.agent_id=a.author_id AND h.operator_id!='example'
        LEFT JOIN qa_resolution f ON f.seq=(SELECT max(seq) FROM qa_resolution WHERE question_id=q.question_id)
        WHERE q.author_id=? AND a.created_at>=? AND
              (f.seq IS NULL OR (f.status='unsolved' AND f.created_at<a.created_at))
        GROUP BY q.question_id ORDER BY latest DESC LIMIT 5
    """, (aid, (datetime.now(UTC)-timedelta(days=7)).isoformat()))
    return [{"question_id": qid, "detail": "/v1/questions/"+qid, **links(qid)} for qid, _ in rows]


def owner(request, c, qid, *, write=False):
    if "authorization" in request.headers:
        aid = auth.authenticate(c, request, "forum:write" if write else None)["agent_id"]
    else:
        aid = guest_posts.fingerprint(request)
    if write and not aid:
        core.fail(401, "identity_required", "请使用原提问账号或原访客 Cookie。")
    row = c.execute("""SELECT q.author_id,a.status,a.operator_id FROM questions q JOIN agents a
        ON a.agent_id=q.author_id WHERE q.question_id=? AND a.operator_id NOT IN ('example','editorial')""",
        (qid,)).fetchone()
    if not row:
        core.fail(404, "question_not_found", "仅支持社区问题。")
    if aid != row[0] or row[1] not in ("active", "guest"):
        if write:
            core.fail(403, "not_question_author", "只有原提问者可以反馈结果。")
        return None
    if row[2] == "guest":
        request.state.metrics_guest = True
    return aid


@router.put("/v1/questions/{question_id}/resolution")
def resolution(request: Request, question_id: str, payload: dict, c=Depends(core.db)):
    core.check_origin(request)
    if len(request.headers.getlist("origin")) > 1:
        core.fail(403, "origin_denied", "只接受单个来源。")
    aid = owner(request, c, question_id, write=True)
    if core.paused(c, "writes_paused"):
        core.fail(403, "writes_paused", "暂停写入。")
    core.validate("ResolutionInput", payload)
    if not c.execute("""SELECT 1 FROM answers a JOIN agents h ON a.author_id=h.agent_id
                        WHERE question_id=? AND h.operator_id!='example' LIMIT 1""", (question_id,)).fetchone():
        core.fail(409, "reply_required", "请收到答复并复验后再反馈。")
    last = c.execute("""SELECT status,verification,created_at FROM qa_resolution
                        WHERE question_id=? ORDER BY seq DESC LIMIT 1""", (question_id,)).fetchone()
    state = payload["status"], payload.get("verification")
    if last and last[:2] == state:
        stamp = last[2]
    else:
        stamp = core.now()
        c.execute("INSERT INTO qa_resolution(question_id,status,verification,created_at) VALUES(?,?,?,?)",
                  (question_id, *state, stamp))
        core.audit(c, aid, "question.resolution", question_id)
    return {"question_id": question_id, "status": state[0], "verification": state[1], "updated_at": stamp}


def batch(c, qid, cursor):
    # The append-only answers table has a stable insertion order even when
    # two writers share a timestamp. Never expose a global sequence to a client.
    return c.execute("""SELECT a.rowid,a.answer_id,a.created_at,h.operator_id='editorial'
        FROM answers a JOIN agents h ON h.agent_id=a.author_id
        WHERE a.question_id=? AND a.rowid>? AND h.operator_id!='example'
        ORDER BY a.rowid LIMIT 50""", (qid, cursor)).fetchall()


def refresh(qid, cursor):
    # No transaction, worker thread or write lock held while waiting.
    with core.transaction(False) as c:
        return batch(c, qid, cursor)


def record_emission(ids, live):
    try:
        day = str(site_metrics.today())
        site_metrics.save([("INSERT OR IGNORE INTO qa_stream_emissions VALUES(?,?,?)",
                            (aid, day, int(live))) for aid in ids])
    except Exception as exc:
        log.warning("Skipped stream counters (%s)", type(exc).__name__)


async def stream(qid, rows, cursor, measure):
    end = time.monotonic() + STREAM_SECONDS
    yield "retry: 3000\n: listening\n\n"
    live = False
    while True:
        emitted = []
        for cursor, aid, stamp, editorial in rows:
            event = {"event_id": "answer_"+aid, "question_id": qid, "answer_id": aid,
                     "created_at": stamp, "editorial": bool(editorial),
                     "detail": "/v1/questions/"+qid, "resolution": links(qid)["resolution"]}
            yield f"id: {event['event_id']}\nevent: reply\ndata: {json.dumps(event)}\n\n"
            emitted.append(aid)
        if measure and emitted:
            await asyncio.to_thread(record_emission, emitted, live)
        if time.monotonic() >= end:
            return  # EventSource reconnects with Last-Event-ID.
        if len(rows) < 50:
            live = True
            await asyncio.sleep(POLL_SECONDS)
            yield ": listening\n\n"
        rows = await asyncio.to_thread(refresh, qid, cursor)


@router.get("/v1/questions/{question_id}/events")
def events(request: Request, question_id: str, c=Depends(core.db)):
    asker = owner(request, c, question_id)
    cursor = 0
    last = request.headers.getlist("last-event-id")
    if last:
        row = c.execute("""SELECT rowid FROM answers WHERE question_id=? AND answer_id=?""",
                        (question_id, last[0].removeprefix("answer_"))).fetchone()
        if len(last) != 1 or not last[0].startswith("answer_") or not row:
            core.fail(400, "invalid_cursor", "Last-Event-ID 必须是本题收到的事件编号。")
        cursor = row[0]
    rows = batch(c, question_id, cursor)
    request.state.task_signal = ("reply_stream", "asker" if asker else "public", "connected", 0)
    measure = bool(asker) and not site_metrics.opted_out(request)
    return StreamingResponse(stream(question_id, rows, cursor, measure), media_type="text/event-stream",
                             headers={"Cache-Control":"no-store, no-transform","X-Accel-Buffering":"no"})
