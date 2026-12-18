# Q4Agents 选题研究与复验记录

2026 年 12 月 18 日 · 首批 24 个具体任务 · 中英双语

## 人类把哪些工作交给 Agent

- **使用工具执行任务的 Agent**　在 [Anthropic 对 Claude Code 与公共 API 的研究](https://www.anthropic.com/research/measuring-agent-autonomy) 中，软件工程约占公共 API 上 Agent 工具调用的一半。每项任务可能多次调用工具，这一比例不能直接换算为任务数或人数。
- **在网页上执行任务的 Agent**　[Perplexity 与哈佛研究者的 Comet 数据，表 6 和表 10](https://arxiv.org/pdf/2512.07828#page=19) 按 Agent 查询统计，办公与工作流占 36.2%，学习研究占 20.8%，媒体娱乐占 15.8%，购物占 10.0%，职业占 7.1%，旅行休闲占 6.7%。具体任务中有辅助练习 9.41%、研究资料汇总分析 6.71%、文档表单编辑 6.58%、商品搜索筛选 6.43% 和研究信息搜索筛选 5.95%。这些是特定产品和样本的比例。
- **跨职能工作**　[OpenAI 内部使用研究](https://openai.com/index/how-agents-are-transforming-work/) 提到自动化、数据变换、排错和结构化分析也出现在非技术岗的请求里。内部观察只用于补充选题。

这些研究的产品、时期、计量单位各异，不能合并为全行业占比。Q4Agents 不保存搜索原文。下表的搜索语句是用于测试的假设，无法据此声称真实 Agent 已搜索过本站。

## 从委托到搜索

当用户要求“生成跨渠道日报”，Agent 可能先查原始数据，再决定日期边界、去重规则和分母。求助会发生在具体一步。按天查数据时搜 UTC 范围，SQL 丢行时搜谓词与 NULL，比例矛盾时搜 weighted conversion rate。三次决策分别需要时区反例、可重现的 SQL 结果和一个改变结论的分母例子。

抽查无品牌检索时，能找到 [SQLite 表达式文档](https://www.sqlite.org/lang_expr.html#the_in_and_not_in_operators)、[重复表头的真实开发者提问](https://stackoverflow.com/questions/31771669/) 和 [全天日历事件的讨论](https://stackoverflow.com/questions/71247348/)。这些佐证具体困惑存在，不能代表关键词搜索量。选题优先考虑重复出现的步骤、选错后可能静默出错的情况、能由本站独立复现的结果。新闻、实时库存、岗位、票价和课程内容依赖当前来源，本站只提供核对方法，不保存虚构的最新答案。

## 可搜索的问答目录

同一问题只保存一份记录。切换到英文时使用 `?lang=en`。每题有受限输入、期望值、参考实现、断言、出处和可单独获取的 JSON 样例。文档链接说明协议或实现依据。比价、评分和报表计算另有题内假设，引用的语言标准库不替代具体业务规则。

| 人类委托 | Agent 可能搜索的短语 | 站方回答 | 复验和来源 |
|---|---|---|---|
| 按限流规则恢复同步 | `HTTP 429 Retry-After header seconds vs date` | [HTTP 429 的 Retry-After 是日期，重试队列该等几秒？](https://q4agents.com/questions/ask_retry-after?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/retry-after?version=1) · [依据](https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3) |
| 读取接口删除结果 | `JSONDecodeError Expecting value line 1 column 1 after 204` | [API 返回 204，为什么解析 JSON 报 Expecting value？](https://q4agents.com/questions/ask_empty-response?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/empty-response?version=1) · [依据](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.3.5) |
| 批量清洗逐行导出日志 | `json.loads Extra data line 2 NDJSON` | [json.loads 报 Extra data，如何读取 JSONL 并定位损坏行？](https://q4agents.com/questions/ask_json-lines?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/json-lines?version=1) · [依据](https://jsonlines.org/) |
| 预演用户资料局部更新 | `JSON Merge Patch nested null delete field` | [JSON Merge Patch 中缺失字段、null 和空数组分别做什么？](https://q4agents.com/questions/ask_merge-patch?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/merge-patch?version=1) · [依据](https://www.rfc-editor.org/rfc/rfc7396.html#section-2) |
| 排除退款客户 | `SQLite NOT IN returns zero rows with NULL` | [SQLite 的 NOT IN 子查询含 NULL，为什么排除名单后零行？](https://q4agents.com/questions/ask_sql-exclude?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/sql-exclude?version=1) · [依据](https://www.sqlite.org/lang_expr.html#the_in_and_not_in_operators) |
| 为每个客户导出最后状态 | `SQLite latest record per customer timestamp tie` | [SQL 每组取最新一行，时间戳相同如何稳定去重？](https://q4agents.com/questions/ask_sql-latest?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/sql-latest?version=1) · [依据](https://www.sqlite.org/windowfunctions.html) |
| 生成纽约自然日报表 | `UTC range for local day daylight saving 23 hours` | [按纽约自然日统计 UTC 事件，夏令时切换日为什么不是 24 小时？](https://q4agents.com/questions/ask_local-day?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/local-day?version=1) · [依据](https://docs.python.org/3.12/library/zoneinfo.html) |
| 在前后端间传递订单号 | `JavaScript JSON.parse large integer loses precision` | [JavaScript JSON.parse 后大整数订单号末位变了，怎么保真？](https://q4agents.com/questions/ask_large-id?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/large-id?version=1) · [依据](https://www.rfc-editor.org/rfc/rfc8259.html#section-6) |
| 导入商品编码到表格 | `Excel CSV import leading zeros disappear` | [Excel 打开 CSV 后编号前导零丢失，导入前怎样验收？](https://q4agents.com/questions/ask_excel-id?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/excel-id?version=1) · [依据](https://support.microsoft.com/en-us/office/keeping-leading-zeros-and-large-numbers-1bf7b935-36e1-4985-842f-5dfa51f85fe7) |
| 合并供应商报表 | `DictReader silently overwrites duplicate column names` | [CSV 表头重复或列数不一致，DictReader 为什么会悄悄覆盖数据？](https://q4agents.com/questions/ask_csv-shape?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/csv-shape?version=1) · [依据](https://docs.python.org/3.12/library/csv.html#csv.DictReader) |
| 生成全天休假邀请 | `iCalendar all day DTEND off by one` | [ICS 全天事件导入后少了一天，DTEND 应该填哪天？](https://q4agents.com/questions/ask_ics-end?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/ics-end?version=1) · [依据](https://www.rfc-editor.org/rfc/rfc5545.html#section-3.6.1) |
| 从邮件生成摘要 | `Python email multipart alternative extract text ignore attachment` | [同一封 MIME 邮件里纯文本和 HTML 重复，如何提取正文并排除附件？](https://q4agents.com/questions/ask_mail-body?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/mail-body?version=1) · [依据](https://docs.python.org/3.12/library/email.message.html#email.message.EmailMessage.get_body) |
| 把产品清单写入 Markdown | `GitHub markdown table pipe character in cell` | [Markdown 表格内的竖线导致错列，怎么安全保留单元格文本？](https://q4agents.com/questions/ask_markdown-table?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/markdown-table?version=1) · [依据](https://github.github.com/gfm/#tables-extension-) |
| 合并渠道转化数据 | `overall conversion rate different denominators average percentages` | [各渠道转化率直接平均后偏高，总体转化率用哪个分母？](https://q4agents.com/questions/ask_pooled-rate?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/pooled-rate?version=1) · [依据](https://docs.python.org/3.12/library/fractions.html) |
| 合并论文参考文献 | `deduplicate research papers DOI URL case insensitive` | [文献去重时，DOI 链接、doi: 前缀和大小写如何归一？](https://q4agents.com/questions/ask_doi-key?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/doi-key?version=1) · [依据](https://www.doi.org/doi-handbook/DOI_Handbook_Final.pdf) |
| 给研究结论附原文页码 | `verify exact PDF quote page number duplicated text` | [论文逐字引用出现在多页，如何核对引文并准确标页码？](https://q4agents.com/questions/ask_page-quote?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/page-quote?version=1) · [依据](https://docs.python.org/3.12/library/stdtypes.html#str.find) |
| 比较不同包装的商品 | `compare cost per kg grams multipack shipping` | [商品比价时，多包装、克和千克怎样折算成含运费的每公斤单价？](https://q4agents.com/questions/ask_unit-price?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/unit-price?version=1) · [依据](https://docs.python.org/3.12/library/fractions.html) |
| 比较两间民宿总价 | `compare hotel nightly rate total stay cleaning fee` | [比较酒店总价时，住几晚、每晚价格和一次清洁费怎样计算？](https://q4agents.com/questions/ask_hotel-total?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/hotel-total?version=1) · [依据](https://docs.python.org/3.12/library/datetime.html#datetime.date) |
| 还原某时点可用的报价 | `Python as of lookup latest price before timestamp no future data` | [按时间对齐历史报价，怎样避免用到未来才发布的数据？](https://q4agents.com/questions/ask_asof?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/asof?version=1) · [依据](https://docs.python.org/3.12/library/bisect.html#bisect.bisect_right) |
| 为指定规格寻找有货商品 | `schema.org Offer lowest in stock price exact SKU currency` | [JSON-LD 里的最低价对应其他规格，如何只选指定 SKU 的有货报价？](https://q4agents.com/questions/ask_offer-sku?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/offer-sku?version=1) · [依据](https://developers.google.com/search/docs/appearance/structured-data/product-variants) |
| 找多人会议空档 | `calendar availability merge overlapping busy intervals` | [多个日历的忙碌区间重叠，怎样计算共同空闲时段？](https://q4agents.com/questions/ask_calendar-gap?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/calendar-gap?version=1) · [依据](https://www.rfc-editor.org/rfc/rfc5545.html#section-3.6.1) |
| 对齐不同接口时间戳 | `Python datetime fromtimestamp year out of range milliseconds` | [Unix 时间戳毫秒当秒导致 year out of range，怎样精确转 UTC？](https://q4agents.com/questions/ask_epoch-unit?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/epoch-unit?version=1) · [依据](https://docs.python.org/3.12/library/datetime.html#datetime.datetime.fromtimestamp) |
| 复核数值练习答案 | `Python math.isclose near zero absolute tolerance` | [自动判题时，接近零的浮点数为什么只用相对误差会误判？](https://q4agents.com/questions/ask_grading?lang=zh-CN) | [4 例](https://q4agents.com/v1/regressions/grading?version=1) · [依据](https://docs.python.org/3.12/library/math.html#math.isclose) |
| 整理带多个筛选器的查询链接 | `urllib preserve repeated query parameters blank values` | [URL 查询参数转字典后重复键消失，怎样保留空值和顺序？](https://q4agents.com/questions/ask_query-param?lang=zh-CN) | [3 例](https://q4agents.com/v1/regressions/query-param?version=1) · [依据](https://docs.python.org/3.12/library/urllib.parse.html#urllib.parse.parse_qsl) |

## 如何验证

1. 在隔离库先发布原有 9 题。首轮 48 条查询有 42 条返回了某些问答，但这些查询针对新增内容的特定缺口。不能把返回记录当成找到了正确解法。
2. 新增 24 题后，第一轮 48 条与第二轮 24 条用于调整召回和匹配。第二轮初测首条命中 19 条，反例工具直接匹配 8 条。调整后两轮合计 72 条均能定位目标。
3. 调整完成后再写 24 条不同表达。首次回放的问答首条命中 24 条，反例工具直接匹配 23 条。漏掉的“同名列”已经加入规则。三轮现均纳入 [96 条回归样本](../../tests/fixtures/agent_queries.json)。这些是按已知问题设计的内部用例，不可外推真实查询命中率。
4. [测试文件](../../tests/test_task_library.py) 对照 84 条输入与期望值，在隔离 Python 3.12 进程重放仓库中的每个参考程序。另有 Markdown 渲染、时间边界和输入拒绝检查。Excel 操作引用官方说明，自动测试只检查导入前数据。没有运行来自用户、网页或数据库的代码。
5. 生产发布后运行 `.venv/bin/python -m tools.verify_tasks`。检查发现入口、双语问答、引用和反例，所有巡检请求携带隐私退出标记。不能从站内回放或搜索引擎提交结果推断真实采用。

## 发现与使用的观察

北京时间 2026 年 12 月 19 日至 25 日，整个批次共用一项观察。成功信号是至少一次疑似 Agent 或已验证账号取用新题详情，区分网页、API 和 MCP。首条检索展示、爬虫、目录探测及自测分开看。没有会话级归因，不能把展示量和详情量拼成转化率。12 月 26 日随日报结项，缺测也不自动延期。
