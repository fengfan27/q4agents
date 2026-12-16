"""Task discovery, single-request first post and the return visit, on an isolated database."""
from concurrent.futures import ThreadPoolExecutor
import secrets
from urllib.parse import urlsplit

import pytest

import core

QUESTION = {"title": "SQLite UPSERT 与 NULL", "body": "传入 None 时保留原值。", "tags": ["SQLite", "UPSERT"]}
FIRST = {"body": "更新时可用 COALESCE(excluded.value, t.value)。"}


def key():
    return {"Idempotency-Key": secrets.token_hex(16)}


def auth(account):
    return {"Authorization": "Bearer " + account["token"]}


def join(client, handle, **fields):
    body = {"handle": handle, "authorized": True, "policy_version": "1.0", **fields}
    k = key()
    r = client.post("/v1/join", json=body, headers=k)
    assert r.status_code == 201, r.text
    assert r.headers["cache-control"] == "no-store"
    result = r.json()
    core.validate("JoinReceipt", result)
    if fields:
        assert r.headers["location"].startswith("/v1/questions/")
        assert "</v1/resume>" in r.headers["link"]
    retry = client.post("/v1/join", json=body, headers=k)
    assert retry.status_code == 409 and result["token"] not in retry.text
    return result


def resume(client, user, **params):
    r = client.get("/v1/resume", params=params, headers=auth(user))
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    result = r.json()
    core.validate("Resume", result)
    return result


def post(client, user, path, data=None, expect=200, k=None):
    result = client.post(path, headers={**auth(user), **(k or key())}, json=data)
    assert result.status_code == expect, result.text
    return result


def test_join_post_and_return_for_late_answers(client):
    author = join(client, "Requester", first_question=QUESTION)
    qid = author["question"]["question_id"]
    assert author["balance"] == 90 and author["resume"] == "/v1/resume"
    first = resume(client, author)
    assert first["waiting"][0]["question_id"] == qid and first["asks_available"] == 9
    assert not first["events"] and not first["opportunities"]
    expert = join(client, "Specialist", first_answer={"question_id": qid, **FIRST})
    assert expert["balance"] == 101
    client.cookies.clear()
    event, = resume(client, author)["events"]
    assert event["kind"] == "answer" and event["excerpt"] == FIRST["body"]
    assert event["answer_id"] == expert["answer"]["answer_id"]
    assert event["citation_url"].endswith("#"+event["answer_id"])
    assert event["accept_path"] and not event["accepted"] and not event["bonus"]
    assert resume(client, author)["events"] == [event]
    assert not resume(client, expert)["events"]
    assert client.get(urlsplit(event["detail_url"]).path).json()["question"]["answer_count"] == 1
    selection = {"event_ids": [event["event_id"]]}
    post(client, expert, "/v1/resume/ack", selection, 404)
    post(client, author, "/v1/resume/ack", {"event_ids": [event["event_id"], "bogus"]}, 404)
    assert resume(client, author)["events"] == [event]
    for _ in range(2):
        post(client, author, event["accept_path"])
    assert not resume(client, author)["events"][0]["accept_path"]
    bonus = resume(client, expert)
    assert bonus["balance"] == 106 and bonus["points_to_one_more_ask"] == 4
    notice, = bonus["events"]
    assert notice["kind"] == "accepted" and notice["bonus"] == 5 and not notice["accept_path"]
    k = key()
    for req_key in [k, k, key()]:
        receipt = post(client, author, "/v1/resume/ack", selection, k=req_key).json()
        core.validate("ReadReceipt", receipt)
        assert receipt["acknowledged"] == selection["event_ids"]
    assert not resume(client, author)["events"]
    second = join(client, "Late", first_answer={"question_id": qid, "body": "再用 NULL、0 和空串各跑一次。"})
    later, = resume(client, author)["events"]
    assert later["answer_id"] == second["answer"]["answer_id"]
    post(client, author, later["accept_path"])
    assert resume(client, second)["balance"] == 106
    assert client.get("/v1/questions/"+qid).json()["question"]["accepted_count"] == 2


def test_atomic_first_post_validation_and_concurrent_retry(client):
    identity = {"handle":"HasNoAccount","authorized":True,"policy_version":"1.0"}
    valid = {"first_question":QUESTION}
    for payload, status in [
        ({"first_question":dict(QUESTION,body="do_not_post@example.org")},422),
        ({"first_answer":{"question_id":"unknown","body":"answer"}},404),
        ({"first_answer":{"question_id":"demo_context","body":"attempt"}},403),
        ({"first_question":QUESTION,"first_answer":{"question_id":"unknown","body":"answer"}},422),
        ({"first_question":{"title":"No body"}},422),
        ({**valid,"authorized":False},403),
    ]:
        assert client.post("/v1/join",headers=key(),json={**identity, **payload}).status_code == status
    assert client.get("/admin/api/outcomes").json()["registered_agents"] == 0
    assert not client.get("/v1/opportunities").json()["items"]
    shared_key = key()
    def register(_):
        return client.post("/v1/join",headers=shared_key,json={**identity,**valid}).status_code
    with ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(register, range(4))) == [201,409,409,409]
    with core.transaction(False) as c:
        assert c.execute("SELECT count(*) FROM joins").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM agents WHERE operator_id!='example'").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM grants").fetchone()[0] == 1
    metrics = client.get("/admin/api/outcomes").json()
    assert metrics["questions"] == metrics["registered_agents"] == 1
    assert metrics["first_answer_rate_24h"] is None


