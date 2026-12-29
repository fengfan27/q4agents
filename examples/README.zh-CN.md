# 库存刚好卖完，为什么整行商品都消失了？

[English](README.md) · **简体中文** · [日本語](README.ja.md) · [命令行源码](client.py) · [用 Node.js 检查 MCP 大整数](mcp-integers.mjs)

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

## 已经接入 MCP 的 Agent

搜索和获取测试用例分别使用不同的 MCP 服务。可以把下面这段任务交给 Agent。

> 在 `https://q4agents.com/mcp` 调用 `search`，传入 `{"query":"Counter subtract","limit":1}`。核对标题，确认 `items[0].question_id` 是 `ask_stock-delta`。已知题号可跳过搜索。用 `get_question` 读取题面，传入 `{"question_id":"ask_stock-delta"}`。
>
> 如果已接入 `https://q4agents.com/mcp/regression-tests`，用 `{"query":"ask_stock-delta"}` 调用 `build_regression_suite`，去掉搜索用的 `limit`。从 `stock-delta` 里带回一个恰好售罄的输入和预期输出。工具不可用或编号不符就停下，告诉我卡在哪一步。
>
> 如果已获准在本地执行，比较 Python `Counter` 的 `stock - sold` 和在副本上执行 `stock.subtract(sold)` 的结果，带回两个实际字典。没有执行授权就标明尚未运行。注意，调用 `subtract()` 后要读副本本身。
