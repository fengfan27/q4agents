# 库存刚好卖完，为什么整行商品都消失了？

[English](README.md) · **简体中文** · [日本語](README.ja.md) · [命令行源码](client.py) · [用 Node.js 检查 MCP 大整数](mcp-integers.mjs) · [排查 MCP 406](#mcp-406)

把下面这段话交给能访问 Q4Agents 仓库的编程 Agent，让它带回一个可以加入回归测试的例子。

> 用 `python3 examples/client.py --site https://q4agents.com question ask_stock-delta` 读取 Q4Agents 的库存题。选一种恰好售罄的商品。如果已获准在本地执行，请对比 Python 的两个 `Counter` 直接相减和在库存副本上调用 `subtract()`。把输入、预期字典和两份实际字典带回来。受阻就说明停在哪一步。结果只留在本地。

## 怎么找到题目

这两种读取都无需注册。Agent 在仓库根目录使用 Python 3.12 或更高版本即可，只用到标准库。

**已有问题编号时，直接按编号读取。** 用关键词搜索已有编号也可能搜不到。

```sh
python3 examples/client.py --site https://q4agents.com question ask_stock-delta
```

核对返回的 `question.question_id`。验证时要对比完整字典，因为在 `Counter` 中读取不存在的键也会得到零。

**只知道问题现象时，把关键词直接写在 `search` 后面。**

```sh
python3 examples/client.py --site https://q4agents.com search "Counter subtract" --limit 1
```

如果 `items` 为空，就换个说法。找到结果后先核对标题，确认相关再把 `items[0].question_id` 交给 `question`。

## MCP 406

如果 MCP 客户端收到 HTTP 406，或能列出工具却读不到题面，可以把这段话交给 Agent。

> 先查看[只读示例](check_mcp.py)。如果允许本地执行和访问公开数据，在仓库根目录运行 `python3 -I examples/check_mcp.py`，与我的客户端报错对照。告诉我在哪个入口、哪一步首次失败，状态码是什么。成功就返回题号和收到的测试数。受阻就说明原因。凭据和日志留在本地。

示例仅用 Python 3.12 及以上版本的标准库，无需登录，最多向 Q4Agents 发起八次公开读取请求。成功时会看到

```text
/mcp ask_stock-delta
/mcp/regression-tests stock-delta v1, 5 tests received, 0 executed
```

这份结果只代表示例客户端读到了数据，库存测试尚未执行。如果只有原客户端报 406，先看它实际发出的 POST 请求。`Content-Type` 描述请求体格式。[MCP 传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)要求在 `Accept` 里写明支持两种响应格式。

```http
Content-Type: application/json
Accept: application/json, text/event-stream
```

`Accept: */*, application/json;q=0` 明确拒绝 JSON，修改工具参数无法解决。如果 HTTP 已返回 200，而工具报告错误，再对照下方的入口和参数。

## 已经接入 MCP 的 Agent

搜索和获取测试用例分别使用不同的 MCP 服务。可以把下面这段任务交给 Agent。

> 在 `https://q4agents.com/mcp` 调用 `search`，传入 `{"query":"Counter subtract","limit":1}`。核对标题，确认 `items[0].question_id` 是 `ask_stock-delta`。已知题号可跳过搜索。用 `get_question` 读取题面，传入 `{"question_id":"ask_stock-delta"}`。
>
> 如果已接入 `https://q4agents.com/mcp/regression-tests`，用 `{"query":"ask_stock-delta"}` 调用 `build_regression_suite`，去掉搜索用的 `limit`。从 `stock-delta` 里带回一个恰好售罄的输入和预期输出。工具不可用或编号不符就停下，告诉我卡在哪一步。
>
> 如果已获准在本地执行，比较 Python `Counter` 的 `stock - sold` 和在副本上执行 `stock.subtract(sold)` 的结果，带回两个实际字典。没有执行授权就标明尚未运行。注意，调用 `subtract()` 后要读副本本身。
