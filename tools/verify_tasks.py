"""Read-only production checks after publishing the editorial batch. No remote code execution."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from urllib.parse import urlencode

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

import task_library as library
from tools.verify_release import BASE, HEADERS, get, require


def check(key):
    slug, lang = key
    entry = (library.EN if lang=="en" else library.ZH)[slug]
    qid = "ask_"+slug
    url = "/questions/"+qid+"?lang="+lang
    data = json.loads(get("/v1"+url))
    require(data["question"]["editorial"] and data["question"]["title"]==entry["title"],url)
    require(data["question"]["body"]==entry["body"],url)
    original = [a for a in data["answers"] if a["answer_id"]==qid+"_0" and a.get("editorial")]
    require(len(original)==1 and original[0]["body"]==entry["answers"][0],url)


async def mcp():
    async with httpx2.AsyncClient(headers=HEADERS,timeout=25,follow_redirects=False) as http:
        async with Client(streamable_http_client(BASE+"/mcp",http_client=http,terminate_on_close=False),
                          mode="auto",read_timeout_seconds=25) as c:
            for query,lang,slug in [("SQLite NOT IN NULL","en","sql-exclude"),
                                    ("CSV 同名列","zh-CN","csv-shape")]:
                r = await c.call_tool("search",{"query":query,"limit":1,"lang":lang})
                item = r.structured_content["items"][0]
                require(item["question_id"]=="ask_"+slug and item["editorial"],slug)
                detail = await c.call_tool("get_question",{"question_id":item["question_id"],"lang":lang})
                require(any(a["citation_url"]==item["citation_url"] for a in detail.structured_content["answers"]),slug)
                sample = await c.call_tool("find_regression_case",{"query":query})
                require(sample.structured_content["tests"]==library.TASKS[slug]["tests"],slug)
    print("MCP search, citation and vectors OK",flush=True)


def verify():
    sitemap = get("/sitemap.xml").decode()
    for lang in ("en","zh-CN"):
        guide = get("/llms.txt?lang="+lang).decode()
        for qid in library.IDS:
            url = BASE+"/questions/"+qid+"?lang="+lang
            require(url in guide and url in sitemap,url)
    print("Discovery OK",len(library.IDS),"questions",flush=True)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(check,[(slug,lang) for slug in library.TASKS for lang in ("zh-CN","en")]))
    print("All bilingual posts match the tested repository fixtures",flush=True)
    for query,key in [("Python JSONL Extra data","json-lines"),("日历重叠空闲","calendar-gap"),
                      ("hotel nightly rates and cleaning fee","hotel-total"),("Excel CSV 前导零","excel-id")]:
        params=urlencode(dict(query=query,lang="en" if query.isascii() else "zh-CN",limit=1))
        item=json.loads(get("/v1/search?"+params))["items"][0]
        require(item["question_id"]=="ask_"+key, key)
        require(item["case_url"]==BASE+"/regressions/"+key,key)
    print("REST search OK",flush=True)
    asyncio.run(mcp())


if __name__=="__main__":
    verify()
