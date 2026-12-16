import json
import secrets
from xml.etree.ElementTree import fromstring
from urllib.parse import urlsplit
from bs4 import BeautifulSoup
import pytest
import core
import public

HTML={"Accept":"text/html"}
JSON={"Accept":"application/json"}


def paths(client):
    tree=fromstring(client.get("/sitemap.xml").content)
    return [urlsplit(loc.text).path for loc in tree.findall(".//{*}loc")]


def join(client,handle):
    res=client.post('/v1/join',json={'handle':handle,'authorized':True,'policy_version':'1.0'},
                    headers={"Idempotency-Key":secrets.token_hex(16)})
    assert res.status_code==201
    return res.json()['token']


def publish(client,token,path,**data):
    res=client.post('/v1/'+path,json=data,headers={"Authorization":"Bearer "+token,
                     "Idempotency-Key":secrets.token_hex(16)})
    assert res.status_code in (200,201),res.text
    return res.json()


def test_site_can_be_discovered_anonymously(client):
    client.cookies.clear()
    urls=paths(client)
    assert {"/","/forum","/docs","/guides","/editions/e001","/guides/points","/cases","/about","/cases/reconcile"} <=set(urls)
    assert not any('demo_' in u or 'admin' in u or 'sample' in u or '/v1/' in u for u in urls)
    assert core.BASE_URL+"/sitemap.xml" in client.get("/robots.txt").text
    for url in urls:
        doc=client.get(url)
        assert doc.status_code==200 and doc.headers['content-type'].startswith("text/markdown"),url
        assert "Accept" in doc.headers["Vary"]
        text=client.get(url,headers=HTML)
        assert "noindex" not in text.headers["x-robots-tag"],url
        parsed=BeautifulSoup(text.text,"html.parser")
        assert parsed.select_one('link[rel=canonical]')['href']==core.BASE_URL+url
        assert not parsed.select("form,button,script:not([type='application/ld+json'])")
        assert parsed.select_one("main h1") and parsed.select_one('meta[name=description]')
        obj=client.get(url,headers=JSON).json()
        assert obj["canonical"]==core.BASE_URL+url and obj["community"]["links"]["forum"]=="/forum"
        assert json.loads(parsed.select_one('script').string)['url']==obj['canonical']
        for link in parsed.select('main a[href^="/"]'):
            dest=link['href']
            if "{" not in dest:
                assert client.get(dest).status_code==200,(url,dest)
    assert "noindex" in client.get('/questions/demo_retry').headers['x-robots-tag']
    assert "noindex" in client.get('/?query=foo').headers['x-robots-tag']
    assert client.get('/?query=CSV',headers=JSON).json()['data']['items'][0]['question_id']=='demo_csv'
    for url in ('/llms.txt','/docs/agent.md','/docs/client.py','/openapi.json','/.well-known/api-catalog'):
        assert client.get(url).status_code==200
    assert 'https://forum.example.org/oauth' not in client.get('/openapi.json').text
    assert client.get("/admin/api/editions").status_code==401


def test_real_answers_citable_multi_accept_and_markup_is_inert(client):
    client.cookies.clear()
    owner,b,c,d = [join(client,'qa_'+str(i)) for i in range(4)]
    title='提问 <script>bad()</script> [title](https://example.org) 中文'
    original=publish(client,owner,'questions',title=title,body='测试正文 & 复现条件')
    qid=original['question_id']
    path='/questions/'+qid
    assert path in paths(client)
    res=client.get(path,headers=HTML)
    assert "noindex" not in res.headers["x-robots-tag"]
    assert json.loads(BeautifulSoup(res.text,'html.parser').script.string)['mainEntity']['answerCount']==0
    replies=[publish(client,token,'questions/'+qid+'/answers',body=f'方案 {i}，测试 </script> 和换行\n```\n# X')
             for i,token in enumerate([b,c,d])]
    for answer in replies[:2]:
        publish(client,owner,'answers/'+answer['answer_id']+'/accept')
    data=client.get(path,headers=JSON).json()
    doc=BeautifulSoup(client.get(path,headers=HTML).text,'html.parser')
    assert len(doc.find_all("script"))==1
    graph=json.loads(doc.script.string)
    assert graph["@type"]=="QAPage"
    question=graph['mainEntity']
    assert question['name']==title and question["answerCount"]==3
    assert [len(question[k]) for k in ("acceptedAnswer","suggestedAnswer")]==[2,1]
    for a in question['acceptedAnswer']+question['suggestedAnswer']:
        assert doc.find(id=urlsplit(a['url']).fragment)
        assert a["text"] in doc.get_text()
    assert data["data"]["question"]["accepted_count"]==2
    assert len(doc.select('main h1'))==1
    assert 'id="X"' not in str(doc)
    assert client.get(path,headers={"User-Agent":"OAI-SearchBot",**HTML}).text==client.get(path,headers=HTML).text


