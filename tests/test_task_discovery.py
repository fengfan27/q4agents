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
    "Excel date serial 1904 1900 system four year offset workbook convert dates":"excel-date",
    "Excel XLOOKUP formula":None,
    "Python zip compress files":None,
    "JSON cursor pagination":None,
    "JSON Pointer CSS cursor color":None,
    "CSV sorting":None,
    "scanned two column PDF OCR reading order text interleaved columns Python":"ocr-columns",
    "NFC payment card reader":None,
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
    ids={row["question_id"] for row in client.get("/v1/search",params={"query":"JSON","limit":50}).json()["items"]}
    assert {"ask_json-pointer","ask_json-output","ask_json-lines"} <= ids
    assert ids.isdisjoint({"ask_calendar-gap","ask_excel-date","ask_zip-length"})
    for label in ("JSON fixtures","测试数据"):
        downloads=client.get("/v1/search",params={"query":label,"limit":50}).json()["items"]
        assert any(r["question_id"]=="ask_excel-date" and r["case_url"] for r in downloads)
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


def test_read_only_argument_recovery(remote):
    from jsonschema import Draft202012Validator
    from tests.test_mcp import rpc
    client,_ = remote
    schemas={t["name"]:t["inputSchema"] for t in rpc(client,"tools/list",{})["tools"]}
    for name in set(regressions.TASKS)-{"check_solution_updates"}:
        check=Draft202012Validator(schemas[name]).is_valid
        assert check({"query":"CSV 重复列"}) and check({"case_id":"csv"})
        for args in ({},{"query":"  "},{"query":"private-text","case_id":"csv"}):
            assert not check(args)
            err=call(client,name,args,error="invalid_arguments")
            assert "case_id" in err["message"] and "private-text" not in str(err)
    for name,field in (("search","query"),("get_question","question_id"),("check_solution_updates","known_version"),
                       ("list_unanswered","limit")):
        err=call(client,name,{"wrong":"private-text"},error="invalid_arguments")
        assert field in err["message"]
        assert all(t not in str(err) for t in ("private-text","confirm_public","idempotency_key"))


def test_suite_by_symptom_and_selection_errors(remote):
    client,_ = remote
    publish(client)
    def invoke(args):
        msg={"jsonrpc":"2.0","id":3,"method":"tools/call",
             "params":{"name":"build_regression_suite","arguments":args}}
        return client.post(regressions.SUITE_PATH,json=msg,headers=ACCEPT).json()["result"]
    for args,reason in (({},"selection"),({"case_ids":["csv","csv"]},"case_ids"),({"suite":"csv"},"suite"),
                        ({"query":" "},"query"),({"query":"x"*201},"query"),
                        ({"query":"private-text","suite":"calendar"},"selection")):
        r=invoke(args)
        assert r["isError"] and r["structuredContent"]["reason"]==reason
        assert "private-text" not in str(r)
    cases = (("CSV 重复列","csv-shape"),("csv-shape","csv-shape"),("ask_csv-shape","csv-shape"),
             ("SQLite NOT IN NULL","sql-exclude"),
             ("Excel 日期 1904","excel-date"),("JSON Pointer escaped slash","json-pointer"),
             ("zip strict different lengths","zip-length"))
    for query,slug in cases:
        data=invoke({"query":query})["structuredContent"]
        assert data["suite"]=="query" and data["test_count"]>=3
        assert data["cases"]==invoke({"case_ids":[slug]})["structuredContent"]["cases"]
    for query in ("CSV sorting","Python zip compress files","Excel XLOOKUP formula","private-text",
                  "zip file checksum mismatch","ZIP code mismatch","Python zip archive strict",
                  "邮编 ZIP code 长度不对","Excel 1900 date leap year bug","JSON pointer CSS cursor color"):
        data=invoke({"query":query})["structuredContent"]
        assert data["result"]=="no_match" and "cases" not in data
        items=client.get("/v1/search",params={"query":query}).json()["items"]
        assert not {r["question_id"] for r in items} & {"ask_zip-length","ask_excel-date","ask_json-pointer"}
    data=invoke({"query":"CSV duplicate header and SQLite NOT IN NULL"})["structuredContent"]
    assert data["result"]=="candidates" and "cases" not in data
    assert {x["case_id"] for x in data["items"]}=={"csv-shape","sql-exclude"}
    rows=stats(client)["task_daily"]
    assert "private-text" not in json.dumps(rows)
    assert sum(r["requests"] for r in rows if r["subject"].startswith("query:"))==len(cases)


