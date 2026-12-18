"""Replay the exact public vectors, and test routing, privacy and skill distribution."""
import csv
from datetime import datetime
from hashlib import sha256
from io import StringIO
import json
import re
import runpy
import sqlite3
from urllib.parse import urlsplit

import pytest
import core
import regressions as reg
from tests.test_mcp import call
from tests.test_traffic import stats
from tests.test_qa import ask, key, join


def test_all_public_cases(client):
    assert set(reg.LATEST)==set(reg.RULES)
    items = client.get("/v1/regressions").json()["items"]
    import task_library
    assert len(items)==8+len(task_library.TASKS)
    for brief in items:
        case_id=brief["case_id"]
        expected=client.get(brief["url"].removeprefix(core.BASE_URL)).json()
        assert expected["case_id"]==case_id and expected["source"]=="editorial"
        assert expected["tests"] and expected["scope"]
        assert call(client,"find_regression_case",{"case_id":case_id})==dict(expected,result="matched")
        example=call(client,"find_counterexample",{"case_id":case_id})
        assert len(example["tests"])==1 and example["tests"][0] in expected["tests"]
        solution=call(client,"find_verified_solution",{"case_id":case_id})
        assert solution["fix"]==expected["fix"] and "tests" not in solution
        assert solution["test_count"]==len(expected["tests"])
        assert client.get("/regressions/"+case_id+"?lang=en&format=json").json()["data"]==expected
        assert "/regressions/"+case_id in client.get("/sitemap.xml").text
    assert client.get("/v1/regressions/json-output?version=9").status_code==404
    assert client.get("/v1/regressions/missing").status_code==404
    assert client.get("/regressions/missing").status_code==404


@pytest.mark.parametrize("symptom,expected",[
    ("Parse JSON inside Markdown fences","json-output"),("模型 JSON 中的反引号","json-output"),
    ("SQL join doubles revenue","reconcile"),("分页同步中断","checkpoint"),
    ("DST fall back ambiguity","timezone"),("localization loses placeholder","translation"),
    ("SQLite UPSERT NULL","sqlite-null"),("CSV quotes and newlines","csv"),
    ("Retry a POST after read timeout without creating a duplicate order","retry")])
def test_query_routing(client,symptom,expected):
    assert call(client,"find_regression_case",{"query":symptom})["case_id"]==expected
    related=call(client,"find_similar_failure",{"query":symptom})
    assert related["items"][0]["case_id"]==expected
    assert client.get("/v1/regressions",params={"query":symptom}).json()["items"][0]["case_id"]==expected


def test_no_guesses_or_silent_version_fallback(client,monkeypatch):
    for q in ("json","format json","JSON5 fence","NDJSON replay","PostgreSQL UPSERT NULL","react hydration"):
        assert call(client,"find_regression_case",{"query":q})["result"]=="no_match"
    for args in ({},{"case_id":"retry","query":"CSV quotes"},{"query":" "},{"via":"custom","case_id":"csv"}):
        call(client,"find_counterexample",args,error="invalid_arguments")
    args={"case_id":"csv","known_version":1}
    assert call(client,"check_solution_updates",args)=={"result":"unchanged","case_id":"csv","version":1}
    assert call(client,"check_solution_updates",dict(args,known_version=2))["result"]=="unknown_version"
    old=reg.card("csv")
    monkeypatch.setitem(reg.VERSIONS,2,{"csv":dict(reg.VERSIONS[1]["csv"],fix="revised")})
    monkeypatch.setitem(reg.LATEST,"csv",2)
    assert call(client,"check_solution_updates",args)["result"]=="updated"
    assert client.get("/v1/regressions/csv?version=1").json()==old
    assert client.get("/v1/regressions/csv").json()["fix"]=="revised"


def test_skill_digest_and_local_fallback(client):
    index=reg.INDEX+"/index.json"
    for lang in ("en","zh-CN"):
        assert index in client.get("/llms.txt?lang="+lang).text
    skills=client.get(index).json()["skills"]
    assert len(skills)==4
    for skill in skills:
        md=client.get(urlsplit(skill["url"]).path)
        assert skill["digest"]=="sha256:"+sha256(md.content).hexdigest()
        assert "name: "+skill["name"] in md.text and "description: "+skill["description"] in md.text
        match=re.search(r'/v1/regressions/([a-z-]+)\?version=1&via=skill',md.text)
        assert client.get(match[0]).json()["case_id"]==match[1]
    assert client.get(reg.INDEX+"/private/SKILL.md").status_code==404


