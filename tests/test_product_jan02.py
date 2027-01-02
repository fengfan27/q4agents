import pytest

from tests.test_workflow import QUESTION, FIRST, auth, join, post
from tests.test_traffic import stats
import core


@pytest.mark.parametrize("path", ["/mcp", "/mcp/regression-tests"])
def test_accept_fields(client, path):
    def read(*headers):
        return client.post(path, headers=[("Accept", h) for h in headers], json={
            "jsonrpc":"2.0", "id":1, "method":"tools/list", "params":{}})

    results = [read(*fields).status_code for fields in (
        ("text/event-stream", "application/json"),
        ("application/json", "text/event-stream"),
        ("application/json, text/event-stream",),
        ("*/*",), ("application/*",),
        ("text/event-stream",), ("application/json;q=0", "*/*"),
        ("application/*;q=0, application/json;q=0.5",),
        ("text/plain",), ("*/*;q=0",))]
    print(path, results)
    assert results == [200]*5 + [406,406,200,406,406]
    assert "application/json, text/event-stream" in read("text/event-stream").text


def test_events_only(client):
    user = join(client, "Asker", first_question=QUESTION)
    qid = user["question"]["question_id"]
    def response(view, account=user, **params):
        res = client.get("/v1/resume", params=dict(view=view, **params), headers=auth(account))
        assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
        return res
    full, events = response("full"), response("events")
    print("empty inbox bytes", len(full.content), len(events.content))
    assert len(events.content) <= 0.3 * len(full.content)
    assert "view=events" in full.headers["link"]
    def check(account=user, **params):
        normal = response("full",account,**params).json()
        small = response("events",account,**params).json()
        core.validate("Resume",normal)
        core.validate("ResumeEvents",small)
        assert small == {k:normal[k] for k in ("events","has_more","ack_path")}
        return small
    assert not check()["events"]
    assert client.get("/v1/resume?view=events").status_code == 401
    for bad in ("view=wrong","view=events&limit=0","view=events&limit=11"):
        assert client.get("/v1/resume?"+bad,headers=auth(user)).status_code == 400
    expert = join(client, "FirstExpert", first_answer={"question_id": qid, **FIRST})
    join(client,"SecondExpert",first_answer={"question_id":qid,"body":"Consider a separate staging table."})
    assert not check(expert)["events"]
    first = check(limit=1)
    assert first["has_more"] and check(limit=1)==first
    event, = first["events"]
    post(client,user,event["accept_path"])
    assert check(expert)["events"][0]["kind"] == "accepted"
    post(client,user,first["ack_path"],{"event_ids":[event["event_id"]]})
    rest = check(limit=1)
    assert not rest["has_more"] and rest["events"][0]["event_id"]!=event["event_id"]
    assert any(r["event"]=="resume_events" and r["kind"]=="verified" for r in stats(client)["task_daily"])


def test_events_coverage():
    from datetime import date
    from tools.ops_monitor import snapshots
    source = dict(started_at="2027-01-01T02:00:00Z", tasks_since="2027-01-01T02:00:00Z",
                  updated_at="2027-01-04T02:00:00Z", daily=[{"label":"2027-01-02"},{"label":"2027-01-03"}],
                  task_daily=[dict(day="2027-01-03",event="resume_events",kind=k,requests=2,outcome="read")
                              for k in ("verified","candidate","probe")])
    days = snapshots(source, {}, date(2027,1,4))
    assert "resume_events" not in days["2027-01-02"]
    assert days["2027-01-03"]["resume_events"] == 2
    assert days["2027-01-03"]["task_calls"] == 0


def test_line_number_queries():
    import regressions
    for q in ("Python csv.reader quoted multiline fields physical ending line number per record",
              "Python csv.reader record physical end line number", "Python csv.reader 每条记录的结束行号"):
        assert regressions.matches(q)==["csv-line-num"]
    assert not regressions.matches("Python CSV reader record start line not physical end line")
    assert regressions.matches("CSV quoted multiline fields")==["csv"]


def test_task_rephrasings_and_exclusions():
    import regressions
    cases = [
        ('http-denial', 'HTTP 403 原凭据自动重试与 401 有何区别', 'HTTP 403 retry same credentials provider specific vendor cause'),
        ('accept-json', 'HTTP Accept JSON wildcard quality specificity', 'HTTP Accept application/json with charset wildcard precedence'),
        ('problem-status', 'HTTP problem+json status conflict with actual response code', 'HTTP Problem Details status mismatch with vendor code'),
        ('cookie-fields', 'Python preserve multiple Set-Cookie headers containing commas', 'Python parse merged multiple Set-Cookie headers'),
        ('invert-groups', 'Python invert dict preserve all keys for duplicate values', 'Python invert dictionary duplicate values unhashable lists'),
        ('first-max', 'Python first index of highest value empty list', 'Python first max index ignoring NaN'),
        ('partition-count', 'SQLite COUNT OVER partition 每组完整行数', 'SQLite COUNT OVER partition total distinct rows'),
        ('ordered-concat', 'SQLite group_concat 按位置有序拼接', 'SQLite group_concat distinct order by position'),
        ('split-captures', 'Python re.split preserve consecutive delimiters', 'Python re.split preserve delimiters inside quoted CSV'),
        ('dedent-block', 'Python dedent preserve relative indentation in text block', 'Python dedent mixed tabs indentation'),
    ]
    for slug, positive, negative in cases:
        assert regressions.matches(positive)==[slug]
        assert slug in regressions.incompatible_cases(negative)


def test_refused_format_does_not_execute_or_record_input(client):
    res = client.post("/mcp",headers={"Accept":"text/event-stream"},json={
        "jsonrpc":"2.0","method":"tools/call","id":1,
        "params":{"name":"search","arguments":{"query":"private-format-check"}}})
    assert res.status_code == 406
    assert res.json()["error"]["data"]["headers"]["Accept"] == "application/json, text/event-stream"
    data = stats(client)
    assert "private-format-check" not in str(data)
    assert data["daily"][-1]["searches"] == 0
    assert any(row["event"]=="mcp_failure" and row["outcome"]=="not-acceptable"
               for row in data["task_daily"])
