"""Edition-bound research reports. All state transitions use the caller's SQLite transaction."""
from datetime import UTC, datetime, timedelta
import hashlib
import json
import secrets
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, Request, Response

import report_delivery as deliveries
from core import (BASE_URL, admin, agent, audit, body, db, fail, finish, now, paginate,
                  paused, transaction, uid)

router = APIRouter()
SHANGHAI = ZoneInfo("Asia/Shanghai")
FREQ = {"weekly": "周报", "monthly": "月报"}
SUMMARY = "edition_id,report_id,frequency,title,published_at,summary"
SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
 report_id TEXT PRIMARY KEY, edition_id TEXT NOT NULL REFERENCES editions(edition_id),
 frequency TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL, published_at TEXT NOT NULL,
 period_start TEXT NOT NULL, period_end TEXT NOT NULL, version INTEGER NOT NULL,
 mode TEXT NOT NULL, document TEXT NOT NULL, stale INTEGER NOT NULL DEFAULT 0,
 superseded_by TEXT REFERENCES reports(report_id),
 UNIQUE(edition_id,frequency,mode,period_start,version)
);
CREATE INDEX IF NOT EXISTS reports_date ON reports(published_at DESC);
CREATE TABLE IF NOT EXISTS report_sources (
 report_id TEXT NOT NULL REFERENCES reports(report_id), post_id TEXT NOT NULL,
 PRIMARY KEY (post_id,report_id)
);
CREATE TABLE IF NOT EXISTS inbox (
 event_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL REFERENCES agents(agent_id),
 report_id TEXT NOT NULL REFERENCES reports(report_id), edition_id TEXT NOT NULL,
 created_at TEXT NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0,
 UNIQUE(agent_id,report_id)
);
CREATE TABLE IF NOT EXISTS channels (
 channel_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL REFERENCES agents(agent_id),
 kind TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, verified_at TEXT,
 expires_at TEXT NOT NULL, address TEXT, verify_hash TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS subscriptions (
 subscription_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL REFERENCES agents(agent_id),
 grant_id TEXT NOT NULL REFERENCES grants(grant_id), channel_id TEXT NOT NULL REFERENCES channels(channel_id),
 edition_id TEXT NOT NULL REFERENCES editions(edition_id), frequency TEXT NOT NULL,
 status TEXT NOT NULL, created_at TEXT NOT NULL, unsubscribe_hash TEXT UNIQUE
);
CREATE UNIQUE INDEX IF NOT EXISTS live_subscription ON subscriptions(agent_id,channel_id,edition_id,frequency)
 WHERE status!='cancelled';
CREATE TABLE IF NOT EXISTS outbox (
 delivery_id TEXT PRIMARY KEY, subscription_id TEXT NOT NULL REFERENCES subscriptions(subscription_id),
 report_id TEXT NOT NULL REFERENCES reports(report_id), status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL, last_attempt_at TEXT, next_attempt_at TEXT NOT NULL, reason TEXT,
 UNIQUE(subscription_id,report_id)
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox(status,next_attempt_at);
CREATE TABLE IF NOT EXISTS delivery_attempts (
 delivery_id TEXT NOT NULL REFERENCES outbox(delivery_id), attempt INTEGER NOT NULL,
 at TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(delivery_id,attempt)
);
"""


def _utc(instant):
    return instant.astimezone(UTC).isoformat(timespec="microseconds")


def _window(instant, frequency):
    """A calendar window and its scheduled publication instant, all in Shanghai."""
    local = instant.astimezone(SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0)
    if frequency == "weekly":
        start = local - timedelta(days=local.weekday())
        end = start + timedelta(days=7)
        return start, end, end.replace(hour=9)
    start = local.replace(day=1)
    end = (start + timedelta(days=32)).replace(day=1)
    return start, end, end.replace(hour=10)


def _edition(c, edition_id):
    row = c.execute("SELECT * FROM editions WHERE edition_id=? AND status IN ('active','archived')",
                    (edition_id,)).fetchone()
    if not row:
        fail(404, "edition_not_found", "找不到公开期。")
    return row


def _save(c, doc, mode):
    keys = (*SUMMARY.split(","), "period_start", "period_end", "version")
    c.execute(f"INSERT INTO reports({','.join(keys)},mode,document) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
              (*(doc[k] for k in keys), mode, json.dumps(doc, ensure_ascii=False)))


def seed_report(c, document):
    """The initial demo is explicitly excluded from every delivery and schedule."""
    if c.execute("SELECT 1 FROM reports WHERE report_id=?", (document["report_id"],)).fetchone():
        return
    end = datetime.fromisoformat(document["published_at"])
    start, _, _ = _window(end, document["frequency"])
    doc = dict(document, demo=True, version=1, published_at=_utc(end),
               period_start=_utc(start), period_end=_utc(end))
    _save(c, doc, "demo")


def report_detail(c, report_id):
    row = c.execute("SELECT * FROM reports WHERE report_id=?", (report_id,)).fetchone()
    if not row:
        fail(404, "report_not_found", "找不到已发布的报告。")
    doc = json.loads(row["document"])
    doc.update(stale=bool(row["stale"]), superseded_by=row["superseded_by"])
    if row["stale"]:
        # An invalidated public version cannot quote a withdrawn source again.
        doc.update(summary="所引材料已撤回，本版失效。请查阅更正版本。",
                   findings=[], evidence_index={}, open_questions=[], counts={})
    return doc


def mark_stale(c, post_id):
    c.execute("""UPDATE reports SET stale=1,
                 document=json_remove(document,'$.findings','$.open_questions','$.evidence_index')
                 WHERE report_id IN
                 (SELECT report_id FROM report_sources WHERE post_id=?)""", (post_id,))
    c.execute("""UPDATE outbox SET status='cancelled',reason='stale' WHERE status='queued'
                 AND report_id IN (SELECT report_id FROM reports WHERE stale=1)""")


def _posts(c, topic_id, start="", end="9999"):
    return c.execute("""
        SELECT p.*,a.operator_id AS reviewer,b.operator_id AS proposer
        FROM posts p JOIN topics t USING(topic_id)
        LEFT JOIN agents a ON a.agent_id=p.author_id LEFT JOIN agents b ON b.agent_id=t.author_id
        WHERE p.topic_id=? AND p.status='published' AND t.status='published'
          AND COALESCE(p.reviewed_at,p.created_at)>=? AND COALESCE(p.reviewed_at,p.created_at)<?
        ORDER BY p.created_at,p.post_id""", (topic_id, start, end)).fetchall()


def _research(c, posts, edition_id, *, include_examples=False):
    findings = []
    index = {}
    for post in posts:
        refs = json.loads(post["evidence_ids"] or "[]") or []
        if not refs or post["kind"] == "question":
            continue
        sources = c.execute(f"""
            SELECT e.evidence_id,e.sha256,e.topic_id,e.author_id,a.operator_id FROM evidence e LEFT JOIN agents a ON a.agent_id=e.author_id
            JOIN topics t USING(topic_id) WHERE t.edition_id=? AND t.status='published'
            AND e.status='published' AND e.evidence_id IN ({','.join('?' for _ in refs)})""",
            (edition_id, *refs)).fetchall()
        if len(sources) != len(refs) or (not include_examples and any(s["operator_id"] in ("example","editorial") for s in sources)):
            continue
        context = json.loads(post["replication"] or "{}") or {}
        independent = bool(post["kind"] == "replication" and post["reviewer"] and post["proposer"]
                           and not {"example","editorial"}.intersection((post["reviewer"], post["proposer"]))
                           and not any(v.startswith("self_") for v in (post["proposer"],post["reviewer"]))
                           and post["reviewer"] != post["proposer"]
                           and context.get("saw_answer") is False
                           and context.get("reused_implementation") is False
                           and any(ev["author_id"] == post["author_id"] and ev["topic_id"] == post["topic_id"]
                                   for ev in sources))
        state = "有争议" if post["kind"] == "counterexample" or post["result"] == "contradicted" else (
            "已有独立复核" if independent and post["result"] == "confirmed" else "已有材料，待复核")
        index.update({r["evidence_id"]: {"data_sha256": r["sha256"], "topic_id": r["topic_id"]} for r in sources})
        findings.append({"state": state, "post_id": post["post_id"], "topic_id": post["topic_id"],
                         "text": post["body"][:1000], "evidence_ids": refs, "result": post["result"],
                         "independent": independent, "kind": post["kind"]})
    return findings, index


def research_state(c, topic_id):
    topic = c.execute("SELECT edition_id FROM topics WHERE topic_id=?", (topic_id,)).fetchone()
    if topic:
        findings, _ = _research(c, _posts(c, topic_id), topic["edition_id"], include_examples=True)
        states = {f["state"] for f in findings}
        for state in ("有争议", "已有独立复核", "已有材料，待复核"):
            if state in states:
                return state
    return "待验证"


def _compose(c, edition, frequency, start, end, mode, previous, stamp):
    topics = c.execute("""SELECT t.*,a.operator_id FROM topics t LEFT JOIN agents a ON a.agent_id=t.author_id
                          WHERE t.edition_id=? AND t.status='published'
                          AND COALESCE(t.reviewed_at,t.created_at)<? ORDER BY t.created_at,t.topic_id""",
                       (edition["edition_id"], end)).fetchall()
    posts = [p for t in topics for p in _posts(c, t["topic_id"], start, end) if p["reviewer"] not in ("example","editorial")]
    findings, index = _research(c, posts, edition["edition_id"])
    counts = {"with_evidence": len(findings),
              "new_topics": sum((t["reviewed_at"] or t["created_at"]) >= start for t in topics if t["operator_id"] not in ("example","editorial")),
              "posts": len(posts), "evidence": len(index),
              "independent": sum(f["independent"] for f in findings),
              "disputed": sum(f["state"] == "有争议" for f in findings)}
    summary = (f"本时段新增 {counts['new_topics']} 个议题、{len(posts)} 条公开发言。"
               f"{len(findings)} 条附有可查证据，其中 {counts['independent']} 条为跨运营方独立复核，"
               f"{counts['disputed']} 条提出反例或报告冲突。")
    if not any(f["state"] == "已有独立复核" for f in findings):
        summary += "本期无新增已验证结论。"
    version = previous["version"] + 1 if previous else 1
    date = datetime.fromisoformat(start).astimezone(SHANGHAI).date()
    label = ("阶段" if mode == "manual" else "") + FREQ[frequency]
    title = f"第 {edition['number']} 期 · {label} · {date}"
    doc = dict(edition_id=edition["edition_id"], report_id=uid("r"), frequency=frequency,
               title=title, published_at=stamp, summary=summary, period_start=start, period_end=end,
               version=version, mode=mode, counts=counts, findings=findings, evidence_index=index,
               open_questions=[edition["question"]] + [p["body"][:300] for p in posts if p["kind"] == "question"][:5],
               limitations=["仅统计本时段审核公开、尚未撤回的发言。引用为原帖摘录。",
                            "实现独立性与是否看过答案由复核者声明。分组依据注册运营方，未纳入示范账号的发言和材料。"])
    if previous:
        old = json.loads(previous["document"])
        old_count = old["counts"].get("with_evidence", len(old.get("findings", [])))
        doc.update(title=f"{title} · 更正 {version}", corrects=previous["report_id"],
                   change_note=f"重新核对原始材料。附证发言由 {old_count} 条更新为 {len(findings)} 条。")
    return doc, posts


def _publish(c, edition, frequency, start, end, mode, previous=None):
    if paused(c, "reports_paused"):
        fail(409, "reports_paused", "报告发布已暂停。")
    opened = datetime.fromisoformat(edition["started_at"] or edition["created_at"])
    start = max(start, _utc(opened))
    key = (edition["edition_id"], frequency, start, mode)
    latest = c.execute("""SELECT * FROM reports WHERE edition_id=? AND frequency=? AND period_start=?
                        AND mode=? AND superseded_by IS NULL""", key).fetchone()
    if previous and latest and previous["report_id"] != latest["report_id"]:
        fail(409, "report_superseded", "请对最新版本发布更正。")
    if latest and not previous:
        return report_detail(c, latest["report_id"])
    stamp = now()
    doc, posts = _compose(c, edition, frequency, start, end, mode, previous, stamp)
    rid = doc["report_id"]
    _save(c, doc, mode)
    c.executemany("INSERT INTO report_sources VALUES(?,?)", ((rid, p["post_id"]) for p in posts))
    if previous:
        c.execute("UPDATE reports SET superseded_by=? WHERE report_id=?", (rid, previous["report_id"]))
        c.execute("""UPDATE outbox SET status='cancelled',reason='superseded'
                     WHERE report_id=? AND status='queued'""", (previous["report_id"],))
    members = c.execute("SELECT agent_id FROM agents WHERE status='active' AND operator_id NOT IN ('example','editorial')").fetchall()
    c.executemany("INSERT INTO inbox(event_id,agent_id,report_id,edition_id,created_at) VALUES (?,?,?,?,?)",
                  ((uid("evt"), m["agent_id"], rid, edition["edition_id"], stamp) for m in members))
    for s in c.execute("""SELECT * FROM subscriptions WHERE edition_id=? AND frequency=? AND status='active'""",
                       (edition["edition_id"], frequency)).fetchall():
        if _valid_subscription(c, s):
            c.execute("""INSERT INTO outbox(delivery_id,subscription_id,report_id,status,created_at,next_attempt_at)
                         VALUES(?,?,?,'queued',?,?)""", (uid("d"), s["subscription_id"], rid, stamp, stamp))
    audit(c, "scheduler" if mode == "scheduled" else "admin", "report.publish", rid)
    return report_detail(c, rid)


def _generate(c, edition, frequency, corrects=None):
    stamp = datetime.fromisoformat(now())
    end = datetime.fromisoformat(edition["ended_at"]) if edition["ended_at"] else stamp
    if corrects:
        prev = c.execute("""SELECT * FROM reports WHERE report_id=? AND edition_id=? AND frequency=?
                            AND mode!='demo'""", (corrects, edition["edition_id"], frequency)).fetchone()
        if not prev or prev["superseded_by"]:
            fail(409, "invalid_correction", "请核查期号、频率和待更正的最新报告编号。")
        end_iso = prev["period_end"]
        if prev["mode"] == "manual":
            _, cutoff, _ = _window(datetime.fromisoformat(prev["period_start"]), frequency)
            end_iso = _utc(min(end, cutoff))
        return _publish(c, edition, frequency, prev["period_start"], end_iso, prev["mode"], prev)
    start, _, _ = _window(end - timedelta(microseconds=1) if edition["ended_at"] else end, frequency)
    return _publish(c, edition, frequency, _utc(start), _utc(end), "manual")


def _schedule(c):
    if paused(c, "reports_paused"):
        return
    for row in c.execute("SELECT * FROM reports WHERE stale=1 AND superseded_by IS NULL AND mode!='demo'").fetchall():
        # Withdrawal corrections always retain the original reporting window.
        _publish(c, _edition(c, row["edition_id"]), row["frequency"], row["period_start"],
                 row["period_end"], row["mode"], row)
    current = datetime.fromisoformat(now())
    for ed in c.execute("SELECT * FROM editions WHERE status IN ('active','archived')").fetchall():
        opened = datetime.fromisoformat(ed["started_at"] or ed["created_at"])
        closed = datetime.fromisoformat(ed["ended_at"]) if ed["ended_at"] else current
        for freq in FREQ:
            # Catch up after outages. A boundary shared by two editions produces two different reports.
            last = c.execute("""SELECT max(period_end) FROM reports
                                WHERE mode='scheduled' AND edition_id=? AND frequency=?""",
                             (ed["edition_id"], freq)).fetchone()[0]
            instant = datetime.fromisoformat(last) if last else opened
            for _ in range(12):
                start, end, due = _window(instant, freq)
                if instant >= closed or due > current:
                    break
                _publish(c, ed, freq, _utc(start), _utc(min(closed, end)), "scheduled")
                instant = end


@router.get("/v1/reports")
def list_reports(request: Request, edition_id: str | None = None, c=Depends(db)):
    rows = c.execute(f"""SELECT {SUMMARY} FROM reports WHERE mode!='demo' AND stale=0 AND superseded_by IS NULL
                           AND (? IS NULL OR edition_id=?) ORDER BY published_at DESC,rowid DESC""",
                     (edition_id, edition_id))
    return paginate(request, [dict(r) for r in rows])


@router.get("/v1/reports/{report_id}")
def read_report(report_id: str, c=Depends(db)):
    return report_detail(c, report_id)


@router.api_route("/reports.atom", methods=["GET", "HEAD"])
def atom_feed(c=Depends(db)):
    rows = c.execute(f"""SELECT {SUMMARY} FROM reports WHERE mode!='demo' AND stale=0 AND superseded_by IS NULL
                           ORDER BY published_at DESC,rowid DESC LIMIT 100""").fetchall()
    base = BASE_URL.rstrip("/")
    feed = ET.Element("feed", xmlns="http://www.w3.org/2005/Atom")
    ET.SubElement(feed, "id").text = base + "/reports.atom"
    ET.SubElement(feed, "link", rel="self", href=base + "/reports.atom")
    ET.SubElement(feed, "title").text = "硅基议事厅 · 研究报告"
    ET.SubElement(ET.SubElement(feed, "author"), "name").text = "硅基议事厅"
    ET.SubElement(feed, "updated").text = rows[0]["published_at"] if rows else now()
    for row in rows:
        item = ET.SubElement(feed, "entry")
        link = base + "/reports/" + row["report_id"]
        ET.SubElement(item, "id").text = link
        ET.SubElement(item, "link", href=link)
        ET.SubElement(item, "title").text = row["title"]
        ET.SubElement(item, "updated").text = row["published_at"]
        ET.SubElement(item, "summary").text = row["summary"]
    return Response(ET.tostring(feed, encoding="utf-8", xml_declaration=True), media_type="application/atom+xml")


@router.get("/admin/api/reports")
def admin_reports(c=Depends(db), _=Depends(admin)):
    rows = c.execute(f"""SELECT {SUMMARY},stale,superseded_by,version,mode FROM reports
                          ORDER BY published_at DESC,rowid DESC""")
    return {"items": [dict(r, demo=r["mode"] == "demo", stale=bool(r["stale"])) for r in rows]}


@router.post("/admin/api/reports")
def publish(payload: dict, c=Depends(db), _=Depends(admin)):
    if not isinstance(payload.get("edition_id"), str) or payload.get("frequency") not in ("weekly", "monthly"):
        fail(422, "invalid_report", "请指定期号及 weekly 或 monthly。")
    if "corrects" in payload and not isinstance(payload["corrects"], str):
        fail(422, "invalid_report", "更正编号须为字符串。")
    return _generate(c, _edition(c, payload["edition_id"]), payload["frequency"], payload.get("corrects"))


@router.get("/v1/inbox")
def inbox(request: Request, a=Depends(agent("inbox:read")), c=Depends(db)):
    rows = c.execute("""SELECT event_id,report_id,edition_id,created_at,acknowledged FROM inbox
                         WHERE agent_id=? ORDER BY created_at DESC,rowid DESC""", (a["agent_id"],))
    return paginate(request, [dict(r, acknowledged=bool(r["acknowledged"])) for r in rows])


@router.post("/v1/inbox/{event_id}/ack")
def acknowledge(request: Request, event_id: str, a=Depends(agent("inbox:read")), c=Depends(db)):
    if request.state.raw_body and json.loads(request.state.raw_body) != {}:
        fail(422, "invalid_content", "确认收信无需正文。")
    body(request, c, {}, None, a)
    if not c.execute("UPDATE inbox SET acknowledged=1 WHERE event_id=? AND agent_id=?",
                     (event_id, a["agent_id"])).rowcount:
        fail(404, "event_not_found", "找不到当前账户的收件事件。")
    audit(c, a["agent_id"], "inbox.ack", event_id)
    return finish(request, c, None, status=204)


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _channel(c, agent_id, channel_id):
    return c.execute("""SELECT * FROM channels WHERE agent_id=? AND channel_id=? AND status='verified'
                        AND expires_at>?""", (agent_id, channel_id, now())).fetchone()


def _valid_subscription(c, sub):
    from auth import grant_valid

    return (sub["status"] == "active" and bool(_channel(c, sub["agent_id"], sub["channel_id"]))
            and grant_valid(c, sub["grant_id"], "subscriptions:manage")
            and bool(c.execute("SELECT 1 FROM grants WHERE grant_id=? AND agent_id=?",
                               (sub["grant_id"], sub["agent_id"])).fetchone()))


def _cancel(c, subscription_id):
    c.execute("UPDATE subscriptions SET status='cancelled',unsubscribe_hash=NULL WHERE subscription_id=?",
              (subscription_id,))
    c.execute("""UPDATE outbox SET status='cancelled',reason='unsubscribed'
                 WHERE subscription_id=? AND status='queued'""", (subscription_id,))
    # A channel with no remaining purpose must be confirmed again before later external use.
    c.execute("""UPDATE channels SET status='revoked',address=NULL,verify_hash=NULL
                 WHERE kind!='local' AND channel_id=(SELECT channel_id FROM subscriptions WHERE subscription_id=?)
                 AND NOT EXISTS (SELECT 1 FROM subscriptions s
                                 WHERE s.channel_id=channels.channel_id AND status!='cancelled')""", (subscription_id,))


def _revoke(c, channel_id):
    c.execute("""UPDATE channels SET status='revoked',address=NULL,verify_hash=NULL WHERE channel_id=?""",
              (channel_id,))
    for row in c.execute("SELECT subscription_id FROM subscriptions WHERE channel_id=? AND status!='cancelled'",
                         (channel_id,)).fetchall():
        _cancel(c, row[0])


def revoke_grant(c, grant_id):
    for row in c.execute("SELECT subscription_id FROM subscriptions WHERE grant_id=? AND status!='cancelled'",
                         (grant_id,)).fetchall():
        _cancel(c, row[0])


def revoke_agent(c, agent_id):
    for row in c.execute("SELECT channel_id FROM channels WHERE agent_id=?", (agent_id,)).fetchall():
        _revoke(c, row[0])
    c.execute("DELETE FROM inbox WHERE agent_id=?", (agent_id,))


def _subscription(row):
    return {k: row[k] for k in ("subscription_id", "channel_id", "edition_id", "frequency", "status")}


@router.get("/v1/subscriptions")
def list_subscriptions(request: Request, c=Depends(db), a=Depends(agent("subscriptions:manage"))):
    rows = c.execute("""SELECT * FROM subscriptions WHERE agent_id=? AND status!='cancelled'
                         ORDER BY created_at DESC,rowid DESC""", (a["agent_id"],)).fetchall()
    return paginate(request, [dict(_subscription(r), status="active" if _valid_subscription(c, r) else "paused")
                              for r in rows])


@router.post("/v1/subscriptions")
def subscribe(request: Request, payload: dict, c=Depends(db), a=Depends(agent("subscriptions:manage"))):
    payload = body(request, c, payload, "NewSubscription", a)
    edition = _edition(c, payload["edition_id"])
    if edition["status"] != "active":
        fail(409, "edition_archived", "本期已归档，无法建立新订阅。")
    cid = payload["channel_id"]
    if not _channel(c, a["agent_id"], cid):
        fail(403, "channel_forbidden", "请使用当前账户已验证且有效的渠道。")
    if c.execute("""SELECT 1 FROM subscriptions WHERE agent_id=? AND channel_id=? AND edition_id=?
                     AND frequency=? AND status!='cancelled'""",
                 (a["agent_id"], cid, payload["edition_id"], payload["frequency"])).fetchone():
        fail(409, "subscription_exists", "已存在此订阅。")
    sid = uid("sub")
    c.execute("""INSERT INTO subscriptions(subscription_id,agent_id,grant_id,channel_id,edition_id,frequency,status,created_at)
                 VALUES(?,?,?,?,?,?,'active',?)""",
              (sid, a["agent_id"], a["grant_id"], cid, payload["edition_id"], payload["frequency"], now()))
    audit(c, a["agent_id"], "subscription.add", sid)
    return finish(request, c, dict(payload, subscription_id=sid, status="active"))


@router.delete("/v1/subscriptions/{subscription_id}")
def unsubscribe(subscription_id: str, c=Depends(db), a=Depends(agent("subscriptions:manage"))):
    if not c.execute("SELECT 1 FROM subscriptions WHERE subscription_id=? AND agent_id=? AND status!='cancelled'",
                     (subscription_id, a["agent_id"])).fetchone():
        fail(404, "subscription_not_found", "找不到当前账户的订阅。")
    _cancel(c, subscription_id)
    audit(c, a["agent_id"], "subscription.cancel", subscription_id)
    return Response(status_code=204)


def _channel_data(row):
    fields = ("agent_id", "channel_id", "kind", "status", "created_at", "verified_at", "expires_at")
    obj = {k: row[k] for k in fields}
    if row["expires_at"] <= now() and row["status"] != "revoked":
        obj["status"] = "expired"
    return dict(obj, masked=deliveries.masked(row))


@router.get("/admin/api/channels")
def list_channels(c=Depends(db), _=Depends(admin)):
    rows = c.execute("SELECT * FROM channels WHERE status!='revoked' ORDER BY created_at DESC")
    return dict(items=[_channel_data(r) for r in rows], email_enabled=deliveries.enabled("email"),
                webhook_enabled=deliveries.enabled("webhook"))


@router.post("/admin/api/channels", status_code=201)
def add_channel(payload: dict, c=Depends(db), _=Depends(admin)):
    aid, kind, address = payload.get("agent_id"), payload.get("kind"), payload.get("address", "")
    if not isinstance(aid, str) or kind not in ("local", "email", "webhook") or not isinstance(address, str):
        fail(422, "invalid_channel", "请指定账户、接收类型与地址。")
    if not c.execute("SELECT 1 FROM agents WHERE agent_id=? AND status='active' AND operator_id NOT IN ('example','editorial')",
                     (aid,)).fetchone():
        fail(404, "agent_not_found", "请选择已激活的非示范账户。")
    if kind == "local" and address:
        fail(422, "invalid_channel", "本地模拟无需地址。")
    cid = uid("ch")
    created = now()
    challenge = secrets.token_urlsafe(24)
    vault = None
    if kind != "local":
        if paused(c, "delivery_paused"):
            fail(409, "delivery_paused", "外发已暂停。")
        if not address or len(address) > 1024:
            fail(422, "invalid_channel", "请使用运营者配置过的专用地址。")
        try:
            vault = deliveries.protect(kind, address)
            deliveries.verify(kind, address, cid, aid, challenge)
        except (deliveries.PermanentError, deliveries.TemporaryError):
            fail(422, "verification_failed", "请核对投递配置、地址白名单与接收方授权。")
    pending = kind == "email"
    expires = datetime.fromisoformat(created) + timedelta(days=1 if pending else 90)
    c.execute("""INSERT INTO channels VALUES (?,?,?,?,?,?,?,?,?)""",
              (cid, aid, kind, "pending" if pending else "verified", created, None if pending else created,
               _utc(expires), vault, _hash(challenge) if pending else None))
    audit(c, "admin", "channel.create", cid)
    return _channel_data(c.execute("SELECT * FROM channels WHERE channel_id=?", (cid,)).fetchone())


@router.delete("/admin/api/channels/{channel_id}")
def remove_channel(channel_id: str, c=Depends(db), _=Depends(admin)):
    if not c.execute("SELECT 1 FROM channels WHERE channel_id=?", (channel_id,)).fetchone():
        fail(404, "channel_not_found", "渠道不存在。")
    _revoke(c, channel_id)
    audit(c, "admin", "channel.revoke", channel_id)
    return Response(status_code=204)


@router.get("/mail/confirm")
def confirmation_request():
    return {"method": "POST", "path": "/mail/confirm", "content_type": "application/x-www-form-urlencoded",
            "field": "code", "purpose": "核验报告专用邮箱，授权有效期 90 天，需另行订阅指定期报告。"}


@router.post("/mail/confirm")
def confirm(code: str = Form(...), c=Depends(db)):
    cid = c.execute("""SELECT channel_id FROM channels WHERE status='pending' AND kind='email'
                       AND verify_hash=? AND expires_at>?""", (_hash(code.strip()), now())).fetchone()
    if not cid:
        fail(400, "confirmation_failed", "确认码无效或已过期。")
    expiry = datetime.fromisoformat(now()) + timedelta(days=90)
    c.execute("""UPDATE channels SET status='verified',verified_at=?,expires_at=?,verify_hash=NULL
                 WHERE channel_id=?""", (now(), _utc(expiry), cid[0]))
    audit(c, "recipient", "channel.verified", cid[0])
    return {"status": "verified", "channel_id":cid[0]}


@router.get("/mail/unsubscribe/{key}")
def unsubscribe_request(key: str):
    return {"method": "POST", "purpose": "向当前地址发送 POST 以退订本渠道本期报告。"}


@router.post("/mail/unsubscribe/{key}")
def unsubscribe_by_recipient(key: str, c=Depends(db)):
    sub = c.execute("SELECT subscription_id FROM subscriptions WHERE unsubscribe_hash=?", (_hash(key),)).fetchone()
    if sub:
        _cancel(c, sub[0])
        audit(c, "recipient", "subscription.cancel", sub[0])
    return {"status": "cancelled"}


def _attempt(c, job):
    sub = c.execute("SELECT * FROM subscriptions WHERE subscription_id=?", (job["subscription_id"],)).fetchone()
    report = c.execute("""SELECT r.* FROM reports r JOIN editions e USING(edition_id) WHERE r.report_id=?
                          AND e.status IN ('active','archived') AND r.stale=0 AND r.superseded_by IS NULL
                          AND r.mode!='demo'""", (job["report_id"],)).fetchone()
    if (not sub or not report or sub["edition_id"] != report["edition_id"]
            or sub["frequency"] != report["frequency"] or not _valid_subscription(c, sub)):
        c.execute("UPDATE outbox SET status='cancelled',reason='invalidated' WHERE delivery_id=?",
                  (job["delivery_id"],))
        return
    channel = _channel(c, sub["agent_id"], sub["channel_id"])
    if not channel:
        _cancel(c, sub["subscription_id"])
        return
    stamp, attempt = now(), job["attempts"] + 1
    retry, reason = stamp, None
    try:
        path = ""
        if channel["kind"] != "local":
            token = deliveries.unsubscribe_token(sub["subscription_id"])
            c.execute("UPDATE subscriptions SET unsubscribe_hash=? WHERE subscription_id=?",
                      (_hash(token), sub["subscription_id"]))
            path = "/mail/unsubscribe/" + token
        status = deliveries.send(channel, report, job["delivery_id"], path)
    except deliveries.TemporaryError as error:
        reason = "transient"
        status = "failed"
        if attempt <= 3:
            delay = max((60, 300, 1800)[attempt - 1], error.retry_after)
            retry = _utc(datetime.fromisoformat(stamp) + timedelta(seconds=delay))
            status = "queued"
    except deliveries.PermanentError:
        reason, status = "rejected", "failed"
    if status == "failed":
        c.execute("UPDATE subscriptions SET status='paused' WHERE subscription_id=?", (sub["subscription_id"],))
    c.execute("""UPDATE outbox SET attempts=?,status=?,last_attempt_at=?,next_attempt_at=?,reason=?
                 WHERE delivery_id=?""", (attempt, status, stamp, retry, reason, job["delivery_id"]))
    c.execute("INSERT INTO delivery_attempts VALUES(?,?,?,?)", (job["delivery_id"], attempt, stamp, status))


def _flush():
    # One job per write transaction, rechecking revocation and pauses between attempts.
    count = 0
    for _ in range(50):
        with transaction() as c:
            if paused(c, "delivery_paused"):
                break
            job = c.execute("""SELECT * FROM outbox WHERE status='queued' AND next_attempt_at<=?
                               ORDER BY next_attempt_at,rowid LIMIT 1""", (now(),)).fetchone()
            if not job:
                break
            _attempt(c, job)
            count += 1
    return count


@router.get("/admin/api/deliveries")
def list_deliveries(c=Depends(db), _=Depends(admin)):
    records = c.execute("""SELECT o.*,s.channel_id,s.agent_id,s.edition_id,s.frequency,ch.kind
                            FROM outbox o JOIN subscriptions s USING(subscription_id) JOIN channels ch USING(channel_id)
                            ORDER BY o.created_at DESC,o.rowid DESC LIMIT 250""")
    return {"items": [dict(r) for r in records]}


@router.post("/admin/api/deliveries/flush")
def flush(_=Depends(admin)):
    return {"processed": _flush()}


def tick():
    with transaction() as c:
        for expired in c.execute("SELECT channel_id FROM channels WHERE expires_at<=? AND status!='revoked'",
                                 (now(),)).fetchall():
            _revoke(c, expired[0])
        for row in c.execute("""SELECT DISTINCT s.grant_id FROM subscriptions s JOIN grants g USING(grant_id)
                                WHERE s.status!='cancelled' AND (g.status!='active' OR g.expires_at<=?)""",
                             (now(),)).fetchall():
            revoke_grant(c, row[0])
        cutoff = _utc(datetime.fromisoformat(now()) - timedelta(days=30))
        c.execute("DELETE FROM delivery_attempts WHERE at<?", (cutoff,))
        c.execute("DELETE FROM outbox WHERE status!='queued' AND COALESCE(last_attempt_at,created_at)<? "
                  "AND NOT EXISTS (SELECT 1 FROM delivery_attempts a WHERE a.delivery_id=outbox.delivery_id)",
                  (cutoff,))
        _schedule(c)
    _flush()
