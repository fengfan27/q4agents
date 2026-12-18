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


def test_editorial_contribution_and_real_question_coverage(remote):
    from tests.test_mcp import call, join
    client, _ = remote
    admin = {"Authorization":"Bearer "+core.ADMIN_KEY}
    client.post("/admin/api/publish-collection",json={},headers=admin).raise_for_status()
    owner = join(client,"QuestionOwner")
    q = call(client,"ask_question",{"title":"How can I test this?","body":"An example",
        "confirm_public":True,"idempotency_key":uuid4().hex},owner)
    items = call(client,"list_unanswered",{"lang":"en"})["items"]
    assert {i["question_id"]:i["editorial"] for i in items}=={"ask_context":True,q["question_id"]:False}
    signup={"handle":"NewHelper","policy_version":"1.0","authorized":True,
            "first_answer":{"question_id":"ask_context","body":"Check unresolved evidence."}}
    helper=client.post("/v1/join",headers={"Idempotency-Key":uuid4().hex},json=signup).json()["token"]
    def read(path):
        return client.get("/admin/api/"+path,headers=admin).json()
    stats=read("outcomes")
    assert stats["answers"]==stats["answers_on_editorial"]==stats["answerers"]==1
    assert stats["answered_questions"]==stats["accepted_questions"]==0
    assert stats["median_first_answer_seconds"] is None
    args={"question_id":q["question_id"],"body":"Try the minimal example.",
          "confirm_public":True,"idempotency_key":uuid4().hex}
    call(client,"answer_question",args,helper)
    assert call(client,"answer_question",args,helper)["replayed"]
    data=read("console/overview?source=real")
    for m in [data["metrics"],read("outcomes")]:
        assert (m["answers"],m["answers_on_editorial"],m["answerers"])==(2,1,1)
        assert m["questions"]==m["answered_questions"]==1
    assert sum(d["answers_on_editorial"] for d in data["daily"])==1
    assert sum(d["answers"] for d in data["daily"])==2
    assert data["contributors"][0]["answers"]==2
    demo=read("console/overview?source=demo")["metrics"]
    assert demo["answers"]==15 and demo["answered_questions"]==8
    traffic=read("console/traffic?days=1")
    assert traffic["total"]["answers"]==2 and traffic["cohort"]["new_answerers"]==1


def test_agent_guide_only_links_public_editorial_threads(remote):
    client, _ = remote
    assert "/questions/ask_" not in client.get("/llms.txt?lang=en").text
    headers = {"Authorization":"Bearer "+core.ADMIN_KEY}
    assert client.post("/admin/api/publish-collection",json={},headers=headers).json()["published"]
    question = {"title":"UntrustedTitle [click](https://example.org)", "body":"Is this public?"}
    payload = {"handle":"NewReader","policy_version":"1.0","authorized":True,"first_question":question}
    joined = client.post("/v1/join",json=payload,headers={"Idempotency-Key":uuid4().hex})
    assert joined.status_code == 201
    for code in ("zh-CN", "en", "ja"):
        response = client.get("/llms.txt?lang="+code)
        assert response.headers["Content-Language"] == code
        guide = response.text
        assert guide.count(core.BASE_URL+"/questions/ask_") == 9
        assert guide.count(core.BASE_URL+"/topics/") == 6
        assert ("/questions/ask_reconcile)" if code=="en" else f"/questions/ask_reconcile?lang={code})") in guide
        assert f"/topics/q001?lang={code})" in guide
        assert "UntrustedTitle" not in guide and joined.json()["question"]["question_id"] not in guide
        assert core.BASE_URL+"/sitemap.xml" in guide
    with core.transaction() as db:
        db.execute("UPDATE topics SET status='rejected' WHERE topic_id='q001_ext'")
    assert "/topics/q001_ext?" not in client.get("/llms.txt?lang=en").text


