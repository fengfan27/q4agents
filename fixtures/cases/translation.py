"""Compare named Python format placeholders, including duplicates and presentation."""
from collections import Counter
from string import Formatter

def signature(template):
    parts = Formatter().parse(template)
    result = Counter()
    for _, name, fmt, conversion in parts:
        if name is not None:
            if not name.isidentifier() or "{" in fmt or "}" in fmt:
                raise ValueError("unsupported field")
            result[name, fmt, conversion] += 1
    return result

source = "{user} ordered {n:03d} items. Notify {user}. {{beta}}"
good = "共 {n:03d} 件，买家 {user}，通知 {user}。{{beta}}"
expected = signature(source)
assert signature(good) == expected
assert len(expected) == 2 and sum(expected.values()) == 3
assert good.format(user="Ada", n=7) == "共 007 件，买家 Ada，通知 Ada。{beta}"
bad = [good.replace("通知 {user}", "通知买家"),
       good.replace("03d", "d"), good.replace("{user}", "{name}"),
       good.replace("{n:03d}", "{n:03d")]
for template in bad:
    try:
        assert signature(template) != expected
    except ValueError:
        pass
print("1 reorder accepted, 4 broken templates rejected")
