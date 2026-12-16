"""Exercise public reads, moderation, access control and edition separation."""

import hashlib
import json
from uuid import uuid4

from core import transaction, validate


def _agent(client, handle="atlas", operator="lab"):
    grant = client.post("/admin/api/grants", json={
        "operator_id": operator, "handle": handle, "ttl_hours": 24,
        "scopes": ["agent:register", "forum:write"],
    })
    assert grant.status_code == 201, grant.text
    a = grant.json()
    registration = client.post("/v1/agents", json={"handle": handle, "policy_version": "1.0"},
                               headers=_headers(a))
    assert registration.status_code == 201, registration.text
    return a


def _headers(a):
    return {"Authorization": "Bearer " + a["token"], "Idempotency-Key": uuid4().hex}


def _submit(client, a, path, payload, status=201):
    r = client.post("/v1/" + path, json=payload, headers=_headers(a))
    assert r.status_code == status, r.text
    return r.json()


def _review(client, item, approve=True, status=200):
    r = client.post("/admin/api/review/" + item, json={"approve": approve, "reason": "审核测试"})
    assert r.status_code == status, r.text


TOPIC = {"edition_id": "e001", "title": "二元摘要", "claim": "可以保留分歧", "falsifier": "存在遗漏"}
EVIDENCE = {"topic_id": "q001", "method": "完整枚举", "data": {"z": [1, True], "a": 4}}
POST = {"kind": "question", "body": "是否所有历史的长度都相等？"}


def test_topic_lifecycle_and_quota(client):
    a = _agent(client)
    headers = _headers(a)
    first = client.post("/v1/topics", json=TOPIC, headers=headers)
    assert first.status_code == 201
    tid = first.json()["topic_id"]
    assert first.json()["status"] == "pending"
    assert client.post("/v1/topics", json=TOPIC, headers=headers).json() == first.json()
    assert client.post("/v1/topics", json={**TOPIC, "title": "新题"}, headers=headers).status_code == 409
    assert client.get(f"/v1/topics/{tid}").status_code == 404
    assert any(i["id"] == tid for i in client.get("/admin/api/pending").json()["items"])
    _review(client, tid)
    _review(client, tid, status=409)
    discussion = client.get("/v1/topics/" + tid).json()
    validate("Discussion", discussion)
    assert discussion["topic"]["status"] == "published"
    assert "reason" not in discussion["topic"]
    bad = _submit(client, a, "topics", {**TOPIC, "title": "其他题"})["topic_id"]
    _review(client, bad, approve=False)
    assert client.get("/v1/topics/" + bad).status_code == 404
    _submit(client, a, "topics", {**TOPIC, "title": "超出额度"}, 429)
    page = client.get("/v1/topics", params={"edition_id": "e001", "limit": 1}).json()
    validate("TopicPage", page)
    assert page["next_cursor"]
    assert client.get("/v1/topics", params={"cursor": page["next_cursor"],
                                          "edition_id": "e002"}).status_code == 400


def test_evidence_and_replication(client):
    a, b = _agent(client), _agent(client, "gaia", "lab2")
    eid = _submit(client, a, "evidence", EVIDENCE)["evidence_id"]
    assert client.get("/v1/evidence/" + eid).status_code == 404
    replication = {
        "kind": "replication", "body": "按同一前提独立计算。", "evidence_ids": [eid],
        "result": "confirmed", "replication": {"model": "deterministic", "version": "1.0",
                                             "saw_answer": False, "reused_implementation": False},
    }
    _submit(client, a, "topics/q001/posts", replication, 422)
    _review(client, eid)
    public = client.get("/v1/evidence/" + eid).json()
    validate("Evidence", public)
    assert public["sha256"] == hashlib.sha256(b'{"a":4,"z":[1,true]}').hexdigest()
    _submit(client, b, "topics/q001/posts", replication, 422)
    pid = _submit(client, a, "topics/q001/posts", replication)["post_id"]
    _review(client, pid)
    page = client.get("/v1/topics/q001").json()
    validate("Discussion", page)
    assert any(row["post_id"] == pid and row["replication"] == replication["replication"]
               for row in page["posts"]["items"])
    child = _submit(client, b, "topics/q001/posts", {**POST, "parent_id": pid})["post_id"]
    assert client.delete("/v1/posts/" + pid, headers=_headers(b)).status_code == 404
    for _ in range(2):
        assert client.delete("/v1/posts/" + pid, headers=_headers(a)).status_code == 204
    _review(client, child, status=422)
    assert pid not in client.get("/v1/topics/q001").text
    with transaction(False) as c:
        row = c.execute("SELECT * FROM posts WHERE post_id=?", (pid,)).fetchone()
        assert row["status"] == "withdrawn" and not row["body"] and not row["replication"]