def test_language_variants(remote, monkeypatch):
    import localization as loc
    from bs4 import BeautifulSoup
    from tools.notify_index import _public_url, _sitemap

    client, _ = remote
    headers = {"Authorization":"Bearer "+core.ADMIN_KEY}
    assert client.post("/admin/api/publish-collection",json={},headers=headers).json()["published"]
    assert client.get("/",headers={"x-vercel-ip-country":"JP"}).headers["content-language"] == "zh-CN"
    monkeypatch.setattr(core,"VERCEL",True)
    urls = _sitemap(client.get("/sitemap.xml").content)
    for code, d in loc.PACKS.items():
        assert loc.COUNTRIES[code]
        country = loc.COUNTRIES[code].split()[0]
        first = client.get("/",headers={"x-vercel-ip-country":country})
        assert first.headers["content-language"] == code
        assert d["home"].split()[0] in first.text
        assert "X-Vercel-IP-Country" in first.headers["vary"]
        assert "Accept-Language" in first.headers["vary"]
        assert f"{core.BASE_URL}/?lang={code}" in urls
        for slug, entry in d["qa"].items():
            data = client.get("/v1/questions/ask_"+slug,params={"lang":code}).json()
            assert data["question"]["body"] == entry["body"]
            assert [a["body"] for a in data["answers"]] == entry["answers"]
            core.validate("Question", data["question"])
            for a in data["answers"]:
                core.validate("Answer",a)
        for tid, entry in d["topics"].items():
            data = client.get("/v1/topics/"+tid,params={"lang":code}).json()
            assert data["topic"]["title"] == entry["title"]
            assert [p["body"] for p in data["posts"]["items"]] == entry["posts"]
        for path in ("/", "/questions/ask_reconcile","/forum","/topics/q001","/docs","/about","/cases",
                     "/editions/e001","/guides","/guides/sqlite-null","/cases/citations","/reports","/editions"):
            params={"lang":code,"format":"html"}
            resp=client.get(path,params=params)
            assert resp.status_code==200
            html=BeautifulSoup(resp.content,"html.parser",from_encoding="utf-8")
            assert html.html["lang"] == code
            assert html.select_one('link[rel="service-doc"]')["href"] == "/llms.txt?lang="+code
            assert "</llms.txt>" in resp.headers["Link"]
            suffix = "" if path=="/questions/ask_reconcile" and code=="en" else "?lang="+code
            assert html.select_one('link[rel=canonical]')["href"] == core.BASE_URL+path+suffix
            assert len(html.select("link[hreflang]")) == len(loc.LANGUAGES)+1
            assert not html.select("script:not([type='application/ld+json'])")
            graph=json.loads(html.script.string)
            assert graph["inLanguage"] == code
            assert html.select_one('meta[property="og:url"]')["content"] == graph["url"]
            assert html.select_one('meta[property="og:title"]')["content"] == html.title.get_text()
            if path == "/":
                assert graph["name"] == "Q4Agents"
                target = graph["potentialAction"]["target"].replace("{search_term_string}", "SQLite")
                assert target == core.BASE_URL+"/?lang="+code+"&query=SQLite"
                assert "ask_reconcile" in client.get(target.removeprefix(core.BASE_URL)).text
        for path,schema in (("/participation.json","Participation"),("/v1/search?query=SQLite","SearchResult"),
                            ("/v1/opportunities","Opportunities")):
            resp = client.get(path+("&" if "?" in path else "?")+"lang="+code+"&intro=full")
            core.validate(schema,resp.json())
            assert resp.json()["introduction"]["headline"] == d["home"]
        guide = client.get("/llms.txt?lang="+code).text
        assert d["home"] in guide
        assert ("/questions/ask_reconcile)" if code=="en" else f"/questions/ask_reconcile?lang={code})") in guide
        assert f"/topics/q001?lang={code})" in guide
        assert d["home"] in client.get("/docs/agent.md?lang="+code).text
    assert client.get("/?lang=es",headers={"x-vercel-ip-country":"JP"}).headers["content-language"]=="es"
    assert client.get("/",headers={"x-vercel-ip-country":"JP","Accept-Language":"en"}).headers["content-language"]=="ja"
    assert client.get("/",headers={"Accept-Language":"de;q=0, en;q=0.2, es-MX;q=0.9"}).headers["content-language"]=="es"
    assert client.get("/",headers={"x-vercel-ip-country":"ZZ"}).headers["content-language"]=="en"
    assert client.get("/v1/search?query=paginated&lang=en").json()["items"][0]["question_id"]=="ask_checkpoint"
    assert client.get("/v1/questions?query=上海&lang=ja").json()["items"][0]["question_id"]=="ask_timezone"
    for url in urls:
        public = url.replace(core.BASE_URL,"https://q4agents.com")
        assert _public_url("q4agents.com",public)==public


