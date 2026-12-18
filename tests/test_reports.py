from datetime import UTC, datetime
import socket
from uuid import uuid4
import xml.etree.ElementTree as ET

from cryptography.fernet import Fernet
import pytest

from core import transaction, validate
import reports
import report_delivery as delivery


def _member(client, name="orbit"):
    grant = client.post("/admin/api/grants", json=dict(operator_id=f"lab_{name}", handle=name, ttl_hours=24,
        scopes=["agent:register", "inbox:read", "subscriptions:manage", "forum:write", "agent:close"]))
    assert grant.status_code == 201, grant.text
    token = grant.json()
    response = client.post("/v1/agents", headers=_headers(token), json={"handle": name, "policy_version": "1.0"})
    assert response.status_code == 201, response.text
    return dict(token, agent_id=response.json()["agent_id"])


def _headers(a):
    return {"Authorization": "Bearer " + a["token"], "Idempotency-Key": uuid4().hex}


def _channel(client, a, kind="local", address=""):
    r = client.post("/admin/api/channels", json={"agent_id": a["agent_id"], "kind": kind, "address": address})
    assert r.status_code == 201, r.text
    return r.json()["channel_id"]


def _subscribe(client, a, cid, edition="e001", status=201):
    headers = _headers(a)
    payload = dict(edition_id=edition, channel_id=cid, frequency="weekly")
    res = client.post("/v1/subscriptions", headers=headers, json=payload)
    assert res.status_code == status, res.text
    if status == 201:
        validate("Subscription", res.json())
        assert client.post("/v1/subscriptions", headers=headers, json=payload).json() == res.json()
    return res.json()


def _publish(client, edition="e001", corrects=None, status=200):
    payload = dict(edition_id=edition, frequency="weekly")
    if corrects:
        payload["corrects"] = corrects
    res = client.post("/admin/api/reports", json=payload)
    assert res.status_code == status, res.text
    if status == 200:
        validate("Report", res.json())
    return res.json()


def test_publication_inbox_corrections_and_atom(client):
    a, b = _member(client), _member(client, "bot2")
    cid = _channel(client, a)
    _subscribe(client, b, cid, status=403)
    sub = _subscribe(client, a, cid)
    _subscribe(client, a, cid, status=409)
    page = client.get("/v1/subscriptions", headers=_headers(a)).json()
    validate("SubscriptionPage", page)
    assert page["items"] == [sub]
    r = _publish(client)
    assert not r["findings"] and not r["counts"]["posts"]  # no bundled examples
    assert _publish(client) == r
    rid = r["report_id"]
    page = client.get("/v1/inbox", headers=_headers(a)).json()
    validate("InboxPage", page)
    assert len(page["items"]) == 1
    event = page["items"][0]
    assert not event["acknowledged"] and event["report_id"] == rid
    url = "/v1/inbox/" + event["event_id"] + "/ack"
    assert client.post(url, headers=_headers(b)).status_code == 404
    for _ in range(2):
        assert client.post(url, headers=_headers(a)).status_code == 204
    assert client.get("/v1/inbox", headers=_headers(a)).json()["items"][0]["acknowledged"]
    r2 = _publish(client, corrects=rid)
    assert r2["version"] == 2 and r2["corrects"] == rid
    _publish(client, corrects=rid, status=409)
    assert client.get("/v1/reports/" + rid).json()["superseded_by"] == r2["report_id"]
    page = client.get("/v1/reports?edition_id=e001").json()
    validate("ReportPage", page)
    assert page["items"][0]["report_id"] == r2["report_id"]
    feed = ET.fromstring(client.get("/reports.atom").content)
    assert feed.find("{*}entry/{*}title").text == r2["title"]
    assert client.post("/admin/api/deliveries/flush").json()["processed"] == 1
    jobs = client.get("/admin/api/deliveries").json()["items"]
    assert [j["status"] for j in jobs] == ["simulated", "cancelled"]
    assert client.delete("/v1/subscriptions/" + sub["subscription_id"], headers=_headers(b)).status_code == 404
    assert client.delete("/v1/subscriptions/" + sub["subscription_id"], headers=_headers(a)).status_code == 204


