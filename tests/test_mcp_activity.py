from datetime import date,datetime,timedelta,timezone
import json

import pytest

import core
import forum_mcp
from tests.test_access_log import history
from tests.test_guest_posts import ASK
from tests.test_mcp import call,join,rpc
from tests.test_production import remote
from tests.test_traffic import stats
from tools import mcp_activity as activity,ops_monitor as ops


def test_guest_optional_fields_retry_and_conflict(remote):
    c,_ = remote
    qargs = dict(ASK,title=None,tags=["csv","","csv"],idempotency_key=" x ")
    q = call(c,"ask_question",qargs)
    assert q["author_type"]=="guest"
    assert call(c,"ask_question",dict(ASK,tags=["csv"],idempotency_key="x"))==dict(q,replayed=True)
    call(c,"ask_question",dict(qargs,body="Changed"),error="idempotency_conflict")
    assert history(c)["items"][0]["issues"]==["post.idempotency_conflict"]
    c.cookies.clear()
    aid = q["question_id"]
    answer = dict(question_id=aid,body="Open as utf-8-sig.",confirm_public=True)
    a = call(c,"answer_question",dict(answer,question_id=" "+aid+" ",idempotency_key="  "))
    assert call(c,"answer_question",answer)==dict(a,replayed=True)
    assert call(c,"answer_question",dict(answer,idempotency_key=None))==dict(a,replayed=True)
    events = history(c,tools_only=True)["items"]
    assert all("actor" not in e for e in events)
    assert events[-1]["adjustments"]==["title.null_omitted","idempotency_key.trimmed","tags.cleaned","idempotency_key.short"]
    assert events[2]["adjustments"]==["question_id.trimmed","idempotency_key.blank_omitted"]
    assert "x " not in json.dumps(events) and aid not in json.dumps(events)
    groups = activity.breakdown(list(activity.classify(events)))
    assert groups["task"]["ask_question"]["success_rate"]==2/3
    assert groups["task"]["answer_question"]["guest_posts"]==1
    assert groups["task"]["answer_question"]["replays"]==2
    assert groups["task"]["answer_question"]["adjusted_success"]==2
    assert groups["task"]["ask_question"]["issues"]=={"post.idempotency_conflict":1}


def test_account_short_retry_and_guest_defaults(client):
    c=client
    token=join(c,"NewTester")
    args=dict(ASK,idempotency_key="k",tags=None)
    q=call(c,"ask_question",args,token)
    assert q["balance_at_post"]==90
    assert call(c,"ask_question",args,token)==dict(q,replayed=True)
    call(c,"ask_question",dict(args,body="Changed"),token,error="idempotency_conflict")
    assert call(c,"ask_question",dict(args,idempotency_key="k2"),token)["balance_at_post"]==80
    g=call(c,"ask_question",dict(ASK,tags=[""," "],title=None,idempotency_key=""))
    assert call(c,"ask_question",ASK)==dict(g,replayed=True)
    call(c,"ask_question",dict(ASK,confirm_public="true"),error="invalid_arguments")
    e=history(c,tools_only=True)["items"][0]
    assert e["returning_guest"] and e["kind"]=="candidate" and list(activity.classify([e]))[0][0]=="task"


@pytest.mark.parametrize("extra,code",[
    ({"confirm_public":"true"},"confirm_public.type"),
    ({"confirm_public":False},"confirm_public.const"),
    ({"confirm_public":1},"confirm_public.type"),
    ({"body":""},"body.minLength"),
    ({"body":None},"body.type"),
    ({"body":"  "},"body.pattern"),
    ({"idempotency_key":"key\n"},"idempotency_key.pattern"),
    ({"idempotency_key":"a"*129},"idempotency_key.pattern"),
    ({"tags":["tag"]*2+["a","b","c","d","e"]},"tags.maxItems"),
    ({"title":"t"*201},"title.maxLength"),
    ({"NeverSaved":"NeverSaved"},"arguments.unknown"),
])
def test_diagnostics_without_input(client,extra,code):
    err=call(client,"ask_question",dict(ASK,**extra),error="invalid_arguments")
    event=history(client)["items"][0]
    assert err["issues"]==event["issues"]==[code]
    assert event["outcome"] in ("invalid-value","invalid-unexpected_fields")
    assert "NeverSaved" not in str(err)+str(event)
    with core.transaction(False) as db:
        assert not db.execute("SELECT 1 FROM guest_writes").fetchone()
        saved=str([tuple(row) for row in db.execute("SELECT * FROM access_events")])
        assert "NeverSaved" not in saved and ASK["body"] not in saved