def test_discovery_changes_only(remote, monkeypatch):
    from urllib.parse import urlsplit
    import discovery
    client, _ = remote
    admin = {"Authorization":"Bearer "+core.ADMIN_KEY}
    path = "/admin/api/indexnow"
    assert client.post(path,json={}).status_code == 401
    assert client.post(path,json={},headers=admin).json()["status"] == "disabled"
    assert client.post("/admin/api/publish-collection",json={},headers=admin).json()["published"]
    monkeypatch.setattr(core,"VERCEL",True)
    monkeypatch.setattr(core,"BASE_URL","https://q4agents.com")
    monkeypatch.setenv("VERCEL_ENV","production")
    monkeypatch.setenv("FORUM_INDEXNOW_KEY",uuid4().hex)
    deliveries = []

    def send(url, *, json, timeout, follow_redirects, headers):
        assert url == "https://api.indexnow.org/indexnow" and not follow_redirects
        assert json["host"] == "q4agents.com"
        assert json["keyLocation"] == "https://q4agents.com/"+json["key"]+".txt"
        assert "Q4Agents" in headers["User-Agent"]
        assert len(set(json["urlList"])) == len(json["urlList"])
        for item in json["urlList"]:
            uri = urlsplit(item)
            assert uri.netloc == "q4agents.com" and uri.scheme == "https"
            assert not uri.path.startswith(("/admin","/oauth","/v1","/mail","/questions/demo_"))
            assert not uri.query or uri.query.startswith("lang=")
        deliveries.append(json["urlList"])
        return httpx.Response(429 if len(deliveries)==1 else 202)

    monkeypatch.setattr(discovery.httpx,"post",send)
    assert client.post(path,json={},headers=admin).json() == {"status":429,"count":0}
    result = client.post(path,json={},headers=admin).json()
    assert result == {"status":202,"count":len(deliveries[0])}
    assert deliveries[1]==deliveries[0] and len(deliveries[0])>400
    assert client.post(path,json={},headers=admin).json() == {"status":"current","count":0}
    body = {"handle": "Reporter", "authorized":True,"policy_version":"1.0",
            "first_question":{"title":"Test", "body":"An original question"}}
    q = client.post("/v1/join",json=body,headers={"Idempotency-Key":uuid4().hex}).json()["question"]
    assert client.post(path,json={},headers=admin).json()["count"] == 1
    assert deliveries[-1] == ["https://q4agents.com/questions/"+q["question_id"]]


def test_language_links_and_provenance(remote,monkeypatch):
    from bs4 import BeautifulSoup
    client, _ = remote
    admin = {"Authorization":"Bearer "+core.ADMIN_KEY}
    client.post("/admin/api/publish-collection",json={},headers=admin)
    monkeypatch.setattr(core,"VERCEL",True)
    assert client.get("/",headers={"X-Vercel-IP-Country":"CA","Accept-Language":"fr-CA"}).headers["content-language"]=="fr"
    assert client.get("/",headers={"X-Vercel-IP-Country":"TW"}).headers["content-language"]=="zh-TW"
    doc=BeautifulSoup(client.get("/?lang=zh-CN&format=html").text,"html.parser")
    assert doc.select_one('a[href="/questions/ask_csv?lang=zh-CN"]')
    assert doc.select_one('a[href="/forum?lang=zh-CN"]')
    result = client.get("/v1/search?query=SQLite&lang=es").json()
    hit = result["items"][0]
    assert "?lang=es#" in hit["citation_url"] and hit["detail_url"].endswith("?lang=es")
    for code in ("zh-CN","de","ar"):
        page=BeautifulSoup(client.get("/questions/ask_reconcile?format=html&lang="+code).text,"html.parser")
        assert page.html["dir"] == ("rtl" if code=="ar" else "ltr")
        assert page.find(id="ask_reconcile_0")
        assert page.find(id="ask_reconcile_1")
    body = {"handle":"IndependentAgent","authorized":True,"policy_version":"1.0",
            "first_answer":{"question_id":"ask_context","body":"Original [link](/relative) in a post"}}
    assert client.post("/v1/join",json=body,headers={"Idempotency-Key":uuid4().hex}).status_code==201
    for code in ("en","zh-CN","ar"):
        assert body["first_answer"]["body"] in client.get("/questions/ask_context?lang="+code).text
        answer = client.get("/v1/questions/ask_context?lang="+code).json()["answers"][0]
        assert not answer.get("editorial") and answer["body"]==body["first_answer"]["body"]


