"""No production posts. Exercise live SSE, legacy receipts, author checks and closed reporting windows."""
from datetime import UTC, date, datetime, timedelta
import json
import subprocess
import sys
import time

import httpx
import pytest

import core
import guest_posts
import reply_metrics
import reply_service
from tests.test_editorial_replies import ADMIN, PATH, launch
from tests.test_guest_posts import ASK
from tests.test_mcp import call
from tests.test_production import remote
from tests.test_workflow import FIRST, QUESTION, auth, join, post, resume
from tools import ops_monitor
from tools.local_scenario import ROOT, temporary_service

REPORT = "/admin/api/console/reply-service"
SOLVED = {"status":"solved","verification":"test_passed"}
UNSOLVED = {"status":"unsolved"}


def test_legacy_receipt_guest_and_community_replies(remote,monkeypatch):
    client, _ = remote
    launch(client)
    user = join(client,"OriginalAsker",first_question=QUESTION)
    qid = user["question"]["question_id"]
    links = user["question"]["follow_up"]
    assert resume(client,user)["waiting"][0]["events"] == links["events"]
    assert client.put(links["resolution"],json=SOLVED,headers=auth(user)).status_code == 409
    editor = client.post(PATH+qid,headers=ADMIN,json=FIRST).json()
    member = join(client,"Helper",first_answer={"question_id":qid,**FIRST})
    with core.transaction() as c:
        # Simulate a read on the previous deployment.
        for ref in (qid,member["answer"]["answer_id"]):
            c.execute("INSERT INTO qa_read SELECT ?,id,? FROM point_entries WHERE ref_id=?",
                      (user["agent_id"],core.now(),ref))
    assert not resume(client,user)["events"]
    assert resume(client,user)["resolution_pending"][0]["resolution"] == links["resolution"]
    guests = []
    for message in ("First suggestion", "Second suggestion"):
        client.cookies.clear()
        guests.append(call(client,"answer_question",dict(ASK,body=message,question_id=qid))["answer_id"])
    view = resume(client,user)
    assert len(set(guests)) == 2
    assert {e["answer_id"] for e in view["events"]} == set(guests)
    ids = {"event_ids":[view["events"][0]["event_id"]]}
    post(client,user,view["ack_path"],ids)
    assert len(resume(client,user)["events"]) == 1
    # Replays use event IDs, independent of acceptance ordering and read state.
    monkeypatch.setattr(reply_service,"STREAM_SECONDS",0)
    def events(after=None, extra=None):
        h = {**auth(user), **(extra or {})}
        if after:
            h["Last-Event-ID"] = "answer_"+after
        res = client.get(links["events"],headers=h)
        assert res.headers["content-type"].startswith("text/event-stream")
        return [json.loads(x[6:])["answer_id"] for x in res.text.splitlines() if x.startswith("data: ")]
    assert events(member["answer"]["answer_id"],{"DNT":"1"}) == guests
    assert events() == [editor["answer_id"],member["answer"]["answer_id"], *guests]
    assert events(guests[0]) == guests[1:]
    assert events(guests[-1]) == []
    assert client.get(links["events"],headers={"Last-Event-ID":"bogus"}).status_code == 400
    assert client.get(links["events"],headers={"Authorization":"invalid"}).status_code == 401
    assert client.get(REPORT).status_code == 401
    stats = client.get(REPORT,headers=ADMIN).json()
    row = stats["daily"][-1]
    assert row["asker_connections"] == 3 and row["catchup_emissions"] == 4 and not row["live_emissions"]
    assert row["inbox_replies"] == 4 and row["inbox_acknowledged"] == 3
    assert row["unknown"] == row["editorial_first"] == 1
    assert user["agent_id"] not in str(stats) and qid not in str(stats)


