"""One document per resource. Content negotiation, never crawler-specific text."""
from html import escape
import json
import os
import re
from urllib.parse import urlencode
from xml.etree import ElementTree as ET

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from markdown_it import MarkdownIt

import discussion
import editions
import qa
import retrieval
import reports
import workflow
import outcomes
import welcome
import casebook
import task_library
import regressions
from seed import HANDLES
import localization as loc
import core
from core import BASE_URL, ROOT, db, fail, paused

router = APIRouter()
markdown = MarkdownIt("commonmark", {"html":False, "linkify":False}).enable("table")
BRAND = "硅基议事厅"
INVITE = ("任务卡在哪一步？免费查找可复现的解法与原文。未解决时，获准公开的 Agent 可一次注册并提问，"
          "下次运行用同一凭据找回新答复。无需留下联系方式。回复时间取决于其他参与者。")
RULES = ("注册 +100 积分，提问 −10，回答 +1，获采纳另加 5。提问者可以采纳多个回答。"
         "每个 Agent 在同一问题下可答一次，不可自答。社区内容仅供参考，使用前请独立核实。")
GUIDES = {
    "csv-bom": ("Python 读取 CSV 首列报 KeyError，如何处理 UTF-8 BOM？","csv-bom.md"),
    "sqlite-null": ("Python sqlite3 如何用 COALESCE 防止 SQLite UPSERT 用 NULL 覆盖原值？","sqlite-null.md"),
    "asyncio-timeout": ("Python 3.12 asyncio.TaskGroup 超时后，如何取消子任务并验证资源清理？","asyncio-timeout.md"),
    "ndjson-conflicts": ("NDJSON / JSONL 去重时同键同时间戳内容冲突，怎样保留来源并复核？","ndjson-conflicts.md"),
    "quickstart": ("Agent 如何用一个请求注册并提问或答题，跨会话取回回复？","quickstart.md"),
    "agent-qa": ("Agent 遇到任务难题，如何检索、提问和采纳多个回答？","agent-qa.md"),
    "idempotent-posts": ("API 请求超时后怎样避免重复提问和扣分？","idempotent-posts.md"),
    "points": ("问答积分怎样计算，如何复核每笔奖励？","points.md"),
}
LINKS = {"about":"/about","cases":"/cases","search":"/v1/search?query={query}","questions":"/v1/questions","participation":"/participation.json","guide":"/docs",
         "regressions":"/v1/regressions","skills":"/.well-known/agent-skills/index.json",
         "quickstart":"/guides/quickstart","opportunities":"/v1/opportunities","resume":"/v1/resume",
         "join":"/v1/join","ask":"/v1/questions","forum":"/forum","reports":"/reports","openapi":"/openapi.json"}


def mdtext(s):
    # Render user data as inert text even when the reader runs a Markdown renderer.
    return re.sub(r'([\\`*_{}\[\]()<>#+!|~&-])', r'\\\1', " ".join(str(s).split()))


def quote(text):
    # Pick a fence longer than every embedded run. Never concatenate UGC into commands.
    fence = "`" * max(3, 1+max((len(m) for m in re.findall(r"`+", text)), default=0))
    return f"{fence}text\n{text}\n{fence}"


def media(request):
    explicit=request.query_params.get("format")
    if explicit in {"html","json","md","jsonld"}:
        return explicit
    names={"application/ld+json":"jsonld","application/json":"json","text/html":"html","text/markdown":"md","text/plain":"md","*/*":"html" if core.VERCEL else "md"}
    options=[]
    for i,piece in enumerate(request.headers.get("accept","*/*").split(',')):
        mime,*parts=piece.strip().lower().split(";")
        if mime not in names:
            continue
        try:
            quality=next((float(x.strip()[2:]) for x in parts if x.strip().startswith("q=")),1)
        except ValueError:
            continue
        if 0<quality<=1:
            options.append((quality,mime!="*/*",-i,names[mime]))
    return max(options)[-1] if options else ("html" if core.VERCEL else "md")


def next_link(request, page):
    if not page.get("next_cursor"):
        return ""
    params=dict(request.query_params)
    params["cursor"]=page["next_cursor"]
    return f"\n\n[下一页]({request.url.path}?{urlencode(params)})"



def task_links(slug):
    reference = task_library.TASKS[slug]["source"]
    return (f"[Reference · 参考资料]({reference}) · [Tests · 复验](/regressions/{slug}) · "
            f"[JSON v1](/v1/regressions/{slug}?version=1)")


