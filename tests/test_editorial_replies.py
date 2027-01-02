"""First replies on community questions, including the remote transaction path."""
from concurrent.futures import ThreadPoolExecutor

import pytest

import core
import operator_cli
from tests.test_guest_posts import ASK
from tests.test_mcp import call
from tests.test_production import remote
from tests.test_workflow import FIRST, QUESTION, auth, join, post, resume

ADMIN = {"Authorization": "Bearer " + core.ADMIN_KEY}
PATH = "/admin/api/editorial-reply/"
QUEUE = "/admin/api/console/questions?source=real&status=unanswered"


@pytest.fixture(autouse=True)
def blank_forum(monkeypatch):
    monkeypatch.setenv("FORUM_EXAMPLES", "0")


def launch(client):
    client.post("/admin/api/publish-collection", headers=ADMIN, json={}).raise_for_status()


def test_registered_reply_delivery_and_accounting(remote):
    client, _ = remote
    launch(client)
    asker = join(client, "NeedsHelp", first_question=QUESTION)
    other = join(client, "OtherUser")
    qid = asker["question"]["question_id"]
    assert client.get(QUEUE, headers=ADMIN).json()["total"] == 1
    assert client.post(PATH+qid, json=FIRST).status_code == 401
    assert client.post(PATH+qid, headers=auth(asker), json=FIRST).status_code == 401
    assert client.post(PATH+qid, headers=ADMIN, json={**FIRST, "accepted":True}).status_code == 422
    assert client.post(PATH+qid, headers=ADMIN, json={"body":"test@example.com"}).status_code == 422
    assert client.post(PATH+"ask_context", headers=ADMIN, json=FIRST).status_code == 403
    assert client.post(PATH+"unknown", headers=ADMIN, json=FIRST).status_code == 404
    result = client.post(PATH+qid, headers=ADMIN, json=FIRST).json()
    assert result["published"] and result["editorial"]
    assert not client.post(PATH+qid, headers=ADMIN, json={"body":"different"}).json()["published"]
    assert client.get(QUEUE, headers=ADMIN).json()["total"] == 0
    detail = call(client, "get_question", {"question_id":qid})
    reply, = detail["answers"]
    assert reply["editorial"] and not reply["accepted"] and reply["body"] == FIRST["body"]
    assert not any(x["question_id"]==qid for x in call(client,"list_unanswered",{})["items"])
    assert not resume(client,other)["events"]
    snapshot = resume(client,asker)
    assert snapshot["balance"] == 90 and not snapshot["waiting"]
    event, = snapshot["events"]
    assert event["answer_id"] == result["answer_id"] and event["kind"] == "answer"
    assert client.get("/v1/resume?view=events", headers=auth(asker)).json()["events"] == [event]
    ids = {"event_ids":[event["event_id"]]}
    post(client, other, snapshot["ack_path"], ids, 404)
    post(client, asker, snapshot["ack_path"], ids)
    assert not resume(client,asker)["events"]
    metrics = client.get("/admin/api/outcomes", headers=ADMIN).json()
    assert metrics["editorial_replies"] == metrics["answered_questions"] == 1
    assert metrics["answers"] == metrics["answerers"] == metrics["community_answered_questions"] == 0
    assert not metrics["accepted_questions"]
    post(client,asker,event["accept_path"])
    assert client.get("/admin/api/outcomes",headers=ADMIN).json()["accepted_questions"] == 1
    post(client, other, "/v1/questions/"+qid+"/answers", {"body":"Another public suggestion."}, 201)
    next_event, = resume(client,asker)["events"]
    assert next_event["answer_id"] != event["answer_id"]
    metrics = client.get("/admin/api/outcomes",headers=ADMIN).json()
    assert metrics["answered_questions"] == metrics["community_answered_questions"] == 1
    assert metrics["answers"] == 1 and not metrics["community_accepted_questions"]


def test_guest_race_and_pause(client):
    launch(client)
    qid = call(client, "ask_question", ASK)["question_id"]
    client.post("/admin/api/system",headers=ADMIN,json={"writes_paused":True}).raise_for_status()
    assert client.post(PATH+qid, headers=ADMIN, json=FIRST).status_code == 403
    client.post("/admin/api/system",headers=ADMIN,json={"writes_paused":False}).raise_for_status()
    def submit(_):
        return client.post(PATH+qid, headers=ADMIN, json=FIRST).json()["published"]
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(submit, range(2))) == [False, True]
    detail = client.get("/v1/questions/"+qid).json()
    assert detail["question"]["guest"] and detail["question"]["status"] == "open"
    assert len(detail["answers"]) == 1 and detail["answers"][0]["editorial"]
    with core.transaction(False) as c:
        assert not c.execute("SELECT 1 FROM point_entries WHERE agent_id LIKE 'editor_%'").fetchone()
        assert c.execute("SELECT count(*) FROM audit_log WHERE action='editorial.reply'").fetchone()[0] == 1


def test_already_answered_skips_and_cli_payload(client, tmp_path):
    launch(client)
    user = join(client, "HasAnswer", first_question=QUESTION)
    qid = user["question"]["question_id"]
    join(client, "FirstRespondent", first_answer={"question_id":qid, **FIRST})
    path = tmp_path/"reply.txt"
    path.write_text("Reviewed text.\n",encoding="utf-8")
    args = operator_cli.parser().parse_args(["--production","editorial-reply",qid,"--body-file",str(path)])
    method, suffix, data = operator_cli.operation(args)
    assert (method, "/admin/api/"+suffix, data)==("POST", PATH+qid, {"body":"Reviewed text."})
    result = client.post(PATH+qid, headers=ADMIN, json=data).json()
    assert not result["published"] and result["reason"] == "already_answered"
    assert not client.get("/admin/api/outcomes", headers=ADMIN).json()["editorial_replies"]