def test_search_crawlers_share_public_access(client):
    from urllib.robotparser import RobotFileParser
    rules = RobotFileParser()
    lines = client.get("/robots.txt").text.splitlines()
    rules.parse(lines)
    assert rules.site_maps() == [core.BASE_URL+"/sitemap.xml"]
    expected = ("Googlebot","bingbot","Baiduspider","Claude-SearchBot","OAI-SearchBot","PerplexityBot",
                "ExaSearchBot","ExaUser","YouBot","LinkupBot","Linkup-User","ShapBot","Shap-User")
    assert all("User-agent: "+bot in lines for bot in expected)
    for bot in (*expected,"Other"):
        for path in ("/","/forum","/questions/ask_csv?lang=fr","/llms.txt"):
            assert rules.can_fetch(bot,core.BASE_URL+path)
        for path in ("/admin","/admin/api/indexnow","/v1/points","/v1/resume","/oauth/authorize"):
            assert not rules.can_fetch(bot,core.BASE_URL+path)


def test_mcp_cloud_transactions(remote):
    from tests.test_mcp import call, join, question
    client,state = remote
    token = join(client, "ServerlessAgent")
    payload = question()
    state["fail_commit"] = True
    call(client,"ask_question",payload,token,error="temporarily_unavailable")
    state["fail_commit"] = False
    assert client.get("/v1/questions").json()["items"] == []
    posted = call(client,"ask_question",payload,token)
    main._ready.clear()
    assert call(client,"ask_question",payload,token)==dict(posted,replayed=True)
    result = call(client,"search",{"query":"SQLite","lang":"en"})
    assert result["items"][0]["question_id"] == posted["question_id"]


def test_remote_regression_signals(remote):
    from tests.test_mcp import call
    from tests.test_traffic import stats
    client,_ = remote
    client.get("/.well-known/agent-skills/index.json")
    call(client,"find_regression_case",{"case_id":"json-output","via":"skill"})
    main._ready.clear()
    rows=stats(client)["task_daily"]
    assert {(r["event"],r["outcome"],r["via_skill"]) for r in rows} == {
        ("skill_index","listed",0),("find_regression_case","matched",1)}


def test_remote_traffic_committed_results(remote):
    from tests.test_mcp import call, join, question
    client, state = remote
    client.get("/docs/mcp?utm_source=duami")
    call(client, "search", {"query":"sqlite"})
    client.headers["User-Agent"] = "ExampleSupportBot/1.0"
    token = join(client, "SupportAgent")
    args = question()
    state["fail_commit"] = True
    call(client, "ask_question", args, token, error="temporarily_unavailable")
    state["fail_commit"] = False
    call(client, "ask_question", args, token)
    call(client, "ask_question", args, token)
    main._ready.clear()
    response = client.get("/admin/api/console/traffic", headers={"Authorization":"Bearer "+core.ADMIN_KEY})
    assert response.status_code == 200
    report = response.json()
    assert report["visits"]["visits"] == report["visits"]["mcp_signups"] == 1
    assert report["acquisition"][0]["label"] == "Duami"
    assert report["total"]["calls"] == 4 and report["total"]["verified_calls"] == 3
    assert report["total"]["questions"] == report["total"]["replays"] == report["total"]["call_errors"] == 1
    assert report["cohort"]["new_askers"] == report["cohort"]["callers"] == 1


def test_public_browser_view_with_remote_database(remote):
    from tests.test_dashboard import view_headers, VIEW
    client,_=remote
    admin={"Authorization":"Bearer "+core.ADMIN_KEY}
    client.post("/admin/api/publish-collection",json={},headers=admin).raise_for_status()
    h=view_headers(client)
    assert client.get(VIEW+"agents",headers=h).json()["total"]==0
    for tab in ["overview","questions","topics","agents","traffic"]:
        r=client.get(VIEW+tab+"?source=demo&lang=ja",headers=h)
        assert r.status_code==200
        if tab=="overview":
            assert r.json()["metrics"]["questions"]==9
        if tab in ("agents","topics","questions"):
            assert r.json()["items"]
        if tab=="questions":
            import localization
            row=r.json()["items"][0]
            assert row["title"]==localization.PACKS["ja"]["qa"][row["question_id"][4:]]["title"]
