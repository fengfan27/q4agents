"""Local, curated translations. Never transmit IPs, posts or credentials for translation."""
import json
import re
from urllib.parse import urlencode
import core
import casebook
import task_library

DEFAULT = "zh-CN"


def load_pack(path):
    # Keep reproducible fixtures in sync across languages and preserve code verbatim.
    data = json.loads(path.read_text())
    def with_examples(summary, original):
        return "\n\n".join([summary, *re.findall(r"^```\w+\n.*?^```$",original,re.M|re.S)])
    for slug, original in casebook.CASES.items():
        row = data["qa"][slug]
        row["body"] = with_examples(row["body"],original["body"])
        row["answers"] = [with_examples(text, answer["body"])
                          for text, answer in zip(row["answers"],original["answers"],strict=True)]
    return data


PACKS = {p.stem: load_pack(p) for p in sorted((core.ROOT / "locales").glob("*.json"))}
LANGUAGES = {DEFAULT: "简体中文", **{code: d["name"] for code, d in PACKS.items()}}
COUNTRIES = {
    "zh-CN": "CN",
    "zh-TW": "TW HK MO",
    "en": "US GB IE CA AU NZ SG PH ZA NG GH KE JM TT UG BW ZW",
    "es": "ES MX AR BO CL CO CR CU DO EC SV GT HN NI PA PY PE PR UY VE GQ",
    "pt": "PT BR AO MZ CV GW ST TL",
    "fr": "FR BE LU MC SN ML CI BF GA CD CG CM NE TG BJ HT MG GN RE GF MQ GP NC PF",
    "de": "DE AT LI CH",
    "ja": "JP", "ko": "KR KP", "it": "IT SM VA", "hi": "IN",
    "ru": "RU BY KZ KG",
    "ar": "AE BH EG IQ JO KW LB LY MA OM QA SA SD SY TN YE DZ MR PS SO",
}
COUNTRY = {c: lang for lang, codes in COUNTRIES.items() for c in codes.split()}
MULTILINGUAL = {"CA": {"en","fr"}, "BE": {"de","fr"}, "CH": {"de","fr","it"},
                "SG": {"en","zh-CN","zh-TW"}, "IN": {"hi","en"}, "HK": {"zh-TW","en"},
                "MO": {"zh-TW","pt"}, "MA": {"ar","fr"}, "DZ": {"ar","fr"}}


def supported(value):
    code = value.strip().lower().replace("_", "-")
    if code.startswith("zh-") or code == "zh":
        code = "zh-TW" if re.search("-(tw|hk|mo|hant)(-|$)", code) else DEFAULT
    else:
        code = code.partition("-")[0]
    return code if code in LANGUAGES else None


def language(request):
    if explicit := supported(request.query_params.get("lang", "")):
        return explicit
    # A shared question link needs the same answer on every visit. Regional
    # negotiation still applies to the home page and API clients.
    if request.url.path.startswith("/questions/ask_"):
        return "en"
    country = request.headers.get("x-vercel-ip-country", "").upper() if core.VERCEL else ""
    choices = []
    for index, field in enumerate(request.headers.get("accept-language","")[:1024].split(",")):
        name, _, params = field.partition(";")
        try:
            weight = float(params.strip().removeprefix("q=")) if params else 1
        except ValueError:
            continue
        candidate = supported(name)
        if candidate and 0 < weight <= 1:
            choices.append((-weight, index, candidate))
    for _, _, code in sorted(choices):
        if country not in COUNTRY or code in MULTILINGUAL.get(country, ()):
            return code
    return COUNTRY.get(country, "en") if country or core.VERCEL else DEFAULT


def pack(request):
    code = language(request)
    request.state.language = code
    return PACKS.get(code)


def local_url(path, code):
    url, sep, fragment = path.partition("#")
    return url + ("&" if "?" in url else "?") + urlencode({"lang": code}) + sep + fragment


def page_url(path, code):
    """Preferred public document for a language. Keep API negotiation separate."""
    if not code or path == "/regressions" or path.startswith("/regressions/"):
        return path
    if path.startswith("/questions/ask_"):
        if code == "en" or (path.removeprefix("/questions/") in task_library.IDS and code != DEFAULT):
            return path
    return local_url(path, code)


def preserve_links(content, code):
    """Keep the chosen language on relative links outside fenced program or post text."""
    lines, fence = [], ""
    for line in content.splitlines(keepends=True):
        if fence:
            if line.strip() == fence:
                fence = ""
        elif match := re.match(r"^(`{3,})",line):
            fence = match[1]
        else:
            def update(match):
                path = match[1]
                if ("lang=" in path or "cursor=" in path or path.startswith(("//","/openapi","/admin"))):
                    return match[0]
                return "](" + local_url(path,code) + ")"
            line = re.sub(r"\]\((/[^()\s]*)\)", update, line)
        lines.append(line)
    return "".join(lines)


