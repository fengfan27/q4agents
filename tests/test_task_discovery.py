"""Task sentences are recorded after the public search experiment, for regression testing only."""
import json
from datetime import date
from bs4 import BeautifulSoup
import core
import regressions
from tests.test_mcp import ACCEPT, call
from tests.test_production import remote
from tests.test_task_library import publish
from tests.test_traffic import stats
from tools import ops_monitor

QUERIES = {
    "SQLite NOT IN subquery null drops all records exclude refunded orders":"sql-exclude",
    "python email multipart alternative extract body without attachments duplicate plain text html":"mail-body",
    "Python csv DictReader duplicate header names missing first value detect before import":"csv-shape",
    "requests response.json DELETE 204 JSONDecodeError expecting value how handle successful empty response":"empty-response",
    "ics 全天事件 结束日期 少一天 DTEND 如何设置":"ics-end",
    "不同渠道转化率 总体转化率 分母不同 加权平均 计算":"pooled-rate",
    "LLM output JSON code fence triple backticks inside value parsing fails Python example":"json-output",
    "SQL sum order total duplicates after join line items why sum distinct wrong same price":"reconcile",
    "Excel date serial 1904 1900 system four year offset workbook convert dates":None,
    "scanned two column PDF OCR reading order text interleaved columns Python":None,
}


def test_task_sentence_search_and_pagination(remote):
    client,_ = remote
    publish(client)
    for query,slug in QUERIES.items():
        lang = "en" if query.isascii() else "zh-CN"
        params = dict(query=query,lang=lang,limit=3)
        api = client.get("/v1/search",params=params).json()
        mcp = call(client,"search",params)
        home = client.get("/",params=dict(params,format="json")).json()["data"]
        ids = [row["question_id"] for row in api["items"]]
        assert ids == [row["question_id"] for row in home["items"]]
        assert ids == [row["question_id"] for row in mcp["items"]]
        if slug:
            assert ids[0]=="ask_"+slug
        else:
            assert not ids and api["result"]==mcp["result"]=="no_match"
    query=dict(q="JSON",limit=1,lang="en",format="json")
    r=client.get("/",params=query)
    assert "noindex" in r.headers["x-robots-tag"]
    page=r.json()["data"]
    assert page["next_cursor"]
    second=client.get("/",params=dict(query,cursor=page["next_cursor"])).json()["data"]
    assert second["items"][0]["question_id"]!=page["items"][0]["question_id"]
    assert client.get("/",params=dict(query,q="x"*201)).status_code==400
    assert client.get("/",params=dict(query,status="broken")).status_code==400


def test_stable_catalog_links_and_short_answer(remote):
    client,_ = remote
    def catalog():
        return BeautifulSoup(client.get("/regressions?format=html").text,"html.parser")
    assert not catalog().find("a",href="/questions/ask_reconcile")
    publish(client)
    doc=catalog()
    for key in set(QUERIES.values())-{None}:
        for lang in ("en","zh-CN"):
            path="/questions/ask_"+key+"?lang="+lang
            assert doc.find("a",href=path.split("?")[0] if lang=="en" else path)
            content=BeautifulSoup(client.get(path+"&format=html").text,"html.parser")
            answer=client.get("/v1"+path).json()["answers"][0]
            lead=answer["body"].splitlines()[0]
            assert content.find("main").find("p").get_text().startswith(lead)
            assert content.find(id=answer["answer_id"])
            assert content.find("meta",attrs={"name":"description"})["content"].startswith(lead[:60])


def test_isolated_read_only_suite_service(remote):
    client,_ = remote
    path=regressions.SUITE_PATH
    def rpc(method,params,**headers):
        msg={"jsonrpc":"2.0","id":2,"method":method,"params":params}
        return client.post(path,json=msg,headers={**ACCEPT,**headers}).json()
    def build(args,**headers):
        return rpc("tools/call",{"name":"build_regression_suite","arguments":args},**headers)["result"]
    manifest=client.get("/regression-server.json").json()
    assert manifest["remotes"]==[{"type":"streamable-http","url":core.BASE_URL+path}]
    init=rpc("initialize",{"protocolVersion":"2025-11-25","clientInfo":{"name":"test","version":"1"},"capabilities":{}})
    assert init["result"]["serverInfo"]["version"]==manifest["version"]
    tools=rpc("tools/list",{})["result"]["tools"]
    assert [t["name"] for t in tools]==list(regressions.SUITE_TOOLS)
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    assert client.get(path).status_code==405
    assert "error" in rpc("tools/call",{"name":"ask_question","arguments":{}})
    cases=rpc("tools/call",{"name":"list_test_suites","arguments":{}})["result"]["structuredContent"]
    assert set(cases["suites"])==set(regressions.SUITES)
    for args in ({},{"suite":"private-text"},{"case_ids":["csv","csv"]},{"case_ids":[]},
                 {"case_ids":["csv"],"suite":"csv-to-sql"},{"suite":"calendar","secret":"private-text"}):
        assert build(args)["isError"]
    publish(client)
    for label,keys in regressions.SUITES.items():
        data=build({"suite":label})["structuredContent"]
        assert [x["case_id"] for x in data["cases"]]==list(keys)
        for k,row in zip(keys,data["cases"],strict=True):
            assert [{v:t[v] for v in t if v!="id"} for t in row["tests"]]==regressions.card(k)["tests"]
        assert len({t["id"] for row in data["cases"] for t in row["tests"]})==data["test_count"]
    custom=build({"case_ids":["reconcile","sql-exclude"]},DNT="1")["structuredContent"]
    assert all("/questions/ask_" in r["question_url"] for r in custom["cases"])
    rows=stats(client)["task_daily"]
    assert "private-text" not in json.dumps(rows)
    assert sum(r["requests"] for r in rows if r["event"]=="build_regression_suite"
               and r["outcome"]=="matched")==len(regressions.SUITES)


def test_count_returned_suites_separately():
    def event(kind, outcome):
        return dict(day="2027-01-01",kind=kind,event="build_regression_suite",outcome=outcome,requests=1,via_skill=0)
    traffic=dict(started_at="2026-12-01",tasks_since="2026-12-01",updated_at="2027-01-03",
                 daily=[{"label":"2027-01-01"}],task_daily=[event("probe","matched"),
                       event("candidate","error"),event("candidate","matched")])
    day=ops_monitor.snapshots(traffic,{},date(2027,1,3))["2027-01-01"]
    assert (day["suite_reads"],day["task_errors"],day["mcp_data"],day["robot_requests"])==(1,1,1,1)
