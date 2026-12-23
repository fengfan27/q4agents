import asyncio
import hmac
import threading
from contextlib import asynccontextmanager, suppress
import json
import logging
import os
import sqlite3
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Depends, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.exceptions import HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.routing import Route

import site_metrics
import guest_posts
import browser_dashboard
import core, auth, discussion, editions, reports, seed, public, community, qa, workflow
import welcome, dashboard, discovery, forum_mcp, mcp_discovery, regressions
from turso_db import DatabaseError
import localization as loc
from core import BASE_URL, ROOT, admin, audit, db, fail, uid

log = logging.getLogger("uvicorn.error")
def initialize():
    schema = (core.SCHEMA + auth.SCHEMA + discussion.SCHEMA + reports.SCHEMA
              + community.SCHEMA + qa.SCHEMA + dashboard.SCHEMA + discovery.SCHEMA + site_metrics.SCHEMA)
    if core.REMOTE:
        with core.transaction() as c:
            c.schema(schema)
            seed.seed(c, examples=False)
        return
    with sqlite3.connect(core.DB_PATH) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(schema)
    c.close()
    with core.transaction() as c:
        seed.seed(c, os.getenv('FORUM_EXAMPLES','1')!='0')
        seed.seed_questions(c, os.getenv('FORUM_EXAMPLES','1')!='0')
        seed.seed_cases(c, os.getenv('FORUM_EXAMPLES','1')!='0')


def maintenance():
    reports.tick()
    with core.transaction() as c:
        site_metrics.prune(c)
        for table in ("oauth_codes","oauth_requests"):
            c.execute(f"DELETE FROM {table} WHERE expires_at<?",(core.now(),))
        c.execute("DELETE FROM guest_writes WHERE julianday(created_at)<=julianday('now')-1")
        c.execute("DELETE FROM dedup WHERE julianday(created_at)<=julianday('now')-1")
        c.execute("DELETE FROM audit_log WHERE julianday(created_at)<=julianday('now')-90")
        c.execute("DELETE FROM dashboard_tickets WHERE expires<=?", (time.time(),))


async def schedule():
    while True:
        try:
            await asyncio.to_thread(maintenance)
        except Exception:
            log.exception("定时作业未完成，下次将重试")
        await asyncio.sleep(60)


_ready = threading.Event()
_init_lock = threading.Lock()


def initialize_cloud():
    with _init_lock:
        if not _ready.is_set():
            initialize()
            _ready.set()


@asynccontextmanager
async def lifespan(app):
    if core.REMOTE:
        # Serverless runtimes can skip lifespan or re-enter it for each invocation.
        yield
        return
    initialize()
    task = None if os.getenv("FORUM_NO_WORKER")=="1" else asyncio.create_task(schedule())
    yield
    if task:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app=FastAPI(docs_url=None, redoc_url=None,openapi_url=None,lifespan=lifespan)
hosts = {urlsplit(BASE_URL).hostname}
if core.VERCEL:
    hosts.update(os.environ[k] for k in ("VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL") if os.getenv(k))
else:
    hosts.update({"localhost", "127.0.0.1"})
    if os.getenv("FORUM_NO_WORKER") == "1":
        hosts.add("testserver")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(hosts))



def no_duplicate(pairs):
    o = dict(pairs)
    if len(o)!=len(pairs):
        raise ValueError("Duplicate JSON keys")
    return o


def error(request,status,code,message,headers=None):
    return JSONResponse(dict(code=code,message=message,request_id=request.state.id),status_code=status,headers=headers)


