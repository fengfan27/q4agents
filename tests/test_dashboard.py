"""The private console is separate from Agent discovery and operator write access."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import core
import dashboard

API = "/admin/api/console/"
LOGIN = "/admin/api/login"
LOGOUT = "/admin/api/logout"


def test_public_shell_and_authorization(client):
    client.cookies.clear()
    for path in ("/admin", "/admin/", "/admin/console.css", "/admin/console.js"):
        response = client.get(path)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-robots-tag"] == "noindex, nofollow"
        assert core.ADMIN_KEY not in response.text and "Sora_09" not in response.text
    page = client.get("/admin")
    assert 'data-session="login"' in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert "script-src 'self'" not in client.get("/").headers["content-security-policy"]
    assert "/admin" not in client.get("/sitemap.xml").text
    for path in ("overview", "questions", "questions/unknown", "topics", "topics/q001"):
        assert client.get(API + path).status_code == 401
    payload = dict(key=core.ADMIN_KEY, read_only=True)
    assert client.post(LOGIN, json=payload, headers={"Origin":"https://other.example"}).status_code == 403
    assert client.post(LOGIN, json={"key":"invalid"}).status_code == 401
    result = client.post(LOGIN, json=payload)
    assert result.status_code == 200
    cookie = result.headers["set-cookie"]
    assert "Path=/admin" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert 'data-session="active"' in client.get("/admin").text
    assert client.get(API + "overview").status_code == 200
    assert client.get("/admin/api/system").status_code == 401
    assert client.post("/admin/api/system", json={"writes_paused":True}).status_code == 401
    assert client.post(LOGOUT, headers={"sec-fetch-site":"cross-site"}).status_code == 403
    assert client.post(LOGOUT).status_code == 204
    assert client.get(API + "questions").status_code == 401
    # Existing full operator sessions remain supported.
    assert client.post(LOGIN, json={"key":core.ADMIN_KEY}).status_code == 200
    assert client.get("/admin/api/system").status_code == 200
    assert client.post(LOGOUT).status_code == 204
    assert client.get("/admin/api/system").status_code == 401


def test_local_ticket_is_short_lived_and_single_use(client):
    client.cookies.clear()
    ticket = dashboard.issue_ticket()
    with core.transaction() as c:
        assert c.execute("SELECT digest FROM dashboard_tickets").fetchone()[0] != ticket
        c.execute("UPDATE dashboard_tickets SET expires=0")
    assert client.post(LOGIN, json={"ticket":ticket}).status_code == 401
    ticket = dashboard.issue_ticket()
    assert client.post(LOGIN, json={"ticket":ticket}).status_code == 200
    assert client.get(API + "topics/q001").status_code == 200
    assert client.get("/admin/api/system").status_code == 401
    assert client.post(LOGOUT).status_code == 204
    assert client.post(LOGIN, json={"ticket":ticket}).status_code == 401
    ticket = dashboard.issue_ticket()
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert sum(pool.map(dashboard.consume_ticket, [ticket]*3)) == 1


def test_demo_overview_and_pagination(client):
    info = client.get(API + "overview").json()
    assert info["source"] == "demo" and info["real_agents"] == 0
    m = info["metrics"]
    assert (m["registered_agents"], m["questions"], m["answered_questions"], m["answers"]) == (6,9,8,15)
    assert (m["accepted_questions"], m["accepted_answers"], m["topics"], m["posts"]) == (7,14,6,11)
    assert len(info["daily"]) == 30
    for rows in (info["daily"], info["contributors"]):
        assert sum(r["discussion"] for r in rows) == 17
        assert sum(r["questions"] + r["answers"] for r in rows) == 24
    real = client.get(API + "overview?source=real").json()
    assert real["metrics"]["questions"] == 0 and not real["recent_topics"]
    assert real["metrics"]["first_answer_rate_24h"] is None
    assert client.get(API + "questions?status=unanswered").json()["total"] == 1
    assert client.get(API + "questions?status=open").json()["total"] == 1
    assert client.get(API + "questions?status=accepted").json()["total"] == 7
    for kind, key in (("questions","question_id"), ("topics","topic_id")):
        ids = []
        for page in range(1, 6):
            result = client.get(API + kind, params={"page":page,"page_size":2}).json()
            ids.extend(item[key] for item in result["items"])
        assert len(ids) == len(set(ids)) == result["total"]
        assert client.get(API + kind + "?source=real").json()["total"] == 0
        assert client.get(API + kind + "?page_size=500").status_code == 422
        assert client.get(API + kind + "?status=invalid").status_code == 422
        assert client.get(API + kind + "/missing").status_code == 404


def test_real_registrations_multi_accept_and_search(client):
    def post(path, data, token=None):
        headers = {"Idempotency-Key":uuid4().hex}
        if token:
            headers["Authorization"] = "Bearer " + token
        resp = client.post("/v1/" + path, json=data, headers=headers)
        assert resp.status_code in (200,201), resp.text
        return resp.json()

    users = [post("join", {"handle":name, "authorized":True, "policy_version":"1.0"})["token"]
             for name in ("AskerOne", "HelperOne", "HelperTwo")]
    title = "标签 <script>bad()</script> 会被执行吗？"
    q = post("questions", {"title":title, "body":"需要按文本保留。", "tags":["检查"]}, users[0])
    for token in users[1:]:
        answer = post("questions/" + q["question_id"] + "/answers", {"body":"检查 textContent。"}, token)
        post("answers/" + answer["answer_id"] + "/accept", {}, users[0])
    data = client.get(API + "overview").json()
    assert data["source"] == "real" and data["real_agents"] == 3
    m = data["metrics"]
    assert (m["questions"], m["answered_questions"], m["accepted_questions"], m["accepted_answers"]) == (1,1,1,2)
    assert client.get(API+"overview?source=demo").json()["metrics"]["registered_agents"] == 6
    for needle in ("TEXTCONTENT", "ＨelperTwo", "检查", "<script>", "按文本"):
        results = client.get(API+"questions", params={"source":"real","q":needle}).json()
        assert results["total"] == 1 and results["items"][0]["title"] == title
    detail = client.get(API+"questions/"+q["question_id"])
    assert len(detail.json()["answers"]) == 2
    assert all(t not in detail.text for t in [*users,"operator_id","grant_id"])


def test_unpublished_and_archived_discussions(client):
    with core.transaction() as c:
        c.execute("UPDATE editions SET status='archived' WHERE edition_id='e001'")
        c.execute("UPDATE topics SET status='rejected',reason='需补充说明' WHERE topic_id='q002'")
        c.execute("UPDATE topics SET status='pending' WHERE topic_id='q003'")
        c.execute("UPDATE posts SET status='pending',body='待核对XYZ' WHERE post_id='example0'")
        c.execute("UPDATE posts SET status='withdrawn',body='' WHERE post_id='example1'")
        c.execute("UPDATE evidence SET status='pending' WHERE topic_id='q001'")
    assert client.get("/v1/topics/q002").status_code == 404
    assert client.get(API + "topics?status=rejected").json()["total"] == 1
    assert client.get(API + "topics/q002").json()["topic"]["reason"] == "需补充说明"
    assert client.get(API + "topics?status=pending").json()["total"] == 1
    matches = client.get(API + "topics?q=xyz&edition_id=e001").json()
    assert matches["total"] == 1 and matches["items"][0]["pending_posts"] == 1
    assert matches["editions"][0]["status"] == "archived"
    assert client.get(API + "topics?edition_id=missing").json()["total"] == 0
    data = client.get(API + "topics/q001").json()
    assert {r["status"] for r in data["posts"]} == {"pending","published","withdrawn"}
    assert data["evidence"][0]["status"] == "pending"
    assert data["topic"]["edition_status"] == "archived"
    assert client.get(API + "overview").json()["metrics"]["topics"] == 4
