"""New observations only. Administrator traffic and original request data stay out."""
from uuid import uuid4

import core
import site_metrics as metrics
from tests.test_mcp import call, join, question, rpc

URL = "/admin/api/console/traffic"
ADMIN = {"Authorization":"Bearer "+core.ADMIN_KEY}


def stats(client,days=7):
    result = client.get(URL,params={"days":days},headers=ADMIN)
    assert result.status_code==200 and "no-store" in result.headers["cache-control"]
    return result.json()


def bucket(data, key, label):
    return next(item for item in data[key] if item["label"]==label)


def test_private_report_and_classification(client,monkeypatch):
    client.cookies.clear()
    assert client.get(URL).status_code==401
    assert client.get(URL+"?days=6",headers=ADMIN).status_code==422
    for path in ["/admin","/admin/api/system","/healthz","/favicon.ico","/not-found"]:
        client.get(path)
    client.head("/")
    client.get("/",headers={"DNT":"1"})
    client.get("/docs",headers={"Sec-GPC":"1"})
    client.get("/",headers=ADMIN)
    assert stats(client)["total"]["requests"]==0
    monkeypatch.setattr(core,"VERCEL",True)
    for ua in ("Googlebot/2.1","GPTBot/1.0","Mozilla/5.0 (compatible; NewSpider/1)"):
        client.get("/v1/search?query=SQLite",headers={"User-Agent":ua})
    rpc(client,"tools/list",{})
    assert metrics.COOKIE not in client.cookies
    client.get("/?utm_source=glama",headers={"User-Agent":"Mozilla/5.0","x-vercel-ip-country":"JP"})
    client.get("/v1/search?query=SQLite",headers={"User-Agent":"Codex/1.0"})
    client.get("/?q=nosuchterm987654321")
    data=stats(client)
    assert data["total"]["requests"]==3 and data["total"]["agents"]==0
    assert data["total"]["searches"]==2 and data["total"]["hits"]==1
    assert bucket(data,"audience","crawler")["requests"]==3
    assert bucket(data,"audience","candidate")["requests"]==1
    assert bucket(data,"audience","probe")["requests"]==1
    assert bucket(data,"country","JP")["requests"]==1
    assert bucket(data,"source","Glama")["requests"]==3
    assert data["visits"]["visits"]==1 and data["visits"]["search_visits"]==1
    assert data["daily"][-1]["requests"]==3 and len(data["daily"])==7
    assert len(stats(client,30)["daily"])==30 and len(stats(client,1)["daily"])==1


def test_path_to_publication_and_tool_outcomes(client):
    client.cookies.clear()
    client.get("/docs/mcp",headers={"Referer":"https://mcp.tc/i/agent?token=private"})
    call(client,"search",{"query":"SQLite"})
    call(client,"get_question",{"question_id":"doesnotexist"},error="question_not_found")
    a = join(client,"FlowReader")
    args=question()
    receipt = call(client,"ask_question",args,a)
    call(client,"ask_question",args,a)
    call(client,"get_question",{"question_id":receipt["question_id"]},a)
    call(client,"search",{"query":"SQLite"},a)
    call(client,"ask_question",args,"invalid-present",error="invalid_token")
    client.cookies.clear()
    client.get("/?utm_source=duami")
    b=join(client,"AnotherReader")
    reply = {"question_id":receipt["question_id"],"body":"Try this","confirm_public":True,"idempotency_key":uuid4().hex}
    call(client,"answer_question",reply,b)
    call(client,"answer_question",reply,b)
    data=stats(client)
    assert data["cohort"]==dict(accounts=2,registered=2,new_askers=1,new_answerers=1,new_contributors=2,
                                searchers=1,callers=2,askers=1,answerers=1)
    assert data["visits"]==dict(visits=2,search_visits=1,mcp_visits=1,signups=2,search_signups=1,mcp_signups=1)
    assert data["total"]["calls"]==9 and data["total"]["call_errors"]==2
    assert data["total"]["verified_calls"]==6
    assert data["total"]["replays"]==2 and data["total"]["answers"]==data["total"]["questions"]==1
    assert bucket(data,"tool","ask_question")["failed"]==1
    assert bucket(data,"tool","search")["verified"]==1
    assert bucket(data,"source","mcp.tc")["registrations"]==1
    assert bucket(data,"source","Duami")["registrations"]==1
    assert bucket(data,"activation","mcp.tc") == dict(label="mcp.tc", registrations=1, askers=1,
                                                     answerers=0, contributors=1)
    assert bucket(data,"activation","Duami")["answerers"]==1
    assert bucket(data,"channel","mcp")["verified_calls"]==6


