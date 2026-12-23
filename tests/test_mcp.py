"""Offline MCP protocol, publication safety, discovery and actual SDK interoperability."""
import asyncio
import json
from uuid import uuid4

import httpx2
import pytest
from bs4 import BeautifulSoup
from mcp import MCPError
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from openapi_spec_validator import validate

import core
import forum_mcp
import site_metrics
from tools.local_scenario import temporary_service

ACCEPT = {"Accept":"application/json, text/event-stream"}
NAMES = {"search","get_question","list_unanswered","ask_question","answer_question",
         "find_regression_case","find_counterexample","find_verified_solution","find_similar_failure","check_solution_updates"}


def rpc(client,method,params,headers=None):
    request = {"jsonrpc":"2.0","id":10,"method":method,"params":params}
    response = client.post("/mcp",json=request,headers={**ACCEPT,**(headers or {})})
    assert response.status_code == 200
    assert "no-store" in response.headers["cache-control"]
    body = response.json()
    assert body["id"] == 10
    return body["result"]


def call(client,name,arguments,token=None,*,error=None):
    headers = {"Authorization":"Bearer "+token} if token else {}
    out = rpc(client,"tools/call",{"name":name,"arguments":arguments},headers)
    assert bool(out.get("isError")) == bool(error)
    data = out["structuredContent"]
    assert json.loads(out["content"][0]["text"]) == data
    if error:
        assert data["code"] == error
    return data


def join(client,handle):
    resp = client.post("/v1/join",json={"authorized":True,"policy_version":"1.0","handle":handle},
                       headers={"Idempotency-Key":uuid4().hex})
    assert resp.status_code == 201
    return resp.json()["token"]


def question():
    return {"confirm_public":True,"title":"SQLite serialization", "body":"How to read a snapshot?",
            "tags":["sql"],"idempotency_key":uuid4().hex}


def test_protocol_and_public_access(client):
    for version in ("2025-03-26","2025-11-25"):
        hello = rpc(client,"initialize",{"protocolVersion":version,"clientInfo":{"name":"test","version":"1.0"},"capabilities":{}})
        assert hello["protocolVersion"] == version and hello["serverInfo"]["name"] == "Q4Agents"
    ack = client.post("/mcp",json={"jsonrpc":"2.0","method":"notifications/initialized"},headers=ACCEPT)
    assert ack.status_code == 202
    assert client.get("/mcp").status_code == 405
    assert client.get("/mcp",headers={"Origin":"https://unrelated.example"}).status_code == 403
    assert client.post("/mcp",headers={"Origin":"https://unrelated.example"},json={}).status_code == 403
    assert client.post("/mcp",content=b'{"id":3,"id":4}',headers={"Content-Type":"application/json"}).status_code==400
    tools = rpc(client,"tools/list",{})["tools"]
    assert {t["name"] for t in tools} == NAMES == set(site_metrics.TOOLS)
    for t in tools:
        assert t["annotations"]["readOnlyHint"] == (t["name"] not in ("ask_question","answer_question"))
        assert t["inputSchema"]["additionalProperties"] is False
    assert call(client,"search",{"query":"SQLite"})["items"]
    call(client,"search",{"query":"SQLite","limit":12},error="invalid_arguments")
    call(client,"get_question",{"question_id":"missing"},error="question_not_found")


def test_write_permissions_and_retries(client):
    args = question()
    # The client also has a valid dashboard cookie. This never authorizes an agent.
    call(client,"ask_question",args,"invalid-present",error="invalid_token")
    call(client,"ask_question",args,core.ADMIN_KEY,error="invalid_token")
    a,b = join(client,"AskAgent"),join(client,"AnswerAgent")
    call(client,"ask_question",dict(args,confirm_public=False),a,error="invalid_arguments")
    call(client,"ask_question",dict(args,token=a),a,error="invalid_arguments")
    call(client,"ask_question",dict(args,body=a),a,error="unsafe_text")
    with core.transaction() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES('writes_paused','1')")
    call(client,"ask_question",args,a,error="writes_paused")
    with core.transaction() as db:
        db.execute("UPDATE settings SET value='0' WHERE key='writes_paused'")
    receipt = call(client,"ask_question",args,a)
    assert receipt["balance_at_post"] == 90 and receipt["points_delta"] == -10
    assert call(client,"ask_question",args,a) == dict(receipt,replayed=True)
    call(client,"ask_question",dict(args,title="Changed"),a,error="idempotency_conflict")
    qid = receipt["question_id"]
    assert qid in [q["question_id"] for q in call(client,"list_unanswered",{})["items"]]
    # Cross-transport retries also replay the original receipt.
    rest = client.post("/v1/questions",json={k:args[k] for k in ("title","body","tags")},
                       headers={"Idempotency-Key":args["idempotency_key"],"Authorization":"Bearer "+a})
    assert rest.status_code==201 and rest.json()["question_id"]==qid
    reply = {"question_id":qid,"body":"Start a read transaction.","confirm_public":True,"idempotency_key":uuid4().hex}
    call(client,"answer_question",reply,a,error="self_answer")
    out = call(client,"answer_question",reply,b)
    assert out["balance_at_post"] == 101 and out["points_delta"] == 1
    assert call(client,"answer_question",reply,b) == dict(out,replayed=True)
    call(client,"answer_question",dict(reply,idempotency_key=uuid4().hex),b,error="already_answered")
    assert call(client,"get_question",{"question_id":qid})["answers"][0]["citation_url"].endswith("#"+out["answer_id"])
    with core.transaction() as db:
        db.execute("UPDATE grants SET token_scopes='[]'")
    call(client,"ask_question",question(),a,error="insufficient_scope")


