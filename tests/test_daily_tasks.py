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


def test_append_to_existing_day_is_atomic_and_idempotent(remote, monkeypatch):
    client,state=remote
    day="2026-12-22"
    extra=library.ADDITIONS[day]
    base=tuple(slug for slug in library.BATCHES[day] if slug not in extra)
    def post():
        return client.post(PATH,headers=AUTH,json={"batch":day})
    client.post("/admin/api/publish-collection",headers=AUTH,json={}).raise_for_status()
    with monkeypatch.context() as m:
        m.delitem(library.ADDITIONS,day)
        m.setitem(library.BATCHES,day,base)
        assert post().json()["questions"]==len(base)
    old=client.get("/v1/questions/ask_"+base[0]).json()
    state["fail_commit"]=True
    assert post().status_code==503
    state["fail_commit"]=False
    assert client.get("/v1/questions/ask_"+extra[0]).status_code==404
    added=post().json()
    assert added["questions"]==added["answers"]==len(extra)
    assert client.get("/v1/questions/ask_"+base[0]).json()==old
    assert post().json()=={"published":False}


def test_same_day_additions_share_one_unchanged_observation(tmp_path,monkeypatch):
    day="2026-12-22"
    today=date.fromisoformat(day)
    state={}
    with monkeypatch.context() as m:
        m.setitem(library.BATCHES,day,library.BATCHES[day][:3])
        item=ops.batch_item(day,"abc1234",day)
        ops.add(state,tmp_path,item)
    final=ops.batch_item(day,"def5678",day)
    with pytest.raises(ValueError):
        ops.register_batch(state,tmp_path,final,date(2026,12,23))
    for _ in range(2):
        ops.register_batch(state,tmp_path,final,today)
    w,=state.values()
    assert w["initial_sha"]=="abc1234" and w["sha"]=="def5678"
    assert w["start"]=="2026-12-23" and w["end"]=="2026-12-29"
    assert ops.batch_summary(w)["details_per_question_day"] is None
    with pytest.raises(ValueError):
        ops.register_batch(state,tmp_path,dict(final,sha="fffffff"),today)
    signals=[dict(day=w["start"],subject=slug,kind="candidate",event="task_qa_api",requests=1)
             for slug in library.BATCHES[day]]
    ops.advance(state,tmp_path,date(2026,12,24),{w["start"]:{"task_qa_agent_reads":12}},{"task_daily":signals})
    assert ops.batch_summary(w)["details_per_question_day"]==1
    assert ops.batch_summary(w)["question_days"]==12


def test_expanded_task_routing_and_near_misses(remote):
    import regressions
    client,_=remote
    publish(client)
    positive={
        "SQL running balance when the same day appears twice":"running-total",
        "SQLite integer division truncates to zero instead of a decimal":"integer-ratio",
        "Excel 第 703 列的列字母是什么":"sheet-column",
        "NETWORKDAYS 遇到节假日如何计算工作日":"workdays",
        "Python ISO 8601 week year on December 31":"iso-week",
        "urllib why is a literal plus lost in a path":"form-plus",
        "Python ElementTree findall with xmlns prefix":"xml-namespace",
        "Python stream UTF8 decoding split characters":"utf8-stream",
        "re.findall with two groups need the whole match":"regex-groups",
    }
    for query,slug in positive.items():
        assert regressions.matches(query)==[slug],query
        args=dict(query=query,lang="en" if query.isascii() else "zh-CN",limit=1)
        for data in (client.get("/v1/search",params=args).json(),
                     client.get("/",params=dict(args,format="json")).json()["data"],
                     call(client,"search",args)):
            assert data["items"][0]["question_id"]=="ask_"+slug,query
    for q in (
        "SQL rolling running sum same date last 3 rows","SQL average by day",
        "SQLite integer division exact decimal","Python integer division gives zero",
        "Excel column letters to number","Excel zero-based column index to letter",
        "Excel NETWORKDAYS.INTL custom weekend workdays","Excel 工作日 NETWORKDAYS 调休补班",
        "Python ISO week year fiscal calendar", "Python fromisocalendar ISO week year",
        "Python quote_plus URL encoding path spaces","Python unquote_plus double decode path",
        "ElementTree findall nested XML namespace descendants","BeautifulSoup XML default namespace",
        "Python incremental UTF-16 stream decoder","Python UTF-8 chunk encoding detection decode",
        "Python regex findall named groups full match","ElementTree findall groups XML"):
        assert not regressions.matches(q),q


def test_featured_links_avoid_duplicates_and_filtered_results(remote):
    from bs4 import BeautifulSoup
    client,_=remote
    publish(client)
    for lang in ("en","zh-CN"):
        for query in ("","?status=unanswered","?query=no-such-task-xyz"):
            page=client.get("/"+query+("&" if query else "?")+"lang="+lang,headers={"Accept":"text/html"})
            links=[a["href"].split("?")[0] for a in BeautifulSoup(page.text,"html.parser").select("a[href]")]
            for slug in ("sql-exclude","json-lines","excel-id","calendar-gap"):
                assert links.count("/questions/ask_"+slug)==int(not query)