def test_suite_query_read_is_a_subset_and_attributed_once():
    day="2027-01-01"
    def event(kind,subject,outcome="matched"):
        return dict(day=day,kind=kind,event="build_regression_suite",subject=subject,
                    outcome=outcome,requests=1,via_skill=0)
    traffic=dict(started_at="2026-12-01",tasks_since="2026-12-01",updated_at="2027-01-03",
                 daily=[{"label":day}],task_daily=[event("candidate","query:excel-date"),
                 event("verified","query:csv"),event("candidate","custom"),event("crawler","query:excel-date"),
                 event("candidate","topic-sheets","no_match"),event("candidate","","candidates")])
    metrics=ops_monitor.snapshots(traffic,{},date(2027,1,3))[day]
    assert (metrics["suite_query_reads"],metrics["suite_reads"],metrics["mcp_data"])==(2,3,3)
    signals=ops_monitor.batch_activity(traffic,dict(batch="2026-12-19",start=day,end=day))
    assert signals[day]=={"samples":1,"topic/excel-date/samples":1}


def test_only_match_supported_sql_operations(remote):
    client,_ = remote
    publish(client)
    for q in ("SQLite COUNT ignores NULL rows","SQL count per group including NULL"):
        assert regressions.matches(q)==["sql-count"]
        assert call(client,"search",{"query":q})["items"][0]["question_id"]=="ask_sql-count"
    for q in ("SQLite WHERE field = NULL returns no rows","SQLite 查询字段为空值 如何用 IS NULL","isnull sqlite"):
        assert regressions.matches(q)==["null-filter"]
        assert call(client,"search",{"query":q})["items"][0]["question_id"]=="ask_null-filter"
    assert regressions.matches("SQLite ORDER BY NULLS LAST")==["null-last"]
    assert call(client,"search",{"query":"SQLite ORDER BY NULLS LAST"})["items"][0]["question_id"]=="ask_null-last"
    for q in ("SQLite ORDER BY NULLS FIRST","SQLite UPDATE field = NULL",
              "join strings in order Python","扫描 PDF 三栏 OCR 阅读顺序","PDF OCR page rotation",
              "JSON import regression tests for JSON5","private-example-text"):
        assert not regressions.matches(q), q
        assert call(client,"search",{"query":q})["result"]=="no_match", q
    q="Python urljoin order endpoint dropped path"
    assert "reconcile" not in regressions.matches(q)
    assert call(client,"search",{"query":q})["items"][0]["question_id"]=="ask_relative-url"
    for q in ("SQLite UPSERT NULL keep existing value","SQLite ON CONFLICT DO UPDATE COALESCE NULL"):
        assert regressions.matches(q)==["sqlite-null"]
        reply=call(client,"search",{"query":q})
        assert reply["result"]=="guide" and "/sqlite-null" in reply["guides"][0]["url"]


