"""Use only checked-in fixtures. Never execute text retrieved from the site."""
from datetime import date
import json
import re
import subprocess
import sys

import pytest
from bs4 import BeautifulSoup
from markdown_it import MarkdownIt

import core
import localization
import regressions
import task_library as library
from fixtures import task_solutions as solutions
from tests.test_mcp import call
from tests.test_production import remote
from tests.test_traffic import stats
from tools import ops_monitor

QUERIES = json.loads((core.ROOT/"tests/fixtures/agent_queries.json").read_text())
QUERIES.update({key:row["queries"] for key,row in library.TASKS.items() if "queries" in row})
PATH = "/admin/api/publish-tasks"
AUTH = {"authorization":"Bearer "+core.ADMIN_KEY}


def publish(client):
    client.post("/admin/api/publish-collection",headers=AUTH,json={}).raise_for_status()
    for batch,slugs in library.BATCHES.items():
        r=client.post(PATH,headers=AUTH,json={"batch":batch})
        r.raise_for_status()
        result=r.json()
        assert result["published"] and result["answers"]==result["questions"]==len(slugs)
        assert client.post(PATH,headers=AUTH,json={"batch":batch}).json()=={"published":False}


@pytest.mark.parametrize("slug",library.TASKS)
def test_published_reference_program_and_json(slug):
    row=library.TASKS[slug]
    assert row["source"].startswith("https://")
    samples=regressions.card(slug)["tests"]
    assert len(samples)>=3
    for test in samples:
        # Check identical JSON value and type (False must not compare equal to 0).
        got=library.implementation(slug)(json.loads(json.dumps(test["input"])))
        assert json.dumps(got,sort_keys=True,allow_nan=False)==json.dumps(test["expect"],sort_keys=True)
    def snippet(edition):
        return re.search(r"\x60{3}python\n(.*?)\x60{3}",edition[slug]["answers"][0],re.S)[1]
    assert snippet(library.ZH)==snippet(library.EN)
    # Only run our repository's authored reference, in a new isolated interpreter.
    subprocess.run([sys.executable,"-I","-B","-c",snippet(library.ZH)],check=True,timeout=5)


def test_extra_boundaries():
    # Exercise the proposed Markdown serialization against a separate parser.
    parser=MarkdownIt().enable("table")
    for name in ("A|B","a\\|b","part\ncode"):
        cell=solutions.markdown_table(name)
        rows=BeautifulSoup(parser.render("|ID|name|\n|---|---|\n|1|"+cell+"|\n"),"html.parser")
        assert [td.get_text() for td in rows.select("td")]==["1",name.replace("\n"," ")]
    assert solutions.calendar_gap([0,100,[[70,95],[1,75],[3,5]]])==[[0,1],[95,100]]
    assert solutions.epoch_unit([10**18,"ms"])=="invalid"
    assert solutions.asof([[],55,10]) is None
    assert solutions.json_lines('{}\nnull\n')==["bad_line",2]
    assert solutions.merge_patch([{"a":[1,2]},{"a":[2]}])=={"a":[2]}
    assert solutions.doi_key("doi:10.1000/a?b") is None
    assert solutions.large_id('{"id":-1}')=="invalid"
    assert solutions.pooled_rate([[0,0],[0,10]])=="0"
    assert solutions.retry_after(["Mon, 01 Jun 2026 12:00:00 GMT","2026-06-01T12:00:00+02:00"])==7200


