from datetime import date
import json
import sys

import pytest
from tools import ops_monitor as ops


def release(**args):
    return dict({"id":"fixture","sha":"123abc1","title":"测试数据","baseline":"无历史",
                 "metric":"case_reads","target":2,"days":2,"deployed":"2026-12-30"},**args)


def test_coverage_and_no_double_counting():
    def signal(event, outcome, via=0, kind="candidate"):
        return dict(day="2027-01-01",kind=kind,via_skill=via,event=event,outcome=outcome,requests=1)
    data=dict(started_at="2026-12-28T02:00:00Z",tasks_since="2026-12-30T16:10:00Z",
              updated_at="2027-01-02T02:00:00Z",
              daily=[{"label":s,"known_calls":3,"known_call_errors":1}
                     for s in ["2026-12-28","2026-12-31","2027-01-01","2027-01-02"]],
              task_daily=[signal("case_read","matched",1),signal("skill_read","read",kind="crawler"),
                          signal("find_counterexample","matched"),signal("find_regression_case","no_match",1),
                          signal("find_similar_failure","error"),signal("check_solution_updates","unchanged")])
    days=ops.snapshots(data,{},date(2027,1,2))
    assert list(days)==["2026-12-31","2027-01-01"]
    assert "case_reads" not in days["2026-12-31"]
    r=days["2027-01-01"]
    assert r["case_reads"]==r["mcp_data"]==r["via_skill"]==r["robot_requests"]==r["no_match"]==1
    assert r["candidate_data"]==2 and r["skill_reads"]==0 and r["task_calls"]==4
    assert r["task_success"]==3 and r["known_success"]==2


def test_monitors_expire_once_and_never_extend(tmp_path):
    state={}
    ops.add(state,tmp_path,release())
    days={"2026-12-30":{"case_reads":999},"2026-12-31":{"case_reads":1},"2027-01-01":{"case_reads":2}}
    assert ops.advance(state,tmp_path,date(2027,1,1),days)==[]
    ops.add(state,tmp_path,release())
    with pytest.raises(ValueError):
        ops.add(state,tmp_path,release(days=10))
    assert state["fixture"]["observed"]=={"2026-12-31":1}
    assert len(ops.advance(state,tmp_path,date(2027,1,2),days))==1
    assert not state and ops.advance(state,tmp_path,date(2027,1,2),days)==[]
    report=(tmp_path/"fixture.md").read_text()
    assert "合计 3" in report and "达到预设" in report and "999" not in report
    with pytest.raises(ValueError):
        ops.add(state,tmp_path,release())


@pytest.mark.parametrize("calls,errors,verdict",[(0,0,"证据不足"),(2,1,"超过上限"),(1,0,"预设上限内")])
def test_error_denominator(tmp_path,calls,errors,verdict):
    state={}
    ops.add(state,tmp_path,release(metric="task_errors",target=0,days=1))
    ops.advance(state,tmp_path,date(2027,1,1),{"2026-12-31":{"task_calls":calls,"task_errors":errors}})
    assert verdict in (tmp_path/"fixture.md").read_text()


def test_capacity_and_early_stop(tmp_path):
    state={}
    for i in range(ops.LIMIT):
        ops.add(state,tmp_path,release(id="test-"+str(i)))
    with pytest.raises(ValueError):
        ops.add(state,tmp_path,release())
    ops.close(state,tmp_path,"test-0",date(2026,12,31),"发现异常，已回滚")
    assert "已回滚" in (tmp_path/"test-0.md").read_text()
    ops.add(state,tmp_path,release())


def test_missed_runs_and_unavailable_data_still_close(tmp_path,monkeypatch,capsys):
    state={}
    ops.add(state,tmp_path,release(deployed="2020-01-01"))
    monkeypatch.setattr(ops,"ROOT",tmp_path)
    ledger=tmp_path/"active.json"
    ledger.write_text(json.dumps(state))
    monkeypatch.setattr(sys,"argv",["ops_monitor","daily"])
    def unavailable(path):
        raise OSError()
    monkeypatch.setattr(ops,"production",unavailable)
    for _ in range(2):
        ops.main()
        out=json.loads(capsys.readouterr().out)
        assert not out["active"] and out["unavailable"] and len(out["reports_today"])==1
    assert "证据不足" in (tmp_path/"fixture.md").read_text()


def test_publication_in_existing_watch_expires_once(tmp_path):
    rows=[dict(day="2027-01-01",tool="ask_question",calls=3,errors=1,replays=1,posts=1,kind="guest"),
          dict(day="2027-01-01",tool="ask_question",calls=1,errors=0,replays=0,posts=1,kind="verified")]
    traffic=dict(guest_since="2026-12-31T00:00:00Z",started_at="2026-12-20T12:00:00Z",
                 updated_at="2027-01-02T04:00:00Z",publication_daily=rows,
                 daily=[dict(label=d,known_calls=4,known_call_errors=1) for d in ("2026-12-31","2027-01-01")])
    days=ops.snapshots(traffic,{},date(2027,1,2))
    assert "publication" not in days["2026-12-31"]
    result=days["2027-01-01"]["publication"]
    assert result["ask_question"]==dict(calls=4,errors=1,replays=1,posts=2,guest_posts=1,account_posts=1,success_rate=.75)
    assert result["answer_question"]["success_rate"] is None
    state={}
    ops.add(state,tmp_path,release(metric="known_call_errors"))
    reports=ops.advance(state,tmp_path,date(2027,1,2),days,traffic)
    assert not state and len(reports)==1
    report=(tmp_path/"fixture.md").read_text()
    assert "75.0%" in report and "访客新帖 1 条" in report and "无调用，证据不足" in report


def test_one_launch_watch_preserves_two_outcomes(tmp_path):
    state={}
    mcp=release(id="task-mcp-1218",metric="mcp_data")
    skill=release(id="skills-1218",metric="via_skill")
    for item in (mcp,skill):
        ops.add(state,tmp_path,item)
    ops.advance(state,tmp_path,date(2027,1,1),{"2026-12-31":{"mcp_data":2,"via_skill":0}})
    ops.combine_task_entrypoints(state)
    ops.combine_task_entrypoints(state)
    assert len(state)==1
    ops.add(state,tmp_path,mcp)
    with pytest.raises(ValueError):
        ops.add(state,tmp_path,skill)
    assert ops.advance(state,tmp_path,date(2027,1,1),{})==[]
    days={"2027-01-01":{"mcp_data":1,"via_skill":1}}
    assert len(ops.advance(state,tmp_path,date(2027,1,2),days))==2
    assert "合计 3。" in (tmp_path/"task-mcp-1218.md").read_text()
    text=(tmp_path/"skills-1218.md").read_text()
    assert "合计 1。" in text and "未达到" in text
    assert not state and not ops.advance(state,tmp_path,date(2027,1,3),days)
