"""Read-only, short-lived diagnostics for API and MCP activity."""
from datetime import timedelta
import json

import pytest

import core
import dashboard
import operator_cli
import site_metrics as metrics
from tests.test_mcp import ACCEPT, call, join, question, rpc
from tests.test_production import remote
from tests.test_traffic import ADMIN, stats

PATH = "/admin/api/console/access-log"


def history(client, **params):
    r = client.get(PATH, headers=ADMIN, params=params)
    assert r.status_code == 200 and "no-store" in r.headers["cache-control"]
    return r.json()


def test_real_onboarding_omits_private_inputs_and_separates_other_activity(remote, monkeypatch):
    client, _ = remote
    monkeypatch.setattr(core,"VERCEL",True)
    client.headers.update({"User-Agent":"CustomSecret/1", "X-Vercel-IP-Country":"HK"})
    client.get("/docs/mcp?utm_source=github")
    token = join(client,"FakePrivateName")
    auth = {"Authorization":"Bearer "+token}
    client.get("/v1/resume",headers=auth)
    client.get("/v1/points",headers=auth)
    call(client,"list_unanswered",{"query":"PrivateThing"},token)
    asker=join(client,"OtherExample")
    args=question()
    qid=call(client,"ask_question",args,asker)["question_id"]
    client.get("/v1/questions/"+qid,headers=auth)
    client.get("/v1/questions",headers=auth)
    client.get("/v1/activity",headers=auth)
    call(client,"list_unanswered",{},token)
    call(client,"ask_question",args,"invalid-present",error="invalid_token")
    events=history(client,days=30)
    assert events["started_at"] and events["retention_days"]==30
    assert events["items"][0]["outcome"]=="permission" and events["items"][0]["actor"]==""
    actor=events["items"][-1]["actor"]
    first=history(client, actor=actor, limit=3)
    assert first["next_before"] == first["items"][-1]["seq"]
    second=history(client, actor=actor, before=first["next_before"])
    assert not second["next_before"]
    rows=list(reversed(first["items"]+second["items"]))
    assert [r["route"] for r in rows]==[
        "/v1/join","/v1/resume","/v1/points","/mcp","/v1/questions/{question_id}",
        "/v1/questions","/v1/activity","/mcp"]
    assert all(r["actor"]==actor and r["kind"]=="verified" and r["client"]=="unknown"
               and r["country"]=="HK" for r in rows)
    assert rows[0]["outcome"]=="registered" and rows[0]["source"]=="GitHub"
    assert [r["result_count"] for r in rows if r["tool"]=="list_unanswered"]==[0,1]
    assert rows[5]["result_count"]==1
    for text in (token,asker, "PrivateThing","CustomSecret",qid,args["body"],args["idempotency_key"],"FakePrivateName"):
        assert text not in json.dumps(events)


def test_privacy_and_operator_boundary(client):
    client.cookies.clear()
    assert client.get(PATH).status_code==401
    ticket=dashboard.issue_ticket()
    assert client.post("/admin/api/login",json={"ticket":ticket}).status_code==200
    assert client.get(PATH).status_code==401
    client.cookies.clear()
    for path in ("/healthz","/docs","/v1/inbox","/v1/subscriptions","/unknown","/admin/api/system"):
        client.get(path)
    for h in ({"User-Agent":"GPTBot"},{"User-Agent":"GlamaBot"},{"DNT":"1"},{"Sec-GPC":"1"},ADMIN):
        client.get("/v1/search?query=Sensitive",headers=h)
    rpc(client,"initialize",{"protocolVersion":"2025-03-26","clientInfo":{"name":"sample","version":"1.0"},"capabilities":{}})
    rpc(client,"tools/list",{})
    assert history(client)["items"]==[]
    assert client.post(PATH,headers=ADMIN,json={}).status_code==405
    for params in ({"days":31},{"limit":101},{"before":0},{"before":2**64},{"actor":"editor_demo"}):
        assert client.get(PATH,headers=ADMIN,params=params).status_code==422
    assert history(client)["items"]==[]


def test_result_categories_and_secrets(client):
    client.cookies.clear()
    client.get("/v1/search?query=NeverSaveThis",headers={"Referer":"https://private.example.com/Phrase"})
    call(client,"search",{"query":"NeverSaveThis"})
    call(client,"search",{"query":" "},error="invalid_search")
    unknown_tool = {"jsonrpc":"2.0","id":1,"method":"tools/call",
                    "params":{"name":"SecretToolName","arguments":{"NeverSaveThis":True}}}
    assert "error" in client.post("/mcp",json=unknown_tool,headers=ACCEPT).json()
    data=history(client)
    assert len(data["items"])==4
    unknown,invalid,search,rest=data["items"]
    assert unknown["tool"]=="unknown" and unknown["outcome"]=="error"
    assert invalid["status"]==200 and invalid["outcome"]=="invalid-value"
    assert search["outcome"]==rest["outcome"]=="miss" and search["result_count"]==rest["result_count"]==0
    assert rest["source"]=="external"
    for raw in ("NeverSaveThis","SecretToolName","private.example.com","Phrase"):
        assert raw not in json.dumps(data)
    assert stats(client)["total"]["requests"]==4


def test_retention_and_pagination(client, monkeypatch):
    client.cookies.clear()
    client.get("/v1/search?query=NeverSaveThis")
    day=metrics.today()
    monkeypatch.setattr(metrics,"today",lambda:day+timedelta(days=29))
    assert len(history(client,days=30)["items"])==1
    assert not history(client,days=29)["items"]
    with core.transaction() as db:
        metrics.prune(db)
        assert db.execute("SELECT count(*) FROM access_events").fetchone()[0]==1
    monkeypatch.setattr(metrics,"today",lambda:day+timedelta(days=30))
    assert not history(client,days=30)["items"]
    client.get("/v1/search?query=Recent")
    with core.transaction() as db:
        metrics.prune(db)
        assert db.execute("SELECT count(*) FROM access_events").fetchone()[0]==1
    assert history(client,days=1)["items"][0]["seq"]==2


def test_operator_cli_log_is_bounded_get_only():
    def op(*args):
        return operator_cli.operation(operator_cli.parser().parse_args(["--production","access-log",*args]))
    assert op()==("GET","console/access-log?days=7&limit=50",None)
    actor="ag_"+"a"*20
    assert op("--actor",actor,"--before","8","--days","30")==(
        "GET","console/access-log?days=30&limit=50&actor="+actor+"&before=8",None)
    for args in (("--days","31"),("--limit","0"),("--actor","username"),("--before","-2")):
        with pytest.raises(ValueError):
            op(*args)