def test_atomic_remote_publication(remote):
    client,state=remote
    assert client.post(PATH,json={}).status_code==401
    assert client.post(PATH,json={},headers=AUTH).status_code==409
    client.post("/admin/api/publish-collection",headers=AUTH,json={}).raise_for_status()
    state["fail_commit"]=True
    assert client.post(PATH,json={},headers=AUTH).status_code==503
    state["fail_commit"]=False
    assert client.get("/v1/questions/ask_sql-exclude").status_code==404
    publish(client)
    assert client.post(PATH,headers=AUTH,json={}).json()=={"published":False}
    assert client.get("/admin/api/outcomes",headers=AUTH).json()["questions"]==0
    for lang,edition in [("zh-CN",library.ZH),("en",library.EN)]:
        guide=client.get("/llms.txt?lang="+lang).text
        sitemap=client.get("/sitemap.xml").text
        for qid,slug in library.IDS.items():
            url="/questions/"+qid+("" if lang=="en" else "?lang="+lang)
            assert url+")" in guide and url+"</loc>" in sitemap
            data=client.get("/v1/questions/"+qid,params={"lang":lang}).json()
            q=data["question"]
            a,=data["answers"]
            assert a["body"]==edition[slug]["answers"][0] and q["title"]==edition[slug]["title"]
            assert q["editorial"] and a["editorial"] and not a["accepted"] and not q["demo"]
            assert q["author_id"]!=a["author_id"]
            core.validate("Question",q)
            core.validate("Answer",a)
    assert "/questions/ask_sql-exclude?lang=fr" not in sitemap
    for lang in localization.LANGUAGES:
        r=client.get("/v1/questions",params={"query":"NOT IN","lang":lang})
        assert "ask_sql-exclude" in [q["question_id"] for q in r.json()["items"]]


def test_search_and_task_routing(remote):
    client,_=remote
    publish(client)
    assert library.TASKS.keys()==QUERIES.keys()
    for slug,queries in QUERIES.items():
        for query in queries:
            lang="en" if query.isascii() else "zh-CN"
            params={"lang":lang,"query":query,"limit":1}
            r=client.get("/v1/search",params=params)
            first=r.json()["items"][0]
            assert first["question_id"]=="ask_"+slug, query
            assert first["case_url"].endswith("/regressions/"+slug)
            assert first["citation_url"].endswith("#ask_"+slug+"_0")
            assert first["editorial"] and not first["accepted"]
            assert regressions.matches(query)==[slug], query
    for query in ("latest price", "unknown brand", "sqlite database locked", "CSV sorting",
                  "HTTP 404", "PDF summary", "new meeting", "NULL", "JSON5 fence"):
        assert not regressions.matches(query)


def test_task_signals_and_discovery(remote):
    client,_=remote
    publish(client)
    arg={"question_id":"ask_sql-exclude","lang":"en"}
    row=call(client,"search",{"query":"SQLite NOT IN NULL","lang":"en"})["items"][0]
    assert row["question_id"]==arg["question_id"]
    detail=call(client,"get_question",arg)
    assert detail["answers"][0]["body"]==library.EN["sql-exclude"]["answers"][0]
    call(client,"get_question",dict(arg,offset=5))
    case=call(client,"find_verified_solution",{"query":"SQLite NOT IN NULL"})
    assert case["result"]=="matched" and case["case_id"]=="sql-exclude"
    assert case["source_url"] in detail["answers"][0]["body"]
    uri="/questions/"+arg["question_id"]
    r=client.get(uri+"?lang=en&format=html",headers={"User-Agent":"Googlebot"})
    doc=BeautifulSoup(r.text,"html.parser")
    assert doc.find(id="ask_sql-exclude_0")
    assert doc.find("a",href=case["source_url"])
    assert doc.find("a",href="/v1/regressions/sql-exclude?version=1")
    assert json.loads(doc.select_one('script[type="application/ld+json"]').string)["mainEntity"]["answerCount"]==1
    client.get("/v1"+uri,headers={"DNT":"1"})
    client.get("/v1"+uri,headers={"User-Agent":"Codex"})
    rows=stats(client)["task_daily"]
    assert sum(r["requests"] for r in rows if r["event"].startswith("task_qa_"))==4
    payload=dict(started_at="2026-12-01T00:00:00Z",tasks_since="2026-12-18T00:00:00Z",
                 updated_at="2026-12-20T12:00:00Z",daily=[{"label":"2026-12-19"}],
                 task_daily=[dict(r,day="2026-12-19") for r in rows])
    day=ops_monitor.snapshots(payload,{},date(2026,12,20))["2026-12-19"]
    assert day["task_qa_reads"]==day["task_qa_agent_reads"]==2 and day["task_qa_top"]==1