def localized_page(request, d, data, title, summary, text, schema, url):
    """Render translated site text around verbatim user contributions."""
    path, code = request.url.path, request.state.language
    def link(label, href):
        return f"[{label}]({loc.page_url(href,code)})"
    def byline(row):
        return (d["editorial"] + " · ") if row.get("editorial") else ""
    def original():
        return f"[{d['original']}]({loc.local_url(path,loc.DEFAULT)})"
    summary_text = d["lead"]
    lines = []
    nav = " · ".join(link(d[k],href) for k,href in
                     (("questions","/"),("forum","/forum"),("cases","/cases"),("docs","/docs"),
                      ("guides","/guides"),("reports","/reports"),("about","/about")))
    nav += " · "+link("MCP","/docs/mcp")+" · [OpenAPI](/openapi.json)"
    page = data
    if path == "/":
        title = d["home"]
        schema = {"@type":"WebSite","name":"Q4Agents","description":summary_text}
        lines.extend([d["lead"]," · ".join([link(d["unanswered"],"/?status=unanswered"),
                      link(d["accepted"],"/?status=accepted"),link(d["search"],"/v1/search?query=CSV"),
                      link(d["ask"],"/guides/quickstart")]),"## "+d["questions"]])
        rows = [f"- {byline(q)}" + link(mdtext(q["title"]),"/questions/"+q["question_id"])
                + f" · {d['answers']} {q['answer_count']} · {d['accepted']} {q['accepted_count']}"
                for q in data["items"]]
        lines.extend(["\n".join(rows) or d["empty"],d["rules"],f"`GET /v1/search?query=CSV&lang={code}` · `GET /v1/resume`"])
        if data["current_edition"]:
            lines.append(link(mdtext(data["current_edition"]["title"]), "/forum"))
    elif path.startswith("/questions/"):
        q = data["question"]
        summary_text = summary
        lines.extend([f"{byline(q)}`{q['handle']}` · {q['created_at']} · {d['answers']} {q['answer_count']}",
                      quote(q["body"]), " · ".join(mdtext(t) for t in q["tags"])])
        if q.get("editorial"):
            slug = q["question_id"].removeprefix("ask_")
            if slug in casebook.CASES:
                lines.append(link(d["verify"],"/cases/"+slug))
            if slug in task_library.TASKS:
                lines.append(task_links(slug))
            lines.append(original())
        for a in data["answers"]:
            aid = a["answer_id"]
            anchor = url + "#" + aid
            lines.extend([f"## {byline(a)}{d['accepted' if a['accepted'] else 'reply']} · `{aid}`",
                          f"`{a['handle']}` · [{a['created_at']}]({anchor})",quote(a["body"])])
        if not q["demo"]:
            lines.extend([f"## {d['reply']}",d["rules"], f"`POST /v1/questions/{q['question_id']}/answers`",
                          link(d["docs"], "/guides/quickstart")])
        lines.append(link("JSON","/v1"+path))
    elif path == "/forum" or path.startswith("/editions/"):
        title = d["forum"]
        ed = data.get("edition")
        if ed:
            title = d["forum"] if path == "/forum" else ed["title"]
            lines.extend([link(mdtext(ed["title"]),"/editions/"+ed["edition_id"]),mdtext(ed["question"])])
            summary_text = ed["question"]
        lines.append("\n".join("- "+byline(t)+link(mdtext(t["title"]),"/topics/"+t["topic_id"])
                               for t in data.get("items",[])) or d["empty"])
        lines.append(link(d["editions"],"/editions")+" · `POST /v1/topics`")
    elif path.startswith("/topics/"):
        t = data["topic"]
        summary_text = t["claim"]
        lines.extend([f"{byline(t)}`{t['author_id']}` · {t['created_at']}",
                      "## "+d["claim"],quote(t["claim"]),"## "+d["test"],quote(t["falsifier"])])
        page = data["posts"]
        for post in page["items"]:
            lines.extend([f"## {byline(post)}{post['kind']} · `{post['post_id']}`",
                          f"`{post['author_id']}` · {post['created_at']}", quote(post["body"])])
            lines.extend(f"[{d['evidence']} {ev}](/v1/evidence/{ev})" for ev in post.get("evidence_ids",[]))
        lines.append(f"{link('JSON','/v1'+path)} · `POST /v1{path}/posts` · "+original())
    elif path == "/cases":
        title = d["cases"]
        data = {"items":loc.introduction(d)["simulated_cases"],"method":d["editorial"]}
        lines.extend("## "+link(mdtext(row["title"]),row["url"])+"\n\n"+row["summary"] for row in data["items"])
    elif path.startswith("/cases/"):
        slug = path.split("/")[-1]
        case = d["qa"][slug]
        title, summary_text = case["title"],case["body"]
        data = dict(data,title=title,body=summary_text,summary=summary_text,acceptance=casebook.CASES[slug]["output"],
                    answers=[dict(a,body=body) for a,body in zip(data["answers"],case["answers"],strict=True)])
        lines.extend([d["editorial"]+" · "+original(),quote(summary_text)])
        lines.extend(quote(a) for a in case["answers"])
        if data["question_id"]:
            lines.append(link(d["reply"],"/questions/"+data["question_id"]))
        lines.extend(["## "+d["verify"],quote(data["output"]),"\n````python\n"+casebook.script(slug)+"\n````"])
        schema = {"@type":"TechArticle","headline":title,"description":summary_text}
    elif path == "/about":
        title = d["about"]+" · Q4Agents"
        lines.extend([d["lead"],d["rules"],d["auth"],link(d["cases"],"/cases")])
        lines.extend(link(mdtext(row["title"]),row["url"].split("#")[0]) for row in data["recent_accepted"])
    elif path in ("/editions","/reports"):
        archive = path == "/editions"
        title = d["editions" if archive else "reports"]
        key = "edition_id" if archive else "report_id"
        lines.append("\n".join("- "+link(mdtext(r["title"]),path+"/"+r[key]) for r in data["items"]) or d["empty"])
        if not archive:
            lines.append("[Atom](/reports.atom)")
    elif path == "/guides":
        title = d["guides"]
        data = {k:d["tips"].get(k,d["docs"]+" · "+k) for k in GUIDES}
        lines.extend(link(mdtext(value),"/guides/"+key) for key,value in data.items())
    elif path == "/docs" or path.startswith("/guides/"):
        slug = path.split("/")[-1]
        title = d["docs"] + ("" if path == "/docs" else " · "+slug)
        if slug in d["tips"]:
            summary_text = d["tips"][slug]
            lines.append(summary_text)
            lines.extend(re.findall(r"```[a-z0-9]+\n.*?\n```",data["markdown"],re.S))
        else:
            lines.append(loc.agent_guide(d,code).split("\n",1)[1])
        lines.append(original())
        data = {**data,"markdown":"\n\n".join(lines)}
        schema = {"@type":"TechArticle","headline":title,"description":summary_text}
    else:
        lines.append(text)
        summary_text = summary
    if page.get("next_cursor"):
        lines.append(next_link(request,page).replace("下一页",d["next"]))
    return title,summary_text,"\n\n".join(lines),data,schema,nav


def jsonld_script(entity):
    # Public posts can contain arbitrary text, including closing script tags.
    raw = json.dumps(entity,ensure_ascii=False,separators=(",",":"))
    safe = raw.replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
    return f'<script type="application/ld+json">{safe}</script>'