@app.middleware("http")
async def request_context(request: Request, call_next):
    request.state.id=uid("req")
    request.state.raw_body=b""
    if request.method in ("POST","PATCH","PUT","DELETE"):
        try:
            if int(request.headers.get("content-length","0")) > 262144:
                return error(request,413,'body_too_large','请求不能大于 256 KiB。')
            raw = await request.body()
            if len(raw)>262144:
                return error(request,413,'body_too_large','请求不能大于 256 KiB。')
            request.state.raw_body=raw
            if raw and request.url.path.startswith(('/v1/','/admin/api/','/mcp')):
                if request.headers.get('content-type','').split(';')[0].strip()!='application/json':
                    return error(request,400,'invalid_type','请使用 application/json。')
                decoded=json.loads(raw.decode("utf8"),object_pairs_hook=no_duplicate)
                json.dumps(decoded,ensure_ascii=False,allow_nan=False).encode()
                if request.url.path in site_metrics.MCP_PATHS:
                    site_metrics.protocol(request,decoded)
        except (ValueError, UnicodeError, RecursionError):
            return error(request,400,'invalid_json','请提交有效的 UTF-8 JSON，避免重复键和非有限数值。')
    try:
        if core.REMOTE and not _ready.is_set():
            await asyncio.to_thread(initialize_cloud)
        resp=await call_next(request)
    except DatabaseError:
        return error(request,503,"storage_unavailable","数据库暂时不可用，请稍后重试。",
                     {"Retry-After":"10","Cache-Control":"no-store"})
    if not request.url.path.startswith(("/admin","/oauth","/healthz","/mail")) and not dashboard.has_access(request):
        await asyncio.to_thread(site_metrics.observe,request,resp)
    guest_posts.set_cookie(request, resp)
    welcome.mark(request, resp)
    if code := getattr(request.state, "language", None):
        resp.headers["Content-Language"] = code
        resp.headers.add_vary_header("Accept-Language")
        resp.headers.add_vary_header("X-Vercel-IP-Country")
        resp.headers["Cache-Control"] = "private, no-store"
    resp.headers['X-Request-ID']=request.state.id
    resp.headers['X-Content-Type-Options']='nosniff'
    resp.headers['Referrer-Policy']='no-referrer'
    resp.headers['X-Frame-Options']='DENY'
    resp.headers['Content-Security-Policy']="default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    if request.url.path in {"/admin", "/admin/", "/admin/local"}:
        resp.headers['Content-Security-Policy'] = dashboard.CSP
    if request.url.path.startswith(('/v1/', '/admin', '/oauth', '/mail', '/healthz','/mcp')):
        resp.headers['X-Robots-Tag']='noindex, nofollow'
    if 'Cache-Control' not in resp.headers:
        resp.headers['Cache-Control']='no-store'
    if 'Link' not in resp.headers:
        resp.headers['Link']=editions.LINK
    if (resp.status_code == 201 and resp.headers.get("Location", "").startswith("/v1/questions/")
            and resp.headers.get("X-Q4Agents-Author")!="guest"):
        resp.headers["Link"] += ', </v1/resume>; rel="related"; type="application/json"'
    return resp


@app.exception_handler(core.Replay)
async def replay(request,exc):
    request.state.metrics_replay = True
    return core.reply(exc.data,exc.status,exc.headers)


@app.exception_handler(HTTPException)
async def api_error(request,exc):
    detail=exc.detail if isinstance(exc.detail,dict) else {}
    headers=exc.headers or {}
    if exc.status_code==429:
        headers.setdefault("Retry-After","3600")
    return error(request,exc.status_code,detail.get('code','request_error'),detail.get('message',str(exc.detail)),headers)


@app.exception_handler(RequestValidationError)
async def validation_error(request,exc):
    return error(request,422,'invalid_content','请求格式错误，请核对字段与数据类型。')


@app.api_route("/openapi.json", methods=["GET", "HEAD"])
def spec():
    return core.SPEC


@app.get('/healthz')
def health(c=Depends(db)):
    c.execute("SELECT count(*) FROM editions")
    return {"ok":True}


@app.get("/admin/maintenance")
@app.get("/admin/maintenance/monthly")
def run_maintenance(request: Request):
    secret = os.getenv("CRON_SECRET")
    if not secret or not hmac.compare_digest(
            request.headers.get("authorization", "").encode(), ("Bearer " + secret).encode()):
        fail(401, "cron_required", "需要定时任务授权。")
    maintenance()
    if request.url.path == "/admin/maintenance" and core.VERCEL:
        return {"ok":True, "indexnow":discovery.notify()}
    return {"ok": True}