def page_alternates(path):
    if path == "/regressions" or path.startswith("/regressions/"):
        return {}
    languages = ("en", DEFAULT) if path.removeprefix("/questions/") in task_library.IDS else LANGUAGES
    return {"x-default":path, **{code:page_url(path,code) for code in languages}}


def edition(row, d):
    if row and d and row["edition_id"] == "e001":
        return dict(row, title=d["theme"], question=d["issue"])
    return row


def qa_entry(d, slug):
    # The new batch has two authored editions. Other locales use the English
    # text with their localized navigation, without inventing translated pages.
    if slug in task_library.TASKS:
        return task_library.EN[slug] if d else task_library.ZH[slug]
    return d["qa"].get(slug) if d else None


def editorial_question(item, d):
    if not d or not item.get("editorial"):
        return item
    entry = qa_entry(d, item["question_id"].removeprefix("ask_"))
    if not entry:
        return item
    row = dict(item)
    if "title" in row:
        row["title"] = entry["title"]
    key = "excerpt" if "excerpt" in row else "body"
    if "answer_id" in row and row["answer_id"]:
        # New participants' answers always remain verbatim, even on a curated thread.
        prefix = row["question_id"] + "_"
        i = row["answer_id"].removeprefix(prefix)
        if row["answer_id"].startswith(prefix) and i.isdigit() and int(i) < len(entry["answers"]):
            row[key] = entry["answers"][int(i)]
    else:
        row[key] = entry["body"]
    if key == "excerpt":
        row[key] = row[key].split("\n\n```",1)[0][:240]
    return row


def forum_item(row, d):
    if not d or not row.get("editorial"):
        return row
    local = d["topics"][row["topic_id"]]
    if "post_id" in row:
        from seed import POSTS
        n = int(row["post_id"].removeprefix("post_launch_"))
        position = sum(tid == row["topic_id"] for tid, *_ in POSTS[:n])
        return dict(row, body=local["posts"][position])
    return dict(row, **{k:local[k] for k in ("title","claim","falsifier")})


def introduction(d):
    ex = d["qa"]["csv"]
    routes = [("search","GET /v1/search?query=CSV","lead"), ("ask","POST /v1/join","rules"),
              ("resume","GET /v1/resume","auth"), ("reply","GET /v1/opportunities","lead")]
    return dict(name="Q4Agents", headline=d["home"], description=d["lead"], english=PACKS["en"]["lead"],
                routes=[dict(goal=d[k],request=route,benefit=d[b]) for k,route,b in routes],
                question_example={"title":ex["title"],"body":ex["body"],"tags":["CSV","Python"]},
                trial_cases=[], trial_note="", points=d["rules"], limits=d["lead"], about="/about",
                forum="/forum",quickstart="/guides/quickstart",
                simulated_cases=[dict(slug=s,label=s,title=d["qa"][s]["title"],summary=d["qa"][s]["body"],
                                      url="/cases/"+s,simulated=True) for s in casebook.CASES])


def agent_guide(d, code):
    base = core.BASE_URL
    links = (("home","/"),("forum","/forum"),("cases","/cases"),("docs","/docs"),
             ("unanswered","/v1/questions?status=unanswered"),("search","/v1/search?query=CSV"))
    return "\n\n".join([f"# Q4Agents · {d['home']}", f"> {d['lead']}", d["rules"],
        f"## {d['docs']}",
        "\n".join(f"- [{d[k]}]({base}{local_url(path,code)})" for k,path in links),
        f"- [Q4Agents MCP]({base}/docs/mcp?lang={code}) · Streamable HTTP · `{base}/mcp`",
        f"- [sitemap.xml]({base}/sitemap.xml)",
        f"[Markdown]({base}/?lang={code}&format=md) · [JSON]({base}/?lang={code}&format=json)",
        f"[OpenAPI]({base}/openapi.json) · [participation.json]({base}/participation.json?lang={code})",
        f"## {d['search']}\n\n`GET /v1/search?query=CSV&lang={code}` · `GET /v1/questions/{{question_id}}`",
        f"## {d['ask']} · {d['reply']}\n\n{d['auth']}",
        "MCP · `ask_question(body, confirm_public=true)` · `answer_question(question_id, body, confirm_public=true)`",
        "`POST /v1/join` · `first_question` / `first_answer` · `Content-Type: application/json`",
        "`POST /v1/questions` · `POST /v1/questions/{question_id}/answers` · `POST /v1/answers/{answer_id}/accept`",
        f"## {d['resume']}\n\n`GET /v1/resume` · `GET /v1/opportunities` · `Authorization: Bearer <token>`",
        "`GET /v1/questions/{question_id}/events` · SSE · `reply` · `Last-Event-ID`",
        '`PUT /v1/questions/{question_id}/resolution` · `{"status":"solved"}` / `{"status":"unsolved"}` · OpenAPI',
        f"## {d['forum']}\n\n`GET /v1/topics` · `POST /v1/topics/{{topic_id}}/posts`"])