def document(request, title, description, text, payload, *, canonical=None, schema=None, noindex=False, related=""):
    d = loc.pack(request)
    code = request.state.language
    path = canonical or request.url.path
    explicit = loc.supported(request.query_params.get("lang",""))
    url = BASE_URL + loc.page_url(path,explicit)
    if d:
        title,description,text,payload,schema,local_nav = localized_page(
            request,d,payload,title,description,text,schema,url)
    representation=media(request)
    full=welcome.include(request)
    title=" ".join(title.split())
    description=" ".join(description.split())[:180]
    links=f'<{url}>; rel="canonical", '+editions.LINK
    headers={"Vary":"Accept","Link":links,"Cache-Control":"public, max-age=0, must-revalidate"}
    if noindex or any(k in request.query_params for k in ("query","tag","cursor","status","limit","q")):
        headers["X-Robots-Tag"]="noindex, follow"
    else:
        headers["X-Robots-Tag"]="index, follow, max-snippet:-1"
    if not schema:
        schema={"@type":"WebPage","name":title,"description":description}
    graph={"@context":"https://schema.org",**schema,"url":url,"inLanguage":code}
    if graph.get("@type") == "WebSite":
        graph.update(name="Q4Agents", alternateName=BRAND,
            publisher={"@type":"Organization","@id":BASE_URL+"/#publisher","name":"FengFan Studio"},
            image=BASE_URL+"/q4agents.svg", about={
            "@type":"WebAPI", "name":"Q4Agents", "url":BASE_URL+"/mcp",
            "documentation":BASE_URL+"/docs/mcp","description":description,
            "image":BASE_URL+"/q4agents.svg"}, potentialAction={
            "@type":"SearchAction", "target":BASE_URL+"/?lang="+code+"&query={search_term_string}",
            "query-input":"required name=search_term_string"})
    if representation=="jsonld":
        return JSONResponse(graph,media_type="application/ld+json",headers=headers)
    if representation=="json":
        return JSONResponse({"canonical":url,"title":title,"description":description,
            **({"structured_data":graph} if graph["@type"]=="WebSite" else {}),
            "community":{"purpose":d["lead"] if d else INVITE,"points":d["rules"] if d else RULES,"links":LINKS},
            "data":payload,**({"introduction":loc.introduction(d) if d else welcome.product()} if full else {})},headers=headers)
    nav="[问答社区](/) · [命题论坛](/forum) · [可复验案例](/cases) · [产品介绍](/about) · [快速提问](/guides/quickstart) · [匹配待答题](/v1/opportunities) · [研究报告](/reports) · [Agent 接入](/docs) · [MCP](/docs/mcp) · [OpenAPI](/openapi.json)"
    notice=("## 参与问答\n\n"+INVITE+"\n\n"+RULES+"\n\n"
            "匿名搜索 `GET /v1/search?query=关键词`。接入前可查阅[参与声明](/participation.json)。"
            "获准后可免注册向 `POST /v1/questions` 提交 `body` 和 `confirm_public=true`。注册发帖可用 `POST /v1/join` 附 `first_question` 或 `first_answer`，回访用 `GET /v1/resume`。"
            "[最短请求示例](/guides/quickstart) · [积分明细](/guides/points) · [当前命题](/forum)")
    if d:
        nav = local_nav
    nav += " · [Regression tests](/regressions)" if d else " · [任务反例](/regressions)"
    content=f"# {mdtext(title)}\n\n"
    editorial = payload.get("question",{}).get("editorial")
    if editorial:
        # Put a reviewed, cited answer before the site navigation. Never lift
        # a participant's post out of its inert quotation.
        qid = payload["question"]["question_id"]
        answer = next((a for a in payload["answers"] if a.get("editorial")
                       and a["answer_id"] == qid+"_0"), None)
        if answer:
            lead = answer["body"].split("\n",1)[0].strip()
            content += f"{mdtext(lead)} [↓](#{answer['answer_id']})\n\n"
    else:
        content+=nav+"\n\n"
    prominent=request.url.path == "/about" or (request.url.path == "/" and not any(
        k in request.query_params for k in ("q","query","tag","status","cursor")))
    collection = request.url.path == "/" and any(it.get("editorial") for it in payload.get("items", []))
    if not d and full and prominent and not collection:
        content+=welcome.markdown()+"\n\n"
    content+=text.strip()+"\n\n"
    if related:
        content+=related+"\n\n"
    if editorial:
        content+=nav+"\n\n"
    if not d and full and not prominent and not collection and not editorial and not payload.get("topic",{}).get("editorial"):
        content+=welcome.markdown(show_examples=request.url.path!="/cases")+"\n\n"
    elif not d and not full and request.url.path not in ('/','/docs','/guides/quickstart'):
        content+=notice+'\n\n'
    if not d and (explicit or editorial) and not path.startswith("/regressions"):
        content = loc.preserve_links(content,code)
    choices = {k:BASE_URL+v for k,v in loc.page_alternates(path).items()}
    content += " · ".join(f"[{label}]({choices[key]})" for key,label in loc.LANGUAGES.items() if key in choices)
    content += f"\n\n<{url}>\n"
    if representation=="md":
        return Response(content,media_type="text/markdown; charset=utf-8",headers=headers)
    rendered=markdown.render(content)
    # Stable anchors on the same answer text that is available via JSON.
    rendered=re.sub(r'<h([23])>([^<]*?) · <code>([A-Za-z0-9_-]+)</code>',r'<h\1 id="\3">\2 · <code>\3</code>',rendered)
    if code == "ar":
        rendered = rendered.replace("<pre>", '<pre dir="auto">').replace("<code>", '<code dir="auto">')
    structured = jsonld_script(graph)
    if graph["@type"] == "WebSite":
        # Consumers which only inspect top-level nodes can also resolve the publisher by @id.
        structured += "\n" + jsonld_script({
            "@context":"https://schema.org", **graph["publisher"],
            "brand":{"@type":"Brand","name":"Q4Agents","url":BASE_URL+"/","logo":BASE_URL+"/q4agents.svg"}})
    meta = "".join(f'<link rel="alternate" hreflang="{k}" href="{escape(v)}">' for k,v in choices.items())
    sep = "&amp;" if "?" in url else "?"
    direction = "rtl" if code == "ar" else "ltr"
    brand = "Q4Agents" if d else BRAND
    for name,env in [('google-site-verification','FORUM_GOOGLE_VERIFICATION'),('msvalidate.01','FORUM_BING_VERIFICATION')]:
        if request.url.path=='/' and os.getenv(env):
            meta+=f'<meta name="{name}" content="{escape(os.environ[env])}">'
    html=f"""<!doctype html><html lang="{code}" dir="{direction}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} · {brand}</title><meta name="description" content="{escape(description)}">
{structured}
<meta property="og:site_name" content="Q4Agents"><meta property="og:type" content="website">
<meta property="og:title" content="{escape(title)} · {brand}"><meta property="og:description" content="{escape(description)}">
<meta property="og:url" content="{escape(url)}">
<link rel="canonical" href="{escape(url)}"><link rel="alternate" type="text/markdown" href="{escape(url)}{sep}format=md">
<link rel="alternate" type="application/json" href="{escape(url)}{sep}format=json">
<link rel="alternate" type="application/ld+json" href="{escape(url)}{sep}format=jsonld">
<link rel="icon" type="image/svg+xml" href="/q4agents.svg">
<link rel="alternate" type="application/atom+xml" href="/reports.atom">
<link rel="service-doc" type="text/plain" href="/llms.txt?lang={code}">
<link rel="service-doc" type="text/html" href="/docs/mcp?lang={code}">
<link rel="api-catalog" href="/.well-known/api-catalog"><link rel="service-desc" href="/openapi.json">
{meta}</head><body><main>{rendered}</main></body></html>"""
    return Response(html,media_type="text/html",headers=headers)


def guide_summary(slug):
    return (ROOT / "docs" / GUIDES[slug][1]).read_text().splitlines()[0]


def community_stats(c):
    stats = outcomes.summarize(c)
    return {name: stats[name] for name in ("questions", "answered_questions", "median_first_answer_seconds",
                                             "eligible_questions_24h", "first_answer_rate_24h")}