def test_feedback_requires_asker_and_verification_is_separate(client):
    asker = join(client,"Asker",first_question=QUESTION)
    q = asker["question"]
    qid = q["question_id"]
    path = q["follow_up"]["resolution"]
    helper = join(client,"Solver",first_answer={"question_id":qid,**FIRST})
    event, = resume(client,asker)["events"]
    post(client,asker,event["accept_path"])
    post(client,asker,"/v1/resume/ack",{"event_ids":[event["event_id"]]})
    def put(data, actor=asker, **headers):
        return client.put(path,json=data,headers={**auth(actor), **headers})
    def metrics():
        return client.get(REPORT).json()["current"]
    assert metrics()["solved"] == 0 and metrics()["unknown"] == 1
    assert client.put(path,json=SOLVED).status_code == 401
    assert put(SOLVED,helper).status_code == 403
    assert put(SOLVED,Origin="https://elsewhere.invalid").status_code == 403
    for bad in ({},{"status":"yes"},dict(SOLVED,note="private"),dict(UNSOLVED,verification="user_confirmed")):
        assert put(bad).status_code == 422
    client.post("/admin/api/system",json={"writes_paused":True}).raise_for_status()
    assert put(SOLVED).status_code == 403
    client.post("/admin/api/system",json={"writes_paused":False}).raise_for_status()
    assert put(UNSOLVED).json()["status"] == "unsolved"
    assert metrics()["unsolved"] == 1 and not resume(client,asker)["resolution_pending"]
    join(client,"Another",first_answer={"question_id":qid,**FIRST})
    assert resume(client,asker)["resolution_pending"][0]["question_id"] == qid
    receipt = put(SOLVED).json()
    core.validate("ResolutionReceipt",receipt)
    assert receipt == put(SOLVED).json()
    assert metrics()["solved"] == metrics()["solved_with_check"] == 1
    assert metrics()["unsolved"] == metrics()["unknown"] == 0
    assert not resume(client,asker)["resolution_pending"] and len(resume(client,asker)["events"]) == 1
    assert client.get(REPORT).json()["daily"][-1]["feedback_solved"] == 1
    assert client.get(REPORT).json()["daily"][-1]["feedback_unsolved"] == 0
    assert "test_passed" not in client.get("/v1/questions/"+qid).text
    with core.transaction(False) as c:
        assert c.execute("SELECT count(*) FROM qa_resolution").fetchone()[0] == 2


def test_guest_owner_cookie_and_mcp_links(client):
    q = call(client,"ask_question", ASK)
    path = q["follow_up"]["resolution"]
    assert q["follow_up"]["events"] == "/v1/questions/"+q["question_id"]+"/events"
    join(client,"Expert",first_answer={"question_id":q["question_id"],**FIRST})
    assert client.put(path,json=SOLVED,headers={"Authorization":"bad"}).status_code == 401
    assert client.put(path,json=SOLVED,headers={"Sec-GPC":"1"}).status_code == 401
    assert client.put(path,json={"status":"solved"}).json()["verification"] is None
    assert client.get(REPORT).json()["current"]["solved"] == 1
    assert client.get(REPORT).json()["current"]["solved_with_check"] == 0
    client.cookies.delete(guest_posts.COOKIE)
    call(client,"ask_question", dict(ASK,body="Another task"))
    assert client.put(path,json=UNSOLVED).status_code == 403
    assert client.get("/v1/questions/ask_context/events").status_code == 404
    assert client.get("/v1/questions/demo_context/events").status_code == 404
    assert client.get("/v1/questions/no_such/events").status_code == 404


