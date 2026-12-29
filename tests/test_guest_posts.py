"""No production writes. Verify public posts, privacy, bounded retries and accounting."""
from uuid import uuid4

import core
import guest_posts
import main
import outcomes
import qa
from tests.test_mcp import ACCEPT, call, join, rpc
from tests.test_production import remote
from tests.test_traffic import stats, bucket

ASK = {"body":"How can I parse a CSV safely?\nPython 3.12, with or without a BOM.", "confirm_public":True}
URL = "/v1/questions"


def test_minimal_mcp_and_rest_guest_round_trip(client):
    tools = {t["name"]:t["inputSchema"] for t in rpc(client,"tools/list",{})["tools"]}
    assert tools["ask_question"]["required"]==["body","confirm_public"]
    assert tools["answer_question"]["required"]==["question_id","body","confirm_public"]
    assert guest_posts.COOKIE not in client.cookies
    q = call(client,"ask_question",ASK)
    qid = q["question_id"]
    assert not q["replayed"] and q["author_type"]=="guest" and q["points_delta"]==0 and q["balance_at_post"] is None
    fp = client.cookies[guest_posts.COOKIE]
    assert fp and fp not in str(q)
    assert call(client,"ask_question",ASK)==dict(q,replayed=True)
    detail=call(client,"get_question",q["next_call"]["arguments"])["question"]
    core.validate("Question",detail)
    assert detail["guest"] and detail["title"]==ASK["body"].splitlines()[0]
    assert "resume" not in detail["follow_up"]
    assert client.post(URL,json=ASK).json()==detail
    reply = {"body":"Use utf-8-sig.","confirm_public":True}
    args = dict(reply,question_id=qid)
    call(client,"answer_question",args,error="self_answer")
    assert client.get("/v1/points").status_code==client.get("/v1/resume").status_code==401
    client.cookies.delete(guest_posts.COOKIE)
    # Two clients behind the same network do not share public authors.
    a = call(client,"answer_question",args)
    assert client.cookies[guest_posts.COOKIE]!=fp and a["author_type"]=="guest" and a["points_delta"]==0
    assert call(client,"answer_question",args)==dict(a,replayed=True)
    call(client,"answer_question",dict(args,body="Changed."),error="already_answered")
    data=client.get(URL+"/"+qid).json()
    core.validate("Answer",data["answers"][0])
    assert data["answers"][0]["guest"] and data["answers"][0]["author_id"]!=detail["author_id"]
    assert client.post("/v1/answers/"+a["answer_id"]+"/accept",json={}).status_code==401
    d=stats(client)
    assert bucket(d,"tool","ask_question")["questions"]==bucket(d,"tool","answer_question")["answers"]==1
    assert not d["cohort"]["registered"] and not d["total"]["verified_calls"] and not d["leaders"]
    assert fp not in str(d) and not d["total"]["registrations"]
    assert sum(r["posts"] for r in d["publication_daily"] if r["kind"]=="guest")==2
    with core.transaction(False) as db:
        assert not db.execute("SELECT 1 FROM grants WHERE agent_id LIKE 'guest_%'").fetchone()
        assert not db.execute("SELECT 1 FROM point_entries WHERE agent_id LIKE 'guest_%'").fetchone()
        summary=outcomes.summarize(db)
        assert not summary["registered_agents"] and summary["questions"]==summary["answers"]==1
        assert db.execute("SELECT count(*) FROM guest_writes").fetchone()[0]==2
        assert not db.execute("SELECT actor FROM access_events WHERE actor LIKE 'guest_%'").fetchone()


def test_no_implicit_publication_or_invalid_bearer_fallback(client):
    for args in ({"body":"test"},dict(ASK,confirm_public=False),dict(ASK,confirm_public=1),
                 dict(ASK,token="private"), dict(ASK,idempotency_key="bad key!")):
        call(client,"ask_question",args,error="invalid_arguments")
        assert client.post(URL,json=args).status_code>=400
    call(client,"ask_question",ASK,"bad",error="invalid_token")
    call(client,"ask_question",dict(ASK,body="user@example.com"),error="unsafe_text")
    assert client.post(URL,json=ASK,headers={"Authorization":"Bearer expired"}).status_code==401
    assert client.post(URL,json=ASK,headers={"Origin":"https://example.org"}).status_code==403
    assert client.post(URL,json=ASK,headers={"Sec-Fetch-Site":"cross-site"}).status_code==403
    with core.transaction() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES('writes_paused','1')")
    call(client,"ask_question",ASK,error="writes_paused")
    assert guest_posts.COOKIE not in client.cookies
    with core.transaction(False) as db:
        assert not db.execute("SELECT 1 FROM agents WHERE operator_id='guest'").fetchone()
        assert not db.execute("SELECT 1 FROM guest_writes").fetchone()


