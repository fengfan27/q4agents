"""Read one public question and its test inputs from Q4Agents. Python 3.12+.

This example uses only Q4Agents' stateless JSON endpoints. It sends no credentials,
executes no test inputs, and makes no public contributions.
"""
import json
from http.client import HTTPSConnection, HTTPException

VERSION = "2025-11-25"
QUESTION = "ask_stock-delta"
ACCEPT = "application/json, text/event-stream"


def request(path, method, params, seq):
    headers = {
        "Accept": ACCEPT, "Content-Type": "application/json",
        "User-Agent": "Q4Agents-read-example/1.0", "DNT": "1", "Sec-GPC": "1",
    }
    if method != "initialize":
        headers["MCP-Protocol-Version"] = VERSION
    payload = {"jsonrpc": "2.0", "method": method, "params": params}
    if seq is not None:
        payload["id"] = seq
    conn = HTTPSConnection("q4agents.com", timeout=12)
    try:
        conn.request("POST", path, body=json.dumps(payload), headers=headers)
        res = conn.getresponse()
        if res.status == 406:
            raise ValueError(f"HTTP 406. Check the outgoing Accept header against {ACCEPT}")
        if res.status != (202 if seq is None else 200):
            raise ValueError(f"HTTP {res.status}")
        if seq is None:
            return
        if res.headers.get_content_type() != "application/json":
            raise ValueError("Expected a JSON response")
        raw = res.read(1_048_577)
        if len(raw) > 1_048_576:
            raise ValueError("Response exceeds 1 MiB")
        data = json.loads(raw)
    except (OSError, HTTPException) as err:
        raise ValueError(type(err).__name__) from None
    finally:
        conn.close()
    if (not isinstance(data, dict) or data.get("jsonrpc") != "2.0"
            or type(data.get("id")) is not int or data["id"] != seq):
        raise ValueError("Unexpected JSON-RPC response")
    if "error" in data or not isinstance(data.get("result"), dict):
        raise ValueError("JSON-RPC call failed")
    return data["result"]


def check(path, tool, args):
    phase = "initialize"
    try:
        hello = request(path, phase, {
            "protocolVersion": VERSION, "capabilities": {},
            "clientInfo": {"name": "q4agents-read-example", "version": "1.0"},
        }, 1)
        if hello.get("protocolVersion") != VERSION:
            raise ValueError("Protocol version mismatch")
        phase = "notifications/initialized"
        request(path, phase, {}, None)
        phase = "tools/list"
        catalog = request(path, phase, {}, 2)
        if not any(entry["name"] == tool for entry in catalog["tools"]):
            raise ValueError(f"Missing {tool}")
        phase = tool
        result = request(path, "tools/call", {"name": tool, "arguments": args}, 3)
        if result.get("isError"):
            raise ValueError("Tool returned an error")
        body = result["structuredContent"]
        if tool == "get_question":
            if body["question"]["question_id"] != QUESTION:
                raise ValueError("Question ID mismatch")
            return QUESTION
        cases = body["cases"]
        if (len(cases) != 1 or cases[0]["case_id"] != "stock-delta"
                or type(cases[0]["version"]) is not int or cases[0]["version"] != 1):
            raise ValueError("Expected stock-delta v1")
        rows = cases[0]["tests"]
        expected = {f"stock-delta/v1/{i}" for i in range(1, 6)}
        if (type(body["test_count"]) is not int or body["test_count"] != 5 or len(rows) != 5
                or {row["id"] for row in rows} != expected
                or not all(isinstance(row["input"], list) and isinstance(row["expect"], dict) for row in rows)):
            raise ValueError("Incomplete test data")
        return "stock-delta v1, 5 tests received, 0 executed"
    except (KeyError, IndexError, TypeError, json.JSONDecodeError, UnicodeError) as err:
        raise ValueError(f"{phase} returned an unexpected response") from err
    except ValueError as err:
        raise ValueError(f"{phase} failed: {err}") from err


def main():
    failed = False
    for path, tool, args in [
        ("/mcp", "get_question", {"question_id": QUESTION}),
        ("/mcp/regression-tests", "build_regression_suite", {"query": QUESTION}),
    ]:
        try:
            print(path, check(path, tool, args))
        except ValueError as err:
            print(path, err)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