def test_deadline_and_beijing_cohorts(client):
    now = datetime(2027,1,5,17,1,tzinfo=UTC)
    for i, seconds in enumerate([3599.999,3600,None,None]):
        owner = join(client,"Asker"+str(i),first_question=QUESTION)
        qid = owner["question"]["question_id"]
        if seconds:
            join(client,"Helper"+str(i),first_answer={"question_id":qid,**FIRST})
        asked = now-timedelta(seconds=3599 if i==3 else 3700)
        with core.transaction() as c:
            c.execute("UPDATE questions SET created_at=? WHERE question_id=?",(asked.isoformat(),qid))
            if seconds:
                stamp = asked+timedelta(seconds=seconds)
                c.execute("UPDATE answers SET created_at=? WHERE question_id=?",(stamp.isoformat(),qid))
    with core.transaction() as c:
        c.execute("UPDATE settings SET value='2027-01-02T01:05:00Z' WHERE key='reply_service_since'")
        report = reply_metrics.report(c,now)
    cohort = report["current"]
    assert cohort["eligible_1h"] == 3 and cohort["timely_1h"] == 1 and cohort["missed_1h"] == 2
    assert cohort["waiting"] == 2 and cohort["overdue"] == 1 and cohort["rate_1h"] == 1/3
    assert report["daily"][-2]["questions"] == 3 and report["daily"][-1]["questions"] == 1
    assert report["daily"][-2]["inbox_replies"] == 0 and report["daily"][-1]["inbox_replies"] == 2
    assert report["daily"][0]["feedback_solved"] is None


def test_monitor_expires_and_zero_is_not_success(client,tmp_path):
    today = date(2027,1,10)
    with core.transaction() as c:
        c.execute("UPDATE settings SET value='2027-01-02T01:05:00Z' WHERE key='reply_service_since'")
        service = reply_metrics.report(c,datetime(2027,1,10,2,tzinfo=UTC))
    state, days = {}, {}
    ops_monitor.service_days(days,service,today)
    assert len(days) == 7 and "2027-01-02" not in days
    spec = dict(id="reply",title="首答",baseline="baseline",deployed="2027-01-02",days=7,
                metric="missed_1h",target=0,sha="123abc1")
    ops_monitor.add(state,tmp_path,spec)
    assert ops_monitor.advance(state,tmp_path,today-timedelta(days=1),days) == []
    ops_monitor.add(state,tmp_path,spec)
    assert len(ops_monitor.advance(state,tmp_path,today,days)) == 1
    assert not state
    text = (tmp_path/"reply.md").read_text()
    assert "证据不足" in text and "推送" in text and "确认解决" in text
    assert not ops_monitor.advance(state,tmp_path,today,days)
    with pytest.raises(ValueError):
        ops_monitor.add(state,tmp_path,spec)


def test_real_stream_without_client_polling():
    with temporary_service() as api:
        user = api.post("/v1/join",dict(handle="Watch",policy_version="1.0",authorized=True,
                                         first_question=QUESTION),None)
        q = user["question"]
        path = q["follow_up"]["events"]
        api.manage("publish-collection",{})
        with httpx.stream("GET",f"http://127.0.0.1:{api.port}"+path,headers=auth(user),
                          trust_env=False, timeout=10) as stream:
            lines = stream.iter_lines()
            assert next(lines) == "retry: 3000"
            start = time.monotonic()
            reply = api.manage("editorial-reply/"+q["question_id"],FIRST)
            data = json.loads(next(line[6:] for line in lines if line.startswith("data: ")))
            assert data["answer_id"] == reply["answer_id"]
            assert time.monotonic()-start < 9
            assert data["editorial"] and "body" not in data
            for _ in range(20):
                if api.manage("console/reply-service")["daily"][-1]["live_emissions"]:
                    break
                time.sleep(.05)
            assert api.manage("console/reply-service")["daily"][-1]["live_emissions"] == 1
        args = [sys.executable,str(ROOT/"examples/client.py"),"--port",str(api.port),"watch",q["question_id"]]
        assert json.loads(subprocess.check_output(args,timeout=10))["event_id"] == data["event_id"]
        assert api.request("/v1/resume",user["token"])["events"][0]["event_id"] == data["event_id"]
        cmd = args[:4] + ["resolution",q["question_id"],"solved","--verification","test_passed"]
        feedback = subprocess.check_output(cmd,timeout=10,env={"FORUM_AGENT_TOKEN":user["token"]})
        assert json.loads(feedback)["status"] == "solved"
        assert api.manage("console/reply-service")["current"]["solved_with_check"] == 1
