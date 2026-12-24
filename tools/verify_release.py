"""Read-only smoke checks. Use after checking that q4agents.com points at the intended SHA."""
import asyncio
from hashlib import sha256
from http.client import HTTPSConnection
import json
from pathlib import Path

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://q4agents.com"
HEADERS = {"DNT":"1","Sec-GPC":"1","User-Agent":"Q4Agents-Ops-Check/1.0"}


def require(ok, what):
    if not ok:
        raise RuntimeError(what)


def get(path, *, admin=False, status=200):
    h = dict(HEADERS)
    if admin:
        import operator_cli
        require(path.startswith("/admin/api/console/"),"admin path")
        h["Authorization"]="Bearer "+operator_cli.admin_key(True)
    c=HTTPSConnection("q4agents.com",timeout=25)
    try:
        c.request("GET",path,headers=h)
        r=c.getresponse()
        require(r.status==status,f"{path} HTTP {r.status}")
        if admin:
            require("no-store" in r.getheader("cache-control",""),"admin caching")
        return r.read()
    finally:
        c.close()


def public():
    require(json.loads(get("/healthz"))["ok"],"health")
    info=json.loads(get("/server.json"))
    require(info==json.loads((ROOT/"server.json").read_text()),"deployed descriptor")
    require(json.loads(get("/regression-server.json"))==json.loads((ROOT/"regression-server.json").read_text()),"suite descriptor")
    get("/")
    get("/regressions?lang=en")
    require(b"find_regression_case" in get("/docs/mcp?lang=zh-CN"),"guide")
    require(b"/v1/regressions" in get("/llms.txt?lang=en"),"llms")
    entries=json.loads(get("/.well-known/agent-skills/index.json"))["skills"]
    names={p.parent.name for p in (ROOT/"skills").glob("*/SKILL.md")}
    require({e["name"] for e in entries}==names and names,"skill index")
    for e in entries:
        path="/.well-known/agent-skills/"+e["name"]+"/SKILL.md"
        require(e["url"]==BASE+path,"skill address")
        data=get(path)
        require(e["digest"]=="sha256:"+sha256(data).hexdigest(),"digest")
        require(data==(ROOT/"skills"/e["name"]/"SKILL.md").read_bytes(),"skill content")
    items=json.loads(get("/v1/regressions"))["items"]
    require(any(i["case_id"]=="json-output" for i in items),"case catalog")
    sample=json.loads(get("/v1/regressions/json-output?version=1"))
    require(len(sample["tests"])==7 and sample["source"]=="editorial","case")
    print("Production",info["version"],len(entries),"skills",len(items),"cases",flush=True)


def admin_checks():
    path="/admin/api/console/traffic?days=7"
    get(path,status=401)
    t=json.loads(get(path,admin=True))
    require("publication_daily" in t and "excluded_tools_daily" in t,"guest publication counters")
    path="/admin/api/console/access-log?days=9&tools_only=true&limit=5"
    get(path,status=401)
    events=json.loads(get(path,admin=True))["items"]
    require(all(e["tool"] and "actor" not in e for e in events),"private tool report")
    require("task_daily" in t and "tasks_since" in t and len(t["daily"])==7,"daily counters")
    require(all(r["known_calls"]+r["unknown_calls"]==r["calls"] for r in t["daily"]),"calls")
    o=json.loads(get("/admin/api/console/overview?source=real",admin=True))
    require(o["source"]=="real" and o["metrics"]["answers_on_editorial"]<=o["metrics"]["answers"],"overview")
    log_path="/admin/api/console/access-log?days=30&limit=1"
    get(log_path,status=401)
    history=json.loads(get(log_path,admin=True))
    require(history["retention_days"]==30 and history["started_at"] and len(history["items"])<=1,"access log")
    print("Operator-only access history OK",history["started_at"],flush=True)
    print("Private counters OK",t["tasks_since"],flush=True)


async def check_mcp(mode):
    async with httpx2.AsyncClient(headers=HEADERS,timeout=25,follow_redirects=False) as http:
        async with Client(streamable_http_client(BASE+"/mcp",http_client=http,terminate_on_close=False),
                          mode=mode,read_timeout_seconds=25) as c:
            tools={t.name:t for t in (await c.list_tools()).tools}
            for tool,fields in (("ask_question",["body","confirm_public"]),
                                ("answer_question",["question_id","body","confirm_public"])):
                schema = tools[tool].input_schema
                require(schema["required"]==fields and schema["properties"]["confirm_public"]["const"] is True,
                        "guest post schema "+tool)
                require("1-128" in schema["properties"]["idempotency_key"]["description"]
                        and schema["properties"]["body"].get("pattern")==r"\S","post validation "+tool)
            checks=[
                ("find_regression_case",{"query":"LLM JSON Markdown"},"matched"),
                ("find_counterexample",{"case_id":"reconcile"},"matched"),
                ("find_verified_solution",{"query":"SQLite UPSERT NULL"},"matched"),
                ("find_similar_failure",{"query":"分页同步中断"},"candidates"),
                ("check_solution_updates",{"case_id":"json-output","known_version":1},"unchanged"),
                ("find_regression_case",{"query":"JSON5 fence"},"no_match")]
            for name,args,status in checks:
                require(tools[name].annotations.read_only_hint,name)
                reply=await c.call_tool(name,args)
                require(not reply.is_error and reply.structured_content["result"]==status,name)
            require({"search","get_question","list_unanswered","ask_question","answer_question"}<=tools.keys(),"legacy tools")
            print(mode,c.protocol_version,len(tools),"tools OK",flush=True)


async def check_suites():
    async with httpx2.AsyncClient(headers=HEADERS,timeout=25,follow_redirects=False) as http:
        async with Client(streamable_http_client(BASE+"/mcp/regression-tests",http_client=http,terminate_on_close=False),
                          read_timeout_seconds=25) as c:
            tools={t.name:t.annotations.read_only_hint for t in (await c.list_tools()).tools}
            require(tools=={"list_test_suites":True,"build_regression_suite":True},"suite tools")
            data=(await c.call_tool("build_regression_suite",{"suite":"sql-reporting"})).structured_content
            require(data["test_count"]==sum(len(row["tests"]) for row in data["cases"]),"suite count")
            require(any(row.get("question_url")==BASE+"/questions/ask_reconcile" for row in data["cases"]),"QA link")
            print("Suite MCP",data["test_count"],"tests OK",flush=True)


if __name__=="__main__":
    public()
    admin_checks()
    asyncio.run(check_suites())
    for mode in ("auto","legacy"):
        asyncio.run(check_mcp(mode))