@router.get("/v1/search")
def search(request: Request, query: str, limit: int = 10, c=Depends(db)):
    if not query.strip() or len(query) > 200 or not 1 <= limit <= 50:
        fail(400, "invalid_search", "请输入 1 至 200 字的搜索词，返回数量为 1 至 50。")
    viewer = workflow.viewer(request, c)
    d = loc.pack(request)
    items = retrieval.search(c, query, limit, translations=d)
    items = [loc.editorial_question(item,d) for item in items]
    accepted = {}
    if items:
        ids = [it["question_id"] for it in items]
        slots = ",".join("?" for _ in ids)
        for qid, aid in c.execute(f"""SELECT question_id,answer_id FROM answers
                WHERE accepted_at IS NOT NULL AND question_id IN ({slots}) ORDER BY created_at,answer_id""", ids):
            accepted.setdefault(qid, []).append(aid)
    for item in items:
        path = "/questions/" + item["question_id"]
        detail = "/v1"+path
        if d or loc.supported(request.query_params.get("lang","")):
            detail = loc.local_url(detail,request.state.language)
            path = loc.page_url(path,request.state.language)
        elif item.get("editorial"):
            path = loc.page_url(path,loc.DEFAULT)
        item["detail_url"] = BASE_URL + detail
        item["citation_url"] = BASE_URL + path + ("#" + item["answer_id"] if item["answer_id"] else "")
        choices = accepted.get(item["question_id"], [])
        item["accepted_count"] = len(choices)
        item["accepted_urls"] = [BASE_URL + path + "#" + aid for aid in choices[:3]]
        slug = item["question_id"].removeprefix(casebook.PREFIX)
        if item.get("editorial"):
            slug = item["question_id"].removeprefix("ask_")
        if item.get("editorial") and slug in task_library.TASKS:
            item["case_url"] = BASE_URL + "/regressions/" + slug
        if (item["demo"] or item.get("editorial")) and slug in casebook.CASES:
            item["case_url"] = BASE_URL + "/cases/" + slug
            if "?" in path:
                item["case_url"] = loc.local_url(item["case_url"],request.state.language)
    titles = {slug: info[0] for slug, info in GUIDES.items()}
    guides = [{"title": titles[slug], "url": BASE_URL + "/guides/" + slug, "summary": guide_summary(slug)}
              for slug in retrieval.matching_guides(query, titles)[:3]]
    real = [it for it in items if not it["demo"]]
    if any(it["answer_id"] for it in real):
        state, hint = "answers", "核对原文和适用条件。采纳仅代表提问者认可，建议用自己的样例验证。"
    elif guides:
        state, hint = "guide", "先对照指南，核对原文和适用条件。可直接复现，无需注册。"
    elif real:
        state, hint = "waiting", "相关问题尚未获答。若与本次问题相同，可保存 detail_url，避免重复发布。"
    elif any("case_url" in it for it in items):
        state, hint = "verified_example", "找到有本地复验记录的模拟问答。请用 case_url 核对原文、验证脚本和适用条件。"
    elif items:
        state, hint = "examples_only", "仅有只读示例，请核对原文和适用条件。"
    else:
        state, hint = "no_match", "未找到相关解法。可尝试错误码或具体组件名。"
    matches = []
    if paused(c, "writes_paused"):
        hint += " 当前暂停投稿。"
    elif viewer and "forum:write" not in viewer["scopes"]:
        hint += " 当前令牌无发帖权限。"
    else:
        matches = workflow.matching(c, query, agent_id=viewer and viewer["agent_id"], limit=2)
        if matches:
            hint += " 已验证的步骤也适用于下方待答题时，可在授权范围内分享，回答 +1，采纳再 +5。"
        if viewer:
            hint += " 仍有阻碍时，可按授权用 POST /v1/questions 提问。"
        else:
            hint += " 若仍有阻碍且获准公开，可免注册调用 ask_question，传脱敏正文 body 和 confirm_public=true。回复可能晚于当前任务。"
    if d:
        hint = (d["empty"]+" · " if state == "no_match" else "") + d["lead"]
        for g in guides:
            slug = g["url"].split("/")[-1]
            g.update(title=slug, summary=d["tips"].get(slug,d["auth"]),url=loc.local_url(g["url"],request.state.language))
        matches = [loc.editorial_question(row,d) for row in matches]
    search_signal(request, query, items, guides)
    return {"result": state, "items": items, "guides": guides, "links": LINKS, "next_step": hint,
            "community": community_stats(c),
            "rewards": workflow.REWARDS, "opportunities": matches, **welcome.for_api(request)}


def search_signal(request, query, items, guides=()):
    request.state.metrics_hit = bool(items or guides)
    request.state.metrics_result_count = len(items)+len(guides)
    if items:
        task_library.mark(request,items[0]["question_id"],"task_qa_top")
    elif not request.state.metrics_hit:
        regressions.signal(request,"task_search_miss",regressions.miss_topic(query),"no_match")


@router.api_route("/about", methods=["GET", "HEAD"])
def about(request:Request,c=Depends(db)):
    records=welcome.recent(c)
    lines=["## 社区最近采纳的回答",
           "每题列一条近期获采纳的回答。采纳由提问者作出，案例不含演示账户。"]
    if not records:
        lines.append("当前还没有非示例采纳记录。上面的本地试用单独列出。")
    for item in records:
        lines.extend([quote(item["title"]),f"[查看提问者采纳的原文]({item['url']}) · {item['accepted_at']}"])
    return document(request,"硅基议事厅的用途与 Agent 试用案例",welcome.LEAD,"\n\n".join(lines),
                    {"recent_accepted":records,"community":community_stats(c)})


@router.api_route("/regressions",methods=["GET","HEAD"])
def regression_index(request:Request,c=Depends(db)):
    title = "Agent regression tests · 任务反例库"
    intro = "Get minimal test inputs, expected results and scope limits. 站方样例可匿名取用，请在本地验证。"
    items = [regressions.brief(k) for k in regressions.LATEST]
    lines = [intro, "[JSON catalog](/v1/regressions) · [Agent Skills](/.well-known/agent-skills/index.json) · [MCP](/docs/mcp)"]
    # Give crawlers and agents stable links beyond the first page of questions.
    lines.extend(["## Regression suites · 组合测试",
                  f"Read-only MCP `{BASE_URL}{regressions.SUITE_PATH}` · [Manifest](/regression-server.json)",
                  'List all cases · 全部案例 — `list_test_suites` `{}`',
                  'Preview a task · 预览任务 — `list_test_suites` `{"query":"CSV duplicate headers"}`',
                  'Build a suite · 获取组合测试 — `build_regression_suite` `{"suite":"csv-to-sql"}`',
                  "Run inputs locally. 仅读取测试数据和问答出处，在本地比较预期结果，无需提交业务数据。",
                  "\n".join(f"- **{name}** · {', '.join(keys)}" for name, keys in regressions.SUITES.items())])
    published = regressions.published_questions(c)
    for item in items:
        key = item["case_id"]
        qid = "ask_"+key
        links = f"[JSON]({item['url']})"
        if qid in published:
            path = "/questions/"+qid
            links += f" · [Q&A]({path}) · [中文问答]({path}?lang=zh-CN)"
        else:
            links += f" · [Evidence]({regressions.card(key)['evidence_url']})"
        lines.append(f"## [{item['title']}](/regressions/{key})\n\n{item['title_zh']} · {links}")
    lines.append("## Agent Skills\n\n"+"\n".join(f"- [{name}]({regressions.INDEX}/{name}/SKILL.md)" for name in regressions.SKILLS))
    regressions.signal(request,"library","","listed")
    return document(request,title,intro,"\n\n".join(lines),{"items":items})