def test_workflow_requests_and_private_error_categories(remote,monkeypatch):
    client,_ = remote
    publish(client)
    def build(**args):
        msg={"jsonrpc":"2.0","id":7,"method":"tools/call",
             "params":{"name":"build_regression_suite","arguments":args}}
        return client.post(regressions.SUITE_PATH,json=msg,headers=ACCEPT).json()["result"]["structuredContent"]

    assert set(regressions.WORKFLOWS)==set(regressions.SUITES)
    for q,label in (("CSV to SQL regression tests","csv-to-sql"),("JSON import test cases","json-import"),
                    ("SQL reporting edge cases","sql-reporting"),("API 同步回归测试","api-sync"),
                    ("日历测试用例","calendar"),("Regression tests for CSV import to SQL","csv-to-sql"),
                    ("SQL 报表边界用例","sql-reporting"),("test cases for API sync","api-sync"),
                    ("Edge cases for JSON ingestion","json-import"),("ＣＳＶ 导入 SQL 测试套件","csv-to-sql"),
                    ("calendar regression tests","calendar"),("API synchronisation tests","api-sync")):
        assert build(query=q)==build(suite=label), q
    for q in ("calendar color export","API sync custom OAuth flow","SQL reporting and calendar tests",
              "calendar","secret-data","JSON import regression tests for JSON5"):
        d=build(query=q)
        assert d["result"]=="no_match" and "cases" not in d and set(d["suites"])==set(regressions.SUITES)
    assert build(suite="secret-data")["code"]=="invalid_arguments"
    def broken(*args):
        raise ValueError("secret-data")
    monkeypatch.setattr(regressions,"test_suite",broken)
    assert build(suite="calendar")["code"]=="temporarily_unavailable"
    rows=stats(client)["task_daily"]
    assert "secret-data" not in json.dumps(rows)
    assert {r["subject"] for r in rows if r["outcome"]=="error"}=={"invalid-suite","server-error"}
    assert sum(r["requests"] for r in rows if r["subject"].startswith("workflow:"))==12


def test_aggregate_and_adjacent_tasks_do_not_leak(remote):
    client,_=remote
    publish(client)
    for phrase in ("SQL SUM per group by month", "SQLite average per group",
                   "SQL max amount per group", "SQL count distinct per group",
                   "SQL sum by group per group","SQL 每组平均值", "Excel COUNT NULL rows",
                   "Python json.dumps allow_nan","Python rstrip whitespace"):
        assert not regressions.matches(phrase), phrase
        assert not call(client,"search",{"query":phrase})["items"], phrase
    for phrase in ("SQL latest payment per group", "SQL 每组最新记录"):
        assert regressions.matches(phrase)==["sql-latest"]


def test_suite_multiple_symptoms_and_safe_recovery(remote):
    from jsonschema import Draft202012Validator
    from forum_mcp import SUITE_TOOLS
    client,_=remote
    schemas={t.name:Draft202012Validator(t.input_schema) for t in SUITE_TOOLS}

    def build(**args):
        msg={"jsonrpc":"2.0","id":7,"method":"tools/call",
             "params":{"name":"build_regression_suite","arguments":args}}
        return client.post(regressions.SUITE_PATH,json=msg,headers=ACCEPT).json()["result"]

    terms=["CSV duplicate header","SQLite NOT IN NULL","CSV 表头重复"]
    result=build(queries=terms)["structuredContent"]
    assert result["case_ids_by_query"]==["csv-shape","sql-exclude","csv-shape"]
    assert result["cases"]==build(case_ids=["csv-shape","sql-exclude"])["structuredContent"]["cases"]
    assert result["test_count"]==sum(len(r["tests"]) for r in result["cases"])
    assert len(build(queries=terms[:2]*4)["structuredContent"]["cases"])==2
    ambiguous="CSV duplicate header and SQLite NOT IN NULL"
    for more,expected in [([ambiguous],"candidates"),(["secret-input"],"no_match"),
                          ([ambiguous,"secret-input"],"no_match"),(["API sync regression tests"],"no_match")]:
        data=build(queries=terms[:1]+more)["structuredContent"]
        assert data["result"]==expected and "cases" not in data and "secret-input" not in str(data)
        assert [issue["index"] for issue in data["issues"]]==list(range(1,1+len(more)))
    for args in ({},{"case_id":"csv"},{"suite":"sql-count"},{"case_ids":"csv"},
                 {"case_ids":[]},{"case_ids":["secret-input"]},{"suite":"calendar","query":"secret-input"},
                 {"queries":["secret-input"]},{"queries":terms*3},{"queries":["a"," "]},
                 {"queries":terms,"case_ids":["csv"]},{"queries":[1,2]},{"queries":["a","x"*201]}):
        r=build(**args)
        assert r["isError"] and "secret-input" not in str(r)
        nxt=r["structuredContent"]["next_call"]
        assert schemas[nxt["name"]].is_valid(nxt["arguments"])
        if args in ({"case_id":"csv"},{"suite":"sql-count"},{"case_ids":"csv"}):
            assert nxt=={"name":"build_regression_suite","arguments":{"case_ids":[next(iter(args.values()))]}}
        else:
            assert nxt=={"name":"list_test_suites","arguments":{}}
    rows=stats(client)["task_daily"]
    assert "secret-input" not in json.dumps(rows)
    assert sum(r["requests"] for r in rows if r["subject"]=="queries" and r["outcome"]=="matched")==2
    assert {"invalid-missing","invalid-multiple","invalid-field","invalid-queries"} <= {r["subject"] for r in rows}


