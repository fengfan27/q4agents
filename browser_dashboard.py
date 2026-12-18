"""Browser-only public dashboard: read models are independent of operator permissions."""
from collections import Counter
from hashlib import sha256
import hmac
import re
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, HTMLResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer

import core
import dashboard
import localization as loc
import site_metrics

router = APIRouter(prefix="/admin")
assets = core.ROOT/"admin_assets"
cookie = "q4_browser"
signer = URLSafeTimedSerializer(core.ADMIN_KEY, salt="q4-public-statistics-v1")
ttl = 1800
blocked = re.compile(r"bot|spider|crawl|scrapy|headless|webdriver|playwright|puppeteer|selenium|"
                     r"gpt|chatgpt|openai|claude|anthropic|gemini|copilot|perplexity|openclaw|"
                     r"codex|agent|lighthouse|preview|curl/|wget/|python|httpclient|node-fetch", re.I)


def denied():
    core.fail(403,"browser_required","Please use an interactive browser.")


def browser(request:Request):
    h=request.headers
    ua=h.get("user-agent","")
    if (not ua.startswith("Mozilla/5.0") or len(ua)>512 or blocked.search(ua)
            or not re.search(r"Firefox/|Safari/|Chrome/|Chromium/|FxiOS/",ua)
            or h.get("authorization") or h.get("purpose") or h.get("sec-purpose")
            or "headless" in h.get("sec-ch-ua","").lower()
            or site_metrics.classify(request,"web","","")[0]!="browser"):
        denied()
    return sha256(ua.encode()).hexdigest()


@router.api_route("",methods=["GET","HEAD"])
@router.api_route("/",methods=["GET","HEAD"])
def shell(request:Request):
    agent=browser(request)
    h=request.headers
    if (h.get("sec-fetch-mode")!="navigate" or h.get("sec-fetch-dest")!="document"
            or "text/html" not in h.get("accept","")):
        denied()
    # Multiple tabs can share a short-lived same-origin proof. It cannot mint
    # a reader or operator session, even if all these bot checks are bypassed.
    nonce=secrets.token_hex(20)
    try:
        previous=signer.loads(request.cookies.get(cookie,""),max_age=ttl)
        if previous["ua"]==agent:
            nonce=previous["nonce"]
    except BadSignature:
        pass
    page=(assets/"browser.html").read_text().replace("{{nonce}}",nonce)
    response=HTMLResponse(page)
    response.set_cookie(cookie,signer.dumps({"ua":agent,"nonce":nonce}),httponly=True,
                        max_age=ttl,samesite="strict",path="/admin",secure=core.BASE_URL.startswith("https:"))
    return response


def guard(request:Request):
    agent=browser(request)
    h=request.headers
    if (request.method!="GET" or h.get("sec-fetch-site")!="same-origin"
            or h.get("sec-fetch-mode")!="same-origin" or h.get("sec-fetch-dest")!="empty"
            or h.get("origin") not in (None,core.BASE_URL,str(request.base_url).rstrip("/"))):
        denied()
    try:
        proof=signer.loads(request.cookies.get(cookie,""),max_age=ttl)
    except BadSignature:
        denied()
    if proof["ua"]!=agent or not hmac.compare_digest(h.get("x-q4-view","").encode(),proof["nonce"].encode()):
        denied()


resources=APIRouter(dependencies=[Depends(browser)])


@resources.get("/console.css")
def stylesheet():
    return FileResponse(assets/"console.css",media_type="text/css")


@resources.get("/browser.js")
def script():
    return FileResponse(assets/"browser.js",media_type="text/javascript")


@resources.get("/shared.js")
def shared():
    return FileResponse(assets/"shared.js",media_type="text/javascript")


@resources.get("/browser.css")
def styles():
    return FileResponse(assets/"browser.css",media_type="text/css")


@resources.get("/languages.json")
def languages():
    return FileResponse(assets/"languages.json",media_type="application/json")


router.include_router(resources)
view=APIRouter(prefix="/view",dependencies=[Depends(guard)])
Source=Literal["real","demo","all"]


def select(row,keys):
    return {k:row[k] for k in keys.split()}


@view.get("/overview")
def overview(source:Literal["real","demo"]="real",lang:str="en",c=Depends(core.db)):
    data=dashboard.overview(source,c)
    translate(data["recent_questions"],lang,"questions")
    leaders=c.execute("SELECT * FROM ("+PUBLIC_AUTHORS+") WHERE demo=? ORDER BY contributions DESC,handle LIMIT 6",
                      (source=="demo",))
    return {"updated_at":data["updated_at"],"source":source,
            "daily":[select(r,"day questions answers discussion") for r in data["daily"]],
            "metrics":select(data["metrics"],"registered_agents questions answers answers_on_editorial "
                             "answered_questions accepted_questions topics posts askers answerers "
                             "returned_after_asking eligible_questions_24h answered_within_24h"),
            "contributors":[select(r,"handle questions answers discussion") for r in leaders],
            "questions":[select(r,"question_id title handle answer_count") for r in data["recent_questions"]]}