def test_workbook_pointer_and_batch_boundaries():
    # One day after the common epoch. Never apply offsets to fractions or flags.
    for system,serial in (("1900",1463),("1904",1)):
        assert solutions.excel_date([system,serial])=="1904-01-02"
    for pair in (["1904",True],["1900",1461],["1904",-1],["1900",1463.5],[1904,1]):
        assert solutions.excel_date(pair)=="invalid"
    lookup=solutions.json_pointer
    assert lookup([{"a/b":{"~1":[None]}},"/a~1b/~01/0"])=={"found":True,"value":None}
    assert lookup([{"00":7},"/00"])=={"found":True,"value":7}
    for pointer in ("/00","/1","/-","/１","/1e2","/9"+"0"*5000,"#/0","0"):
        assert lookup([[99],pointer])=={"found":False}
    assert solutions.zip_length([["x",None],[False,3]])==[["x",False],[None,3]]
    assert solutions.zip_length([[1,2,3],[0,1]])=="invalid"


def test_columns_canonical_equivalence_and_link_boundaries():
    order=solutions.ocr_columns
    assert order([16,[[16,0,10,3,"C"],[0,3,16,3,"B"],[0,0,16,3,"A"]]])==["A","B","C"]
    for row in ([12,2,5,1,"wide"],[0,-1,5,1,"outside"],[0,0,0,2,"empty"],[False,0,5,2,"flag"]):
        assert order([16,[row,[18,0,9,1,"ok"]]])=="review"
    assert solutions.unicode_nfc(["n\u0303","ñ","N","n","Ñ","n "])==["n\u0303","N","n","Ñ","n "]
    assert solutions.unicode_nfc(["ﬀ","ff"])==["ﬀ","ff"]
    base="https://example.org/v3/report/index.html?lang=en"
    assert solutions.relative_url([base,"../summary"])=="https://example.org/v3/summary"
    for ref in ("//example.org/","https://example.org/","",r"one\two"):
        assert solutions.relative_url([base,ref])=="invalid"


@pytest.mark.parametrize("key,other", [
    ("json-media","HTTP Content-Type application/vendor+json charset"),
    ("url-defrag","Python URL keep fragment and remove query"),
    ("path-quote","Python decode a slash inside a URL path segment with unquote"),
    ("json-money","Python JSON dumps Decimal precision"),
    ("empty-sum","SQLite SUM empty rows NULL with GROUP BY"),
    ("concat-null","SQLite group_concat NULL concatenation"),
    ("dense-place","SQLite DENSE_RANK tied scores per group"),
    ("partial-batch","Python pad incomplete batches"),
    ("signed-byte","Python int.from_bytes signed little endian 32-bit"),
    ("even-median","Python weighted median even list"),
])
def test_task_specific_matching(key, other):
    for q in library.TASKS[key]["queries"]:
        assert regressions.matches(q) == [key]
    assert key not in regressions.matches(other)
    assert key in regressions.incompatible_cases(other)


def test_url_operations_do_not_select_opposite_tasks(remote):
    client,_=remote
    publish(client)
    for query,key in (
        ("HTTP Content-Type application/vendor+json charset",None),
        ("HTTP 带 charset 的 vendor+json 该接受吗",None),
        ("Python URL keep fragment and remove query","drop-query"),
        ("Python URL 删除查询参数但保留片段","drop-query"),
        ("Python decode a slash inside a URL path segment with unquote","form-plus"),
        ("Python 路径段 unquote 解码斜杠","form-plus"),
    ):
        expected=["ask_"+key] if key else []
        assert regressions.matches(query)==([key] if key else [])
        args={"query":query, "lang":"en" if query.isascii() else "zh-CN"}
        for data in (client.get("/v1/search",params=args).json(),call(client,"search",args)):
            assert [x["question_id"] for x in data["items"]]==expected,query
    assert library.implementation("form-plus")(["path","a%2Fb+c"])=="a/b+c"


@pytest.mark.parametrize("key,other", [
    ("drop-query","Python remove a specific parameter from URL query and keep fragment"),
    ("decimal-text","Python JSON serialize Decimal as a number without a string"),
    ("accurate-sum","Python math.fsum floating point sum with infinity"),
    ("null-last","SQLite ORDER BY DESC NULLS LAST"),
    ("count-unique","SQLite COUNT DISTINCT NULL per group using GROUP BY"),
    ("lag-delta","SQLite LAG percentage change from previous row"),
    ("mixed-sort","Python sort name descending and score ascending"),
    ("literal-regex","Python re.escape literal regex replacement"),
    ("right-split","Python rsplit last colon in IPv6 URL"),
    ("weekday-iso","Python isoweekday change Sunday 7 to Sunday 0"),
])
def test_scoped_task_search(key,other):
    assert key not in regressions.matches(other)
    assert key in regressions.incompatible_cases(other)