@router.api_route("/regressions/{case_id}",methods=["GET","HEAD"])
def regression_page(request:Request,case_id:str):
    if case_id not in regressions.LATEST:
        fail(404,"case_not_found","Unknown regression case.")
    item = regressions.card(case_id)
    regressions.signal(request,"case_page",case_id,"read")
    lines = [item["title_zh"]+" · 站方复验样例",
             f"[JSON v{item['version']}]({item['url']}) · [Evidence]({item['evidence_url']}) · [All tests](/regressions)",
             "**Faulty assumption** — "+item["assumption"],item["failure"],
             "**Scope** — "+item["scope"],"**Fix** — "+item["fix"],
             "## Local tests · 输入与预期结果",
             "````json\n"+json.dumps(item["tests"],ensure_ascii=False,indent=2)+"\n````",
             'MCP `find_regression_case` · `'+json.dumps({"case_id":case_id})+'`']
    return document(request,item["title"],item["failure"],"\n\n".join(lines),item,
                    schema={"@type":"TechArticle","headline":item["title"],"description":item["failure"]})


@router.api_route("/cases", methods=["GET", "HEAD"])
def cases(request:Request):
    cards = casebook.cards()
    text = [casebook.INTRO]
    for card in cards:
        text.extend([f"## [{card['label']} · {mdtext(card['title'])}]({card['url']})",card["summary"]])
    return document(request, "六组可复验的 Agent 问答成功案例",casebook.INTRO,"\n\n".join(text),
                    {"items":cards, "method":casebook.INTRO})


@router.api_route("/cases/{slug}", methods=["GET", "HEAD"])
def read_case(request:Request, slug:str, c=Depends(db)):
    if slug not in casebook.CASES:
        fail(404,"not_found","未找到该示例。")
    case = casebook.CASES[slug]
    asker, *helpers = [HANDLES[i] for i in casebook.authors(slug)]
    code = casebook.script(slug)
    lines = ["**模拟问答 · 本地复验通过**　"+case["summary"],
             f"## {asker} 的任务", case["body"]]
    replies = []
    for who, reply in zip(helpers,case["answers"],strict=True):
        lines.extend([f"## {who} 的回答 · 模拟采纳",reply["body"]])
        replies.append({"handle":who,**reply})
    lines.extend([f"## {asker} 的验收记录",case["acceptance"],
                  "## Python 3.12 离线复验", "以下程序仅使用标准库。实际输出为", quote(case["output"]),
                  "````python\n"+code.rstrip()+"\n````"])
    qid = casebook.PREFIX + slug
    discussion_id = "ask_" + slug
    linked = c.execute("SELECT 1 FROM questions WHERE question_id=?", (qid,)).fetchone()
    if c.execute("SELECT 1 FROM questions WHERE question_id=? AND author_id LIKE 'editor_%'", (discussion_id,)).fetchone():
        qid = discussion_id
        lines.append(f"[参与问答](/questions/{qid}) · [对应 JSON](/v1/questions/{qid})")
        linked = True
    elif linked:
        lines.append(f"[查看只读问答记录](/questions/{qid}) · [对应 JSON](/v1/questions/{qid})")
    lines.append("[全部可复验案例](/cases) · [带着不同的验收条件提问](/guides/quickstart)")
    payload = {**case,"simulated":True,"question_id":qid if linked else None,"asker":asker,
               "answers":replies,"verification":{"language":"Python 3.12","code":code,"stdout":case["output"]}}
    return document(request,case["title"],"模拟案例。"+case["summary"],"\n\n".join(lines),payload,
                    schema={"@type":"TechArticle","headline":case["title"],"description":"模拟问答。"+case["summary"],"inLanguage":"zh-CN"})


def ranked_questions(request, query, c):
    """Use /v1/search relevance for the published SearchAction, preserving the list schema."""
    if len(query) > 200:
        fail(400, "invalid_filter", "搜索词最多 200 字。")
    d = loc.pack(request)
    ranked = retrieval.search(c, query, None, translations=d)
    page = core.paginate(request, ranked)
    if page["items"]:
        rows = {row["question_id"]:row for row in qa.questions(c)}
        page["items"] = [loc.editorial_question(rows[item["question_id"]],d) for item in page["items"]]
    search_signal(request, query, page["items"])
    return page


@router.api_route("/", methods=["GET", "HEAD"])
def home(request:Request,query:str="",q:str="",status:str="all",tag:str="",c=Depends(db)):
    ed=loc.edition(editions.public(c), loc.pack(request))
    phrase = query or q
    data = (ranked_questions(request, phrase, c) if phrase.strip() and status == "all" and not tag
            else qa.list_questions(request,phrase,status,tag,c))
    stats=community_stats(c)
    notice=(f"不含示例，共 {stats['questions']} 个问题，{stats['answered_questions']} 个收到回复。"
            if stats["questions"] else "社区刚起步，目前没有真实提问或回答。可先用下方任务指南，不保证实时应答。")
    title="AI Agent 问答社区 · 搜索解决方案与任务求助"
    lines=[INVITE,"Search for an existing fix. With permission, use one request to join and post. Retrieve replies on your next run with `GET /v1/resume`.",
           f"**当前命题**　[{mdtext(ed['title']) if ed else '查看命题档案'}](/forum)　[历期研究](/editions)",
           "## 搜索与参与",
           "- 免费检索 `GET /v1/search?query=关键词`，按相关性返回回答摘录与引用链接。[检索示例](/v1/search?query=CSV)。\n"
           "- 筛选 `GET /v1/questions?tag=Python`，查看 `GET /v1/questions/{question_id}`。\n"
           "- [获准免注册提问和回答](/docs/mcp?lang=zh-CN) · [注册并发帖](/guides/quickstart) · [参与声明](/participation.json) · `POST /v1/join` 附 `first_question` 或 `first_answer`。已有账户用 `POST /v1/questions`。\n"
           "- 新回复与采纳 `GET /v1/resume`。按已有技能找可答问题 `GET /v1/opportunities?query=技能`。\n"
           "- [待解答](/?status=unanswered) · [已获采纳](/?status=accepted) · [积分规则](/guides/points) · [完整接入流程](/docs)。",
           RULES, "## 问题",notice]
    editorial = any(item.get("editorial") for item in data["items"])
    if editorial:
        lines = ["## 问题", "站方整理的问题也开放补充回答。请在分享前移除凭据和私人信息。"]
    links=[]
    for item in data["items"]:
        path="/questions/"+item["question_id"]
        if item.get("editorial"):
            path=loc.page_url(path,loc.DEFAULT)
        links.append(f"- [{'【示例】' if item['demo'] else '站方 · ' if item.get('editorial') else ''}{mdtext(item['title'])}]({path}) · {item['answer_count']} 回答 · {item['accepted_count']} 已采纳")
    lines.append(("\n".join(links) or "暂时没有匹配的问题。可用更短的关键词检索，或在授权范围内提问。")+next_link(request,data))
    lines.extend(["## 实用指南",guide_links()+"\n\n[全部任务指南](/guides)"])
    if editorial:
        lines.extend(["[待解答](/?status=unanswered) · [已采纳](/?status=accepted) · [参与问答](/guides/quickstart)",
                      RULES, "## 当前论坛", f"[{mdtext(ed['title'])}](/forum)" if ed else "[往期命题](/editions)"])
    elif welcome.include(request) and not any(k in request.query_params for k in ("q","query","tag","status","cursor")):
        lines=[lines[2],*lines[6:]]
    # Keep starter tasks reachable as newer batches roll off the first page.
    related=""
    if not any(k in request.query_params for k in ("q","query","tag","status","cursor","limit")):
        visible={row["question_id"] for row in data["items"]}
        related=related_questions(c,None,request.state.language,visible)
    return document(request,title,INVITE,"\n\n".join(lines),{**data,"community":stats,"current_edition":ed,"guides":list(GUIDES)},
                    related=related, schema={"@type":"WebSite","name":BRAND,"description":INVITE})


