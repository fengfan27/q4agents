"""Regression checks for subsequent days without publishing any new live posts."""
from copy import deepcopy
from datetime import date
import json

import pytest

import operator_cli
import task_library as library
from tests.test_mcp import call
from tests.test_production import remote
from tests.test_task_library import AUTH, PATH, publish
from tests.test_traffic import stats
from tools import ops_monitor as ops


def sample():
    entry=deepcopy(library.TASKS["excel-id"])
    entry.update(intent="synthetic-input-test", queries=["fixture issue","示例新题","test heading"],
                 tests=[{"input":i,"expect":i} for i in range(3)])
    entry["zh"]["title"]="测试中第二天的唯一标题"
    entry["en"]["title"]="A second isolated test title"
    return entry


def test_batch_manifest_and_content_duplicates(tmp_path):
    (tmp_path/"task_questions.json").write_text(json.dumps(library.TASKS))
    folder=tmp_path/"task_batches"
    folder.mkdir()
    path=folder/"2030-01-01.json"
    def write(entry):
        path.write_text(json.dumps({"another-task":entry}))
    row=sample()
    write(row)
    tasks,batches=library.load_batches(tmp_path)
    assert batches["2030-01-01"]==("another-task",) and tasks["another-task"]==row
    for broken in (dict(row,source="http://example.org"), dict(row,tests=row["tests"][:2]),
                   dict(row,intent="excel-id"), dict(row,queries=["English only"])):
        write(broken)
        with pytest.raises(ValueError):
            library.load_batches(tmp_path)
    path.write_text('{"duplicate":{},"duplicate":{}}')
    with pytest.raises(ValueError,match="Duplicate key"):
        library.load_batches(tmp_path)
    copy=sample()
    copy["zh"]["title"]=library.ZH["excel-id"]["title"]+"？"
    write(copy)
    with pytest.raises(ValueError,match="Duplicate task"):
        library.load_batches(tmp_path)


def test_next_day_and_live_conflicts(remote,monkeypatch):
    client,_=remote
    publish(client)
    day="2030-01-01"
    args=operator_cli.parser().parse_args(["--production","publish-tasks","--batch",day])
    method,path,payload=operator_cli.operation(args)
    assert (method,path,payload)==("POST","publish-tasks",{"batch":day})
    assert client.post(PATH,json=payload).status_code==401
    assert client.post(PATH,headers=AUTH,json=payload).status_code==404
    assert client.post(PATH,headers=AUTH,json=dict(payload,body="override")).status_code==422
    monkeypatch.setitem(library.BATCHES,day,("another-task",))
    monkeypatch.setitem(library.TASKS,"another-task",sample())
    for lang,edition in (("zh",library.ZH),("en",library.EN)):
        monkeypatch.setitem(edition,"another-task",dict(title=sample()[lang]["title"],body="fixture",answers=["sample"]))
    with monkeypatch.context() as m:
        m.setitem(library.ZH["another-task"],"title",library.ZH["excel-id"]["title"])
        assert client.post(PATH,headers=AUTH,json=payload).status_code==409
    result=client.post(PATH,headers=AUTH,json=payload).json()
    assert result["published"] and result["questions"]==result["answers"]==1
    assert client.post(PATH,headers=AUTH,json=payload).json()=={"published":False}
    assert not client.post(PATH,headers=AUTH,json={}).json()["published"]
    assert client.get("/v1/questions/ask_another-task").json()["question"]["editorial"]
    assert client.get("/admin/api/outcomes",headers=AUTH).json()["questions"]==0


def test_no_query_text_in_topic_labels(remote):
    client,_=remote
    query="docker ZYX-nonpublic-label"
    call(client,"find_regression_case",{"query":query})
    client.get("/v1/search",params={"query":query},headers={"User-Agent":"Codex"})
    call(client,"search",{"query":query})
    client.get("/v1/regressions",params={"query":query},headers={"User-Agent":"Codex","DNT":"1"})
    traffic=stats(client)
    assert "nonpublic" not in json.dumps(traffic)
    rows=traffic["task_daily"]
    assert {r["subject"] for r in rows}=={"topic-code"}
    assert ops.unmet_topics(traffic,{rows[0]["day"]})["requests"]=={"code":3}
    assert ops.unmet_topics(traffic,set())["requests"] is None


def test_observations_are_scoped_and_expire_once(tmp_path, monkeypatch):
    day="2026-12-19"
    monkeypatch.setitem(library.BATCHES,day,("new-case",))
    state={}
    w=ops.batch_item(day,"abc3210",day)
    ops.add(state,tmp_path,w)
    ops.add(state,tmp_path,ops.batch_item(library.FIRST,"abc3211",library.FIRST))
    def signal(slug,kind,event,n=1):
        return dict(day="2026-12-20",subject=slug,kind=kind,source="direct",
                    event=event,requests=n,outcome="matched",via_skill=0)
    traffic={"task_daily":[signal("new-case","candidate","task_qa_top",5),
                           signal("new-case","verified","task_qa_mcp",2),
                           signal("new-case","crawler","task_qa_page",18),
                           signal("new-case","browser","task_qa_api",14),
                           signal("new-case","candidate","case_read",3),
                           signal("sql-exclude","candidate","task_qa_page",7)]}
    days={"2026-12-"+str(d):{"task_qa_agent_reads":9} for d in range(19,27)}
    ops.advance(state,tmp_path,date(2026,12,21),days,traffic)
    ops.add(state,tmp_path,w)
    entry=state[w["id"]]
    assert entry["observed"]=={"2026-12-20":2}
    assert state["task-qa-1218"]["observed"]["2026-12-20"]==7
    assert ops.batch_summary(entry)["topics"]=={"new-case":{"top":5,"details":2,"samples":3}}
    assert len(ops.advance(state,tmp_path,date(2026,12,27),days,traffic))==2
    report=(tmp_path/(w["id"]+".md")).read_text()
    assert "合计 2" in report and "展示 5" in report and "样例 3" in report
    assert not state
    with pytest.raises(ValueError):
        ops.add(state,tmp_path,w)
