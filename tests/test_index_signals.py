"""Only published questions may enter the primary sitemap. Alias pages stay readable."""
from datetime import date
import json
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup

import core
import task_library
from tests.test_production import remote
from tests.test_task_library import publish
from tools import ops_monitor


def test_canonical_english_question_and_aliases(remote,monkeypatch):
    client,_ = remote
    publish(client)
    monkeypatch.setattr(core,"VERCEL",True)
    p="/questions/ask_sql-exclude"
    for tail,country,lang,preferred in [
        ("","CN","en",p), ("","US","en",p), ("?lang=en","JP","en",p),
        ("?lang=fr","FR","fr",p), ("?lang=zh-CN","US","zh-CN",p+"?lang=zh-CN")
    ]:
        url=core.BASE_URL+preferred
        r=client.get(p+tail,headers={"Accept":"text/html","X-Vercel-IP-Country":country,"Accept-Language":"fr"})
        assert r.status_code==200 and r.headers["content-language"]==lang
        assert r.headers["link"].startswith("<"+url+'>; rel="canonical"')
        assert "noindex" not in r.headers["x-robots-tag"]
        doc=BeautifulSoup(r.text,"html.parser")
        assert doc.select_one('link[rel="canonical"]')["href"]==doc.select_one('meta[property="og:url"]')["content"]==url
        langs={a["hreflang"]:a["href"] for a in doc.select("link[hreflang]")}
        assert langs=={"x-default":core.BASE_URL+p,"en":core.BASE_URL+p,"zh-CN":core.BASE_URL+p+"?lang=zh-CN"}
        ld=json.loads(doc.script.string)
        assert ld["url"]==ld["mainEntity"]["url"]==url
        a=ld["mainEntity"]["suggestedAnswer"][0]
        assert a["url"]==url+"#ask_sql-exclude_0"
        assert a["author"]==ld["mainEntity"]["author"]
        assert doc.find(id="ask_sql-exclude_0")
        if lang!="zh-CN":
            assert "NOT EXISTS" in doc.h1.find_next("p").get_text()
    for path in ("/","/regressions","/questions/ask_reconcile"):
        r=client.get(path,headers={"Accept":"text/html","X-Vercel-IP-Country":"US"})
        doc=BeautifulSoup(r.text,"html.parser")
        assert doc.find("a",href=p)
        assert doc.select_one('link[rel="canonical"]')["href"]==core.BASE_URL+path
    assert client.get(p+"?format=json").json()["canonical"]==core.BASE_URL+p
    assert client.get(p+"?format=md&lang=en").headers["link"].startswith("<"+core.BASE_URL+p+">")
    assert client.get("/v1/search?lang=en&query=SQLite%20NOT%20IN%20NULL").json()["items"][0]["citation_url"]==core.BASE_URL+p+"#ask_sql-exclude_0"


def test_primary_sitemap_only_published_questions(remote):
    client,_=remote
    def urls(path):
        response=client.get(path)
        assert response.status_code==200
        rows=[it.text for it in ET.fromstring(response.content).findall(".//{*}loc")]
        assert len(rows)==len(set(rows))
        return set(rows)
    primary="/sitemap-questions.xml"
    assert not urls(primary)
    publish(client)
    full=urls("/sitemap.xml")
    focus=urls(primary)
    assert focus=={u for u in full if "/questions/ask_" in u and "?" not in u}
    assert core.BASE_URL+"/questions/ask_reconcile" in focus
    for qid in task_library.IDS:
        u=core.BASE_URL+"/questions/"+qid
        assert u in focus and u+"?lang=zh-CN" in full and u+"?lang=en" not in full
    for u in focus:
        data=client.get(u.removeprefix(core.BASE_URL)+"?format=json").json()
        assert data["canonical"]==u and data["data"]["question"].get("editorial")


def test_search_source_observation_excludes_robots_and_tools():
    def row(event,kind,source):
        return dict(event=event,source=source,requests=1,kind=kind,day="2027-01-02",outcome="read",via_skill=0)
    traffic={"started_at":"2026-12-01","tasks_since":"2026-12-14","updated_at":"2027-01-03",
             "daily":[{"label":"2027-01-02"}],"task_daily":[row("task_qa_page","candidate","Google"),
                row("task_qa_page","browser","Bing"),row("task_qa_api","candidate","Google"),
                row("task_qa_page","probe","Bing"),row("task_qa_page","crawler","Google"),
                row("task_qa_page","browser","direct")]}
    data=ops_monitor.snapshots(traffic,{},date(2027,1,3))["2027-01-02"]
    assert data["search_qa_reads"]==2 and data["task_qa_reads"]==4
