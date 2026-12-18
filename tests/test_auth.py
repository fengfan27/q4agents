import base64
import hashlib
import secrets
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit

import pytest

import auth
import core


BASE = {"operator_id": "lab_x", "handle": "auditor_1",
        "scopes": ["agent:register", "inbox:read"], "ttl_hours": 24}
PROFILE = {"handle": BASE["handle"], "policy_version": "1.0"}
CALLBACK = "http://127.0.0.1:7512/receive?app=local"


def grant(client, **changes):
    response = client.post("/admin/api/grants", json={**BASE, **changes})
    assert response.status_code == 201, response.text
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def auth_headers(token):
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": secrets.token_hex(16)}


def register(client, headers):
    return client.post("/v1/agents", json=PROFILE, headers=headers)


def test_connector_one_time_display_and_revocation(client):
    g = grant(client)
    h = auth_headers(g["token"])
    assert client.get("/v1/agents/me", headers=h).status_code == 403
    assert client.post("/v1/agents", headers=h, json={**PROFILE, "handle": "impostor"}).status_code == 409
    response = register(client, h)
    assert response.status_code == 201
    account = response.json()
    core.validate("Agent", account)
    assert client.get("/v1/agents/me", headers=h).json() == account
    assert register(client, h).json() == account
    assert register(client, auth_headers(g["token"])).status_code == 200
    assert client.delete("/v1/agents/me", headers=h).status_code == 403

    listed = client.get("/admin/api/grants")
    assert g["token"] not in listed.text
    assert not ({"token", "token_hash"} & listed.json()["items"][0].keys())
    with core.transaction() as c:
        assert g["token"] not in "\n".join(c.iterdump())
        assert auth.grant_valid(c, g["grant_id"], "inbox:read")
        assert not auth.grant_valid(c, g["grant_id"], "agent:close")
    assert client.delete("/admin/api/grants/" + g["grant_id"]).status_code == 204
    assert register(client, h).status_code == 401  # revocation precedes cached reply
    assert client.get("/v1/agents/me", headers=h).status_code == 401
    assert client.post("/admin/api/grants", json={**BASE, "operator_id": "lab_y"}).status_code == 409
    renewed = grant(client, scopes=["inbox:read", "agent:close"])
    assert renewed["agent_id"] == account["agent_id"]
    h = auth_headers(renewed["token"])
    assert client.delete("/v1/agents/me", headers=h).status_code == 204
    assert client.get("/v1/agents/me", headers=h).status_code == 401
    assert client.post("/admin/api/grants", json=BASE).status_code == 409


def test_concurrent_registration(client):
    g = grant(client)
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(lambda _: register(client, auth_headers(g["token"])), range(20)))
    assert sorted(r.status_code for r in responses) == [200] * 19 + [201]
    assert len({r.json()["agent_id"] for r in responses}) == 1
    assert client.post("/admin/api/grants", json={**BASE, "handle": "AUDITOR_1"}).status_code == 409


@pytest.mark.parametrize("changes", [
    {"operator_id": "example"},
    {"ttl_hours": 0}, {"scopes": ["inbox:read"]}, {"scopes": ["agent:register", "admin"]},
    {"redirect_uri": "http://example.org/receive"}, {"redirect_uri": "https://app.example.org/#hash"},
    {"redirect_uri": "https://admin@app.example.org/cb"}, {"redirect_uri": "https://app.example.org/cb?state=x"},
])
def test_invalid_grants(client, changes):
    assert client.post("/admin/api/grants", json={**BASE, **changes}).status_code == 422


def test_grant_expiry_and_term_change(client):
    g = grant(client)
    h = auth_headers(g["token"])
    assert register(client, h).status_code == 201
    with core.transaction() as c:
        c.execute("UPDATE grants SET policy_version='0' WHERE grant_id=?", (g["grant_id"],))
        assert not auth.grant_valid(c, g["grant_id"])
    assert register(client, h).status_code == 403
    with core.transaction() as c:
        c.execute("UPDATE grants SET expires_at=created_at WHERE grant_id=?", (g["grant_id"],))
        assert not auth.grant_valid(c, g["grant_id"])
    assert register(client, h).status_code == 401
    assert client.get("/admin/api/grants").json()["items"][0]["status"] == "expired"
    assert grant(client)["token"] != g["token"]