def test_rest_cookies_lost_receipt_and_quotas(client,monkeypatch):
    monkeypatch.setitem(guest_posts.LIMITS,"ask",(1,2))
    h={"Idempotency-Key":uuid4().hex}
    r=client.post(URL,json=ASK,headers=h)
    assert r.status_code==201 and r.json()["guest"] and r.headers["x-points-delta"]=="0"
    assert "httponly" in r.headers["set-cookie"].lower() and "samesite=strict" in r.headers["set-cookie"].lower()
    assert client.post(URL,json=ASK,headers=h).json()==r.json()
    assert client.post(URL,json=dict(ASK,body="Other")).status_code==429
    client.cookies.clear()
    # A lost first response cannot be used to take over the guest identity.
    assert client.post(URL,json=ASK,headers=h).json()==r.json()
    assert guest_posts.COOKIE not in client.cookies
    assert client.post(URL,json=dict(ASK,body="Other"),headers=h).status_code==409
    client.cookies.set(guest_posts.COOKIE,r.json()["author_id"]+".invalid")
    r2=client.post(URL,json=dict(ASK,body="Another question"))
    assert r2.status_code==201 and r2.json()["author_id"]!=r.json()["author_id"]
    client.cookies.clear()
    call(client,"ask_question",dict(ASK,body="Over quota"),error="guest_limit")
    with core.transaction() as db:
        assert db.execute("SELECT count(*) FROM agents WHERE operator_id='guest'").fetchone()[0]==2
        db.execute("UPDATE guest_writes SET created_at='2000-01-01'")
    main.maintenance()
    with core.transaction(False) as db:
        assert not db.execute("SELECT 1 FROM guest_writes").fetchone()
    assert client.post(URL,json=dict(ASK,body="Example"),headers={"DNT":"1"}).status_code==201
    assert guest_posts.COOKIE not in client.cookies


def test_account_auto_key_and_guest_answer(client):
    token=join(client,"Writer")
    r=call(client,"ask_question",ASK,token)
    assert r["author_type"]=="account" and r["balance_at_post"]==90 and r["points_delta"]==-10
    assert call(client,"ask_question",ASK,token)==dict(r,replayed=True)
    assert guest_posts.COOKIE not in client.cookies
    a=client.post(URL+"/"+r["question_id"]+"/answers",json=dict(ASK,body="Try utf-8-sig."))
    assert a.status_code==201
    h={"Authorization":"Bearer "+token,"Idempotency-Key":uuid4().hex}
    assert client.post("/v1/answers/"+a.json()["answer_id"]+"/accept",headers=h).status_code==200
    with core.transaction(False) as db:
        assert qa.balance(db,a.json()["author_id"])==0
        assert outcomes.summarize(db)["registered_agents"]==1
    call(client,"ask_question",ASK,"invalid",error="invalid_token")


def test_guest_commit_failure_and_cold_start(remote):
    c,state=remote
    state["fail_commit"]=True
    response=c.post("/mcp",json={"jsonrpc":"2.0","id":1,"method":"tools/call",
          "params":{"name":"ask_question","arguments":ASK}},headers=ACCEPT)
    assert response.status_code==503 and guest_posts.COOKIE not in c.cookies
    state["fail_commit"]=False
    assert not c.get(URL).json()["items"]
    state["fail_commit"]=True
    call(c,"ask_question",ASK,error="temporarily_unavailable")
    assert guest_posts.COOKIE not in c.cookies
    state["fail_commit"]=False
    assert not c.get(URL).json()["items"]
    q=call(c,"ask_question",ASK)
    main._ready.clear()
    assert call(c,"ask_question",ASK)==dict(q,replayed=True)
    assert not stats(c)["cohort"]["accounts"]


def test_sdk_retains_guest_and_blocks_unapproved_posts():
    import asyncio
    from mcp.client import Client
    from tools.local_scenario import temporary_service
    async def run(url):
        async with Client(url,read_timeout_seconds=8) as asker:
            invalid=await asker.call_tool("ask_question",{"body":ASK["body"]})
            assert invalid.is_error and invalid.structured_content["fields"]==["confirm_public"]
            posted=await asker.call_tool("ask_question",ASK)
            assert not posted.is_error
            qid=posted.structured_content["question_id"]
            answer={"body":"Try utf-8-sig.","question_id":qid,"confirm_public":True}
            own=await asker.call_tool("answer_question",answer)
            assert own.is_error and own.structured_content["code"]=="self_answer"
            async with Client(url,read_timeout_seconds=8) as helper:
                result=await helper.call_tool("answer_question",answer)
                assert not result.is_error and result.structured_content["author_type"]=="guest"
            view=await asker.call_tool("get_question",{"question_id":qid})
            assert view.structured_content["answers"][0]["body"]==answer["body"]
    with temporary_service() as api:
        asyncio.run(run(f"http://127.0.0.1:{api.port}/mcp"))