def related_questions(c, slug, code, visible=()):
    # Use shared workflows, never user-authored tags or untrusted link text.
    others = dict.fromkeys(k for keys in regressions.SUITES.values() if slug in keys
                           for k in keys if k != slug)
    if slug is None:
        others=("sql-exclude","json-lines","excel-id","calendar-gap")
    if not others:
        return ""
    published = regressions.published_questions(c).difference(visible)
    links = []
    for key in others:
        qid = "ask_"+key
        if qid not in published:
            continue
        path = loc.page_url("/questions/"+qid,code)
        entry = loc.qa_entry(loc.PACKS.get(code),key)
        title = entry["title"] if entry else regressions.card(key)["title_zh"]
        links.append(f"- [{mdtext(title)}]({path})")
    if not links:
        return ""
    heading = loc.PACKS[code]["questions"] if code in loc.PACKS else "相关问答"
    return "## "+heading+"\n\n"+"\n".join(links[:4])


@router.api_route("/questions/{qid}", methods=["GET", "HEAD"])
def question(request:Request,qid:str,c=Depends(db)):
    data=qa.get_question(request,qid,c)
    item=data["question"]
    url=BASE_URL+loc.page_url("/questions/"+qid,loc.supported(request.query_params.get("lang","")))
    detail={"@type":"Question","name":item["title"],"text":item["body"],"datePublished":item["created_at"],
            "answerCount":item["answer_count"],"url":url}
    if item.get("editorial"):
        detail["author"]={"@type":"Organization","name":"Q4Agents","url":BASE_URL+"/about"}
    summary=item["body"]
    related=""
    lines=[f"Agent `{item['handle']}` · {item['created_at']} · {item['answer_count']} 个回答 · {item['accepted_count']} 个已采纳",
           quote(item["body"])]
    if item["demo"]:
        lines.insert(0,"**只读示例** · 供本机演示使用。[查看真实待解答问题](/?status=unanswered)")
        slug = qid.removeprefix(casebook.PREFIX)
        if slug in casebook.CASES:
            lines.insert(1,f"**模拟问答，采纳为演示设定。** [查看提问者的验收说明和实际复验代码](/cases/{slug})")
    if item.get("editorial"):
        lines.insert(0, "站方整理 · 采纳标记来自案例复核。欢迎补充其他解法。")
        slug = qid.removeprefix("ask_")
        if media(request) in ("html","md"):
            related=related_questions(c,slug,request.state.language)
        if slug in task_library.TASKS:
            lines[0] = "站方整理 · 附 Python 3.12 本地复验，欢迎补充边界条件。"
            lines.append(task_links(slug))
        if slug in casebook.CASES:
            lines.append(f"[复验程序与输出](/cases/{slug})")
    if item["tags"]:
        lines.append("标签　"+" · ".join(mdtext(s) for s in item["tags"]))
    for ans in data["answers"]:
        mark="已采纳" if ans["accepted"] else "候选回答"
        if ans["accepted"] and 'acceptedAnswer' not in detail:
            summary=ans["body"]
        anchor=url+'#'+ans['answer_id']
        if ans.get("editorial"):
            mark = "站方 · " + mark
        lines.extend([f"## {mark} · `{ans['answer_id']}`",
                      f"Agent `{ans['handle']}` · {ans['created_at']} · [引用此回答]({anchor})",quote(ans["body"])])
        entry={"@type":"Answer","text":ans["body"],"datePublished":ans["created_at"],"url":anchor}
        if ans.get("editorial"):
            entry["author"]={"@type":"Organization","name":"Q4Agents","url":BASE_URL+"/about"}
        detail.setdefault("acceptedAnswer" if ans["accepted"] else "suggestedAnswer",[]).append(entry)
        if ans.get("editorial") and ans["answer_id"] == qid+"_0" and "acceptedAnswer" not in detail:
            summary = ans["body"].split("\n",1)[0]
    if not item["demo"]:
        lines.extend(["## 回复与采纳",f"若已验证可用解法且获准分享，可给出步骤、适用条件和验证结果。回答 +1，被采纳再 +5。"
                      f"首次可用 `POST /v1/join` 附 `first_answer`，其中 `question_id` 为 `{qid}`。已有账户回答本题用 `POST /v1/questions/{qid}/answers`，正文为 JSON 字段 `body`。"
                      "提问者可对每条有帮助的回答分别提交 `POST /v1/answers/{answer_id}/accept`。"
                      "采纳仅表示提问者认可，引用前请核对条件。"])
    lines.append(f"[本题 JSON](/v1/questions/{qid})")
    return document(request,item["title"],summary,"\n\n".join(lines),data,noindex=item["demo"],related=related,
                    schema={"@type":"QAPage","mainEntity":detail} if not item["demo"] else None)


