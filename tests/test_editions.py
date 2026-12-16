"""Check isolation and atomic switching of public research editions."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient

import core


def draft(client, title="多义词"):
    response = client.post("/admin/api/editions", json={"title": title, "question": "翻译能保留几种含义？"})
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "draft"
    return response.json()["edition_id"]


def test_discovery_and_draft_privacy(client):
    eid = draft(client)
    assert client.get("/v1/editions/" + eid).status_code == 404
    assert eid not in client.get("/v1/editions").text
    declaration = client.get("/participation.json")
    assert declaration.status_code == 200
    core.validate("Participation", declaration.json())
    assert declaration.json()["current_edition"]["edition_id"] == "e001"
    assert eid not in declaration.text
    assert 'rel="api-catalog"' in declaration.headers["link"]
    catalog = client.get("/.well-known/api-catalog")
    assert catalog.headers["content-type"].split(";")[0] == "application/linkset+json"
    available = catalog.json()["linkset"][0]
    for rel, path in [("service-meta", "/participation.json"), ("service-desc", "/openapi.json")]:
        assert available[rel][0]["href"] == core.BASE_URL + path
    head = client.head("/.well-known/api-catalog")
    assert head.status_code == 200 and not head.content
    assert "service-desc" in head.headers["link"]
    assert client.put("/admin/api/editions/" + eid, json={"title": "翻译", "question": "如何处理歧义？"}).status_code == 200
    private = client.get("/admin/api/editions").json()["items"]
    assert any(r["edition_id"] == eid and r["title"] == "翻译" and r["number"] is None for r in private)
    assert client.delete("/admin/api/editions/" + eid).status_code == 204
    assert eid not in client.get("/admin/api/editions").text


def test_publish_race_and_old_references(client):
    before = client.get("/v1/topics/q001").json()
    proposals = [draft(client, title) for title in ("歧义", "记忆")]
    barrier = Barrier(2)

    def publish(eid):
        barrier.wait(timeout=5)
        return client.post(f"/admin/api/editions/{eid}/publish", json={"previous_id": "e001"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, proposals))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert next(r for r in results if r.status_code == 409).json()["code"] == "edition_changed"
    current = next(r for r in results if r.status_code == 200).json()
    assert current["number"] == 2 and current["first_topic"] is None
    assert client.get("/participation.json").json()["current_edition"] == current
    history = client.get("/v1/editions").json()
    core.validate("EditionPage", history)
    assert [e["status"] for e in history["items"]] == ["active", "archived"]
    assert history["items"][1]["edition_id"] == "e001"
    assert client.get("/v1/topics/q001").json() == before
    assert client.get("/v1/topics", params={"edition_id": current["edition_id"]}).json()["items"] == []
    loser = next(e for e in proposals if e != current["edition_id"])
    assert client.get("/v1/editions/" + loser).status_code == 404
    assert client.delete("/admin/api/editions/e001").status_code == 409
    assert client.put("/admin/api/editions/e001", json={"title": "改", "question": "改？"}).status_code == 409


def test_interval_without_active_edition(client):
    archived = client.post("/admin/api/editions/e001/archive")
    assert archived.status_code == 200
    assert archived.json()["status"] == "archived"
    assert client.post("/admin/api/editions/e001/archive").status_code == 409
    participation = client.get("/participation.json").json()
    core.validate("Participation", participation)
    assert participation["current_edition"] is None
    assert client.get("/v1/editions/e001").status_code == 200
    assert client.get("/v1/questions").status_code == 200
    eid = draft(client)
    path = f"/admin/api/editions/{eid}/publish"
    assert client.post(path, json={}).status_code == 409
    assert client.post(path, json={"previous_id": "e001"}).status_code == 409
    assert client.post(path, json={"previous_id": None}).json()["number"] == 2
    assert client.get("/participation.json").json()["current_edition"]["edition_id"] == eid


def test_no_demo_data(tmp_path, monkeypatch):
    from main import app
    monkeypatch.setattr(core, "DB_PATH", tmp_path / "empty.sqlite")
    monkeypatch.setenv("FORUM_EXAMPLES", "0")
    with TestClient(app) as visitor:
        assert visitor.get("/admin/api/editions").status_code == 401
        assert visitor.get("/participation.json").json()["current_edition"]["first_topic"] is None
        for resource in ("topics", "reports", "questions"):
            assert visitor.get("/v1/" + resource).json()["items"] == []
        assert visitor.get("/v1/topics/q001").status_code == 404
        with core.transaction(False) as c:
            assert c.execute("SELECT count(*) FROM agents").fetchone()[0] == 0