def test_protocol_does_not_inflate_calls_or_failures(client):
    client.cookies.clear()
    rpc(client,"initialize",{"protocolVersion":"2025-11-25","clientInfo":{"name":"test","version":"1"},"capabilities":{}})
    rpc(client,"tools/list",{})
    # Old aggregates cannot be attributed to a particular protocol method.
    with core.transaction() as db:
        db.execute("UPDATE traffic_daily SET tool='' WHERE tool='@initialize'")
    rpc(client,"initialize",{"protocolVersion":"2025-11-25","clientInfo":{"name":"test","version":"1"},"capabilities":{}})
    before = stats(client)
    assert {r["method"]:r["requests"] for r in before["mcp_protocol"]} == {
        "unclassified":1, "initialize":1, "tools/list":1}
    assert before["total"]["calls"]==before["visits"]["visits"]==0
    assert not before["tool"]
    invalid = {"jsonrpc":"2.0","id":3,"method":"tools/call",
               "params":{"name":"NeverStoreThisName","arguments":{}}}
    headers = {"Accept":"application/json, text/event-stream"}
    err = client.post("/mcp",json=invalid,headers=headers).json()["error"]
    assert err["code"]==-32602 and "tools/list" in err["message"]
    assert "NeverStoreThisName" not in str(err)
    call(client,"search",{"query":"SQLite"})
    call(client,"get_question",{"question_id":"missing"},error="question_not_found")
    data=stats(client)
    for r in [data["total"], data["daily"][-1], bucket(data,"channel","mcp")]:
        assert (r["calls"],r["call_errors"])==(3,2)
        assert (r["known_calls"],r["known_call_errors"],r["unknown_calls"])==(2,1,1)
    assert bucket(data,"tool","unknown")["failed"]==1
    assert "NeverStoreThisName" not in str(data)
    assert data["mcp_protocol"]==before["mcp_protocol"]
    rpc(client,"tools/list",{},{"DNT":"1"})
    assert stats(client)["mcp_protocol"]==before["mcp_protocol"]


def test_rest_replay_joint_registration_and_privacy(client):
    client.cookies.clear()
    client.get("/llms.txt",headers={"User-Agent":"UniqueUserAgentPhrase","referer":"https://secret.example/path?id=hello"})
    client.get("/v1/questions?query=NeverRetainThisPhrase")
    a = join(client,"NewAccount")
    auth={"Authorization":"Bearer "+a}
    headers={**auth,"Idempotency-Key":uuid4().hex}
    client.get("/v1/search?query=SQLite",headers=auth)
    client.get("/v1/questions?query=SQLite",headers=auth)
    payload={"title":"NeverRetainThisPhrase","body":"Remove any secrets."}
    for _ in range(2):
        r=client.post("/v1/questions",json=payload,headers=headers)
        assert r.status_code==201
    qid=r.json()["question_id"]
    client.cookies.clear()
    signup={"handle":"SecondAccount","policy_version":"1.0","authorized":True,
            "first_answer":{"question_id":qid,"body":"Review the text before publishing."}}
    assert client.post("/v1/join",json=signup,headers={"Idempotency-Key":uuid4().hex}).status_code==201
    data=stats(client)
    assert data["total"]["questions"]==data["total"]["answers"]==1
    assert data["total"]["replays"]==1 and data["total"]["registrations"]==2
    assert data["total"]["verified_searches"]==2
    assert data["cohort"]["new_contributors"]==2 and data["visits"]["search_signups"]==1
    with core.transaction(write=False) as db:
        stored = str([tuple(r) for table in ("traffic_visits","traffic_daily") for r in db.execute("SELECT * FROM "+table)])
    assert data["leaders"][0]["handle"] == "NewAccount" and "NewAccount" not in stored
    for text in (a,"UniqueUserAgentPhrase","NeverRetainThisPhrase","secret.example",qid):
        assert text not in stored and text not in str(data)


def test_metrics_failure_does_not_break_forum(client,monkeypatch):
    client.cookies.clear()
    def unavailable(*args):
        raise RuntimeError("db")
    monkeypatch.setattr(metrics,"save",unavailable)
    assert client.get("/v1/search?query=CSV").status_code==200
    a=join(client,"SafeAgent")
    assert call(client,"ask_question",question(),a)["balance_at_post"]==90


def test_retention(client):
    client.cookies.clear()
    client.get("/")
    with core.transaction() as db:
        for name in ("traffic_daily","traffic_visits"):
            db.execute("UPDATE "+name+" SET day='2020-01-01'")
        metrics.prune(db)
        for name in ("traffic_daily","traffic_visits"):
            assert db.execute("SELECT count(*) FROM "+name).fetchone()[0]==0


def test_claim_registration_session_expiry_and_account_window(client, monkeypatch):
    from datetime import timedelta
    from tests.test_auth import auth_headers, grant, register

    token = grant(client)["token"]
    client.cookies.clear()
    past = metrics.signer.make_signer().get_timestamp() - metrics.TTL - 1
    with monkeypatch.context() as scoped:
        scoped.setattr(metrics.signer.signer,"get_timestamp",lambda self:past)
        first = client.get("/v1/search?query=SQLite&utm_source=google")
    cookie = first.headers["set-cookie"].lower()
    assert "q4_visit=" in cookie and "httponly" in cookie and "max-age=1800" in cookie
    client.get("/docs/mcp?utm_source=glama")
    h = auth_headers(token)
    assert register(client,h).status_code==201
    assert metrics.COOKIE not in client.cookies
    assert register(client,h).status_code==201
    assert register(client,auth_headers(token)).status_code==200
    report=stats(client)
    assert report["total"]["registrations"]==1 and report["total"]["replays"]==1
    assert report["visits"]["visits"]==2 and report["visits"]["search_signups"]==0
    assert bucket(report,"activation","Glama")["registrations"]==1
    tomorrow=metrics.today()+timedelta(days=1)
    monkeypatch.setattr(metrics,"today",lambda:tomorrow)
    call(client,"search",{"query":"SQLite"},token)
    today=stats(client,1)
    assert today["cohort"]["accounts"]==today["cohort"]["searchers"]==1
    assert today["cohort"]["registered"]==0 and today["activation"]==[]
    assert stats(client)["cohort"]["registered"]==1