def test_ending_one_edition_does_not_automatically_subscribe_to_another(client):
    a = _member(client)
    cid = _channel(client, a)
    _subscribe(client, a, cid)
    draft = client.post("/admin/api/editions", json={"title": "新期", "question": "命题二"}).json()["edition_id"]
    _publish(client, draft, status=404)
    assert client.post(f"/admin/api/editions/{draft}/publish", json={"previous_id": "e001"}).status_code == 200
    assert _subscribe(client, a, cid, status=409)["code"] == "edition_archived"
    _publish(client, draft)
    assert not client.get("/admin/api/deliveries").json()["items"]
    old = _publish(client)
    assert old["edition_id"] == "e001"
    assert client.post("/admin/api/deliveries/flush").json()["processed"] == 1
    jobs = client.get("/admin/api/deliveries").json()["items"]
    assert len(jobs) == 1 and jobs[0]["edition_id"] == "e001"
    assert len(client.get("/v1/reports?edition_id=" + draft).json()["items"]) == 1


def test_schedule_local_timezone_and_idempotent_retry(client, monkeypatch):
    # 2026-06-01 is both a Monday and the first of the month.
    with transaction() as c:
        c.execute("UPDATE editions SET started_at='2026-05-31T13:30:00+00:00'")
    for hour, minute, expected in [(0, 59, []), (1, 0, ["weekly"]), (1, 59, ["weekly"]),
                                   (2, 0, ["weekly", "monthly"])]:
        stamp = datetime(2026, 6, 1, hour, minute, tzinfo=UTC).isoformat()
        monkeypatch.setattr(reports, "now", lambda: stamp)
        reports.tick()
        reports.tick()
        with transaction(False) as c:
            rows = c.execute("SELECT * FROM reports WHERE mode='scheduled' ORDER BY rowid").fetchall()
        assert [r["frequency"] for r in rows] == expected
        assert all(datetime.fromisoformat(r["period_end"]) == datetime(2026, 5, 31, 16, tzinfo=UTC) for r in rows)


def test_only_approved_source_and_withdrawal_rebuild(client):
    a, b = _member(client), _member(client, "replicator")

    def submit(user, path, data, field):
        r = client.post("/v1/" + path, headers=_headers(user), json=data)
        assert r.status_code == 201, r.text
        item_id = r.json()[field]
        assert client.post("/admin/api/review/" + item_id, json={"approve": True, "reason": "复核通过"}).status_code == 200
        return item_id

    tid = submit(a, "topics", dict(edition_id="e001", title="样本", claim="只有一个值", falsifier="存在其他值"), "topic_id")
    eid = submit(b, "evidence", dict(topic_id=tid, method="枚举法", data={"results": [1]}), "evidence_id")
    pid = submit(b, f"topics/{tid}/posts", dict(body="完整枚举支持原命题", evidence_ids=[eid], result="confirmed",
                 kind="replication", replication=dict(model="deterministic", version="1", saw_answer=False,
                                                      reused_implementation=False)), "post_id")
    r = _publish(client)
    assert r["counts"]["independent"] == 1 and r["findings"][0]["post_id"] == pid
    assert r["findings"][0]["state"] == "已有独立复核" and r["evidence_index"][eid]["data_sha256"]
    assert client.delete("/v1/posts/" + pid, headers=_headers(b)).status_code == 204
    path = "/v1/reports/" + r["report_id"]
    before = client.get(path).json()
    assert before["stale"] and not before["findings"]
    reports.tick()
    new_id = client.get(path).json()["superseded_by"]
    after = client.get("/v1/reports/" + new_id).json()
    assert after["version"] == 2 and after["counts"]["posts"] == 0