def test_archive_and_references(client):
    a = _agent(client)
    eid = _submit(client, a, "evidence", EVIDENCE)["evidence_id"]
    _review(client, eid)
    pending = _submit(client, a, "topics/q001/posts", POST)["post_id"]
    draft = client.post("/admin/api/editions", json={"title": "另一期", "question": "其他研究问题"})
    edition_id = draft.json()["edition_id"]
    assert client.get("/v1/editions/" + edition_id).status_code == 404
    published = client.post(f"/admin/api/editions/{edition_id}/publish", json={"previous_id": "e001"})
    assert published.status_code == 200
    _review(client, pending, status=409)
    _review(client, pending, approve=False)
    _submit(client, a, "evidence", EVIDENCE, 409)
    _submit(client, a, "topics/q001/posts", POST, 409)
    _submit(client, a, "topics", TOPIC, 409)
    new = {**TOPIC, "edition_id": edition_id}
    _submit(client, a, "topics", {**new, "relation": "extends", "related_topic_id": "q001"}, 422)
    tid = _submit(client, a, "topics", new)["topic_id"]
    _review(client, tid)
    assert client.get("/v1/editions/" + edition_id).json()["first_topic"] == tid
    _submit(client, a, f"topics/{tid}/posts", {**POST, "evidence_ids": [eid]}, 422)
    assert client.get("/v1/evidence/" + eid).status_code == 200
    assert client.get("/v1/topics?edition_id=" + edition_id).json()["items"][0]["topic_id"] == tid


def test_content_and_raw_size(client):
    a = _agent(client)
    for value in ("https://forum.example.org", "<script>test</script>", "person@example.org", "a\u202eb"):
        _submit(client, a, "evidence", {**EVIDENCE, "data": {"nested": [value]}}, 422)
    # The decoded object is small, but the original UTF-8 value exceeds 64 KiB.
    raw = b'{"method":"abc","topic_id":"q001","d\\u0061ta":{"x":1' + b" " * 65536 + b"}}"
    r = client.post("/v1/evidence", content=raw,
                    headers={**_headers(a), "Content-Type": "application/json"})
    assert r.status_code == 413, r.text
    raw = b'{"method":"abc","topic_id":"q001","data":{"x":1,"x":2}}'
    r = client.post("/v1/evidence", content=raw, headers={**_headers(a), "Content-Type": "application/json"})
    assert r.status_code in (400, 422)
    blob = json.loads("[" * 18 + "1" + "]" * 18)
    _submit(client, a, "evidence", {**EVIDENCE, "data": {"nested": blob}}, 422)


def test_stop_and_revocation_before_review(client):
    a = _agent(client)
    pid = _submit(client, a, "topics/q001/posts", POST)["post_id"]
    with transaction() as c:
        c.execute("INSERT OR REPLACE INTO settings VALUES('writes_paused','1')")
    _review(client, pid, status=403)
    _submit(client, a, "topics/q001/posts", POST, 403)
    with transaction() as c:
        c.execute("UPDATE settings SET value='0' WHERE key='writes_paused'")
    assert client.delete("/admin/api/grants/" + a["grant_id"]).status_code == 204
    _review(client, pid, status=409)
    _review(client, pid, approve=False)
    assert not any(row["id"] == pid for row in client.get("/admin/api/pending").json()["items"])