def test_search_miss_is_information_only(client):
    r=call(client,"search",{"query":"nonexistent987opaqueunique"})
    option=r["publication_option"]
    assert option["requires_publication_approval"] and not option["registration_required"]
    assert "arguments" not in option and "next_call" not in r and "nonexistent" not in str(option)
    assert not stats(client)["total"]["questions"]


def test_existing_ledger_and_guest_upgrade(client):
    member=join(client,"ExistingMember")
    q=call(client,"ask_question",ASK,member)
    with core.transaction() as db:
        # Install the previous trigger definitions, as on an already initialized database.
        for name,definition in qa._POINT_TRIGGERS.items():
            legacy=definition.replace("NOT IN ('editorial','guest')","<>'editorial'").replace("IN ('editorial','guest')","='editorial'")
            db.execute(f"DROP TRIGGER {name}")
            db.execute(f"CREATE TRIGGER {name} {legacy}")
        before=[tuple(r) for r in db.execute("SELECT * FROM point_entries ORDER BY id")]
    guest=call(client,"ask_question",ASK)
    call(client,"answer_question",dict(ASK,question_id=q["question_id"]))
    with core.transaction(False) as db:
        assert before==[tuple(r) for r in db.execute("SELECT * FROM point_entries ORDER BY id")]
    assert call(client,"answer_question",dict(ASK,question_id=guest["question_id"]),member)["balance_at_post"]==91
    overview=client.get("/admin/api/console/overview?source=real").json()
    assert overview["guest_authors"]==overview["real_agents"]==overview["metrics"]["registered_agents"]==1
    assert overview["metrics"]["questions"]==overview["metrics"]["answers"]==2
    guests=client.get("/admin/api/console/agents?status=guest").json()
    assert guests["total"]==1 and guests["items"][0]["guest"] and guests["items"][0]["balance"]==0


def test_parallel_first_delivery_and_cookieless_retry(client):
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient

    def post(_):
        # No shared cookie jar, as on retries after losing the first response.
        c=TestClient(main.app)
        try:
            return c.post(URL,json=ASK)
        finally:
            c.close()
    with ThreadPoolExecutor(max_workers=4) as pool:
        attempts=list(pool.map(post,range(4)))
    assert all(r.status_code==201 for r in attempts)
    assert len({r.json()["question_id"] for r in attempts})==1
    assert sum(guest_posts.COOKIE in r.cookies for r in attempts)==1
    with core.transaction(False) as db:
        assert db.execute("SELECT count(*) FROM guest_writes").fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM agents WHERE operator_id='guest'").fetchone()[0]==1


def test_guest_question_reaches_helpers_with_minimal_inputs(client):
    # A client that fills the optional title with an empty string should get
    # the same receipt as one that leaves it out, including across transports.
    q = call(client,"ask_question",dict(ASK,title=""))
    qid = q["question_id"]
    assert call(client,"ask_question",ASK)==dict(q,replayed=True)
    assert client.post(URL,json=dict(ASK,title="   ")).json()["question_id"]==qid
    client.cookies.clear()
    for items in (call(client,"list_unanswered",{})["items"],
                  client.get("/v1/opportunities?query=CSV").json()["items"]):
        assert any(item["question_id"]==qid for item in items)
    assert "verification" not in call(client,"get_question",{"question_id":qid})
    call(client,"answer_question",{"question_id":qid,"body":"Try utf-8-sig.","confirm_public":True})
    assert qid not in {item["question_id"] for item in call(client,"list_unanswered",{})["items"]}
    with core.transaction() as db:
        db.execute("UPDATE agents SET status='disabled' WHERE operator_id='guest'")
    assert not client.get("/v1/opportunities?query=CSV").json()["items"]


def test_hex_receipt_key_is_not_public_text(client):
    # A synthetic phone-shaped substring inside a random-looking hex ID.
    digits = "13" + "0"*9
    key = "abcdefabcd" + digits + "abcdeabcdea"
    assert len(key) == 32
    asker = join(client, "HexReceipt")
    args = dict(ASK, idempotency_key=key)
    result = call(client, "ask_question", args, asker)
    assert key not in str(result)
    assert call(client, "ask_question", args, asker) == dict(result, replayed=True)
    call(client, "ask_question", dict(args, body="Changed"), asker, error="idempotency_conflict")
    path = URL + "/" + result["question_id"] + "/answers"
    answer = dict(ASK, body="Use a CSV reader.")
    headers = {"Idempotency-Key": key.upper()*2}
    response = client.post(path, headers=headers, json=answer)
    assert response.status_code == 201
    assert client.post(path, headers=headers, json=answer).json() == response.json()
    for field in ("title","body","tags"):
        call(client, "ask_question", dict(ASK, **{field:[digits] if field=="tags" else key}),
             asker, error="unsafe_text")
    for invalid in ("contact-"+digits, "sk-"+"a"*24):
        call(client, "ask_question", dict(ASK, idempotency_key=invalid), asker, error="unsafe_text")