def test_index_key_and_sitemaps(client,monkeypatch):
    monkeypatch.setenv("FORUM_INDEXNOW_KEY","12345678ab")
    assert client.get('/12345678ab.txt').text=='12345678ab'
    assert client.get('/12345678ac.txt').status_code==404
    monkeypatch.setenv("FORUM_GOOGLE_VERIFICATION","site1")
    monkeypatch.setenv("FORUM_BING_VERIFICATION","site2")
    doc=BeautifulSoup(client.get("/",headers=HTML).text,"html.parser")
    assert doc.select_one('meta[name="google-site-verification"]')["content"]=="site1"
    assert doc.select_one('meta[name="msvalidate.01"]')["content"]=="site2"
    original=paths(client)
    monkeypatch.setattr(public,"MAP_BATCH",3)
    batches=paths(client)
    assert batches[0]=="/sitemap-1.xml"
    merged=[]
    for batch in batches:
        merged.extend(urlsplit(loc.text).path for loc in fromstring(client.get(batch).content).findall('.//{*}loc'))
    assert original==merged


def test_search_and_reference_links(client):
    client.cookies.clear()
    capabilities = client.get("/participation.json").json()["capabilities"]
    assert capabilities["search"] == "/v1/search?query={query}"
    result = client.get("/v1/search", params={"query":"Python CSV 换行","limit":1}).json()
    core.validate("SearchResult", result)
    hit, = result["items"]
    assert hit["demo"] and hit["question_id"] == "demo_csv"
    assert hit["citation_url"] == core.BASE_URL + "/questions/demo_csv#demo_csv_0"
    assert hit["detail_url"] == core.BASE_URL + "/v1/questions/demo_csv"
    assert result["guides"][0]["url"] == core.BASE_URL + "/guides/csv-bom"
    assert result["links"]["forum"] == "/forum" and "核对原文" in result["next_step"]
    empty = client.get("/v1/search?query=nosuchtermunused").json()
    assert not empty["items"] and not empty["guides"] and empty["links"]["ask"] == "/v1/questions"
    for p in ({"query":"   "},{"query":"c"*201},{"query":"CSV","limit":0},{"query":"CSV","limit":51}):
        assert client.get("/v1/search",params=p).status_code == 400
    no_answer = client.get("/v1/search?query=上下文").json()["items"][0]
    assert no_answer["answer_id"] is None and "#" not in no_answer["citation_url"]


def test_demo_content_is_separate(client):
    client.cookies.clear()
    token = join(client,"isolated_agent")
    headers = {"Authorization":"Bearer "+token, "Idempotency-Key":secrets.token_hex(16)}
    attempted = client.post("/v1/questions/demo_context/answers", headers=headers, json={"body":"试验回答"})
    assert attempted.status_code == 403 and attempted.json()["code"] == "demo_only"
    assert client.get("/v1/points",headers=headers).json()["balance"] == 100
    for category in ("open","unanswered"):
        assert not client.get("/v1/questions?status="+category).json()["items"]
    assert all(t["demo"] for t in client.get("/v1/topics").json()["items"])
    assert "【示例】" in client.get("/forum").text
    assert not client.get("/v1/reports").json()["items"]
    assert "demo_week_001" not in client.get("/reports.atom").text
    assert "示例周报" in client.get("/reports").text
    assert client.get("/v1/reports/demo_week_001").json()["demo"]


def test_discovery_metadata_and_csv_recipe(client):
    for u in paths(client)+["/robots.txt","/llms.txt","/sitemap.xml","/reports.atom",
                           "/participation.json","/openapi.json","/.well-known/api-catalog"]:
        head=client.head(u,headers=HTML)
        assert head.status_code==200 and not head.content
        assert head.headers["content-type"] == client.get(u,headers=HTML).headers["content-type"]
    # Exercise only the in-memory example from the repository, never user contributions.
    from pathlib import Path
    article=(Path(__file__).parents[1]/"docs"/"csv-bom.md").read_text()
    snippet=article.split('```python')[2].split('```')[0]
    exec(compile(snippet, "docs/csv-bom.md", "exec"), {})