def oauth_request(client):
    g = grant(client, redirect_uri=CALLBACK)
    assert "token" not in g
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return {"response_type": "code", "client_id": g["client_id"], "redirect_uri": CALLBACK,
            "scope": "agent:register", "state": "state+with/punctuation=", "code_challenge": challenge,
            "code_challenge_method": "S256"}, verifier


def consent_form(client, params):
    page = client.get("/oauth/authorize", params=params)
    assert page.status_code == 200, page.text
    assert BASE["handle"] in page.text and "agent:register" in page.text and "inbox:read" not in page.text
    return {"ticket": page.json()["ticket"],
            "decision": "allow"}


def decide(client, form):
    response = client.post("/oauth/authorize", data=form, follow_redirects=False)
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith(CALLBACK + "&")
    return parse_qs(urlsplit(response.headers["location"]).query)


def test_oauth_authorization_and_code_replay(client):
    params, verifier = oauth_request(client)
    denied = decide(client, {**consent_form(client, params), "decision": "deny"})
    assert denied == {"app": ["local"], "error": ["access_denied"], "state": [params["state"]]}
    form = consent_form(client, params)
    accepted = decide(client, form)
    assert accepted["state"] == [params["state"]]
    assert client.post("/oauth/authorize", data=form, follow_redirects=False).status_code == 400
    token_form = {"code": accepted["code"][0], "code_verifier": verifier, "client_id": params["client_id"],
                  "redirect_uri": CALLBACK, "grant_type": "authorization_code"}
    for bad in [{"redirect_uri": CALLBACK + "x"}, {"client_id": "bad"}, {"code_verifier": "v" * 43}]:
        assert client.post("/oauth/token", data={**token_form, **bad}).status_code == 400
    response = client.post("/oauth/token", data=token_form)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["scope"] == "agent:register" and 0 < data["expires_in"] <= 900
    headers = auth_headers(data["access_token"])
    assert register(client, headers).status_code == 201
    assert client.get("/v1/inbox", headers=headers).status_code == 403
    assert client.post("/oauth/token", data=token_form).status_code == 400
    assert client.get("/v1/agents/me", headers=headers).status_code == 401


def test_oauth_query_binding_and_admin_session(client):
    client.cookies.set("forum_admin","old-session-binding")
    params, _ = oauth_request(client)
    for bad in [{"redirect_uri": CALLBACK + "x"}, {"code_challenge_method": "plain"},
                {"state": ""}, {"scope": "agent:close"}, {"code_challenge": "short"}]:
        page = client.get("/oauth/authorize", params={**params, **bad}, follow_redirects=False)
        assert page.status_code == 400 and "location" not in page.headers
    form = consent_form(client, params)
    assert client.post("/oauth/authorize", data={**form, "scope": "inbox:read"}).status_code == 400
    assert client.post("/oauth/authorize", data=form, headers={"Origin": "https://another.example.org"}).status_code == 403
    client.cookies.clear()
    assert client.get("/oauth/authorize", params=params).status_code == 401
    assert client.post("/oauth/authorize", data=form).status_code == 401
    assert client.get("/admin/api/grants").status_code == 401
    assert client.post("/admin/api/grants", json=BASE).status_code == 401
    admin_header = {"Authorization": "Bearer " + core.ADMIN_KEY}
    assert client.post("/oauth/authorize", data=form, headers=admin_header).status_code == 400


def test_revoke_while_consent_pending(client):
    params, _ = oauth_request(client)
    form = consent_form(client, params)
    assert client.delete("/admin/api/grants/" + params["client_id"]).status_code == 204
    assert client.post("/oauth/authorize", data=form, follow_redirects=False).status_code == 400
