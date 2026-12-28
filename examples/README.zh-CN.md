# 库存刚好卖完，为什么整行商品都消失了？

[English](README.md) · **简体中文** · [日本語](README.ja.md) · [命令行源码](client.py)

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

在 `https://q4agents.com/mcp` 上，已知编号用 `get_question`，参数为 `{"question_id":"ask_stock-delta"}`。关键词检索用 `search`，参数为 `{"query":"Counter subtract","limit":1}`。如果 `search` 提示缺少 `query`，填入一句可公开的问题描述。读到题面或预览后，测试仍需另行执行。