def test_scoped_catalog_previews_and_safe_handoffs(remote):
    from forum_mcp import SUITE_TOOLS
    from jsonschema import Draft202012Validator
    client,_ = remote
    schema = Draft202012Validator(SUITE_TOOLS[0].input_schema)

    def invoke(args, name="list_test_suites"):
        msg = {"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":name,"arguments":args}}
        return client.post(regressions.SUITE_PATH,json=msg,headers=ACCEPT).json()["result"]["structuredContent"]

    catalog = invoke({})
    assert set(catalog)=={"suites","cases","choices"}
    assert [c["id"] for c in catalog["cases"]]==list(regressions.LATEST)
    for key, queries in (("csv-shape",["CSV duplicate headers","CSV 表头重复","ask_csv-shape"]),
                         ("sql-exclude",["SQLite NOT IN NULL","sql-exclude"]),
                         ("mail-body",["Python email MIME attachment plain text"])):
        for query in queries:
            args = {"query":query}
            assert schema.is_valid(args)
            data = invoke(args)
            assert data["result"]=="preview" and [c["id"] for c in data["cases"]]==[key]
            choice, = data["choices"]
            assert choice["call"]=={"name":"build_regression_suite","arguments":{"case_ids":[key]}}
            case, = invoke(choice["call"]["arguments"],choice["call"]["name"])["cases"]
            assert choice["preview"]["scope"]==case["scope"]
            assert choice["preview"]["test"]==case["tests"][0]
    for choice in catalog["choices"]:
        assert invoke({"query":choice["label"]})["choices"]==[choice]
    assert invoke({"query":"SQL reporting edge cases"})["choices"]==invoke({"query":"sql-reporting"})["choices"]
    ambiguous=invoke({"query":"CSV duplicate header and SQLite NOT IN NULL"})
    assert ambiguous["result"]=="candidates" and not ambiguous["choices"]
    assert len(ambiguous["cases"])==2 and all(c["scope"] for c in ambiguous["cases"])
    assert invoke({"query":"private-text"})=={"result":"no_match","cases":[],"choices":[],"suites":{}}
    for args in ({"query":" "},{"query":None},{"query":"x"*201},{"query":"csv","other":"private-text"}):
        assert not schema.is_valid(args)
        result=invoke(args)
        assert result["code"]=="invalid_arguments" and "private-text" not in str(result)
    rows=stats(client)["task_daily"]
    assert "private-text" not in str(rows)
    assert not any(r["subject"].startswith("query:") for r in rows)
    catalog_rows = [r for r in rows if r["event"]=="list_test_suites"]
    assert {r["outcome"] for r in catalog_rows}=={"listed","preview","no_match","candidates","error"}
    assert {r["subject"] for r in catalog_rows if r["outcome"]=="no_match"}=={"topic-other"}
    assert {r["subject"] for r in catalog_rows if r["outcome"]=="preview"}=={
        "case:csv-shape","case:sql-exclude","case:mail-body",*("suite:"+s for s in regressions.SUITES)}
    doc=BeautifulSoup(client.get("/regressions?format=html").text,"html.parser")
    snippets=[c.get_text() for c in doc.find_all("code")]
    examples=[(k,json.loads(snippets[i+1])) for i,k in enumerate(snippets) if k in regressions.SUITE_TOOLS]
    assert len(examples)==3
    assert [invoke(args,k).get("result","ok") for k,args in examples]==["ok","preview","ok"]


