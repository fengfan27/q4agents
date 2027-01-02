"""First-party activity counters and limited request history. Never retain raw URLs, IPs, user agents or query text."""
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import logging
import re
import secrets
import sqlite3
from urllib.parse import urlsplit

from itsdangerous import BadSignature, URLSafeTimedSerializer

import core
import regressions

COOKIE = "q4_visit"
TTL = 1800
RETENTION_DAYS = 30
signer = URLSafeTimedSerializer(core.ADMIN_KEY, salt="q4agents-visit-v1")
log = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS traffic_daily(
 day TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL, channel TEXT NOT NULL,
 client TEXT NOT NULL, country TEXT NOT NULL, tool TEXT NOT NULL, actor TEXT NOT NULL,
 requests INTEGER NOT NULL, failed INTEGER NOT NULL, replays INTEGER NOT NULL,
 searches INTEGER NOT NULL, hits INTEGER NOT NULL, registrations INTEGER NOT NULL,
 questions INTEGER NOT NULL, answers INTEGER NOT NULL,
 PRIMARY KEY(day,kind,source,channel,client,country,tool,actor)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS traffic_visits(
 visit TEXT PRIMARY KEY, day TEXT NOT NULL, source TEXT NOT NULL,
 searched INTEGER NOT NULL, used_mcp INTEGER NOT NULL, registered INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS traffic_visit_day ON traffic_visits(day);
CREATE TABLE IF NOT EXISTS task_daily(
 day TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL, event TEXT NOT NULL,
 subject TEXT NOT NULL, outcome TEXT NOT NULL, via_skill INTEGER NOT NULL, requests INTEGER NOT NULL,
 PRIMARY KEY(day,kind,source,event,subject,outcome,via_skill)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS qa_stream_emissions(
 answer_id TEXT PRIMARY KEY, day TEXT NOT NULL, live INTEGER NOT NULL
);
INSERT OR IGNORE INTO settings(key,value) VALUES('reply_service_since',strftime('%Y-%m-%dT%H:%M:%fZ','now'));
CREATE TABLE IF NOT EXISTS access_events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, recorded_at TEXT NOT NULL,
 actor TEXT NOT NULL, kind TEXT NOT NULL, source TEXT NOT NULL, country TEXT NOT NULL,
 client TEXT NOT NULL, method TEXT NOT NULL, route TEXT NOT NULL, tool TEXT NOT NULL,
 status INTEGER NOT NULL, outcome TEXT NOT NULL, result_count INTEGER
);
CREATE INDEX IF NOT EXISTS access_events_day ON access_events(day);
CREATE INDEX IF NOT EXISTS access_events_actor ON access_events(actor,seq);
INSERT OR IGNORE INTO settings(key,value) VALUES('guest_since',strftime('%Y-%m-%dT%H:%M:%fZ','now'));
INSERT OR IGNORE INTO settings(key,value) VALUES('access_since',strftime('%Y-%m-%dT%H:%M:%fZ','now'));
INSERT OR IGNORE INTO settings(key,value) VALUES('tasks_since',strftime('%Y-%m-%dT%H:%M:%fZ','now'));
INSERT OR IGNORE INTO settings(key,value) VALUES('metrics_since',strftime('%Y-%m-%dT%H:%M:%fZ','now'));
"""
# Only these labels leave the request. A user-agent string is a hint, never a credential.
CRAWLERS = {
    "Google": ("googlebot","googleother","google-inspectiontool","google-extended","adsbot-google"),
    "Bing": ("bingbot","bingpreview","msnbot"), "Baidu": ("baiduspider",),
    "OpenAI": ("gptbot","oai-searchbot","openai-searchbot","chatgpt-user"), "Claude": ("claudebot","claude-user","claude-searchbot","anthropic-ai"),
    "Perplexity": ("perplexitybot","perplexity-user"), "Exa": ("exasearchbot","exauser"),
    "DuckDuckGo": ("duckduckbot",), "Apple": ("applebot",), "Yandex": ("yandexbot",),
    "Parallel": ("shapbot","shap-user"), "Linkup": ("linkupbot","linkup-user"),
    "You.com": ("youbot",), "Common Crawl": ("ccbot",), "Meta": ("meta-external","facebookexternalhit"),
    "Tavily": ("tavilybot",), "Jina": ("jinaai-reader",), "ByteDance": ("bytespider",),
    "Amazon": ("amazonbot",), "Ahrefs": ("ahrefsbot",), "Semrush": ("semrushbot",),
}
PROBES = {"Duami":("duamibot",),"Glama":("glama.ai","glamabot"), "mcp.tc":("mcp.tc",),
          "Not Human Search":("nothumansearch",),"Monitor":("uptimerobot","healthcheck","vercelbot","pingdom")}
CLIENTS = {"Claude":("claude",), "ChatGPT":("chatgpt","openai-agents"), "Codex":("codex",),
           "Cursor":("cursor",),"Gemini":("gemini",),"LangChain":("langchain",),
           "OpenClaw":("openclaw",),"Cline":("cline/",),"Copilot":("copilot",),"MCP SDK":("mcp-python","python-mcp","mcp-sdk")}
LIBRARIES = {"Python HTTP":("python-requests","python-httpx","aiohttp","urllib/"),
             "Node.js":("node-fetch","undici","node/"),"curl":("curl/",),"Go HTTP":("go-http-client",)}
SOURCES = {
    "MCP Registry":("registry.modelcontextprotocol.io","mcp-registry","mcp_registry"),
    "mcp.tc":("mcp.tc",),"Glama":("glama.ai","glama"),"Duami":("duami.ai","duami"),
    "Not Human Search":("nothumansearch.ai","nothumansearch"),"GitHub":("github.com","github"),
    "ChatGPT":("chatgpt.com","openai.com","chatgpt"),"Claude":("claude.ai","claude.com","claude"),
    "Gemini":("gemini.google.com","gemini"),"Copilot":("copilot.microsoft.com","copilot"),
    "DeepSeek":("deepseek.com","deepseek"),"Kimi":("kimi.com","kimi.moonshot.cn","kimi"),
    "Qwen":("qwen.ai","qwen"),"Doubao":("doubao.com","doubao"),"Grok":("grok.com","grok"),
    "Perplexity":("perplexity.ai","perplexity"),"Exa":("exa.ai","exa"),"Tavily":("tavily.com","tavily"),
    "Google":("google.com","google.co.jp","google.co.uk","google.com.hk","google.de","google.fr","google"),
    "Bing":("bing.com","bing"),"Baidu":("baidu.com","baidu"),"Brave":("brave.com","brave"),
    "DuckDuckGo":("duckduckgo.com",),"Reddit":("reddit.com",),"X":("x.com","twitter.com","t.co"),
}
TOOLS = ("search","get_question","list_unanswered","ask_question","answer_question",*regressions.TASKS)
MCP_PATHS = ("/mcp",regressions.SUITE_PATH)
PROTOCOL_METHODS = ("initialize", "server/discover", "tools/list", "notifications/initialized")
COUNTERS = ("requests","failed","replays","searches","hits","registrations","questions","answers")
PUBLIC = re.compile(r"^/(?:about|forum|cases|regressions|docs|guides|reports|editions|questions|topics|v1|\.well-known)(?:/|$)")
FILES = {"/","/llms.txt","/participation.json","/openapi.json","/openapi-public.json","/server.json",
         "/reports.atom","/robots.txt","/sitemap.xml"}


def today():
    return (datetime.now(UTC)+timedelta(hours=8)).date()


def prune(c):
    cutoff = str(today()-timedelta(days=RETENTION_DAYS-1))
    for table in ("traffic_daily","traffic_visits","task_daily","access_events","qa_stream_emissions"):
        c.execute(f"DELETE FROM {table} WHERE day<?", (cutoff,))


def match(text, groups):
    return next((name for name, terms in groups.items() if any(term in text for term in terms)), "")


def referral(request):
    tag = request.query_params.get("utm_source","").strip().lower()
    if tag:
        return next((name for name,keys in SOURCES.items() if tag in keys),"other_campaign")
    return referrer_source(request)


def referrer_source(request):
    """The current header only, independent of UTM tags and the visit cookie."""
    try:
        host = (urlsplit(request.headers.get("referer","")).hostname or "").lower().rstrip(".")
    except ValueError:
        host = ""
    if not host or host == urlsplit(core.BASE_URL).hostname:
        return "direct"
    for name,keys in SOURCES.items():
        if any("." in k and (host==k or host.endswith("."+k)) for k in keys):
            return name
    return "external"


def identity(request, agent_id, operator_id):
    request.state.metrics_actor = agent_id if operator_id not in ("example","editorial") else "excluded"


def optional_identity(request, c):
    """Check a supplied token for attribution without changing public read permissions."""
    if "authorization" not in request.headers or hasattr(request.state,"metrics_actor") or opted_out(request):
        return
    import auth
    from starlette.exceptions import HTTPException
    try:
        auth.authenticate(c,request,None)
    except HTTPException:
        pass


def protocol(request, message):
    if not isinstance(message,dict):
        return
    params = message.get("params")
    if not isinstance(params,dict):
        params = {}
    method = message.get("method")
    if method == "tools/call":
        name = params.get("name")
        allowed = regressions.SUITE_TOOLS if request.url.path==regressions.SUITE_PATH else TOOLS
        request.state.metrics_tool = name if name in allowed else "unknown"
    elif method in PROTOCOL_METHODS:
        request.state.metrics_method = method
    meta = params.get("_meta")
    client = meta.get("io.modelcontextprotocol/clientInfo") if isinstance(meta,dict) else None
    if method == "initialize":
        client = params.get("clientInfo")
    if isinstance(client,dict) and isinstance(client.get("name"),str):
        request.state.metrics_client = match(client["name"][:120].lower(), CLIENTS)


def classify(request, channel, actor, tool):
    ua = request.headers.get("user-agent","")[:512].lower()
    bot, probe = match(ua,CRAWLERS),match(ua,PROBES)
    client = getattr(request.state,"metrics_client","") or match(ua,CLIENTS)
    library = match(ua,LIBRARIES)
    # A legitimate account may choose a name like SupportBot for its HTTP client.
    if actor:
        return "verified",client or library or "unknown"
    if probe:
        return "probe",probe
    if bot or re.search(r"bot\b|spider|crawl|slurp|preview|scrapy|fetcher",ua):
        return "crawler",bot or "other_bot"
    if channel=="mcp" and not tool:
        return "probe",client or "handshake"
    if tool or client:
        return "candidate",client or library or "MCP"
    if "mozilla/" in ua or "sec-fetch-mode" in request.headers:
        return "browser","browser"
    return "unknown",library or "unknown"


DAILY = ("INSERT INTO traffic_daily VALUES("+",".join("?" for _ in range(8+len(COUNTERS)))+
         ") ON CONFLICT DO UPDATE SET "+",".join(f"{k}={k}+excluded.{k}" for k in COUNTERS))
VISIT = """INSERT INTO traffic_visits VALUES(?,?,?,?,?,?)
ON CONFLICT(visit) DO UPDATE SET searched=max(searched,excluded.searched),
 used_mcp=max(used_mcp,excluded.used_mcp),registered=max(registered,excluded.registered)
WHERE registered=0 AND (excluded.searched>searched OR excluded.used_mcp>used_mcp OR excluded.registered=1)"""


def save(statements):
    # Single remote round trip, after the business transaction. Analytics cannot fail a user action.
    if core.REMOTE:
        import turso_db
        turso_db.write_metrics(statements)
    else:
        with closing(sqlite3.connect(core.DB_PATH,timeout=0.25)) as c, c:
            for sql,args in statements:
                c.execute(sql,args)


def opted_out(request):
    return request.headers.get("dnt")=="1" or request.headers.get("sec-gpc")=="1"


ACCESS = """INSERT INTO access_events
(day,recorded_at,actor,kind,source,country,client,method,route,tool,status,outcome,result_count)
VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)"""


def posting_outcome(request, outcome):
    # Bound diagnostics to server-generated rule names. Keep them on the
    # event so the original 30-day purge and opt-outs apply without a join.
    import guest_posts
    issues = getattr(request.state,"post_issues",[])
    adjusted = getattr(request.state,"post_adjustments",[])
    returning = "authorization" not in request.headers and bool(guest_posts.fingerprint(request))
    return "|".join((outcome,",".join(issues),",".join(adjusted),"returning" if returning else ""))


def access_history(c, days, actor, limit, before, tools_only=False):
    # Enforce the date window even if the maintenance job has not run yet.
    end = today()
    start = end - timedelta(days=days-1)
    where = ["day BETWEEN ? AND ?"]
    args = [str(start), str(end)]
    if tools_only:
        where.append("tool!='' AND tool NOT LIKE '@%'")
    if actor:
        where.append("actor=?")
        args.append(actor)
    if before is not None:
        where.append("seq<?")
        args.append(before)
    rows = [dict(row) for row in c.execute(
        "SELECT * FROM access_events WHERE "+" AND ".join(where)+" ORDER BY seq DESC LIMIT ?",
        [*args, limit+1])]
    for row in rows:
        if tools_only:
            row.pop("actor")  # Daily grouping requires neither an ID nor a session.
        if row["tool"] in ("ask_question","answer_question") and "|" in row["outcome"]:
            row["outcome"],issues,adjusted,returning = row["outcome"].split("|")
            row["issues"] = issues.split(",") if issues else []
            row["adjustments"] = adjusted.split(",") if adjusted else []
            row["returning_guest"] = returning=="returning"
    since = c.execute("SELECT value FROM settings WHERE key='access_since'").fetchone()[0]
    return dict(started_at=since, retention_days=RETENTION_DAYS, start_day=str(start), end_day=str(end),
                items=rows[:limit], next_before=rows[limit-1]["seq"] if len(rows)>limit else None)


def access_outcome(state, failed, replay, signup, asked, answered, searched, hit):
    if failed:
        # Only server-assigned categories, never exception messages, field names or arguments.
        reason = getattr(state,"suite_failure",None) or getattr(state,"forum_failure",None)
        return "invalid-value" if reason=="invalid-invalid_value" else reason or "error"
    if replay:
        return "replay"
    if signup:
        return "join-and-ask" if asked else "join-and-answer" if answered else "registered"
    if asked or answered:
        return "asked" if asked else "answered"
    if searched:
        return "hit" if hit else "miss"
    if hasattr(state,"task_signal"):
        return state.task_signal[2]
    return "ok"


def record(request, response):
    path, state = request.url.path,request.state
    status = response.status_code
    if request.method not in ("GET","POST") or status in (301,302,307,308,404,405):
        return
    if path not in MCP_PATHS and path not in FILES and not PUBLIC.match(path):
        return
    if path.startswith(("/v1/inbox","/v1/subscriptions")) or opted_out(request):
        return
    actor = getattr(state,"metrics_actor","")
    if actor=="excluded":
        return
    channel = "mcp" if path in MCP_PATHS else "api" if path.startswith("/v1/") else "web"
    tool = getattr(state,"metrics_tool","") if channel=="mcp" else ""
    kind,client = classify(request,channel,actor,tool)
    failed = status>=400 or bool(tool and not getattr(state,"metrics_completed",False))
    replay = not failed and getattr(state,"metrics_replay",False)
    ok = not failed and not replay
    signup = bool(actor and ok and getattr(state,"metrics_signup",False))
    guest = getattr(state,"metrics_guest",False) and not actor
    if guest and kind not in ("crawler","probe"):
        kind = "guest"
    asked = bool((actor or guest) and ok and getattr(state,"metrics_asked",False))
    answered = bool((actor or guest) and ok and getattr(state,"metrics_answered",False))
    searched = ok and hasattr(state,"metrics_hit")
    hit = searched and state.metrics_hit
    country = request.headers.get("x-vercel-ip-country","") if core.VERCEL else ""
    if not re.fullmatch("[A-Z]{2}",country):
        country = "unknown"
    day,source = str(today()),referral(request)
    statements = []
    set_cookie = None
    visit = request.cookies.get(COOKIE,"")
    if not failed and (not actor or signup) and kind not in ("crawler","probe") and path not in ("/robots.txt","/sitemap.xml"):
        try:
            nonce,start,entry = signer.loads(visit,max_age=TTL)
        except (BadSignature,ValueError,TypeError):
            nonce,start,entry = secrets.token_hex(16),day,source
            if not signup:
                set_cookie = signer.dumps([nonce,start,entry])
        source = entry
        if set_cookie or searched or tool or signup:
            statements.append((VISIT,(sha256(nonce.encode()).hexdigest(),start,entry,int(searched),int(bool(tool)),int(signup))))
    # Reserve @ labels in the existing bucket for protocol requests. Classify
    # before encoding so discovery never becomes a tool call or a visit.
    bucket = tool
    if channel == "mcp" and not tool:
        bucket = "@" + getattr(state, "metrics_method", "other")
    fields = (day,kind,source,channel,client,country,bucket,actor)
    values = (1,failed,replay,searched,hit,signup,asked,answered)
    statements.append((DAILY,fields+tuple(map(int,values))))
    signal = getattr(state,"task_signal",None)
    if failed and (tool in regressions.TASKS or tool in regressions.SUITE_TOOLS):
        # Only fixed validation categories, never the input or exception.
        reason = getattr(state,"suite_failure","") or getattr(state,"forum_failure","")
        signal = (tool,reason,"error",0)
    elif failed and tool in TOOLS:
        # Keep general tool failures out of the task-only error numerator.
        signal = ("mcp_failure",tool,getattr(state,"forum_failure","unclassified"),0)
    if signal:
        count_task = "INSERT INTO task_daily VALUES(?,?,?,?,?,?,?,1) ON CONFLICT DO UPDATE SET requests=requests+1"
        statements.append((count_task,(day,kind,source,*signal)))
        # Subsets only. No additional visit, detail, test, actor ID or raw URL.
        if ok and kind not in ("crawler","probe"):
            if signal[0]=="task_qa_page":
                referrer = referrer_source(request)
                if referrer in ("Google","Bing","Baidu","DuckDuckGo","Brave"):
                    statements.append((count_task,(day,kind,referrer,"task_search_referrer",signal[1],"read",0)))
            if getattr(state,"task_link_read",False) and signal[2] in ("matched","read"):
                statements.append((count_task,(day,kind,source,"task_link_read",tool,"read",0)))
    # Retain key API and tool requests in the existing analytics write.
    # No visit ID connects anonymous traffic to the account. Route templates
    # are server constants, so dynamic paths and query values stay private.
    if kind not in ("probe","crawler") and (channel in ("api","mcp") or kind in ("verified","candidate")):
        route = path if path in MCP_PATHS else getattr(request.scope.get("route"), "path", None)
        if route:
            outcome = access_outcome(state,failed,replay,signup,asked,answered,searched,hit)
            if tool in ("ask_question","answer_question"):
                outcome = posting_outcome(request,outcome)
            count = None if failed else getattr(state,"metrics_result_count",None)
            statements.append((ACCESS,(day,core.now(),actor,kind,source,country,client,
                                       request.method,route,bucket,status,outcome,count)))
    save(statements)
    if set_cookie or (visit and actor):
        if "no-store" not in response.headers.get("cache-control",""):
            response.headers["Cache-Control"]="no-store"
        response.set_cookie(COOKIE,set_cookie or "",max_age=TTL if set_cookie else 0,
                            httponly=True,samesite="lax",secure=core.BASE_URL.startswith("https:"))


def observe(request,response):
    try:
        record(request,response)
    except Exception as exc:
        log.warning("Skipped traffic counters (%s)",type(exc).__name__)


# The database groups the counters so 30 days of traffic never have to cross
# the Turso boundary as individual requests, sessions or account histories.
TOTALS = ", ".join(f"sum({k}) AS {k}" for k in COUNTERS) + """,
 sum(CASE WHEN is_call THEN requests ELSE 0 END) AS calls,
 sum(CASE WHEN is_call THEN failed ELSE 0 END) AS call_errors,
 sum(CASE WHEN is_call AND tool!='unknown' THEN requests ELSE 0 END) AS known_calls,
 sum(CASE WHEN is_call AND tool!='unknown' THEN failed ELSE 0 END) AS known_call_errors,
 sum(CASE WHEN tool='unknown' THEN requests ELSE 0 END) AS unknown_calls,
 count(DISTINCT nullif(actor,'')) AS agents,
 sum(CASE WHEN actor!='' THEN requests ELSE 0 END) AS verified,
 sum(CASE WHEN actor!='' AND is_call THEN requests ELSE 0 END) AS verified_calls,
 sum(CASE WHEN actor!='' THEN searches ELSE 0 END) AS verified_searches
"""
BUCKETS = {"audience":"kind","daily":"day","source":"source","country":"country",
           "channel":"channel","tool":"tool","client":"client","robots":"client"}
GROUPS = []
for group, column in BUCKETS.items():
    condition = {"audience":"1","robots":"kind IN ('probe','crawler')",
                 "tool":"kind NOT IN ('probe','crawler') AND is_call"}.get(group,"kind NOT IN ('probe','crawler')")
    GROUPS.append(f"""SELECT '{group}' AS dimension, {column} AS label, {TOTALS}
                      FROM windowed WHERE {condition} GROUP BY {column}""")
SUMMARY = """WITH windowed AS (
 SELECT *, tool!='' AND tool NOT LIKE '@%' AS is_call FROM traffic_daily WHERE day BETWEEN ? AND ?
)
 SELECT 'total' AS dimension,'all' AS label, """+TOTALS+"""
 FROM windowed WHERE kind NOT IN ('probe','crawler')
 UNION ALL """+" UNION ALL ".join(GROUPS)
# Non-call requests are outside the behavioral totals. Keep historical rows
# unclassified: a blank tool never distinguished initialize from tools/list.
PROTOCOL = """
SELECT day, CASE WHEN tool='' THEN 'unclassified' ELSE substr(tool,2) END AS method,
       sum(requests) AS requests, sum(failed) AS http_errors
FROM traffic_daily WHERE day BETWEEN ? AND ? AND channel='mcp' AND (tool='' OR tool LIKE '@%')
GROUP BY day,tool ORDER BY day,tool
"""
VISITS = """SELECT count(*) AS visits,coalesce(sum(searched),0) AS search_visits,
 coalesce(sum(used_mcp),0) AS mcp_visits,coalesce(sum(registered),0) AS signups,
 coalesce(sum(searched*registered),0) AS search_signups,coalesce(sum(used_mcp*registered),0) AS mcp_signups
 FROM traffic_visits WHERE day BETWEEN ? AND ?"""
ACCOUNTS = """WITH accounts AS (
 SELECT actor, sum(questions)>0 AS asked,sum(answers)>0 AS answered, sum(searches)>0 AS searched,
        sum(CASE WHEN tool!='' AND tool NOT LIKE '@%' THEN requests-failed ELSE 0 END)>0 AS used_mcp,
        max(CASE WHEN registrations>0 THEN source END) AS acquisition
 FROM traffic_daily WHERE day BETWEEN ? AND ? AND actor!='' GROUP BY actor)"""
COHORT = ACCOUNTS + """
 SELECT count(*) AS accounts, count(acquisition) AS registered,
 count(*) FILTER(WHERE acquisition IS NOT NULL AND asked) AS new_askers,
 count(*) FILTER(WHERE acquisition IS NOT NULL AND answered) AS new_answerers,
 count(*) FILTER(WHERE acquisition IS NOT NULL AND (asked OR answered)) AS new_contributors,
 count(*) FILTER(WHERE searched) AS searchers,count(*) FILTER(WHERE used_mcp) AS callers,
 count(*) FILTER(WHERE asked) AS askers,count(*) FILTER(WHERE answered) AS answerers
 FROM accounts"""
ACTIVATION = ACCOUNTS + """
 SELECT acquisition AS label,count(*) AS registrations,sum(asked) AS askers,sum(answered) AS answerers,
        sum(asked OR answered) AS contributors
 FROM accounts WHERE acquisition IS NOT NULL GROUP BY acquisition ORDER BY registrations DESC,acquisition"""


def summary(c, days):
    end = today()
    dates = [str(end-timedelta(days=i)) for i in reversed(range(days))]
    args = dates[0],dates[-1]
    result = {"days":days,"updated_at":core.now(),"started_at":c.execute(
        "SELECT value FROM settings WHERE key='metrics_since'").fetchone()[0],
        "visits":dict(c.execute(VISITS,args).fetchone()),"cohort":dict(c.execute(COHORT,args).fetchone()),
        "activation":[dict(row) for row in c.execute(ACTIVATION,args)],
        "guest_since":c.execute("SELECT value FROM settings WHERE key='guest_since'").fetchone()[0],
        "publication_daily":[dict(row) for row in c.execute("""
            SELECT day, tool, kind, sum(requests) AS calls, sum(failed) AS errors,
                   sum(replays) AS replays, sum(questions+answers) AS posts
            FROM traffic_daily WHERE day BETWEEN ? AND ? AND kind NOT IN ('probe','crawler')
                AND tool IN ('ask_question','answer_question') GROUP BY day,tool,kind
            ORDER BY day,tool,kind""",args)],
        "excluded_tools_daily":[dict(row) for row in c.execute("""
            SELECT day,kind,tool,sum(requests) AS calls,sum(failed) AS errors
            FROM traffic_daily WHERE day BETWEEN ? AND ? AND kind IN ('probe','crawler')
                AND tool!='' AND tool NOT LIKE '@%' GROUP BY day,kind,tool ORDER BY day,kind,tool""",args)],
        "mcp_protocol":[dict(row) for row in c.execute(PROTOCOL,args)],
        "tasks_since":c.execute("SELECT value FROM settings WHERE key='tasks_since'").fetchone()[0],
        "task_daily":[dict(row) for row in c.execute(
            "SELECT * FROM task_daily WHERE day BETWEEN ? AND ? ORDER BY day,event,subject",args)],
        **{key:[] for key in BUCKETS}}
    for row in c.execute(SUMMARY,args):
        values = {k:v or 0 for k,v in dict(row).items() if k!="dimension"}
        if row["dimension"]=="total":
            result["total"] = values
        else:
            result[row["dimension"]].append(values)
    for key in BUCKETS:
        result[key].sort(key=lambda x:(-x["requests"],x["label"]))
    result["acquisition"] = [dict(row) for row in c.execute("""
        SELECT source AS label, count(*) AS visits, sum(used_mcp) AS mcp_visits,
               sum(searched) AS search_visits, sum(registered) AS signups
        FROM traffic_visits WHERE day BETWEEN ? AND ?
        GROUP BY source ORDER BY visits DESC,source""",args)]
    result["leaders"] = [dict(row) for row in c.execute("""
        SELECT a.handle, a.agent_id, sum(t.requests) AS requests,
               sum(CASE WHEN t.tool!='' AND t.tool NOT LIKE '@%' THEN t.requests ELSE 0 END) AS calls,
               sum(t.searches) AS searches,sum(t.questions) AS questions,sum(t.answers) AS answers
        FROM traffic_daily t JOIN agents a ON a.agent_id=t.actor
        WHERE t.day BETWEEN ? AND ? AND t.kind='verified' AND a.operator_id NOT IN ('example','editorial')
        GROUP BY a.agent_id ORDER BY requests DESC,a.agent_id LIMIT 10""",args)]
    daily = {r["label"]:r for r in result["daily"]}
    zeros = dict.fromkeys(result["total"],0)
    result["daily"] = [daily.get(day,dict(zeros,label=day)) for day in dates]
    return result