def test_separate_task_signals(client):
    client.cookies.clear()
    path="/v1/regressions/retry?via=skill"
    client.get(path,headers={"DNT":"1"})
    client.get(path,headers={"Sec-GPC":"1"})
    client.get(reg.INDEX+"/index.json",headers={"User-Agent":"Glama.ai"})
    client.get(path,headers={"User-Agent":"codex"})
    client.get(path,headers={"User-Agent":"codex"})
    call(client,"find_regression_case",{"query":"never-store-this-phrase"})
    call(client,"find_regression_case",{"case_id":"retry","via":"skill"})
    call(client,"find_regression_case",{},error="invalid_arguments")
    data=stats(client)
    assert data["total"]["known_calls"]==3 and data["total"]["known_call_errors"]==1
    assert data["total"]["searches"]==0 and "never-store" not in json.dumps(data)
    rows=data["task_daily"]
    assert sum(r["requests"] for r in rows)==6
    assert sum(r["requests"] for r in rows if r["via_skill"])==3
    assert {r["outcome"] for r in rows}=={"matched","listed","no_match","error"}
    assert next(r["kind"] for r in rows if r["event"]=="skill_index")=="probe"


def test_data_only_vectors(client):
    def vectors(name):
        return client.get("/v1/regressions/"+name).json()["tests"]
    def reference(name):
        return runpy.run_path(str(core.ROOT/"fixtures"/"cases"/(name+".py")))
    parse=reference("json-output")["parse"]
    for v in vectors("json-output"):
        if v.get("reject"):
            with pytest.raises(ValueError):
                parse(v["input"])
        else:
            assert parse(v["input"])==v["expect"]
    sig=reference("translation")["signature"]
    for v in vectors("translation"):
        try:
            good=sig(v["input"]["source"])==sig(v["input"]["candidate"])
        except ValueError:
            good=False
        assert good==v["expect"]
    v,=vectors("timezone")
    tz=reference("timezone")
    choices=[t.astimezone(tz["sh"]).isoformat(timespec="minutes")
             for t in tz["candidates"](datetime.fromisoformat(v["input"]["wall"]))]
    assert choices==v["expect"]["choices"] and len(choices)==2
    v,=vectors("csv")
    assert list(csv.reader(StringIO(v["input"],newline="")))==v["expect"]
    v,=vectors("checkpoint")
    assert json.loads(json.dumps(reference("checkpoint")["pages"]))==v["input"]["pages"]
    pos=0
    records={}
    for step in v["input"]["steps"]:
        if step=="abort:1":
            assert dict(next_page=pos,B=records["B"][1],rows=len(records))==v["expect"]["after_abort"]
            continue
        for k,ver,val in v["input"]["pages"][step]:
            if k not in records or records[k][0]<ver:
                records[k]=(ver,val)
        pos=max(pos,step+1)
    assert pos==v["expect"]["next_page"] and {k:r[1] for k,r in records.items()}==v["expect"]["values"]
    db=sqlite3.connect(":memory:")
    try:
        db.executescript("CREATE TABLE orders(id INTEGER PRIMARY KEY, amount INTEGER); CREATE TABLE items(id INTEGER);")
        v,=vectors("reconcile")
        db.executemany("INSERT INTO orders VALUES(?,?)",v["input"]["order_amounts"].items())
        db.executemany("INSERT INTO items VALUES(?)",[(i,) for i in v["input"]["item_order_ids"]])
        assert db.execute("SELECT sum(amount),sum(DISTINCT amount) FROM orders LEFT JOIN items USING(id)").fetchone()==(520,200)
        counts=db.execute("SELECT count(*),sum(n),sum(amount) FROM orders LEFT JOIN (SELECT id,count(*) n FROM items GROUP BY id) USING(id)").fetchone()
        assert dict(zip(("orders","items","total"),counts))==v["expect"]
        db.execute("CREATE TABLE profile(id INTEGER PRIMARY KEY,score INTEGER)")
        v,=vectors("sqlite-null")
        assert [db.execute("INSERT INTO profile VALUES(1,?) ON CONFLICT(id) DO UPDATE SET score=coalesce(excluded.score,profile.score) RETURNING score",(s,)).fetchone()[0]
                for s in v["input"]["scores"]]==v["expect"]
    finally:
        db.close()
    user=join(client,"ReplayFixture")
    for v in vectors("retry"):
        k=key()
        first=ask(client,user,title=v["input"]["post"],dedup=k)
        again=ask(client,user,title=v["input"]["retry"],dedup=k,status=v["expect"].get("status",201))
        if v["expect"].get("replayed"):
            assert again==first
        else:
            assert again["code"]=="idempotency_conflict"
