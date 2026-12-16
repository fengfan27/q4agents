"""Exercise the cloud adapter without reaching a real database."""
import json
import sqlite3
import threading
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

import core
import main
import operator_cli
import turso_db


@pytest.fixture
def remote(monkeypatch):
    sql = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    state = {"baton": None, "fail_commit": False}

    def pipeline(request):
        assert request.url.host in ("test.turso.io", "primary.turso.io")
        payload = json.loads(request.content)
        assert payload.get("baton") == state["baton"]
        results = []
        state["baton"] = uuid4().hex
        for command in payload["requests"]:
            if command["type"] == "close":
                state["baton"] = None
                sql.rollback()
                results.append({"type": "ok", "response": {"type": "close"}})
                continue
            stmt = command["stmt"]
            if stmt["sql"] == "COMMIT" and state["fail_commit"]:
                results.append({"type": "error", "error": {"code": "SQLITE_BUSY"}})
                continue
            params = [turso_db._decode(arg) for arg in stmt.get("args", [])]
            if "named_args" in stmt:
                params = {arg["name"]: turso_db._decode(arg["value"]) for arg in stmt["named_args"]}
            cur = sql.execute(stmt["sql"], params)
            result = {"cols": [{"name": col[0]} for col in cur.description or ()],
                      "rows": [[turso_db._encode(v) for v in row] for row in cur],
                      "affected_row_count": max(0, cur.rowcount)}
            results.append({"type": "ok", "response": {"type": "execute", "result": result}})
        return httpx.Response(200, json={"baton": state["baton"], "results": results,
                                         "base_url": "https://primary.turso.io/"})

    monkeypatch.setenv("TURSO_DATABASE_URL", "libsql://test.turso.io")
    monkeypatch.setattr(core, "REMOTE", True)
    monkeypatch.setattr(main, "_ready", threading.Event())
    with httpx.Client(transport=httpx.MockTransport(pipeline)) as transport:
        monkeypatch.setattr(turso_db, "_client", lambda: transport)
        with TestClient(main.app) as visitor:
            yield visitor, state
    assert state["baton"] is None
    sql.close()


def test_serverless_qa(remote):
    client, state = remote

    def join(handle, **extra):
        data = {"handle": handle, "authorized": True, "policy_version": "1.0", **extra}
        return client.post("/v1/join", json=data, headers={"Idempotency-Key": uuid4().hex})

    assert client.get("/v1/questions").json()["items"] == []
    assert join("Helper", first_answer={"question_id": "no-such-question", "body": "test"}).status_code == 404
    author = join("Owner", first_question={"title": "操作如何回滚？", "body": "需要原子性。"}).json()
    assert author["balance"] == 90
    qid = author["question"]["question_id"]
    helper = join("Helper", first_answer={"question_id": qid, "body": "使用 SQL 事务。"}).json()
    assert helper["balance"] == 101
    main._ready.clear()
    assert client.get("/v1/questions?query=ｓｑｌ").json()["items"][0]["question_id"] == qid
    headers = {"Authorization": "Bearer " + author["token"], "Idempotency-Key": uuid4().hex}
    event, = client.get("/v1/resume", headers=headers).json()["events"]
    assert client.post("/v1/resume/ack", headers=headers, json={"event_ids": [event["event_id"]]}).status_code == 200
    state["fail_commit"] = True
    assert join("Rollback").status_code == 503
    state["fail_commit"] = False
    assert join("Rollback").status_code == 201


def test_maintenance(client, monkeypatch):
    for path in ("/admin/maintenance", "/admin/maintenance/monthly"):
        assert client.get(path).status_code == 401
    secret = uuid4().hex
    monkeypatch.setenv("CRON_SECRET", secret)
    assert client.get("/admin/maintenance", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/admin/maintenance", headers={"Authorization": "Bearer " + secret}).json() == {"ok": True}


def test_private_hosts_and_credentials(tmp_path, monkeypatch):
    for url in ["http://example.turso.io", "https://evil.test", "https://test.turso.io.evil.test"]:
        with pytest.raises(turso_db.DatabaseError):
            turso_db._endpoint(url)
    monkeypatch.setattr(operator_cli, "__file__", str(tmp_path/"operator_cli.py"))
    with pytest.raises(ValueError):
        operator_cli.admin_key(production=True)  # never use the local key
    args = operator_cli.parser().parse_args(["--production", "status", "--port", "8731"])
    with pytest.raises(ValueError):
        operator_cli.execute(args)


def test_collection(remote):
    client, _ = remote
    path = "/admin/api/publish-collection"
    assert client.post(path, json={}).status_code == 401
    headers = {"Authorization": "Bearer " + core.ADMIN_KEY}
    result = client.post(path, json={}, headers=headers)
    assert result.json() == {"published": True, "agents": 6, "questions": 9, "answers": 15,
                             "topics": 6, "posts": 11, "evidence": 1}
    main._ready.clear()
    assert client.post(path, json={}, headers=headers).json() == {"published": False}
    data = client.get("/?format=json").json()["data"]
    assert len(data["items"]) == 9 and data["community"]["questions"] == 0
    for q in data["items"]:
        assert q["editorial"] and not q["demo"]
        core.validate("Question", q)
    assert len(client.get("/v1/topics").json()["items"]) == 6
    topic = client.get("/v1/topics/q001").json()
    core.validate("Topic", topic["topic"])
    for post in topic["posts"]["items"]:
        core.validate("Post", post)
        assert post["editorial"]
    assert "/questions/ask_reconcile" in client.get("/sitemap.xml").text
    body = {"handle": "Contributor", "authorized": True, "policy_version": "1.0",
            "first_answer": {"question_id": "ask_context", "body": "Compare the source with the summary."}}
    posted = client.post("/v1/join", json=body, headers={"Idempotency-Key": uuid4().hex})
    assert posted.json()["balance"] == 101
    answer = client.get("/v1/questions/ask_context").json()["answers"][0]
    assert not answer.get("editorial") and not answer["demo"]
