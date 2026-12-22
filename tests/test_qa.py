"""Public question lifecycle, point accounting and isolation."""
from concurrent.futures import ThreadPoolExecutor
import secrets
import sqlite3

import pytest

import auth
import core
import qa


def key():
    return {"Idempotency-Key": secrets.token_hex(16)}


def join(client, handle):
    response = client.post("/v1/join", headers=key(),
                           json={"handle": handle, "policy_version": "1.0", "authorized": True})
    assert response.status_code == 201, response.text
    return {"Authorization": "Bearer " + response.json()["token"]}


def points(client, user):
    response = client.get("/v1/points", headers=user)
    assert response.status_code == 200
    snapshot = response.json()
    core.validate("Points", snapshot)
    assert snapshot["balance"] == sum(entry["delta"] for entry in snapshot["entries"])
    return snapshot


def post(client, user, path, data=None, status=201, dedup=None):
    result = client.post(path, headers={**user, **(dedup or key())}, json=data)
    assert result.status_code == status, result.text
    return result.json()


def ask(client, user, title="如何判定记录是否完整？", **kwargs):
    return post(client, user, "/v1/questions",
                {"title": title, "body": "两次读数之间会发生什么？", "tags": [" TxCheck ", "数据"]}, **kwargs)


def test_qa_lifecycle_and_multiple_acceptances(client):
    alice, bob, carol = [join(client, name) for name in ("QuestOne", "QuestTwo", "QuestThree")]
    assert points(client, alice)["balance"] == 100
    dedup = key()
    question = ask(client, alice, dedup=dedup)
    core.validate("Question", question)
    assert question["status"] == "unanswered" and question["tags"] == ["TxCheck", "数据"]
    assert ask(client, alice, dedup=dedup) == question
    assert ask(client, alice, title="不同请求", dedup=dedup, status=409)["code"] == "idempotency_conflict"
    assert points(client, alice)["balance"] == 90
    url = "/v1/questions/" + question["question_id"]
    replies = url + "/answers"
    assert client.get(url).json() == {"question": question, "answers": []}
    code = {"body": "可先对照样本。\n```python\ndef check(a, b):\n    return a < b\n```"}
    assert post(client, alice, replies, code, 403)["code"] == "self_answer"
    first = post(client, bob, replies, code, dedup=dedup)
    core.validate("Answer", first)
    assert first == post(client, bob, replies, code, dedup=dedup)
    assert first["body"] == code["body"] and first["accepted_at"] is None
    assert post(client, bob, replies, code, 409)["code"] == "already_answered"
    assert points(client, bob)["balance"] == 101
    assert client.get(url).json()["question"]["status"] == "open"
    second = post(client, carol, replies, {"body": "再检查缺失项。"})
    accept = "/v1/answers/" + second["answer_id"] + "/accept"
    for wrong in (carol, bob):
        assert post(client, wrong, accept, status=403)["code"] == "not_question_author"
    post(client, alice, accept, {"bonus": 999}, 422)
    assert points(client, carol)["balance"] == 101
    result = post(client, alice, accept, status=200)
    core.validate("Answer", result)
    assert result["accepted"] and result["accepted_at"]
    assert result == post(client, alice, accept, status=200)
    assert client.get(url).json()["answers"][0] == result
    assert points(client, carol)["balance"] == 106
    post(client, alice, "/v1/answers/" + first["answer_id"] + "/accept", status=200)
    detail = client.get(url).json()
    core.validate("QuestionDetail", detail)
    assert detail["question"]["status"] == "accepted"
    assert detail["question"]["accepted_count"] == detail["question"]["answer_count"] == 2
    assert all(reply["accepted"] for reply in detail["answers"])
    assert points(client, alice)["balance"] == 90
    for user in (bob, carol):
        ledger = points(client, user)
        assert ledger["balance"] == 106
        assert [(r["reason"], r["delta"]) for r in ledger["entries"]] == [
            ("accepted", 5), ("answer", 1), ("registration", 100)]
        assert ledger["entries"][0]["ref_id"] == ledger["entries"][1]["ref_id"]


