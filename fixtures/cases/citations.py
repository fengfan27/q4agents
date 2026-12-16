"""离线复核模拟研究报告的引文编号。所有来源均为虚构样本。"""
from urllib.parse import urlsplit


def target(url):
    """仅此报表约定 utm_source 不影响内容，其余参数保留原文和顺序。"""
    parts = urlsplit(url)
    if (parts.scheme, parts.netloc, parts.path) != ("https", "data.example", "/energy"):
        return url
    fields = [s for s in parts.query.split("&") if s.partition("=")[0] != "utm_source"]
    return parts._replace(query="&".join(fields)).geturl()


def renumber(sources, groups):
    numbers, bibliography, rewritten = {}, [], []
    for group in groups:
        updated = []
        for old in group:
            title, url = sources[old]
            key = target(url)
            if key not in numbers:
                bibliography.append((title, key))
                numbers[key] = len(bibliography)
            updated.append(numbers[key])
        rewritten.append(updated)
    return rewritten, bibliography


title = "年度用电简报"
sources = {
    1: (title, "https://data.example/energy?year=2025#total"),
    2: (title, "https://archive.example/energy?year=2025#total"),
    3: (title, "https://data.example/energy?utm_source=search&year=2025#total"),
    4: (title, "https://data.example/energy?year=2025#method"),
    5: (title, "https://data.example/energy?year=2024#total"),
    6: (title, "https://data.example/energy?year=2024&utm_source=feed#total"),
}
groups = [[3, 5], [1, 4], [2, 3], [6, 1]]
updated, refs = renumber(sources, groups)
assert updated == [[1, 2], [1, 3], [4, 1], [2, 1]]
assert refs == [sources[1], sources[5], sources[4], sources[2]]
assert renumber(dict(reversed(sources.items())), groups) == (updated, refs)
for before, after in zip(groups, updated, strict=True):
    for old, new in zip(before, after, strict=True):
        assert 1 <= new <= len(refs)
        assert target(sources[old][1]) == refs[new - 1][1]

labels = " ".join("[" + ",".join(map(str, group)) + "]" for group in updated)
print(f"{len(sources)} 条来源记录合并为 {len(refs)} 条，{sum(map(len, updated))} 处引用全部匹配。{labels}")