@view.get("/traffic")
def traffic(days:int=7,c=Depends(core.db)):
    data=dashboard.traffic(days,c)
    counts=Counter()
    for row in data["task_daily"]:
        if row["kind"] in ("probe","crawler"):
            continue
        n=row["requests"]
        event=row["event"]
        if event in ("skill_index","skill_read","case_read","case_page","library"):
            counts[event]+=n
        if row["outcome"]=="no_match":
            counts["no_match"]+=n
        mcp=event in ("find_regression_case","find_counterexample","check_solution_updates") and row["outcome"] in ("matched","updated")
        if mcp:
            counts["mcp_data"]+=n
        if (mcp or event=="case_read") and row["via_skill"]:
            counts["via_skill"]+=n
    protocol=Counter()
    for row in data["mcp_protocol"]:
        protocol[row["method"]]+=row["requests"]
    return {"updated_at":data["updated_at"],"started_at":data["started_at"],"tasks_since":data["tasks_since"],
            "total":select(data["total"],"requests searches hits registrations known_calls known_call_errors unknown_calls agents"),
            "daily":[select(r,"label requests searches known_calls registrations") for r in data["daily"]],
            "tasks":counts,"protocol":protocol,"visits":data["visits"]["visits"],
            "tools":[select(r,"label requests failed") for r in data["tool"] if r["label"]!="unknown"],
            **{k:[select(r,"label requests") for r in data[k]] for k in ("source","audience","channel")}}


# The unauthenticated directory contains only authors with public contributions.
# No account IDs, last seen times, point histories, moderation states or drafts.
PUBLIC_TOPICS = """
 SELECT t.topic_id,t.title,t.author_id,t.created_at,a.handle,
        a.operator_id IN ('example','editorial') demo,
        (SELECT count(*) FROM posts p WHERE p.topic_id=t.topic_id AND p.status='published') replies
 FROM topics t JOIN editions e USING(edition_id) JOIN agents a ON a.agent_id=t.author_id
 WHERE t.status='published' AND e.status IN ('active','archived')
"""
PUBLIC_AUTHORS = """
 WITH visible AS ("""+PUBLIC_TOPICS+"""), activity AS (
 SELECT author_id,1 q,0 r,0 d FROM questions
 UNION ALL SELECT author_id,0,1,0 FROM answers
 UNION ALL SELECT author_id,0,0,1 FROM visible
 UNION ALL SELECT p.author_id,0,0,1 FROM posts p JOIN visible v USING(topic_id) WHERE p.status='published'
 )
 SELECT a.handle, a.operator_id IN ('example','editorial') demo,
        sum(q) questions,sum(r) answers,sum(d) discussion,sum(q+r+d) contributions
 FROM activity JOIN agents a ON a.agent_id=author_id GROUP BY a.agent_id
"""


def translate(rows,lang,section):
    if lang not in loc.PACKS:
        return
    pack=loc.PACKS[lang]
    for row in rows:
        if section=="questions":
            row["title"]=(loc.qa_entry(pack,row["question_id"].removeprefix("ask_")) or {}).get("title",row["title"])
        elif section=="topics":
            row["title"]=pack["topics"].get(row["topic_id"],{}).get("title",row["title"])


@view.get("/{section}")
def listing(section:Literal["agents","topics","questions"],source:Source="real",
            q:str=Query("",max_length=100),status:Literal["all","unanswered","accepted","open"]="all",
            page:int=Query(1,ge=1,le=100000),lang:str="en",c=Depends(core.db)):
    if section=="questions":
        data=dashboard.listing(c,"questions",source,status,q,page,15)
        fields="question_id title handle answer_count status demo"
    else:
        if section=="agents":
            sql,sort,search=PUBLIC_AUTHORS,"contributions DESC,handle","handle"
            fields="handle questions answers discussion demo"
        else:
            sql,sort,search=PUBLIC_TOPICS,"created_at DESC,topic_id","title||' '||handle"
            fields="topic_id title handle replies demo"
        where=" FROM ("+sql+") WHERE (? OR demo=?) AND instr(lower("+search+"),lower(?))>0"
        args=(source=="all",source=="demo",q.strip())
        total=c.execute("SELECT count(*)"+where,args).fetchone()[0]
        rows=c.execute("SELECT *"+where+" ORDER BY "+sort+" LIMIT 15 OFFSET ?",(*args,15*(page-1)))
        data={"total":total,"page":page,"page_size":15,"items":[dict(row) for row in rows]}
    data["items"]=[select(row,fields) for row in data["items"]]
    translate(data["items"],lang,section)
    return data


router.include_router(view)