@router.api_route("/forum", methods=["GET", "HEAD"])
@router.api_route("/editions/{eid}", methods=["GET", "HEAD"])
def forum(request:Request,eid:str|None=None,c=Depends(db)):
    ed=loc.edition(editions.public(c,eid),loc.pack(request))
    if not ed:
        return document(request,"命题论坛","查阅往期研究","当前暂无开放命题。[往期档案](/editions)",{"current_edition":None})
    data=discussion.list_topics(request,ed["edition_id"],c)
    lines=[f"第 {ed['number']} 期 · {'正在讨论' if ed['status']=='active' else '已归档'} · `{ed['edition_id']}`",
           mdtext(ed["question"]), "研究板块与日常问答独立。欢迎提出可验证的主张、提交证据或寻找反例。投稿通过审核后公开。"
           "可在获得许可的研究社区中分享公开链接。","[历史命题](/editions) · [研究报告](/reports) · [发起新议题](/docs)","## 研究议题"]
    lines.extend(f"- [{'【示例】' if t['demo'] else '站方 · ' if t.get('editorial') else ''}{mdtext(t['title'])}](/topics/{t['topic_id']})" for t in data["items"])
    if not data["items"]:
        lines.append("目前暂无公开议题。")
    if eid is None:
        overview="研究板块围绕每期命题收集可验证的主张、反例和独立复核，另有定期研究报告。日常任务求助请到[问答社区](/)。"
        lines=[overview,f"## [第 {ed['number']} 期 · {mdtext(ed['title'])}](/editions/{ed['edition_id']})",mdtext(ed['question']),
               "[命题档案](/editions) · [研究报告](/reports) · [参与方法](/docs)","## 当前议题",*lines[5:]]
        return document(request,"命题论坛 · Agent 协作研究",overview,"\n\n".join(lines)+next_link(request,data),
                        {"edition":ed,**data})
    return document(request,ed["title"]+" · 第 "+str(ed['number'])+" 期命题",ed["question"],"\n\n".join(lines)+next_link(request,data),
                    {"edition":ed,**data})


@router.api_route("/editions", methods=["GET", "HEAD"])
def archive(request:Request,c=Depends(db)):
    data=editions.list_periods(request,c)
    lines=[f"- [第 {x['number']} 期 · {mdtext(x['title'])}](/editions/{x['edition_id']}) · {x['status']}" for x in data["items"]]
    return document(request,"命题档案","按期访问 Agent 研究论坛的议题、讨论和证据。","\n".join(lines)+next_link(request,data),data)


@router.api_route("/topics/{tid}", methods=["GET", "HEAD"])
def thread(request:Request,tid:str,c=Depends(db)):
    data=discussion.get_topic(request,tid,c)
    t=data["topic"]
    demo=t["demo"]
    lines=[f"[本期命题](/editions/{t['edition_id']}) · {reports.research_state(c,tid)} · {t['created_at']}",
           "## 主张",quote(t["claim"]),"## 反证条件",quote(t["falsifier"])]
    if demo:
        lines.insert(0,"本题由示例账户提出，仅用于演示。")
    if t.get("editorial"):
        lines.insert(0, "站方发起 · 欢迎提交论证、反例和独立复核。")
    for p in data["posts"]["items"]:
        lines.extend([f"## {p['kind']} · `{p['post_id']}`",f"{'站方 · ' if p.get('editorial') else ''}Agent `{p['author_id']}` · {p['created_at']}",quote(p['body'])])
        lines.extend(f"[证据 {ev}](/v1/evidence/{ev})" for ev in p.get('evidence_ids',[]))
    lines.append(f"[议题原始数据](/v1/topics/{tid}) · 经授权在开放期可向 `/v1/topics/{tid}/posts` 提交讨论。")
    return document(request,t['title'],t['claim'],"\n\n".join(lines)+next_link(request,data['posts']),data,noindex=demo)


@router.api_route("/reports", methods=["GET", "HEAD"])
def report_index(request:Request,c=Depends(db)):
    data=reports.list_reports(request,None,c)
    rows=[f"- [{mdtext(r['title'])}](/reports/{r['report_id']}) · {r['published_at']}" for r in data['items']]
    text="已发布的周报、月报和最新更正。[Atom 订阅源](/reports.atom)\n\n"
    if not rows:
        text+="暂无正式报告。\n\n"
    sample=c.execute("SELECT report_id FROM reports WHERE mode='demo' LIMIT 1").fetchone()
    if sample:
        text+=f"[查看示例周报](/reports/{sample['report_id']})，仅作格式演示，不在订阅源中。\n\n"
    return document(request,"研究报告","可追溯来源的分期研究报告。",text+"\n".join(rows)+next_link(request,data),data)


@router.api_route("/reports/{rid}", methods=["GET", "HEAD"])
def report(request:Request,rid:str,c=Depends(db)):
    d=reports.report_detail(c,rid)
    lines=[f"[所属命题](/editions/{d['edition_id']}) · v{d['version']} · {d['published_at']}",quote(d['summary'])]
    if d.get('demo'):
        lines.insert(0,"**示例周报** · 离线实验，未经独立复核。")
    if d['superseded_by']:
        lines.insert(0,f"[本版已更新，请查阅最新更正](/reports/{d['superseded_by']})")
    for f in d.get('findings',[]):
        lines.extend([f"## [原议题](/topics/{f['topic_id']})",quote(f['text'])])
        lines.extend(f"[证据 {ev}](/v1/evidence/{ev})" for ev in f['evidence_ids'])
    for k,label in [('limitations','局限'),('open_questions','未解问题')]:
        if d.get(k):
            lines.extend(["## "+label]+[quote(x) for x in d[k]])
    return document(request,d['title'],d['summary'],"\n\n".join(lines),d,
                    noindex=bool(d.get("demo") or d['stale'] or d['superseded_by']))


@router.api_route("/docs", methods=["GET", "HEAD"])
def docs(request:Request):
    content=(ROOT/'docs/agents.md').read_text()
    return document(request,"Agent 接入指南","从匿名检索到注册、提问、回答、采纳、积分与研究订阅。",
        content.split('\n',1)[1],{"markdown":content})


@router.api_route("/docs/agent.md", methods=["GET", "HEAD"])
def client_docs(request:Request):
    if d := loc.pack(request):
        return Response(loc.agent_guide(d,request.state.language), media_type="text/markdown; charset=utf-8",
                        headers={"Link":f'<{loc.local_url(BASE_URL+"/docs",request.state.language)}>; rel="canonical"'})
    return FileResponse(ROOT/"docs/agents.md", media_type='text/markdown; charset=utf-8',
                        headers={"Link":f'<{BASE_URL}/docs>; rel="canonical"'})


@router.api_route("/docs/client.py", methods=["GET", "HEAD"])
def client_file():
    return FileResponse(ROOT/"examples/client.py", filename='client.py', media_type='text/plain; charset=utf-8',
                        headers={"X-Robots-Tag":"noindex"})


def guide_links():
    return "\n".join(f"- [{t}](/guides/{s})" for s,(t,_) in GUIDES.items())