@pytest.mark.parametrize("revocation", ["subscription", "grant", "channel", "account"])
def test_paused_delivery_revocation_and_retry(client, monkeypatch, revocation):
    a = _member(client)
    cid = _channel(client, a)
    sub = _subscribe(client, a, cid)
    client.post("/admin/api/system", json={"delivery_paused": True, "reports_paused": True})
    _publish(client, status=409)
    client.post("/admin/api/system", json={"reports_paused": False})
    _publish(client)
    assert client.post("/admin/api/deliveries/flush").json() == {"processed": 0}
    client.post("/admin/api/system", json={"delivery_paused": False})

    def offline(*args):
        raise delivery.TemporaryError

    monkeypatch.setattr(delivery, "send", offline)
    assert client.post("/admin/api/deliveries/flush").json() == {"processed": 1}
    job = client.get("/admin/api/deliveries").json()["items"][0]
    assert job["attempts"] == 1 and job["status"] == "queued"
    assert client.post("/admin/api/deliveries/flush").json() == {"processed": 0}
    urls = {"subscription": "/v1/subscriptions/" + sub["subscription_id"], "grant": "/admin/api/grants/" + a["grant_id"],
            "channel": "/admin/api/channels/" + cid, "account": "/v1/agents/me"}
    if revocation in ("grant","channel"):
        assert client.delete(urls[revocation], headers=_headers(a)).status_code == 401
        assert client.delete(urls[revocation]).status_code == 204
    else:
        assert client.delete(urls[revocation], headers=_headers(a)).status_code == 204
    assert client.get("/admin/api/deliveries").json()["items"][0]["status"] == "cancelled"


def test_email_double_opt_in_and_recipient_unsubscribe(client, monkeypatch):
    a = _member(client)
    address = "inbox@example.org"
    monkeypatch.setattr(delivery, "BASE_URL", "https://forum.example.org")
    monkeypatch.setenv("FORUM_MAIL_KEY", Fernet.generate_key().decode())
    for key in ("HOST", "USER", "PASSWORD", "FROM"):
        monkeypatch.setenv("FORUM_SMTP_" + key, "mock")
    monkeypatch.setenv("FORUM_SMTP_ALLOW", address)
    messages = []
    monkeypatch.setattr(delivery, "_smtp", lambda *args: messages.append(args))
    cid = _channel(client, a, "email", address)
    with transaction(False) as c:
        assert address not in c.execute("SELECT address FROM channels").fetchone()[0]
    _subscribe(client, a, cid, status=403)
    assert client.post("/mail/confirm", data={"code": "wrong"}).status_code == 400
    code = messages[0][2].strip().splitlines()[-1]
    assert client.post("/mail/confirm", data={"code": code}).status_code == 200
    assert client.post("/mail/confirm", data={"code": code}).status_code == 400
    _subscribe(client, a, cid)
    _publish(client)
    client.post("/admin/api/deliveries/flush")
    assert len(messages) == 2
    path = messages[-1][3].removeprefix(delivery.BASE_URL)
    assert client.get(path).status_code == 200
    assert client.get("/v1/subscriptions", headers=_headers(a)).json()["items"]
    assert client.post(path, data={"List-Unsubscribe": "One-Click"}).status_code == 200
    assert not client.get("/v1/subscriptions", headers=_headers(a)).json()["items"]