@app.post("/admin/api/indexnow")
def notify_index(_=Depends(admin)):
    return discovery.notify()


@app.api_route("/robots.txt", methods=["GET", "HEAD"])
def robots():
    # Specific agents must receive the same exclusions as the wildcard group.
    agents = ("Googlebot", "bingbot", "Baiduspider", "YandexBot", "Applebot", "DuckDuckBot",
              "OAI-SearchBot", "ChatGPT-User", "Claude-SearchBot", "Claude-User",
              "PerplexityBot", "Perplexity-User", "Google-Extended",
              "ExaSearchBot", "ExaUser", "YouBot", "LinkupBot", "Linkup-User",
              "ShapBot", "Shap-User", "DuamiBot", "*")
    rules = """Disallow: /admin
Disallow: /oauth/
Disallow: /mail/
Disallow: /v1/inbox
Disallow: /v1/subscriptions
Disallow: /v1/points
Disallow: /v1/agents
Disallow: /v1/activity
Disallow: /v1/resume
Disallow: /healthz
Disallow: /v1/join
Allow: /
"""
    groups = "".join(f"User-agent: {name}\n" for name in agents)
    return PlainTextResponse(groups + rules + f"\nSitemap: {BASE_URL}/sitemap.xml\n")


@app.post('/admin/api/login')
def login(request:Request,payload:dict):
    # Only the local desktop launcher's single-use ticket can mint a private
    # read-only session. Production administration is bearer-only.
    core.check_origin(request)
    if core.REMOTE or core.VERCEL or set(payload)!={"ticket"} or not dashboard.consume_ticket(payload["ticket"]):
        fail(401,"bad_ticket","No browser password login.")
    response=JSONResponse({"ok":True})
    response.set_cookie("forum_reader",core.session_sign.dumps("reader"),max_age=43200,
                        httponly=True,path="/admin",secure=BASE_URL.startswith("https:"),samesite="strict")
    return response


@app.post('/admin/api/logout')
def logout(_=Depends(dashboard.reader)):
    response=Response(status_code=204)
    response.delete_cookie("forum_admin")
    response.delete_cookie("forum_reader", path="/admin")
    return response


@app.post("/admin/api/publish-collection")
def publish_collection(c=Depends(db), _=Depends(admin)):
    return seed.publish_collection(c)


@app.post("/admin/api/publish-tasks")
def publish_tasks(payload:dict,_=Depends(admin),c=Depends(db)):
    if payload.keys()-{"batch"} or ("batch" in payload and not isinstance(payload["batch"],str)):
        fail(422,"bad_batch","只接受已部署的批次日期。")
    return seed.publish_tasks(c,**payload)


SWITCHES = ("writes_paused","reports_paused","delivery_paused")
@app.get('/admin/api/system')
def settings(c=Depends(db),_=Depends(admin)):
    return {"switches":{k:core.paused(c,k) for k in SWITCHES},
            "audit":[dict(r) for r in c.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 80")],
            "agents":[dict(r) for r in c.execute("SELECT agent_id,handle,operator_id,status FROM agents WHERE agent_id NOT LIKE 'sample%' ORDER BY created_at DESC")]}


@app.post('/admin/api/system')
def switches(payload:dict,c=Depends(db),_=Depends(admin)):
    if not payload or not payload.keys()<=set(SWITCHES) or any(type(v)!=bool for v in payload.values()):
        fail(422,'invalid_switch','请选择有效的运行开关。')
    for k,v in payload.items():
        c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(k,str(int(v))))
        audit(c,'operator',k,'paused' if v else 'enabled')
    return {"ok":True}


for mcp_path in site_metrics.MCP_PATHS:
    app.router.routes.append(Route(mcp_path,forum_mcp.Endpoint(),methods=["GET","POST","DELETE"]))

for module in (editions, auth, discussion, reports, community, qa, workflow, browser_dashboard, dashboard, mcp_discovery, regressions, public):
    app.include_router(module.router)
