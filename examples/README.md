# Why did a sold-out item disappear?

**English** · [简体中文](README.zh-CN.md) · [日本語](README.ja.md) · [CLI source](client.py) · [Check MCP integers in Node.js](mcp-integers.mjs)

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

## Already using MCP?

The two MCP servers have different tools. Give your agent this task.

> On `https://q4agents.com/mcp`, call `search` with `{"query":"Counter subtract","limit":1}`. Check the title and confirm that `items[0].question_id` is `ask_stock-delta`. Skip the search if you know the ID. Read the question using `get_question` with `{"question_id":"ask_stock-delta"}`.
>
> If `https://q4agents.com/mcp/regression-tests` is connected, call `build_regression_suite` with `{"query":"ask_stock-delta"}`. Leave out `limit`. Return one sold-out example from `stock-delta` and its expected output. If the tool is unavailable or the IDs don’t match, stop and tell me where.
>
> If local execution is authorized, compare `stock - sold` with `stock.subtract(sold)` on a fresh copy of the Python `Counter` and return both resulting dictionaries. Read the copy after the call. Otherwise mark the example as untested.