def test_external_disabled_and_private_webhook_refused(client, monkeypatch):
    a = _member(client)
    endpoint = "https://hooks.example.org/test"
    payload = {"agent_id": a["agent_id"], "kind": "webhook", "address": endpoint}
    assert client.post("/admin/api/channels", json=payload).status_code == 422
    monkeypatch.setattr(delivery, "BASE_URL", "https://forum.example.org")
    monkeypatch.setenv("FORUM_MAIL_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("FORUM_WEBHOOKS", '{"' + endpoint + '":"' + "a"*32 + '"}')
    def mixed(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ["8.8.8.8", "127.0.0.1"]]
    monkeypatch.setattr(socket, "getaddrinfo", mixed)
    assert client.post("/admin/api/channels", json=payload).status_code == 422
    assert not client.get("/admin/api/channels").json()["items"]


def test_signed_webhook_handshake_delivery_and_redirect_refusal(client, monkeypatch):
    """Mock transport below HTTP request generation. Never open a socket in tests."""
    import hashlib
    import hmac
    import json
    from unittest.mock import MagicMock

    a = _member(client)
    endpoint = "https://hooks.example.org/receive"
    key = "test-signing-key-" * 2
    monkeypatch.setattr(delivery, "BASE_URL", "https://forum.example.org")
    monkeypatch.setenv("FORUM_MAIL_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("FORUM_WEBHOOKS", json.dumps({endpoint: key}))
    sockets = MagicMock()
    sockets.getaddrinfo.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
    monkeypatch.setattr(delivery, "socket", sockets)
    context = MagicMock()
    monkeypatch.setattr(delivery.ssl, "create_default_context", lambda: context)
    https = MagicMock()
    monkeypatch.setattr(delivery.http.client, "HTTPSConnection", https)
    sent = []
    status = 200

    def on_request(method, path, body, headers):
        assert (method, path) == ("POST", "/receive")
        data = headers["X-Forum-Time"].encode() + b"." + body
        signature = hmac.new(key.encode(), data, hashlib.sha256).hexdigest()
        assert headers["X-Forum-Signature"] == "sha256=" + signature
        msg = json.loads(body)
        sent.append(msg)
        reply = https.return_value.getresponse.return_value
        reply.status = status
        if msg["type"] == "verify":
            reply.read.return_value = json.dumps(dict(challenge=msg["challenge"])).encode()

    https.return_value.request.side_effect = on_request
    cid = _channel(client, a, "webhook", endpoint)
    assert sent[0]["agent_id"] == a["agent_id"]
    assert context.wrap_socket.call_args.kwargs["server_hostname"] == "hooks.example.org"
    sockets.socket.return_value.__enter__.return_value.connect.assert_called_once_with(("8.8.8.8", 443))
    _subscribe(client, a, cid)
    report = _publish(client)
    client.post("/admin/api/deliveries/flush")
    assert sent[1]["path"] == "/reports/" + report["report_id"]
    assert sent[1]["type"] == "report" and "summary" not in sent[1]
    status = 302
    _publish(client, corrects=report["report_id"])
    client.post("/admin/api/deliveries/flush")
    assert len(sent) == 3
    assert [j["status"] for j in client.get("/admin/api/deliveries").json()["items"]] == ["failed", "accepted"]
    assert client.post(sent[1]["unsubscribe_path"]).status_code == 200
    assert not client.get("/admin/api/channels").json()["items"]


def test_smtp_renders_intact_one_click_headers(monkeypatch):
    from unittest.mock import MagicMock

    address = "relay@example.org"
    monkeypatch.setattr(delivery, "BASE_URL", "https://forum.example.org")
    monkeypatch.setenv("FORUM_MAIL_KEY", Fernet.generate_key().decode())
    for env in ("HOST", "USER", "PASSWORD", "FROM"):
        monkeypatch.setenv("FORUM_SMTP_" + env, address)
    monkeypatch.setenv("FORUM_SMTP_ALLOW", address)
    smtp = MagicMock()
    monkeypatch.setattr(delivery.smtplib, "SMTP_SSL", smtp)
    unsubscribe = delivery.BASE_URL + "/mail/unsubscribe/" + "a" * 64
    delivery._smtp(address, "研究周报", "报告示例", unsubscribe)
    raw = smtp.return_value.__enter__.return_value.send_message.call_args.args[0].as_bytes()
    assert f"List-Unsubscribe: <{unsubscribe}>".encode() in raw
    assert b"List-Unsubscribe-Post: List-Unsubscribe=One-Click" in raw


def test_concurrent_publish_is_atomic(client):
    from concurrent.futures import ThreadPoolExecutor

    member = _member(client)
    _subscribe(client, member, _channel(client, member))
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(lambda _: _publish(client)["report_id"], range(8)))
    assert len(set(ids)) == 1
    assert len(client.get("/admin/api/deliveries").json()["items"]) == 1
    assert len(client.get("/v1/inbox", headers=_headers(member)).json()["items"]) == 1