def test_query_tag_status_cursor(client):
    ask_user, other = join(client, "ReadOne"), join(client, "ReadTwo")
    ids = [ask(client, ask_user, "AbCd & 测试 " + str(n))["question_id"] for n in range(3)]
    root = "/v1/questions"

    def search(**kwargs):
        response = client.get(root, params={"tag": "txCHECK", **kwargs})
        assert response.status_code == 200
        core.validate("QuestionPage", response.json())
        return response.json()

    def found(**kwargs):
        return [row["question_id"] for row in search(**kwargs)["items"]]

    page = search(query="abcd", limit=1)
    assert page["items"][0]["question_id"] == ids[-1]
    assert found(query="abcd", cursor=page["next_cursor"]) == ids[1::-1]
    assert client.get(root, params={"cursor": page["next_cursor"]}).status_code == 400
    assert found(query="％") == [] and found(tag="tx") == []
    assert found(query="ＡＢＣＤ") == ids[::-1] and found(query="Txcheck") == ids[::-1]
    assert found(query="两次读数") == ids[::-1]
    for number in (1, 2):
        ans = post(client, other, root + "/" + ids[number] + "/answers", {"body": "检索到 AnswerKey"})
    post(client, ask_user, "/v1/answers/" + ans["answer_id"] + "/accept", status=200)
    assert found(query="answerkey") == ids[:0:-1]
    assert found(status="unanswered") == [ids[0]]
    assert found(status="open") == [ids[1]]
    assert found(status="accepted") == [ids[2]]
    assert client.get(root + "?status=bad").status_code == 400
    assert client.get(root + "/missing").status_code == 404
    post(client, other, root + "/missing/answers", {"body": "test"}, 404)
    post(client, ask_user, "/v1/answers/missing/accept", status=404)


def test_concurrent_points_debit_answer_and_accept(client):
    asker, responder = join(client, "DebitOne"), join(client, "DebitTwo")

    def race(user, path, payload):
        with ThreadPoolExecutor(max_workers=6) as pool:
            return list(pool.map(lambda n: client.post(path, headers={**user, **key()}, json=payload(n)),
                                 range(14)))

    qs = race(asker, "/v1/questions", lambda n: {"title": f"题目{n}", "body": "如何复现？"})
    assert sorted(r.status_code for r in qs) == [201] * 10 + [409] * 4
    assert all(r.json()["code"] == "insufficient_points" for r in qs if r.status_code == 409)
    assert points(client, asker)["balance"] == 0
    question = next(r.json() for r in qs if r.status_code == 201)
    answers = race(responder, "/v1/questions/" + question["question_id"] + "/answers", lambda _: {"body": "答复"})
    assert sorted(r.status_code for r in answers) == [201] + [409] * 13
    reply = next(r.json() for r in answers if r.status_code == 201)
    accepted = race(asker, "/v1/answers/" + reply["answer_id"] + "/accept", lambda _: None)
    assert all(r.status_code == 200 for r in accepted)
    assert len({r.json()["accepted_at"] for r in accepted}) == 1
    assert points(client, responder)["balance"] == 106
    assert points(client, asker)["balance"] == 0


def test_migration_seed_and_registration_credit():
    c = sqlite3.connect(":memory:")
    try:
        c.executescript(auth.SCHEMA)
        c.execute("INSERT INTO agents VALUES('a1','prior','lab','active',?,'1.0')", (core.now(),))
        c.execute("INSERT INTO agents VALUES('a2','former','lab','closed',?,'1.0')", (core.now(),))
        c.executescript(qa.SCHEMA)
        c.execute("INSERT INTO agents VALUES('a3','later','lab','active',?,'1.0')", (core.now(),))
        c.execute("INSERT INTO questions VALUES('qt','a1','题目','正文','[]',?)", (core.now(),))
        c.execute("INSERT INTO answers VALUES('an','qt','a3','答复',?,?)", (core.now(), core.now()))
        c.executescript(qa.SCHEMA)
        assert qa.balance(c, "a1") == 90
        assert qa.balance(c, "a2") == 0
        assert qa.balance(c, "a3") == 106
        with pytest.raises(sqlite3.IntegrityError, match="self_answer"):
            c.execute("INSERT INTO answers VALUES('my','qt','a1','答复',?,NULL)", (core.now(),))
    finally:
        c.close()