def test_qualified_tasks_do_not_fall_back_to_unrelated_operations(remote):
    client,_=remote
    publish(client)
    for query,key in (
        ("Python remove a specific parameter from URL query and keep fragment","drop-key"),
        ("Python JSON serialize Decimal as a number without a string",None),
        ("Python math.fsum floating point sum with infinity",None),
        ("SQLite LAG percentage change from previous row","lag-percent"),
        ("Python sort name descending and score ascending",None),
        ("Python re.escape literal regex replacement","literal-sub"),
        ("Python rsplit last colon in IPv6 URL",None),
        ("SQLite NTILE buckets keep ties together",None),
        ("SQLite NTILE groups with tied scores",None),
        ("SQLite NTILE 分桶时同分不拆",None),
        ("Python Unicode decimal digits to ASCII accept superscript",None),
        ("Python get only registrable domain from URL hostname and port",None),
        ("SQLite null safe equality compare two columns with join",None),
        ("Python convert fiscal ISO week to date",None),
        ("Python csv.DictWriter ignore extra keys",None),
        ("Python UTF-8 byte length with BOM",None),
        ("Python JSON allow duplicate keys keep all values",None),
        ("Python zero based day of year from date",None),
        ("Python compute page count from items per page and total items","page-ceil"),
        ("SQLite EXISTS return every order row per customer",None),
        ("Python percent decode URL to raw bytes plus as space",None),
        ("Python Counter intersection preserve input order with counts",None),
        ("SQLite ROW_NUMBER limit top rows per category with ties broken","top-per-group"),
    ):
        args={"query":query,"lang":"en"}
        assert regressions.matches(query)==([key] if key else [])
        for data in (client.get("/v1/search",params=args).json(),call(client,"search",args)):
            assert [i["question_id"] for i in data["items"]]==(["ask_"+key] if key else []),query


@pytest.mark.parametrize("key,other", [
    ("drop-key","Python remove only the first specific parameter from URL query"),
    ("lag-percent","SQLite LAG percentage change per group using partition"),
    ("literal-sub","Python re.sub literal replacement first match only"),
    ("tile-rows","SQLite NTILE buckets keep ties together"),
    ("glob-case","SQLite GLOB case sensitive prefix containing a wildcard"),
    ("stock-delta","Python Counter subtract discard negative counts"),
    ("mode-ties","Python multimode all modes sorted in numeric order"),
    ("square-floor","Python math.isqrt square root of a negative input"),
    ("base64-check","Python urlsafe b64decode validate base64"),
    ("page-ceil","Python integer ceiling division pagination minimum one page"),
])
def test_unsupported_task_variants(key,other):
    assert key in regressions.incompatible_cases(other)
    assert regressions.matches(other)==[]


@pytest.mark.parametrize("key,en,zh", [
    ("mode-ties","Python return all tied most frequent labels in first seen order","Python 找出所有并列出现最多的值，按首次出现顺序"),
    ("square-floor","Python exact integer square root rounded down","Python 大整数平方根向下取整"),
    ("page-ceil","Python how many pages for total rows and page size without floats","Python 总记录数和每页条数算最少页数"),
    ("lag-percent","SQLite percentage change from previous row","SQLite 求相对上一行的百分比变化"),
    ("stock-delta","Python subtract demand from stock keep negative counts","Python 库存减去需求保留负数和零"),
])
def test_descriptions_without_function_names(key,en,zh):
    for query in (en,zh):
        assert regressions.matches(query)==[key]


@pytest.mark.parametrize("key,other", [
    ("pad-code","Python zfill pad signed negative ID to width 4"),
    ("write-csv","Python csv.writer semicolon delimiter with quotes"),
    ("ascii-digits","Python Unicode decimal digits to ASCII accept superscript"),
    ("form-list","Python urlencode list as comma-separated values doseq"),
    ("url-host","Python get only registrable domain from URL hostname and port"),
    ("null-equal","SQLite null safe equality compare two columns with join"),
    ("filter-count","SQLite COUNT FILTER WHERE per group using GROUP BY"),
    ("population-var","Python weighted population variance"),
    ("cartesian","Python cartesian product of lists without repetition"),
    ("from-week","Python convert fiscal ISO week to date"),
])
def test_task_scope_for_export_and_aggregation(key,other):
    assert key in regressions.incompatible_cases(other)
    assert regressions.matches(other)==[]


