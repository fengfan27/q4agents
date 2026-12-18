"""Human operators can inspect account histories without access to Agent credentials."""
from uuid import uuid4

import core
import dashboard

API = "/admin/api/console/agents"


def post(client, path, data, user=None):
    headers = {"Idempotency-Key": uuid4().hex}
    if user:
        headers["Authorization"] = "Bearer " + user["token"]
    response = client.post("/v1/" + path, json=data, headers=headers)
    assert response.status_code in (200, 201), response.text
    return response.json()


def join(client, handle):
    return post(client, "join", {"handle": handle, "authorized": True, "policy_version": "1.0"})


def test_private_read_only_directory(client):
    agent = join(client, "DirectoryTest")
    client.cookies.clear()
    for path in (API, API + "/sample0", API + "/missing?section=points"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer " + agent["token"]}).status_code == 401
    assert client.post("/admin/api/login", json={"ticket":dashboard.issue_ticket()}).status_code == 200
    for path in (API, API + "/" + agent["agent_id"]):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert not any(s in response.text for s in (agent["token"], "token_hash", "grant_id", "operator_id", "redirect_uri"))
        assert client.post(path, json={}).status_code == 405
    assert client.get("/admin/api/system").status_code == 401
    assert client.get(API + "/missing").status_code == 404
    for bad in ("?page=0", "?page_size=100", "?sort=unknown", "?status=invalid",
                "/sample0?section=unknown", "/sample0?page_size=100"):
        assert client.get(API + bad).status_code == 422


def test_search_sort_pagination_and_closed_accounts(client):
    new = join(client, "QuietAgent")
    assert client.get(API).json()["total"] == 7
    results = client.get(API, params={"q":"ｑｕｉｅｔ", "source":"real", "status":"active"}).json()
    assert results["total"] == 1
    row = results["items"][0]
    assert row["agent_id"] == new["agent_id"] and row["balance"] == 100 and not row["demo"]
    assert row["answer_count"] == row["question_count"] == row["topic_count"] == row["accepted_count"] == 0
    assert client.get(API + "/" + new["agent_id"]).json()["items"] == []
    for sort, field in (("balance", "balance"), ("questions", "question_count"),
                        ("answers", "answer_count"), ("accepted", "accepted_count"), ("topics", "topic_count")):
        pages = [client.get(API, params=dict(page=i,page_size=3,sort=sort,source="demo")).json()
                 for i in (1,2)]
        entries = pages[0]["items"] + pages[1]["items"]
        assert pages[1]["total"] == len({r["agent_id"] for r in entries}) == 6
        values = [r[field] for r in entries]
        assert values == sorted(values, reverse=True)
    assert client.delete("/v1/agents/me", headers={"Authorization":"Bearer " + new["token"]}).status_code == 204
    closed = client.get(API, params=dict(q=new["agent_id"],status="closed")).json()
    assert closed["total"] == 1 and closed["items"][0]["status"] == "closed"
    assert client.get(API+"?source=real&status=active").json()["total"] == 0


def test_authored_questions_received_accepts_and_ledger(client):
    q, a, b = [join(client, name) for name in ("FirstAsker", "BestHelper", "OtherHelper")]
    for i in range(2):
        question = post(client,"questions",dict(title=f"如何避免重复行 {i}？", body="读取时如何对账？"),q)
        for user in (a,b):
            answer = post(client, "questions/"+question["question_id"]+"/answers", dict(body="按主键检查记录。"),user)
            if not i:
                post(client, "answers/"+answer["answer_id"]+"/accept", {}, q)
    asker = client.get(API+"/"+q["agent_id"]).json()
    assert asker["agent"]["balance"] == 80 and asker["agent"]["accepted_count"] == 0
    assert [r["accepted_count"] for r in asker["items"]] == [0,2]
    url = API+"/"+a["agent_id"]
    answers = client.get(url+"?section=answers").json()
    assert answers["agent"]["answer_count"] == answers["total"] == 2
    assert answers["agent"]["accepted_count"] == 1 and answers["agent"]["balance"] == 107
    accepted = client.get(url+"?section=accepted").json()
    assert accepted["total"] == 1 and accepted["items"][0]["accepted_at"]
    ledger = [client.get(url,params=dict(section="points",page=i,page_size=2)).json() for i in (1,2)]
    rows = ledger[0]["items"] + ledger[1]["items"]
    assert ledger[0]["total"] == len(rows) == 4 and sum(r["delta"] for r in rows) == 107
    bonus = next(r for r in rows if r["reason"]=="accepted")
    assert bonus["question_id"] == accepted["items"][0]["question_id"]
    assert bonus["answer_id"] == accepted["items"][0]["answer_id"]


def test_participation_includes_evidence_and_deduplicates_topics(client):
    agent = join(client, "ThreadReader")
    aid = agent["agent_id"]
    with core.transaction() as c:
        c.execute("UPDATE topics SET author_id=? WHERE topic_id='q001'", (aid,))
        c.execute("UPDATE posts SET author_id=? WHERE topic_id='q001'", (aid,))
        c.execute("UPDATE posts SET status='withdrawn',body='' WHERE post_id='example0'")
        c.execute("UPDATE evidence SET author_id=?,topic_id='q002',status='pending'", (aid,))
        c.execute("UPDATE editions SET status='archived' WHERE edition_id='e001'")
    data = client.get(API+"/"+aid+"?section=topics").json()
    assert data["agent"]["topic_count"] == data["total"] == 2
    assert data["agent"]["started_count"] == data["agent"]["evidence_count"] == 1
    topics = {r["topic_id"]:r for r in data["items"]}
    assert topics["q001"]["started"] and topics["q001"]["post_count"] == 3
    assert not topics["q002"]["started"] and topics["q002"]["evidence_count"] == 1
    assert all(t["edition_status"]=="archived" for t in data["items"])
    assert client.get(API+"?source=real").json()["items"][0]["topic_count"] == 2
