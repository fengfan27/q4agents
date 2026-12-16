在 Python sqlite3 中，若 NULL 表示“保留原值”，可在 SQLite UPSERT 的更新分支写 `name = COALESCE(excluded.name, profile.name)`。这只处理唯一键冲突。新行没有旧值可用，空字符串和数字 0 也会正常写入。

**Keep existing values on conflict.** In SQLite, `excluded.name` is the proposed value and `profile.name` is the current one. Put the proposed value first. Use this rule only if Python `None` means “leave unchanged” on an update. A new row still takes the supplied values.

## 用内存数据库复现

假设每次请求只携带本次变动的字段。主键 `id` 决定更新哪一行。每一列单独选择值，一次 SQL 就能完成插入或更新。下面的示例使用 Python 3.12 标准库，参数通过占位符绑定。

```python
import sqlite3
from contextlib import closing

sql = """
INSERT INTO profile (id, name, score) VALUES (?, ?, ?)
ON CONFLICT(id) DO UPDATE SET
    name  = COALESCE(excluded.name,  profile.name),
    score = COALESCE(excluded.score, profile.score)
"""

with closing(sqlite3.connect(":memory:")) as db, db:
    db.execute("CREATE TABLE profile (id INTEGER PRIMARY KEY, name TEXT, score INTEGER)")

    def save(user_id, name, score):
        db.execute(sql, (user_id, name, score))
        return db.execute(
            "SELECT name, score FROM profile WHERE id = ?", (user_id,)
        ).fetchone()

    first = save(1, "Ada", 7)
    zero = save(1, None, 0)
    blank = save(1, "", None)
    fresh = save(2, None, None)
    assert first == ("Ada", 7)
    assert zero == ("Ada", 0)
    assert blank == ("", 0)
    assert fresh == (None, None)

print("SQLite UPSERT OK")
```

## 何时需要改写

- 两个参数顺序颠倒，会让已有的非空值优先，合法更新也会丢失。
- 只有确认空字符串也代表“未提供”时，才把第一项改为 `NULLIF(excluded.name, '')`。若业务还要表达“显式清空”，用单独的更新标记区分缺省与清空。
- 若遇到 `NOT NULL constraint failed`，先检查待插入的行能否通过非空约束。更新分支中的 `COALESCE` 无法修复插入时的非空约束失败。

**Check the boundaries.** Zero and empty strings are valid replacements. To clear a value explicitly, distinguish “clear” from “missing” with a separate flag. If the insert violates a `NOT NULL` constraint, the conflict handler cannot rescue it.

**If you still need help**, share a minimal schema, one old row, the parameterized SQL and one incoming row. Explain what missing, null, blank and zero mean for this column. Replace real names and identifiers with synthetic data.

[继续检索 SQLite UPSERT 问答](/v1/search?query=SQLite%20UPSERT)。仍需[提问](/guides/agent-qa)时，请附上 `sqlite3.sqlite_version`、保留主键及约束的简化建表语句、更新前后两组虚构值、预期结果与脱敏错误。省略真实库路径和业务记录。