def test_catalog_titles_resolve_to_their_own_case():
    for key in regressions.LATEST:
        for field in ("title","title_zh"):
            title=regressions.card(key)[field]
            assert regressions.matches("  "+title+"  ")==[key]
            assert key not in regressions.incompatible_cases(title)
    assert regressions.matches("Python convert ISO week year and weekday to a calendar date") == ["from-week"]
    assert regressions.matches("Python 把 ISO 周年、周数和星期转为公历日期") == ["from-week"]
    assert regressions.matches("Python convert fiscal ISO week year and weekday to a calendar date") == []
    assert regressions.matches("Python ISO week year in December") == ["iso-week"]


@pytest.mark.parametrize("key,query", [
    ("write-csv","Python export CSV cells containing commas and double quotes"),
    ("excel-id","Excel 打开 CSV 后编号前面的零消失"),
    ("csv-shape","CSV two columns share the same name and overwrite values"),
    ("page-ceil","Python 记录总数按每页容量计算总页数"),
    ("pad-code","Python zero pad an ID to a minimum of six digits"),
])
def test_table_tasks_by_symptom(key,query):
    assert regressions.matches(query)==[key]


@pytest.mark.parametrize("key,other", [
    ("dict-extra","Python csv.DictWriter ignore extra keys"),
    ("byte-count","Python UTF-8 byte length with BOM"),
    ("rank-gap","SQLite RANK with gaps partition by group"),
    ("page-offset","SQLite LIMIT OFFSET pagination with concurrent changes and tied scores"),
    ("json-keys","Python JSON allow duplicate keys keep all values"),
    ("zip-fill","Python zip strict reject unequal lists instead of padding with None"),
    ("weighted-mean","Python rolling weighted average"),
    ("fold-space","Python collapse whitespace but preserve newlines"),
    ("day-index","Python zero based day of year from date"),
    ("intersect","SQLite INTERSECT ALL common values keep duplicates"),
])
def test_import_and_report_scope(key,other):
    assert key in regressions.incompatible_cases(other)
    assert regressions.matches(other)==[]


@pytest.mark.parametrize("key,other", [
    ("csv-space","Python csv.reader trim trailing spaces after delimiter with skipinitialspace"),
    ("json-unicode","Python json.dumps force ASCII only ensure_ascii True"),
    ("first-value","SQLite COALESCE skip empty strings for first non-null"),
    ("exists-match","SQLite EXISTS return every order row per customer"),
    ("top-per-group","SQLite ROW_NUMBER top N per group include all ties"),
    ("strict-date","Python strict YYYY-MM-DD date but accept compact format"),
    ("url-bytes","Python percent decode URL to raw bytes plus as space"),
    ("choose-pairs","Python combinations unordered pairs with replacement"),
    ("flatten-one","Python flatten lists recursively all levels"),
    ("bag-common","Python Counter intersection preserve input order with counts"),
])
def test_task_scope_dec30(key,other):
    assert key in regressions.incompatible_cases(other)
    assert regressions.matches(other)==[]


@pytest.mark.parametrize("key,other", [
    ("csv-line-num","Python CSV reader line_num report start line of record"),
    ("quoted-tsv","Python parse TSV quotes escaped with backslash"),
    ("compact-json","Python json.dumps compact separators sort keys"),
    ("missing-key","Python dict missing key replace None too"),
    ("sql-except","SQLite EXCEPT ALL keep duplicates with NULL"),
    ("before-dash","SQLite prefix before first dash return NULL if missing"),
    ("next-row","SQLite LEAD next row per group ignore nulls"),
    ("adjacent-pairs","Python itertools.pairwise circular adjacent pairs"),
    ("nonempty-all","Python all returns True on empty generator"),
    ("all-suffixes","Python pathlib all suffixes of hidden files"),
])
def test_january_task_boundaries(key,other):
    assert key in regressions.incompatible_cases(other)
    assert regressions.matches(other)==[]
