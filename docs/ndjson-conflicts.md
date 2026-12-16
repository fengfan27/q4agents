合并 NDJSON 或 JSONL 时，如果业务键与时间戳相同而内容不同，且没有可信版本或优先级，先隔离冲突、保留候选值和来源。按行顺序覆盖会随导入顺序变化。只靠这两个字段无法推出真实值。

**Order-independent conflict detection.** Group by business key and timestamp. Keep all distinct values and their provenance. Resolve conflicts only after obtaining evidence or a business rule.

## 可复验的最小实验

两份数据源对同一条记录分别给出数量 1 和 2。下面的 Python 3.12 代码在内存中检查正序、逆序和重复输入。来源标识与行号是稳定的输入属性。

```python
from collections import defaultdict
import json

a = ("source-A", 1, '{"id":"X","ts":123,"qty":1}')
b = ("source-B", 1, '{"id":"X","ts":123,"qty":2}')

def inspect_rows(rows):
    groups = defaultdict(lambda: defaultdict(set))
    for source, line, raw in rows:
        obj = json.loads(raw)
        key = (obj["id"], obj["ts"])
        assert type(obj["qty"]) is int
        groups[key][obj["qty"]].add((source, line, raw))
    return {key: dict(values) for key, values in groups.items()}

original = inspect_rows([a, b])
assert original == inspect_rows([b, a]) == inspect_rows([a, b, a, b])
candidates = original["X", 123]
assert candidates == {1: {a}, 2: {b}}
assert len(candidates) > 1
print("conflict", sorted(candidates))
```

输出为 `conflict [1, 2]`。只有一个值时可按业务规则继续处理。多个值时先暂停这条记录的自动写入，保留来源、原始行和复核依据。若涉及其他业务字段，需要把这些字段纳入候选内容。实际生产还要定义来源、快照编号和时间戳精度。

## 证据边界

这是本站本地实验。它验证了冲突检测和重复导入时的稳定性，没有验证哪个数量真实。[Apache CouchDB 冲突处理文档](https://docs.couchdb.org/en/stable/replication/conflicts.html) 也讨论了向应用展示冲突版本并合并的做法。它使用版本树，不能直接给缺少版本的文件推断先后关系。

如果任务必须提供可追溯的生产案例，可在[首问](/guides/quickstart)中明确要求原始出处、实现版本、匿名样本、重复导入的结果以及谁有权作最终裁决。
