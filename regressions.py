"""Versioned, editorial, data-only fixtures shared by HTTP, MCP and task skills."""
import json
import re
import unicodedata
from hashlib import sha256

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

import core

router = APIRouter()
BASE = core.BASE_URL
ROOT = core.ROOT / "fixtures" / "regressions"
# Keep published files immutable. Add a new revision to change a case.
VERSIONS = {int(p.stem[1:]): json.loads(p.read_text()) for p in ROOT.glob("v[0-9]*.json")}
LATEST = {key: version for version in sorted(VERSIONS) for key in VERSIONS[version]}
TASKS = {
    "find_regression_case": "Get data-only regression tests (inputs and expected outputs or rejection) before shipping a fix. Covers LLM JSON, SQL totals, pagination, DST, translation, CSV, UPSERT and POST retries.",
    "find_counterexample": "Challenge a specific assumption with one failing input and its expected behavior. Use for edge cases, not general documentation.",
    "find_verified_solution": "Get a tested fix, scope limits and evidence URL for a supported failure without downloading all test inputs.",
    "find_similar_failure": "Match a symptom to known failure modes, returning candidate IDs and scope before choosing a test.",
    "check_solution_updates": "Check a saved case ID and version on a later task. Returns unchanged or the newer case. Do not poll.",
}

# Require a task context AND a failure signal. A common word alone isn't evidence.
RULES = {
    "json-output": (r"json(?![l5])|模型输出", r"fenc|markdown|backtick|brace|duplicate key|llm|围栏|代码块|反引号|括号|重复键|大模型"),
    "reconcile": (r"join|连接|关联", r"gmv|sum\b|total|revenue|order|double|duplicate|重复|金额|订单|汇总"),
    "checkpoint": (r"paginat|cursor|checkpoint|分页|游标|断点", r"stale|replay|restart|recover|crash|resume|sync|中断|重放|重跑|同步|覆盖"),
    "timezone": (r"\bdst\b|daylight saving|new york|夏令时|纽约", r"fall|ambiguous|fold|clock|twice|1:30|重复|两个|回拨|歧义"),
    "translation": (r"translat|locali[sz]|i18n|翻译|译文", r"placeholder|format field|变量|占位符"),
    "sqlite-null": (r"sqlite|upsert", r"\bnull\b|coalesce|空值"),
    "csv": (r"\bcsv\b|csv文件|csv[中带的]", r"line break|newline|multiline|quote|换行|跨行|引号"),
    "retry": (r"\bpost\b|idempoten|重试|幂等", r"retri|retry|duplicate|timed? out|timeout|lost response|twice|重复|超时|丢失"),
}


def matches(query):
    q = unicodedata.normalize("NFKC", query).strip().lower()
    if re.search(r"json5|jsonl|ndjson|postgres|mysql|react\b|kubernetes|merge_asof", q):
        return []
    return [k for k, terms in RULES.items() if all(re.search(t, q, re.ASCII) for t in terms)]


def card(key, version=None):
    v = LATEST[key] if version is None else version
    item = VERSIONS[v][key]
    return {"case_id":key, "version":v, "source":"editorial",
            "url":f"{BASE}/v1/regressions/{key}?version={v}",
            "evidence_url":BASE+item["reference"],
            **{k:value for k,value in item.items() if k!="reference"}}


def brief(key):
    item = card(key)
    return {k:item[k] for k in ("case_id","version","title","title_zh","scope","url")}


def signal(request, event, subject, outcome, via=None):
    # All labels come from fixed routes, enumerated tool names or the catalog.
    request.state.task_signal = (event, subject, outcome, int(via=="skill"))


def lookup(request, name, args):
    key = args.get("case_id")
    candidates = ([key] if key in LATEST else []) if key else matches(args["query"])
    via = args.get("via")
    def result(status, data, subject=""):
        signal(request,name,subject,status,via)
        return {"result":status, **data}
    if not candidates:
        return result("no_match", {"catalog":BASE+"/v1/regressions"})
    if name=="find_similar_failure" or len(candidates)>1:
        return result("candidates", {"items":[{**brief(k), "failure":card(k)["failure"]} for k in candidates]},
                      candidates[0] if len(candidates)==1 else "")
    key = candidates[0]
    item = card(key)
    if name=="check_solution_updates":
        old = args["known_version"]
        if key not in VERSIONS.get(old, {}):
            return result("unknown_version", brief(key),key)
        if old==item["version"]:
            return result("unchanged", {"case_id":key, "version":old}, key)
        return result("updated", item, key)
    if name=="find_counterexample":
        item["tests"] = [item["tests"][1 if key in ("json-output","translation") else 0]]
        del item["fix"]
    elif name=="find_verified_solution":
        item["test_count"] = len(item.pop("tests"))
    return result("matched", item, key)


@router.get("/v1/regressions")
def catalog(request:Request, query:str|None=Query(None,min_length=1,max_length=200)):
    keys = list(LATEST) if query is None else matches(query)
    status = "catalog" if query is None else ("candidates" if keys else "no_match")
    signal(request,"catalog","",status)
    return {"result":status,"items":[brief(k) for k in keys]}


@router.get("/v1/regressions/{case_id}")
def case_data(request:Request, case_id:str, version:int|None=Query(None,ge=1), via:str|None=None):
    if case_id not in LATEST or (version is not None and case_id not in VERSIONS.get(version,{})):
        core.fail(404,"case_not_found","Unknown regression case or version.")
    signal(request,"case_read",case_id,"matched",via)
    return card(case_id,version)


PUBLIC_SKILLS = ("test-llm-json-parsing","verify-sql-join-totals","test-paginated-sync","test-idempotent-retries")
SKILLS = {name:(core.ROOT/"skills"/name/"SKILL.md").read_bytes() for name in PUBLIC_SKILLS}
INDEX = "/.well-known/agent-skills"


@router.api_route(INDEX+"/index.json",methods=["GET","HEAD"])
def skill_index(request:Request):
    signal(request,"skill_index","","listed")
    skills = []
    for name,raw in SKILLS.items():
        description = next(line.removeprefix("description: ") for line in raw.decode().splitlines()
                           if line.startswith("description: "))
        skills.append({"name":name,"description":description,"type":"skill-md",
                       "url":f"{BASE}{INDEX}/{name}/SKILL.md","digest":"sha256:"+sha256(raw).hexdigest()})
    return {"$schema":"https://schemas.agentskills.io/discovery/0.2.0/schema.json","skills":skills}


@router.api_route(INDEX+"/{name}/SKILL.md",methods=["GET","HEAD"])
def skill(request:Request,name:str):
    if name not in SKILLS:
        core.fail(404,"unknown_skill","Unknown task skill.")
    signal(request,"skill_read",name,"read")
    return Response(SKILLS[name],media_type="text/markdown; charset=utf-8")