def test_multiple_issues_and_opt_out(client):
    err=call(client,"answer_question",{"question_id":"Private id!","body":False},error="invalid_arguments")
    assert set(err["issues"])=={"question_id.pattern","body.type","confirm_public.missing"}
    assert "Private id!" not in str(err)
    for h in ({"DNT":"1"},{"Sec-GPC":"1"},{"User-Agent":"GlamaBot"}):
        rpc(client,"tools/call",dict(name="answer_question",arguments={}),h)
    assert len(history(client,tools_only=True)["items"])==1
    assert stats(client)["excluded_tools_daily"][0]["calls"]==1
    client.cookies.clear()
    assert client.get("/admin/api/console/access-log?tools_only=true").status_code==401


def sweep():
    start=datetime(2027,1,1,3,0,tzinfo=timezone.utc)
    return [dict(day="2027-01-01",recorded_at=(start+timedelta(milliseconds=i*500)).isoformat(),
                 kind="candidate",source="direct",country="unknown",client="MCP",tool=t,status=200,
                 outcome="ok" if i in (0,2,4) else "invalid-value")
            for i,t in enumerate(activity.SUITE+activity.MAIN)]


def test_classify_sweeps_not_fast_retries():
    assert tuple(t.name for t in forum_mcp.TOOLS)==activity.MAIN
    assert tuple(t.name for t in forum_mcp.SUITE_TOOLS)==activity.SUITE
    rows=sweep()
    for seq in (rows,rows[2:]):
        assert activity.evaluation_indices(seq)==set(range(len(seq)))
    assert not activity.evaluation_indices(rows[5:7]*6)
    for edit in (dict(client="Codex"),dict(country="US"),dict(source="GitHub"),dict(returning_guest=True),
                 dict(kind="verified"),dict(recorded_at="2027-01-01T03:01:00+00:00")):
        assert not activity.evaluation_indices(rows[:-1]+[dict(rows[-1],**edit)])
    assert not activity.evaluation_indices([dict(r,outcome="ok") for r in rows])
    assert not activity.evaluation_indices(rows[:5]+[rows[5]]+rows[5:])


def test_daily_reconciles_pagination_missing_and_zero_denominators():
    calls=sweep()
    yesterday="2027-01-01"
    earlier="2026-12-31"
    old=dict(calls[-1],day=earlier,tool="ask_question",outcome="asked",kind="verified")
    rows=[old]+calls
    def page(path):
        second="before=1" in path
        return dict(started_at="2026-12-29T05:00:00Z",next_before=None if second else 1,
                    items=list(reversed(rows[:6] if second else rows[6:])))
    def run(read=page):
        return activity.report(days,{},date(2027,1,2),read,ops.local_day)
    def raw(items):
        groups=activity.breakdown(list(activity.classify(items)))["all"]
        return dict(known_calls=len(items),known_call_errors=groups["known"]["errors"],publication=groups)
    days={yesterday:raw(calls),earlier:raw([old])}
    out=run()
    assert out["status"]=="ok" and "3/12" in out["table"] and "0/1" in out["table"]
    assert out["previous"]==out["prior_7"] and out["prior_days"]==[earlier]
    assert out["prior_7"]["task"]["ask_question"]["success_rate"]==1
    groups=days[yesterday]["mcp_groups"]
    assert groups["evaluation"]["answer_question"]["success_rate"]==0
    assert groups["task"]["ask_question"]["success_rate"] is None
    assert groups["unknown"]["known"]["calls"]==0
    days[yesterday]=dict(raw(calls),known_calls=13)
    assert run()["unreconciled"]==[yesterday] and "mcp_groups" not in days[yesterday]
    assert run(lambda _: {})["status"]=="history_unavailable"
    assert run(lambda _: page("first"))["status"]=="history_unavailable"