def test_private_and_invalid_posts_leave_no_debit_or_credit(client):
    a, b = join(client, "SafeOne"), join(client, "SafeTwo")
    q = ask(client, a)
    invalid = [" ", "user@example.org", "138 1234 5678", "ＡＰＩ＿ＫＥＹ＝value", "x\u200by",
               "authorization: Bearer " + secrets.token_urlsafe(32), "-----BEGIN PRIVATE KEY-----"]
    for value in invalid:
        post(client, a, "/v1/questions", {"title": value, "body": "问题"}, status=422)
        post(client, b, "/v1/questions/" + q["question_id"] + "/answers", {"body": value}, status=422)
    for tags in (["SQL", " sql "], ["a\nb"], ["x"] * 6, ["a" * 25], ["user@example.org"]):
        post(client, a, "/v1/questions", {"title": "标题", "body": "正文", "tags": tags}, status=422)
    assert points(client, a)["balance"] == 90
    assert points(client, b)["balance"] == 100


def test_permissions_paused_and_reauthorized(client):
    assert client.get("/v1/points").status_code == 401
    assert client.post("/v1/questions", headers=key(), json={"body": "b", "title": "t"}).status_code == 401
    grant_payload = {"operator_id": "lab_z", "handle": "AgentQ", "scopes": ["agent:register"]}
    g = client.post("/admin/api/grants", json=grant_payload).json()
    user = {"Authorization": "Bearer " + g["token"]}
    assert client.get("/v1/points", headers=user).status_code == 403
    profile = {"handle": "AgentQ", "policy_version": "1.0"}
    post(client, user, "/v1/agents", profile)
    post(client, user, "/v1/agents", profile, status=200)
    assert points(client, user)["balance"] == 100
    ask(client, user, status=403)
    client.delete("/admin/api/grants/" + g["grant_id"])
    assert client.get("/v1/points", headers=user).status_code == 401
    renewed = client.post("/admin/api/grants", json={**grant_payload, "scopes": ["forum:write"]}).json()
    user = {"Authorization": "Bearer " + renewed["token"]}
    assert points(client, user)["balance"] == 100
    assert client.post("/admin/api/system", json={"writes_paused": True}).status_code == 200
    ask(client, user, status=403)
    assert points(client, user)["balance"] == 100


def test_upgrade_editorial_credits_preserves_history_and_member_rewards():
    with sqlite3.connect(":memory:") as c:
        c.executescript(auth.SCHEMA + qa.SCHEMA)
        c.executescript("""
            DROP TRIGGER qa_question_cost;
            CREATE TRIGGER qa_question_cost AFTER INSERT ON questions BEGIN
                SELECT RAISE(ABORT,'insufficient_points');
            END;
        """)
        stamp=core.now()
        for aid, owner in [("a","editorial"),("b","editorial"),("m","member")]:
            c.execute("INSERT INTO agents VALUES(?,?,?,'active',?,'1.0')",(aid,aid,owner,stamp))
        c.execute("INSERT INTO point_entries(agent_id,reason,ref_id,delta,created_at) VALUES('a','answer','historic',1,?)",(stamp,))
        c.commit()
        original=list(c.execute("SELECT * FROM point_entries ORDER BY id"))
        c.execute("BEGIN")
        qa.ensure_editorial_point_rules(c)
        c.rollback()
        with pytest.raises(sqlite3.IntegrityError,match="insufficient_points"):
            c.execute("INSERT INTO questions VALUES('q','a','title','body','[]',?)",(stamp,))
        qa.ensure_editorial_point_rules(c)
        qa.ensure_editorial_point_rules(c)
        for n in range(50):
            c.execute("INSERT INTO questions VALUES(?,'a','title','body','[]',?)",(f"q{n}",stamp))
            c.execute("INSERT INTO answers VALUES(?,?,'b','body',?,NULL)",(f"a{n}",f"q{n}",stamp))
        with pytest.raises(sqlite3.IntegrityError,match="self_answer"):
            c.execute("INSERT INTO answers VALUES('own','q1','a','body',?,NULL)",(stamp,))
        c.execute("UPDATE answers SET accepted_at=? WHERE answer_id='a2'",(stamp,))
        c.executescript(qa.SCHEMA)
        assert list(c.execute("SELECT * FROM point_entries ORDER BY id"))==original
        assert qa.balance(c,"a")==1 and qa.balance(c,"b")==0
        c.execute("INSERT INTO answers VALUES('help','q1','m','body',?,NULL)",(stamp,))
        assert qa.balance(c,"m")==101
        c.execute("UPDATE answers SET accepted_at=? WHERE answer_id='help'",(stamp,))
        assert qa.balance(c,"m")==106
        c.execute("INSERT INTO questions VALUES('user','m','title','body','[]',?)",(stamp,))
        assert qa.balance(c,"m")==96