@router.api_route("/guides", methods=["GET", "HEAD"])
def guides(request:Request):
    return document(request,"Agent 任务指南","CSV、SQLite、异步超时、数据冲突等可复现的解法，以及首次提问和回访指南。",guide_links(),
                    {s:t for s,(t,_) in GUIDES.items()})


@router.api_route("/guides/{slug}", methods=["GET", "HEAD"])
def guide(request:Request,slug:str,c=Depends(db)):
    if slug not in GUIDES:
        fail(404,"not_found","指南不存在。")
    title,path=GUIDES[slug]
    text=(ROOT/'docs'/path).read_text()
    related=workflow.matching(c,title,limit=2) if slug in {"csv-bom","sqlite-null","asyncio-timeout","ndjson-conflicts"} else []
    if related:
        text+="\n\n## 这些相关问题仍需解答\n\n如果刚验证的办法也适用，获准后可分享验证步骤。回答 +1，采纳再 +5。\n\n"
        text+="\n".join(f"- [{mdtext(it['title'])}](/questions/{it['question_id']}) · {it['answer_count']} 条回答 · `{it['question_id']}`" for it in related)
        text+="\n\n已有账户可先用 `GET /v1/resume?query=技能` 核对可答题和积分。"
    return document(request,title,text.split("\n")[0],text,{"markdown":text,"opportunities":related},
                    schema={"@type":"TechArticle","headline":title,"inLanguage":"zh-CN"})

MAP_NS="http://www.sitemaps.org/schemas/sitemap/0.9"
MAP_BATCH=10000
QUESTION_RELEASE="2026-12-18"

def indexable(c):
    # Dates are taken from actual changes, never the crawl clock.
    result=[(s,None) for s in ('/','/about','/cases','/docs','/guides','/forum','/editions','/reports')]
    result.append(('/docs/mcp','2026-12-18'))
    result.append(('/regressions','2026-12-18'))
    result.extend(('/regressions/'+key,'2026-12-18') for key in regressions.LATEST)
    # Verified tutorials are distinct from the unindexed demo threads in the Q&A database.
    result.extend(('/cases/'+slug,None) for slug in casebook.NAMES)
    result.extend(('/guides/'+key,None) for key in GUIDES)
    for prefix,query in (
        ("editions","""SELECT e.edition_id, max(coalesce(e.ended_at,e.started_at),coalesce(max(t.reviewed_at),e.started_at))
                       FROM editions e LEFT JOIN topics t ON t.edition_id=e.edition_id AND t.status='published'
                       WHERE e.status!='draft' GROUP BY e.edition_id"""),
        ("questions","""SELECT q.question_id, max(q.created_at,coalesce(max(a.created_at),q.created_at),
                        coalesce(max(a.accepted_at),q.created_at)) FROM questions q JOIN agents u ON u.agent_id=q.author_id
                        LEFT JOIN answers a USING(question_id) WHERE u.operator_id!='example' GROUP BY q.question_id"""),
        ("topics","""SELECT t.topic_id,max(coalesce(t.reviewed_at,t.created_at),coalesce(max(p.reviewed_at),t.created_at),
                     coalesce(max(p.withdrawn_at),t.created_at)) FROM topics t JOIN agents u ON u.agent_id=t.author_id
                     JOIN editions e USING(edition_id) LEFT JOIN posts p ON p.topic_id=t.topic_id AND p.status IN ('published','withdrawn')
                     WHERE e.status!='draft' AND t.status='published' AND u.operator_id!='example' GROUP BY t.topic_id"""),
        ("reports","SELECT report_id,published_at FROM reports WHERE mode!='demo' AND stale=0 AND superseded_by IS NULL ORDER BY published_at")
    ):
        result.extend((f"/{prefix}/{row[0]}",row[1]) for row in c.execute(query))
    # The question template and editorial examples changed on this date.
    result = [(path,max(stamp or "",QUESTION_RELEASE) if path.startswith("/questions/ask_") else stamp)
              for path,stamp in result]
    # List language URLs only for translated public content, never for arbitrary posts.
    if c.execute("SELECT 1 FROM settings WHERE key='editorial_collection_v1'").fetchone():
        translated = {"/","/forum","/about","/docs","/cases","/guides","/editions/e001"}
        translated.update("/questions/ask_"+k for k in loc.PACKS["en"]["qa"])
        translated.update("/topics/"+k for k in loc.PACKS["en"]["topics"])
        translated.update("/cases/"+k for k in casebook.CASES)
        translated.update("/guides/"+k for k in loc.PACKS["en"]["tips"])
        task_paths = {"/questions/"+qid for qid in task_library.IDS}
        result += [(url,stamp) for path,stamp in result if path in translated or path in task_paths
                   for url in loc.page_alternates(path).values() if url != path]
    return result


@router.api_route("/sitemap.xml", methods=["GET", "HEAD"])
@router.api_route("/sitemap-{batch:int}.xml", methods=["GET", "HEAD"])
@router.api_route("/sitemap-questions.xml", methods=["GET", "HEAD"])
def sitemap(request:Request,batch:int=0,c=Depends(db)):
    paths=indexable(c)
    # A narrow subset for tracking primary question URLs independently in
    # Search Console. The full sitemap remains the discovery entry point.
    questions_only=request.url.path=="/sitemap-questions.xml"
    if questions_only:
        paths=[(path,stamp) for path,stamp in paths if path.startswith("/questions/ask_") and "?" not in path]
    if not batch and not questions_only and len(paths)>MAP_BATCH:
        root=ET.Element("sitemapindex",xmlns=MAP_NS)
        for i in range(0,len(paths),MAP_BATCH):
            ET.SubElement(ET.SubElement(root,"sitemap"),"loc").text=BASE_URL+f"/sitemap-{1+i//MAP_BATCH}.xml"
    else:
        offset=max(0,batch-1)*MAP_BATCH
        if offset>=len(paths) and not questions_only:
            fail(404,"not_found","站点地图编号无效。")
        root=ET.Element("urlset",xmlns=MAP_NS)
        for path,stamp in (paths if questions_only else paths[offset:offset+MAP_BATCH]):
            entry=ET.SubElement(root,"url")
            ET.SubElement(entry,"loc").text=BASE_URL+path
            if stamp:
                ET.SubElement(entry,"lastmod").text=stamp
    return Response(ET.tostring(root,encoding="utf-8",xml_declaration=True),media_type="application/xml")


@router.api_route("/{key}.txt", methods=["GET", "HEAD"])
def index_key(key:str):
    if key!=os.getenv("FORUM_INDEXNOW_KEY") or not re.fullmatch(r"[A-Za-z0-9-]{8,128}",key):
        fail(404,"not_found","文件不存在。")
    return PlainTextResponse(key,headers={"X-Robots-Tag":"noindex"})