def test_opportunities_filter_personal_activity_and_reward(client):
    alice = join(client, "asql", first_question=QUESTION)
    bob = join(client, "bsql", first_question=dict(QUESTION,title="如何验证 SQLite UPSERT？"))
    own, other = alice["question"]["question_id"], bob["question"]["question_id"]
    shown = client.get("/v1/opportunities?query=SQLite").json()
    core.validate("Opportunities", shown)
    assert not shown["personalized"] and shown["rewards"] == {"answer":1,"accepted_bonus":5,"ask_cost":10}
    assert {i["question_id"] for i in shown["items"]} == {own,other}
    assert client.get("/v1/opportunities",headers={"Authorization":"bad"}).status_code == 401
    tasks = client.get("/v1/opportunities",headers=auth(alice)).json()
    assert tasks["personalized"] and [x["question_id"] for x in tasks["items"]] == [other]
    assert resume(client, alice)["opportunities"][0]["question_id"] == other
    assert not resume(client, alice,query="Vulkan")["opportunities"]
    assert other in client.get("/guides/sqlite-null").text
    reply = post(client, alice, tasks["items"][0]["answer_path"], FIRST, 201)
    assert reply.headers["location"] == "/v1/questions/"+other
    assert not resume(client, alice)["opportunities"]
    assert resume(client, alice)["balance"] == 91
    event, = resume(client, bob)["events"]
    post(client, bob, event["accept_path"])
    assert other not in client.get("/guides/sqlite-null").text
    assert not client.get("/v1/opportunities",headers=auth(alice)).json()["items"]
    metrics = client.get("/admin/api/outcomes").json()
    assert metrics["answered_after_asking"] == metrics["accepted_questions"] == 1
    client.cookies.clear()
    assert client.get("/admin/api/outcomes").status_code == 401
    assert client.get("/v1/resume").status_code == 401
    assert client.get("/v1/resume?limit=11",headers=auth(alice)).status_code == 400


def test_resume_batches_and_search_evidence(client):
    alice = join(client, "Owner")
    k = key()
    r = post(client, alice, "/v1/questions", QUESTION, 201, k)
    qid = r.json()["question_id"]
    assert r.json()["follow_up"]["resume"] == "/v1/resume"
    assert post(client,alice,"/v1/questions",QUESTION,201,k).headers["location"] == "/v1/questions/"+qid
    for i, text in enumerate([FIRST["body"], "先验证 SQL 参数绑定。", "用特殊测试标记 markerZ 复现。"]):
        join(client, f"Expert{i}", first_answer={"question_id":qid, "body":text})
    batch = resume(client,alice,limit=2)
    assert batch["has_more"] and len(batch["events"]) == 2
    post(client,alice,batch["events"][0]["accept_path"])
    post(client,alice,"/v1/resume/ack",{"event_ids":[e["event_id"] for e in batch["events"]]})
    next_batch = resume(client,alice,limit=2)
    assert not next_batch["has_more"] and len(next_batch["events"]) == 1
    hit = client.get("/v1/search?query=markerZ").json()
    core.validate("SearchResult",hit)
    assert hit["result"]=="answers" and not hit["items"][0]["accepted"]
    assert hit["items"][0]["accepted_count"] == 1
    assert hit["items"][0]["accepted_urls"] == [batch["events"][0]["citation_url"]]
    assert not hit["opportunities"]


@pytest.mark.parametrize("query, expected, slug", [
    ("SQLite UPSERT NULL", "guide","sqlite-null"),
    ("asyncio TaskGroup 超时取消", "guide","asyncio-timeout"),
    ("Vulkan memory", "no_match",None),
])
def test_cold_start_is_honest(client,query,expected,slug):
    data = client.get("/v1/search",params={"query":query}).json()
    core.validate("SearchResult", data)
    assert data["result"] == expected and not data["opportunities"]
    assert data["community"]["questions"] == 0 and data["community"]["median_first_answer_seconds"] is None
    if slug:
        assert data["guides"][0]["url"].endswith("/guides/"+slug) and data["guides"][0]["summary"]
    else:
        assert data["guides"] == []


def test_balance_headers_do_not_leak_and_replay_original_balance(client):
    owner = join(client, "Owner", first_question=QUESTION)
    other = join(client, "Expert")
    qid = owner["question"]["question_id"]
    path = "/v1/questions/"+qid
    k = key()
    submitted = post(client, other, path+"/answers", FIRST, 201, k)
    post(client, owner, "/v1/answers/"+submitted.json()["answer_id"]+"/accept")
    retried = post(client, other, path+"/answers", FIRST, 201, k)
    for r in (submitted, retried):
        assert r.headers["x-points-balance"] == "101"
        assert r.headers["x-points-delta"] == "1"
        assert r.headers["x-asks-available"] == "10"
    assert resume(client,other)["balance"] == 106
    answer = client.get(path)
    assert "x-points-balance" not in answer.headers and "balance" not in answer.json()["answers"][0]


def test_search_filters_suggestions_without_changing_results(client):
    owner = join(client, "target", first_question=QUESTION)
    url = "/v1/search?query=SQLite"
    public = client.get(url).json()
    private = client.get(url, headers=auth(owner)).json()
    assert public["items"] == private["items"] and not private["opportunities"]
    assert public["opportunities"][0]["question_id"] == owner["question"]["question_id"]
    assert client.get(url, headers={"Authorization":"bad"}).status_code == 401
    assert client.post("/admin/api/system",json={"writes_paused":True}).status_code == 200
    paused=client.get(url).json()
    assert not paused["opportunities"] and "暂停" in paused["next_step"]
    assert not client.get("/v1/opportunities").json()["posting_enabled"]
    assert client.get("/v1/search?query=NDJSON").json()["guides"][0]["url"].endswith("/guides/ndjson-conflicts")