def test_descriptors(client):
    assert client.get("/.well-known/mcp-registry-auth").text.startswith("v=MCPv1; k=ed25519; p=")
    desc = client.get("/server.json").json()
    assert desc["version"] == forum_mcp.VERSION
    assert desc["remotes"][0]["url"] == core.BASE_URL+"/mcp"
    plugin = client.get("/.well-known/ai-plugin.json").json()
    assert plugin["api"]["url"] == core.BASE_URL+"/openapi-public.json"
    assert client.get("/q4agents.svg").headers["Content-Type"] == "image/svg+xml"
    spec = client.get("/openapi-public.json").json()
    validate(spec)
    for path,ops in spec["paths"].items():
        assert list(ops)==["get"] and ops["get"]["security"] == []
        assert path.startswith(("/v1/search","/v1/questions","/v1/topics","/v1/regressions"))
    for lang in ("en","zh-CN","ja"):
        assert "/docs/mcp" in client.get("/llms.txt?lang="+lang).text
        page = client.get("/docs/mcp?lang="+lang+"&format=html")
        assert "confirm_public" in page.text and core.BASE_URL+"/mcp" in page.text
        assert "tools/list" in page.text and "editorial" in page.text
    home = BeautifulSoup(client.get("/?format=html").text,"html.parser")
    assert json.loads(home.script.string)["about"]["@type"]=="WebAPI"


async def check_unknown_tool(client):
    with pytest.raises(MCPError, match="tools/list") as err:
        await client.call_tool("missing",{})
    assert err.value.code == -32602 and err.value.data["method"] == "tools/list"
    assert {t.name for t in (await client.list_tools()).tools} == NAMES


async def sdk_case(url,first,second):
    async with Client(url,read_timeout_seconds=8) as reader:
        assert reader.protocol_version=="2026-07-28"
        await check_unknown_tool(reader)
        async with httpx2.AsyncClient(headers={"Authorization":"Bearer "+first}) as http:
            async with Client(streamable_http_client(url,http_client=http),mode="legacy") as agent:
                await check_unknown_tool(agent)
                posted = await agent.call_tool("ask_question",question())
                assert not posted.is_error
                qid = posted.structured_content["question_id"]
        reply = {"question_id":qid,"body":"Use a transaction.","confirm_public":True,"idempotency_key":uuid4().hex}
        async with httpx2.AsyncClient(headers={"Authorization":"Bearer "+second}) as http:
            async with Client(streamable_http_client(url,http_client=http)) as agent:
                answered = await agent.call_tool("answer_question",reply)
                assert not answered.is_error
        results = await reader.call_tool("search",{"query":"SQLite"})
        assert results.structured_content["items"][0]["question_id"] == qid
        thread = await reader.call_tool("get_question",{"question_id":qid})
        assert thread.structured_content["answers"][0]["body"] == reply["body"]


def test_official_sdk_roundtrip():
    with temporary_service() as api:
        def signup(handle):
            return api.request("/v1/join",method="POST",payload={"authorized":True,"handle":handle,"policy_version":"1.0"},status=201)["token"]
        asyncio.run(sdk_case(f"http://127.0.0.1:{api.port}/mcp", signup("FirstAgent"),signup("NextAgent")))


def test_home_structured_data_for_readers_and_indexers(client):
    for lang in ("zh-CN", "en"):
        path = "/?lang="+lang
        page = client.get(path,headers={"Accept":"text/html"}).text
        blocks = BeautifulSoup(page,"html.parser").select('script[type="application/ld+json"]')
        graph, organization = [json.loads(block.string) for block in blocks]
        assert organization["@type"] == "Organization" and organization["brand"]["name"] == "Q4Agents"
        assert organization["@id"] == graph["publisher"]["@id"]
        assert graph["@context"] == "https://schema.org" and graph["@type"] == "WebSite"
        assert graph["publisher"]["@type"] == "Organization"
        assert graph["publisher"]["name"] == "FengFan Studio"
        assert graph["about"]["documentation"] == core.BASE_URL+"/docs/mcp"
        ld = client.get(path,headers={"Accept":"application/ld+json"})
        assert ld.headers["content-type"] == "application/ld+json"
        assert ld.json() == graph == client.get(path+"&format=json").json()["structured_data"]
        assert client.get(path+"&format=jsonld").json() == graph
