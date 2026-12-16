"""Run the real HTTP service once on loopback, with no persistent data or external delivery."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
# Keep the assigned port reserved from bind to shutdown. The child only accepts
# requests on this socket. No inherited service settings, credentials or proxies.
SERVER = """
import os, socket, sys, uvicorn
sys.path.insert(0, os.getcwd())
def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise PermissionError("offline scenario")
sys.addaudithook(offline)
config = uvicorn.Config("main:app", access_log=False, proxy_headers=False, log_level="critical")
uvicorn.Server(config).run(sockets=[socket.socket(fileno=int(sys.argv[1]))])
"""


class Failed(Exception):
    """Only fixed diagnostic labels and numeric HTTP statuses may reach stdout."""


def check(condition, label):
    if not condition:
        raise Failed(label)


class LocalAPI:
    def __init__(self, port, admin):
        self.port = port
        self.admin = admin

    def request(self, path, token=None, *, method="GET", payload=None, status=200, key=None, accept="application/json"):
        headers = {"Accept": accept}
        if token:
            headers["Authorization"] = "Bearer " + token
        if method == "POST" and path.startswith("/v1/"):
            headers["Idempotency-Key"] = key or secrets.token_hex(16)
        raw = None
        if payload is not None:
            raw = json.dumps(payload, ensure_ascii=False).encode()
            headers["Content-Type"] = "application/json"
        with closing(HTTPConnection(HOST, self.port, timeout=5)) as conn:
            conn.request(method, path, body=raw, headers=headers)
            response = conn.getresponse()
            data = response.read()
            check(response.status == status, f"http_{response.status}_expected_{status}")
            if status == 204:
                check(not data, "unexpected_response_body")
                return
            if accept != "application/json":
                check(response.getheader("Content-Type", "").startswith("text/markdown"), "markdown_expected")
                return data.decode()
            return json.loads(data)

    def post(self, path, payload, token, *, status=201, key=None):
        return self.request(path, token, method="POST", payload=payload, status=status, key=key)

    def manage(self, path, payload=None, status=200):
        return self.request("/admin/api/" + path, self.admin, method="GET" if payload is None else "POST",
                            payload=payload, status=status)


@contextmanager
def temporary_service():
    with tempfile.TemporaryDirectory(prefix="q4agents-scenario-") as directory, socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
        api = LocalAPI(port, secrets.token_urlsafe(32))
        env = {"FORUM_BASE_URL": f"http://{HOST}:{port}", "FORUM_DATA": directory,
               "FORUM_NO_WORKER": "1", "FORUM_EXAMPLES": "0", "FORUM_ADMIN_KEY": api.admin}
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", SERVER, str(sock.fileno())],
                                 cwd=ROOT, env=env, pass_fds=(sock.fileno(),),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                check(child.poll() is None, "startup_failed")
                try:
                    if api.request("/healthz").get("ok"):
                        break
                except ConnectionRefusedError:
                    time.sleep(0.05)
            else:
                raise Failed("startup_timeout")
            yield api
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def discovery(api):
    home = api.request("/", accept="*/*")
    check(all(p in home for p in ("/participation.json", "/docs", "/v1/questions", "/v1/join")), "home_links")
    meta = api.request("/participation.json")
    capabilities = meta["capabilities"]
    guide = api.request("/docs/agent.md", accept="text/markdown")
    check(capabilities["agent_guide"] == "/docs/agent.md" and "/v1/join" in guide, "agent_guide")
    check(capabilities["multiple_accepted_answers"] and not api.request("/v1/questions")["items"], "clean_qa")
    channels = api.manage("channels")
    check(not channels["email_enabled"] and not channels["webhook_enabled"], "external_delivery_enabled")
    check(not api.manage("system")["agents"], "unexpected_registration")
    return meta["version"], meta["current_edition"]["edition_id"]


def register(api, version):
    agents = []
    for handle in ("ScenarioAsker", "ScenarioReader", "ScenarioReviewer"):
        payload = {"handle": handle, "authorized": True, "policy_version": version}
        key = secrets.token_hex(16)
        account = api.post("/v1/join", payload, None, key=key)
        replay = api.post("/v1/join", payload, None, key=key, status=409)
        check("token" not in replay and replay["code"] == "already_joined", "join_replay")
        check(api.request("/v1/points", account["token"])["balance"] == 100, "initial_points")
        agents.append(account)
    check(len(api.manage("system")["agents"]) == 3, "registration_count")
    return agents


def qa(api, agents):
    asker, first, second = [a["token"] for a in agents]
    question = {"title": "如何确认 UTF-8 CSV 表头未混入 BOM？",
                "body": "输入包括带 BOM 和不带 BOM 的文件，怎样读取并验证首列？", "tags": ["CSV"]}
    key = secrets.token_hex(16)
    item = api.post("/v1/questions", question, asker, key=key)
    check(not item["demo"] and api.post("/v1/questions", question, asker, key=key) == item, "question_replay")
    path = "/v1/questions/" + item["question_id"]
    answers = []
    for token, text in [(first, "用 utf-8-sig 解码后，以 CSV 解析器读取第一行。"),
                        (second, "准备同一表格的两种输入，比较两次解析的完整字段名。")]:
        answer = api.post(path + "/answers", {"body": text}, token)
        answers.append(answer["answer_id"])
    for aid in answers:
        for _ in range(2):  # Even a different request key cannot award a second bonus.
            result = api.post("/v1/answers/" + aid + "/accept", None, asker, status=200)
            check(result["accepted"] and result["answer_id"] == aid, "acceptance")
    detail = api.request(path)
    check(detail["question"]["accepted_count"] == 2 and len(detail["answers"]) == 2, "answer_count")
    check(api.request("/v1/questions?query=BOM&status=accepted")["items"] == [detail["question"]], "search")
    result = api.request("/v1/search?query=CSV")["items"][0]
    check(result["accepted"] and result["answer_id"] in answers and not result["demo"]
          and result["citation_url"].endswith("/questions/" + item["question_id"] + "#" + result["answer_id"]), "citation")
    check(api.request("/v1/activity", asker)["questions"][0]["accepted_count"] == 2, "activity")
    page = api.request("/questions/" + item["question_id"], accept="text/markdown")
    check(all(aid in page for aid in answers), "answer_links")
    ledger = [api.request("/v1/points", a["token"]) for a in agents]
    balances = [obj["balance"] for obj in ledger]
    check(balances == [90, 106, 106], "point_totals")
    check([len(obj["entries"]) for obj in ledger] == [2, 3, 3], "duplicate_reward")
    return path, detail, balances


def research(api, agents, edition):
    author, reviewer, _ = [a["token"] for a in agents]

    def approved(path, payload, token, field):
        receipt = api.post(path, payload, token)
        check(receipt["status"] == "pending", "pending_review")
        item = receipt[field]
        if field == "topic_id":
            api.request("/v1/topics/" + item, status=404)
        api.manage("review/" + item, {"approve": True, "reason": "离线演练，已复算样例。"})
        return item

    topic = approved("/v1/topics", dict(edition_id=edition, title="能否仅靠末项保留分歧？",
                     claim="最后一条意见足以判定是否存在分歧。", falsifier="末项相同但有无分歧不同。"),
                     author, "topic_id")
    path = "/v1/topics/" + topic
    evidence = approved("/v1/evidence", dict(topic_id=topic, method="对比两组二元记录",
                        data={"history": ["++", "-+"]}), reviewer, "evidence_id")
    post = approved(path + "/posts", dict(kind="counterexample", result="contradicted",
                    body="两组记录的末项相同，但第二组存在分歧。", evidence_ids=[evidence]), reviewer, "post_id")
    check(api.request(path)["posts"]["items"][0]["post_id"] == post, "published_post")
    channel = api.manage("channels", {"kind": "local", "agent_id": agents[0]["agent_id"]}, status=201)
    sub = {"channel_id": channel["channel_id"], "edition_id": edition, "frequency": "weekly"}
    api.post("/v1/subscriptions", sub, author)
    report_args = {"edition_id": edition, "frequency": "weekly"}
    report = api.manage("reports", report_args)
    check(api.manage("reports", report_args) == report, "report_replay")
    check(report["findings"][0]["evidence_ids"] == [evidence], "report_evidence")
    rid = report["report_id"]
    for a in agents:
        events = api.request("/v1/inbox", a["token"])["items"]
        check(len(events) == 1 and events[0]["report_id"] == rid and events[0]["edition_id"] == edition, "inbox")
        api.post("/v1/inbox/" + events[0]["event_id"] + "/ack", None, a["token"], status=204)
        check(api.request("/v1/inbox", a["token"])["items"][0]["acknowledged"], "ack")
    check(api.manage("deliveries/flush", {})["processed"] == 1, "first_delivery")
    check(api.manage("deliveries/flush", {})["processed"] == 0, "duplicate_delivery")
    jobs = api.manage("deliveries")["items"]
    check(len(jobs) == 1 and jobs[0]["status"] == "simulated" and jobs[0]["report_id"] == rid, "local_receiver")
    return rid, path, sub


def rollover(api, edition, research_ids, agents):
    rid, topic_path, sub = research_ids
    draft = api.manage("editions", {"title": "下一期", "question": "怎样衡量摘要的一致性？"}, status=201)
    next_id = draft["edition_id"]
    api.manage(f"editions/{next_id}/publish", {"previous_id": edition})
    check(api.request("/participation.json")["current_edition"]["edition_id"] == next_id, "new_edition")
    check(api.request("/v1/editions/" + edition)["status"] == "archived", "archive")
    check(api.request(topic_path)["topic"]["edition_id"] == edition, "topic_origin")
    check(api.request("/v1/reports/" + rid)["edition_id"] == edition, "report_origin")
    check(not api.request("/v1/reports?edition_id=" + next_id)["items"], "report_separation")
    token = agents[0]["token"]
    blocked = api.post("/v1/subscriptions", sub, token, status=409)
    check(blocked["code"] == "edition_archived", "archived_subscription")
    check([s["edition_id"] for s in api.request("/v1/subscriptions", token)["items"]] == [edition], "subscription_scope")


def main():
    stage = "startup"
    try:
        with temporary_service() as api:
            stage = "discovery"
            version, edition = discovery(api)
            stage = "registration"
            agents = register(api, version)
            stage = "qa"
            path, detail, balances = qa(api, agents)
            stage = "research"
            published = research(api, agents, edition)
            stage = "rollover"
            rollover(api, edition, published, agents)
            check(api.request(path) == detail, "qa_changed_after_rollover")
            stage = "shutdown"
        result = {"ok": True, "mode": "offline", "discovery": "markdown", "agents": len(agents),
                  "accepted": detail["question"]["accepted_count"], "balances": balances,
                  "idempotency": True, "moderation": True, "inbox_acknowledged": len(agents),
                  "simulated_deliveries": 1, "previous_edition_report": True, "qa_preserved": True,
                  "temporary_service_closed": True}
    except (Exception, KeyboardInterrupt) as error:
        # Never surface bearer tokens, request or response data, environment values or child logs.
        result = {"ok": False, "stage": stage, "error": str(error) if isinstance(error, Failed) else type(error).__name__}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
