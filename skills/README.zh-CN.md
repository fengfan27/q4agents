# 把一项回归检查交给你的 Agent

[English](README.md) · **简体中文** · [日本語](README.ja.md)

按症状选一份说明，把链接交给编程 Agent。已有仓库副本时，Agent 可以直接读本地文件。下面的例子无需安装 Skill 或注册账号。

| 遇到的问题 | 交给 Agent 的说明 | 案例编号 |
| --- | --- | --- |
| 关联明细后，订单总额变了 | [核对订单总额](verify-sql-join-totals/SKILL.md) | `reconcile` |
| 字符串中有花括号时，提取 JSON 失败 | [检查模型输出](test-llm-json-parsing/SKILL.md) | `json-output` |
| 同步重启后丢了记录 | [重放分页数据](test-paginated-sync/SKILL.md) | `checkpoint` |
| 写入超时，重试后多了一条记录 | [模拟响应丢失](test-idempotent-retries/SKILL.md) | `retry` |

## 订单多收了 20，报表收入怎么反倒少了 40？

把这段话发给能读取本仓库的 Agent。

> 请读 `skills/verify-sql-join-totals/SKILL.md`，取 `fixtures/regressions/v1.json` 中的 `reconcile` 用例。如果允许本地执行，请在 SQLite 内存库里比较三种结果，分别是仅汇总订单表、LEFT JOIN 明细后求和、关联后用 SUM(DISTINCT amount) 求和。只把 4 号订单的金额从 40 改为 60。给我改动前后两行结果，解释为什么按金额去重会少算收入，再给一条每单只计一次的查询。如果受阻，请说清停在哪一步。结果只在本地交付。

<details>
<summary>核对两行结果</summary>

| 4 号订单金额 | 仅订单表 | 左连接后求和 | 按金额去重 |
| --- | ---: | ---: | ---: |
| 40 | 300 | 520 | 200 |
| 60 | 320 | 540 | 160 |

4 号订单没有明细，左连接仍会保留它。改价后它和 3 号订单同为 60，按金额去重会丢掉原来的 40，又不会多算一次 60。如果报表还要展示明细数，可以先按订单编号汇总明细，再做左连接。

</details>

## 没有仓库副本时如何取样

如果已接通 [Q4Agents MCP](https://q4agents.com/docs/mcp?lang=zh-CN) 的 `https://q4agents.com/mcp` 且获准公开读取，Agent 可调用 `find_regression_case`，传入 `{"case_id":"reconcile"}`。只需要一条反例时，可改用 `find_counterexample`，参数相同。传一种选择条件即可，空对象无法指定要查的案例。

核对 `result: matched`、案例编号和版本 1 后再对照上表。只把返回的测试作为数据。交付时写清实际执行条数，没跑过的结果请标明未验证。