def test_filtered_previews_are_not_downloads_or_historical_zeros():
    labels=["2026-12-28","2026-12-29"]
    def entry(kind,outcome):
        return dict(day=labels[1],kind=kind,event="list_test_suites",outcome=outcome,requests=1,via_skill=0)
    traffic=dict(started_at="2026-12-01",tasks_since="2026-12-01",updated_at="2026-12-30",
                 daily=[dict(label=day) for day in labels],
                 task_daily=[entry(k,"preview") for k in ("browser","unknown","candidate","verified","crawler","probe")]
                            +[entry("candidate",o) for o in ("listed","no_match","candidates","error")])
    days=ops_monitor.snapshots(traffic,{},date(2026,12,30))
    assert "catalog_previews" not in days[labels[0]]
    day=days[labels[1]]
    assert (day["catalog_previews"],day["mcp_data"],day["task_qa_reads"],day["suite_reads"])==(2,0,0,0)
    assert (day["task_calls"],day["task_errors"],day["no_match"])==(8,1,1)


def test_read_task_citations_without_fetching_urls(remote):
    import forum_mcp
    client,_ = remote
    publish(client)
    qid = "ask_sql-exclude"
    url = core.BASE_URL+"/questions/"+qid
    zh = url+"?lang=zh-CN#"+qid+"_0"
    assert forum_mcp.VALIDATORS["get_question"].is_valid({"question_id":zh})
    assert not forum_mcp.VALIDATORS["answer_question"].is_valid(
        {"question_id":zh,"body":"This is a sufficiently long test answer.","confirm_public":True})
    en_title = call(client,"get_question",{"question_id":qid,"lang":"en"})["question"]["title"]
    for ref,extra,is_en in [(url,{},True),(zh,{},False),(zh,{"lang":"en"},True)]:
        item = call(client,"get_question",dict(question_id=ref,**extra))["question"]
        assert item["question_id"]==qid and (item["title"]==en_title)==is_en
    for name in ("find_regression_case","find_counterexample","find_verified_solution"):
        assert call(client,name,{"query":zh})["case_id"]=="sql-exclude"

    def suite(name,args):
        msg = {"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":name,"arguments":args}}
        return client.post(regressions.SUITE_PATH,json=msg,headers=ACCEPT).json()["result"]["structuredContent"]

    assert suite("list_test_suites",{"query":zh})["result"]=="preview"
    build = "build_regression_suite"
    assert suite(build,{"query":url})["cases"][0]["case_id"]=="sql-exclude"
    assert suite(build,{"queries":[url,zh,"ask_csv-shape"]})["case_ids_by_query"]==["sql-exclude","sql-exclude","csv-shape"]
    for bad in (url+"?secret-input=1",url+"#ask_csv-shape_0",url+"-missing",url+"?lang=fr",
                url.replace(core.BASE_URL,"https://example.org"),url+"/../ask_csv-shape"):
        result = call(client,"get_question",{"question_id":bad},error="invalid_arguments")
        assert bad not in str(result)
        assert call(client,"find_regression_case",{"query":bad})["result"]=="no_match"
        assert "cases" not in suite(build,{"queries":[url,bad]})
    rows = stats(client)["task_daily"]
    assert "secret-input" not in str(rows)
    assert sum(r["requests"] for r in rows if r["event"]=="task_qa_mcp")==4
    assert sum(r["requests"] for r in rows if r["event"]=="task_link_read")==8


