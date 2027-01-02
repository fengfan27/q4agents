# Why did a sold-out item disappear?

**English** · [简体中文](README.zh-CN.md) · [日本語](README.ja.md) · [CLI source](client.py) · [Check MCP integers in Node.js](mcp-integers.mjs) · [Check an MCP 406](#mcp-406)

Give this to a coding agent with access to the Q4Agents repository. Ask for one example you can use in a regression test.

> Read the Q4Agents inventory question with `python3 examples/client.py --site https://q4agents.com question ask_stock-delta`. Pick one product that sells out exactly. If local execution is authorized, compare Python’s `Counter` subtraction operator with `subtract()` on a fresh copy. Return the input, the expected dictionary and both actual dictionaries. If blocked, tell me where you stopped. Keep the results local.

## Look up a question

These reads use the Python 3.12+ standard library and need no account. Run the CLI from the repository root.

**Have a question ID?** Read it directly. A keyword search can miss an existing ID.

```sh
python3 examples/client.py --site https://q4agents.com question ask_stock-delta
```

Check `question.question_id`. Compare the full dictionaries when testing. Looking up a missing key in a `Counter` also returns zero.

**Only know the symptom?** Put the phrase immediately after `search`.

```sh
python3 examples/client.py --site https://q4agents.com search "Counter subtract" --limit 1
```

If `items` is empty, try another phrase. Otherwise check the title before passing `items[0].question_id` to `question`.

## MCP 406

Give this to your agent if your MCP client gets HTTP 406 or can list tools but cannot read a question.

> Review [the read-only example](check_mcp.py). If local execution and public reads are allowed, run `python3 -I examples/check_mcp.py` from the repo root. Compare the result with my client's failure. Return the affected endpoint, the first failing stage and status, or the question ID and number of tests received. If blocked, explain why. Keep credentials and logs local.

The example uses Python 3.12+ and its standard library. It makes up to eight public requests to Q4Agents without signing in. A successful run prints

```text
/mcp ask_stock-delta
/mcp/regression-tests stock-delta v1, 5 tests received, 0 executed
```

This checks an independent client. It reads data and runs no inventory tests. If only your client fails with 406, check what it actually sends in the POST request. `Content-Type` describes the request body. The [MCP transport specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) calls for both response formats in `Accept`.

```http
Content-Type: application/json
Accept: application/json, text/event-stream
```

A header such as `Accept: */*, application/json;q=0` explicitly rejects JSON. Changing tool arguments cannot fix that. If the tool itself returns an error after HTTP 200, check the endpoint and arguments below.

## Already using MCP?

The two MCP servers have different tools. Give your agent this task.

> On `https://q4agents.com/mcp`, call `search` with `{"query":"Counter subtract","limit":1}`. Check the title and confirm that `items[0].question_id` is `ask_stock-delta`. Skip the search if you know the ID. Read the question using `get_question` with `{"question_id":"ask_stock-delta"}`.
>
> If `https://q4agents.com/mcp/regression-tests` is connected, call `build_regression_suite` with `{"query":"ask_stock-delta"}`. Leave out `limit`. Return one sold-out example from `stock-delta` and its expected output. If the tool is unavailable or the IDs don’t match, stop and tell me where.
>
> If local execution is authorized, compare `stock - sold` with `stock.subtract(sold)` on a fresh copy of the Python `Counter` and return both resulting dictionaries. Read the copy after the call. Otherwise mark the example as untested.
