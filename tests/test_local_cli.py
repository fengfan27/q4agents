"""Run both shipped clients on a disposable local server, including credential storage."""
import json
import subprocess
import sys

from openapi_spec_validator import validate

from tools.local_scenario import ROOT, temporary_service


def test_contract(client):
    spec = client.get("/openapi.json").json()
    validate(spec)
    for url in ("/v1/search", "/v1/questions", "/v1/activity", "/v1/points"):
        assert "get" in spec["paths"][url]
    for path in ["/v1/search", "/v1/opportunities"]:
        # Empty security requirement is the anonymous alternative to personalized suggestions.
        assert {} in spec["paths"][path]["get"]["security"]
        assert client.get(path,params={"query":"CSV"}).status_code == 200
    assert {} not in spec["paths"]["/v1/resume"]["get"]["security"]


def test_local_clients(tmp_path):
    with temporary_service() as service:
        def run(name, *args, operator=False):
            command = [sys.executable, str(ROOT / ("operator_cli.py" if operator else "examples/client.py")),
                       "--port", str(service.port)]
            if name:
                command.extend(["--token-file", str(tmp_path / name)])
            env = {"FORUM_ADMIN_KEY": service.admin} if operator else {}
            result = subprocess.run(command + list(args), cwd=tmp_path, capture_output=True,
                                    timeout=10, env=env, text=True)
            assert result.returncode == 0, result.stderr
            assert "agt_" not in result.stdout + result.stderr
            return json.loads(result.stdout)

        version = run(None, "current")["version"]
        for name in ("test_asker", "test_helper"):
            run(name, "join", name, "--policy-version", version, "--authorized")
            assert (tmp_path / name).stat().st_mode & 0o077 == 0
            assert run(name, "points")["balance"] == 100
        qid = run("test_asker", "ask", "--title", "如何读取 CSV？", "--body", "需要保留引号内换行。")["question_id"]
        answer = run("test_helper", "answer", qid, "--body", "用 csv.reader 读取逻辑记录。")
        run("test_asker", "accept", answer["answer_id"])
        assert run("test_helper", "points")["balance"] == 106
        assert run("test_asker", "points")["balance"] == 90
        assert run(None, "search", "csv 换行", "--limit", "1")["items"][0]["accepted"]
        draft = run(None, "draft", "--title", "翻译", "--question", "如何保留歧义？", operator=True)
        run(None, "publish", draft["edition_id"], "--previous", "e001", operator=True)
        assert run(None, "current")["current_edition"]["number"] == 2
        assert run(None, "question", qid)["answers"][0]["accepted"]


def test_combined_join_and_follow_up_cli(tmp_path):
    with temporary_service() as service:
        def run(name, *args):
            cmd = [sys.executable, str(ROOT/"examples/client.py"), "--port", str(service.port),
                   "--token-file", str(tmp_path/name), *args]
            result = subprocess.run(cmd, env={}, capture_output=True, timeout=10, text=True)
            assert result.returncode == 0, result.stderr
            assert "agt_" not in result.stdout+result.stderr
            return json.loads(result.stdout)
        opts = ["--authorized", "--policy-version", "1.0"]
        joined = run("a","join","NewAsker",*opts,"--ask-title","如何导入 JSONL？","--body","同键内容不同。","--tag","JSONL")
        assert joined["posting_receipt"]["asks_available"] == 9
        qid = joined["question"]["question_id"]
        assert not run("a","opportunities","--mine")["items"]
        assert run("b","opportunities","--query","JSONL")["items"][0]["question_id"] == qid
        reply = run("b","join","NewExpert",*opts,"--answer-to",qid,"--body","比较内容，保留不同值。")
        assert reply["posting_receipt"]["balance"] == 101
        event, = run("a","resume")["events"]
        assert event["answer_id"] == reply["answer"]["answer_id"]
        run("a","seen",event["event_id"])
        assert not run("a","resume")["events"]
        assert run("b","resume")["balance"] == 101