def test_current_search_referrer_is_separate_from_visit_source(remote):
    client,_ = remote
    publish(client)
    uri = "/questions/ask_sql-exclude"
    def page(host="",tail="",**extra):
        headers = {"User-Agent":"Mozilla/5.0","Accept":"text/html",**extra}
        if host:
            headers["Referer"]="https://"+host+"/?q=secret-input"
        assert client.get(uri+tail,headers=headers).status_code==200
    client.cookies.clear()
    page("www.google.com")
    page("q4agents.com")
    client.cookies.clear()
    page(tail="?utm_source=google")
    client.cookies.clear()
    page()
    page("www.bing.com")
    page("www.google.com",DNT="1")
    page("www.google.com",**{"Sec-GPC":"1"})
    page("www.google.com",**{"User-Agent":"Googlebot"})
    rows = stats(client)["task_daily"]
    assert "secret-input" not in str(rows)
    assert sorted((r["source"],r["requests"]) for r in rows if r["event"]=="task_search_referrer")==[("Bing",1),("Google",1)]
    assert sum(r["requests"] for r in rows if r["event"]=="task_qa_page" and r["kind"]!="crawler")==5
    links = [dict(day="2026-12-31",event="task_link_read",outcome="read",kind=k,requests=1,subject="get_question",via_skill=0)
             for k in ("candidate","verified","browser","crawler")]
    payload = dict(started_at="2026-12-01T00:00:00Z",tasks_since="2026-12-18T00:00:00Z",
                   updated_at="2027-01-01T12:00:00Z",daily=[{"label":"2026-12-30"},{"label":"2026-12-31"}],
                   task_daily=[dict(r,day="2026-12-31") for r in rows]+links)
    days = ops_monitor.snapshots(payload,{},date(2027,1,1))
    assert "task_link_reads" not in days["2026-12-30"]
    day = days["2026-12-31"]
    assert day["search_referrer_reads"]==day["task_link_reads"]==2 and day["task_qa_reads"]==5


def test_search_handoff_and_editorial_answer_ids(remote):
    client,_ = remote
    publish(client)
    for lang,query in (("zh-CN","CSV 表头重复"),("en","CSV duplicate headers")):
        hit = call(client,"search",{"query":query,"lang":lang,"limit":1})["items"][0]
        read = hit["read_call"]
        assert read=={"name":"get_question","arguments":{"question_id":"ask_csv-shape","lang":lang}}
        original = call(client,read["name"],read["arguments"])
        assert original["question"]["title"]==hit["title"]
        assert original["answers"][0]["citation_url"]==hit["citation_url"]
        assert call(client,"get_question",{"question_id":hit["answer_id"],"lang":lang})==original
        assert call(client,"get_question",{"question_id":hit["answer_id"],"offset":5})["answers"]==[]
    for bad in ("ask_csv-shape_1","ask_csv-shape_0_0","ask_private-text_0","ask_missing_0"):
        reply = call(client,"get_question",{"question_id":bad},error="question_not_found")
        assert "read_call" in reply["message"] and bad not in str(reply)
    rows = stats(client)["task_daily"]
    assert "private-text" not in str(rows)
    assert sum(r["requests"] for r in rows if r["event"]=="task_qa_mcp")==4
    assert sum(r["requests"] for r in rows if r["event"]=="mcp_failure" and r["outcome"]=="question-not-found")==4
    assert not any(r["event"]=="task_link_read" for r in rows)
    day = "2026-12-31"
    data = dict(started_at="2026-12-01",tasks_since="2026-12-18",updated_at="2027-01-01",
                daily=[{"label":day}],task_daily=[dict(r,day=day) for r in rows])
    snapshot = ops_monitor.snapshots(data,{},date(2027,1,1))[day]
    assert snapshot["task_mcp_details"]==snapshot["task_qa_agent_reads"]==4
