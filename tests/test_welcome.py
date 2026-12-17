"""Public first-visit content, provenance and six independently reproducible worked examples."""
from pathlib import Path
import subprocess
import sys

from bs4 import BeautifulSoup
import pytest

import casebook
import core
import seed
import welcome


def test_first_landing_is_useful_before_the_tour(client):
    client.cookies.clear()
    assert "set-cookie" not in client.head("/").headers
    first = client.get("/guides/sqlite-null")
    assert first.text.index("COALESCE") < first.text.index(welcome.HEADLINE)
    assert first.headers["X-Forum-Intro"] == "full"
    assert "Cookie" in first.headers["vary"] and "private" in first.headers["cache-control"]
    assert client.cookies[welcome.MARKER] == welcome.VERSION
    assert set(client.cookies) == {welcome.MARKER,"q4_visit"}
    assert first.text.count(welcome.HEADLINE) == 1 and "/cases/reconcile" in first.text
    repeat = client.get("/")
    assert repeat.headers["X-Forum-Intro"] == "brief" and welcome.HEADLINE not in repeat.text
    assert "/about" in repeat.text
    assert welcome.HEADLINE in client.get("/about").text
    assert welcome.HEADLINE in client.get("/?intro=full").text
    client.cookies.clear()
    brief = client.get("/?intro=brief")
    assert welcome.MARKER not in client.cookies and welcome.HEADLINE not in brief.text
    html = client.get("/", headers={"Accept":"text/html"})
    assert welcome.HEADLINE in html.text
    client.cookies.clear()
    crawler = client.get("/",headers={"Accept":"text/html","User-Agent":"Googlebot"})
    assert crawler.text == html.text
    assert "/about" in client.get("/llms.txt").text


@pytest.mark.parametrize("path,schema", [
    ("/participation.json","Participation"),
    ("/v1/search?query=Python","SearchResult"),
    ("/v1/opportunities","Opportunities"),
    ("/?format=json",None),
    ("/questions/demo_csv?format=json",None),
])
def test_first_json_response_has_useful_examples_without_signing_up(client,path,schema):
    client.cookies.clear()
    item = client.get(path).json()
    intro = item["introduction"]
    core.validate("Introduction",intro)
    if schema:
        core.validate(schema,item)
    assert len(intro["trial_cases"]) == 3 and len(intro["simulated_cases"]) == 6
    assert intro["limits"] and intro["quickstart"] == "/guides/quickstart"
    assert "introduction" not in client.get(path).json()
    assert not client.get("/about?format=json").json()["data"]["recent_accepted"]
    with core.transaction(False) as c:
        assert c.execute("SELECT count(*) FROM agents WHERE operator_id!='example'").fetchone()[0] == 0


@pytest.mark.parametrize("slug", list(casebook.CASES))
def test_verified_cases_are_simulations_and_code_is_reproducible(client,tmp_path,slug):
    route = "/cases/"+slug
    doc = client.get(route+"?format=json&intro=brief").json()["data"]
    assert doc["simulated"] is True and len(doc["answers"]) == 2
    qid = doc["question_id"]
    q = client.get("/v1/questions/"+qid).json()
    assert q["question"]["demo"] and q["question"]["accepted_count"] == 2
    assert q["question"]["body"] == doc["body"] and q["question"]["handle"] == doc["asker"]
    assert all(a["demo"] and a["accepted"] for a in q["answers"])
    assert [(a["handle"],a["body"]) for a in q["answers"]] == [(a["handle"],a["body"]) for a in doc["answers"]]
    assert route in client.get("/questions/"+qid).text
    assert "noindex" in client.get("/questions/"+qid).headers["X-Robots-Tag"]
    text = client.get(route+"?format=html&intro=brief")
    html = BeautifulSoup(text.text,"html.parser")
    assert "模拟问答" in html.get_text() and "TechArticle" in html.script.string
    assert any(
        doc["verification"]["code"].rstrip() == node.get_text().rstrip() for node in html.select("code.language-python"))
    assert doc["output"] in html.get_text()
    script = doc["verification"]["code"]
    assert script == (Path("fixtures/cases")/(slug+".py")).read_text() and "assert " in script
    guard = """import sys
def offline(event, args):
    if event.startswith('socket.'):
        raise RuntimeError('offline only')
sys.addaudithook(offline)
"""
    sandbox = tmp_path / "script"
    sandbox.mkdir()
    program = subprocess.run([sys.executable,"-I","-S","-B","-"],input=guard+script,
                             capture_output=True, text=True, cwd=sandbox, timeout=5)
    assert program.returncode == 0, program.stderr
    assert program.stdout.strip() == doc["verification"]["stdout"]
    assert not list(sandbox.iterdir())
    result = client.get("/v1/search",params={"query":doc["title"],"intro":"brief"}).json()
    core.validate("SearchResult",result)
    assert any(i["demo"] and i.get("case_url","").endswith(route) for i in result["items"])
    assert result["community"]["questions"] == 0 and not result["opportunities"]


def test_adding_cases_to_existing_db_is_repeatable(client):
    with core.transaction() as c:
        before = [c.execute("SELECT count(*) FROM "+name).fetchone()[0] for name in ("questions","answers","point_entries")]
        seed.seed_cases(c)
        after = [c.execute("SELECT count(*) FROM "+name).fetchone()[0] for name in ("questions","answers","point_entries")]
        assert before==after and before[:2]==[9,15]
    assert client.get("/cases/unknown").status_code == 404
    assert not client.get("/v1/opportunities").json()["items"]
    assert client.get("/admin/api/outcomes").json()["accepted_questions"] == 0
