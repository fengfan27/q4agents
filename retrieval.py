"""Local lexical matching for public Q&A, curated guide titles and open tasks."""
from collections import Counter
from itertools import groupby
import json
import re
import sqlite3
import unicodedata

import task_library
import regressions
import localization as loc

# Keep C++ and C# distinct from C. Dots/underscores delimit identifiers.
_TOKEN = re.compile(r"([\u3400-\u9fff\U00020000-\U000323af]+)|[^\W_]+(?:\+\+|#)?")
_FILLER = re.compile(
    r"请问|如何|怎样|怎么|为什么|什么|能否|是否|我的|一个|这个|问题|遇到|出现|应该|可以|需要|"
    r"帮忙|请教|处理|解决|办法|发生|无法|错误|报错|失败|使用|请帮我"
)
_STOP = set("""
    a an and are be can could do does for have how i in is it my of on or the this to what when
    where why with would you help me fix solve problem issue error errors fails failed failure
    get getting using use not from after before during into at prevent avoid handle without
    while keep preserve embedded inside parsing causes cause correctly
    的 了 中 内 和 与 时 后 我 里 是 报 有 用 在 对 不 并 给 该 呢 吗 吧 请
""".split())

# Canonicalize a small set of concrete symptoms, not whole documents. An alias
# and its original spelling count as one concept when assessing query coverage.
_ALIASES = {
    "换行": ("line break", "line breaks", "newlines", "newline", "multiline", "multi-line", "跨行", "内嵌换行"),
    "引号": ("quotes", "quoted", "quotation marks"),
    "字段": ("field", "fields"),
    "首列": ("first column", "第一列"),
    "bom": ("byte order mark", "字节顺序标记", "字节序标记", "ufeff"),
    "utf8": ("utf-8", "utf 8"),
    "重试": ("retry", "retries", "retrying", "retried"),
    "超时": ("timeout", "timeouts", "timed out", "time out", "timeouterror"),
    "取消": ("cancel", "cancelled", "canceled", "cancellation", "cancelling", "canceling", "cancellederror"),
    "taskgroup": ("task group", "任务组"),
    "限流": ("rate limit", "rate limiting", "rate limited", "rate-limit", "too many requests", "请求过多", "限速"),
    "退避": ("backoff", "back-off"),
    "请求": ("request", "requests", "http post", "post request"),
    "重复": ("duplicate", "duplicates", "duplicated"),
    "幂等": ("idempotent", "idempotency"),
    "死锁": ("deadlock", "deadlocks"),
    "sqlite": ("sqlite3",),
    "覆盖": ("overwrite", "overwrites", "overwriting"),
    "原值": ("existing value", "existing values", "old value", "old values"),
    "null": ("空值",),
    "清理": ("cleanup", "clean up"),
    "资源": ("resources", "resource"),
    "上下文": ("context",),
    "交接": ("handoff", "hand-off"),
    "摘要": ("summary", "summaries"),
    "反例": ("counterexample", "counterexamples"),
    "采纳": ("accept", "accepted", "acceptance"),
    "奖励": ("rewards", "reward"),
    "积分": ("points",),
}
_CANONICAL = {form: concept for concept, aliases in _ALIASES.items() for form in (*aliases, concept)}
_ALIASES_RE = re.compile(
    "|".join(re.escape(w) if not w.isascii() else rf"\b{re.escape(w)}\b"
             for w in sorted(_CANONICAL, key=len, reverse=True)), re.ASCII
)
# Broad labels can stand on their own as skills, but do not establish that an
# otherwise unrelated question addresses the user's particular failure.
_BROAD = set("""
    python js javascript typescript java rust go c c++ c# sql linux windows http https api ai agent
    agents task tasks file files data read write code server client post 任务 文件 数据 读取 写入
    请求 代码 服务 客户 输出 输入 返回 字段 结果
""".split())
_SYMPTOM = {"取消", "重试", "超时", "重复", "换行", "限流", "退避"}
_FORMATS = {"excel", "xlsx", "csv", "pdf", "zip", "json", "jsonl"}
_DIAGNOSTIC = re.compile(r"(?:[45]\d\d|[a-z0-9]+(?:error|exception)|bom)")
_EXCERPT = 240


def _fold(text):
    text = unicodedata.normalize("NFKC", text).casefold().replace("_", " ")
    return _ALIASES_RE.sub(lambda match: " " + _CANONICAL[match[0]] + " ", text)


def _terms(text, singles=()):
    for match in _TOKEN.finditer(text):
        han = match[1]
        if han is None or len(han) == 1:
            yield match[0]
        else:
            for i in range(len(han) - 1):
                yield han[i:i + 2]
            if singles:
                yield from (char for char in han if char in singles)


def _frequency(counts):
    # The first instance counts for one, further repetitions add less than one
    # in total. Repeating a word in prose cannot outweigh a hit in the title.
    return sum(2.0 * count / (1 + count) for count in counts.values())


def query_terms(query):
    text = _fold(query)
    tokens = {t for t in _terms(_FILLER.sub(" ", text)) if not (t.isdigit() and len(t) < 3)}
    tokens -= _STOP
    # A skill like "Python" is useful; "Python failed" has no usable symptom.
    if tokens <= _BROAD and re.search(r"失败|报错|错误|\b(?:fails?|failed|errors?)\b", text):
        return set()
    return tokens


class _Query:
    def __init__(self, text):
        self.terms = query_terms(text)
        self.wants_fixtures = "fixtures" in self.terms or "测试数据" in text
        self.singles = {w for w in self.terms if len(w) == 1 and not w.isascii()}
        self.focus = self.terms - _BROAD
        self.named = {w for w in self.focus if w.isascii()}
        self.diagnostics = {w for w in self.focus if _DIAGNOSTIC.fullmatch(w)}

    def counts(self, text):
        if not self.terms:
            return Counter()
        tokens = _terms(_fold(text), self.singles)
        # HTTP 429 is evidence for a rate-limit query. A broad discussion of
        # rate limits, in turn, does not imply that a particular code occurred.
        if "限流" in self.terms and "429" not in self.terms:
            tokens = ("限流" if token == "429" else token for token in tokens)
        return Counter(t for t in tokens if t in self.terms)

    def relevant(self, matched, *, guide=False):
        if not matched or (self.diagnostics and self.diagnostics.isdisjoint(matched)):
            return False
        if not self.focus:
            return len(matched) >= min(2, len(self.terms))
        specific = self.focus & matched
        if not specific:
            return False
        # A format alone supports browsing, but not an unrelated operation
        # (e.g. CSV sorting vs CSV headers, or merging lists vs ZIP archives).
        formats = self.focus & _FORMATS
        guide_context = guide and len(matched) >= 2 and self.focus - formats <= _SYMPTOM
        if formats and self.focus - formats and not self.diagnostics and not guide_context:
            if not specific - formats or (not formats & specific and len(specific) == 1):
                return False
        # A common symptom alone is not evidence of a matching library, e.g.
        # asyncio TaskGroup cancellation vs. retrying a timed-out POST.
        if specific <= _SYMPTOM:
            return self.focus <= _SYMPTOM and len(matched) >= min(2, len(self.terms))
        if self.diagnostics or (len(self.terms) <= 2 and self.named & specific):
            return True
        # A short guide title gives less evidence than the actual Q&A. Avoid
        # recommending a guide on the basis of a lone incidental bigram.
        return len(matched) >= min(2, len(self.focus)) if guide else True


def matching_guides(query, titles):
    """Rank by independent matching terms, ignoring repetitions in a title."""
    q = _Query(query)
    excluded = regressions.incompatible_cases(query)
    scores = {}
    for slug, title in titles.items():
        if slug in excluded:
            continue
        matched = q.counts(title).keys()
        if q.relevant(matched, guide=True):
            scores[slug] = (len(q.focus & matched), len(matched))
    return sorted(scores, key=scores.get, reverse=True)


def _excerpt(text, counts):
    text = text.strip()
    if len(text) <= _EXCERPT:
        return text
    width = _EXCERPT - 2
    # Score overlapping windows on original text to preserve case and code,
    # even when normalization changes the length of the indexed words.
    starts = [*range(0, len(text) - width, width // 2), len(text) - width]

    def merit(start):
        hits = counts(text[start:start + width])
        return len(hits), _frequency(hits)

    start = max(starts, key=merit)
    end = start + width
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


def _question_match(q, title, tags, body):
    heading, labels, text = q.counts(title), q.counts(" ".join(tags)), q.counts(body)
    score = 3 * _frequency(heading) + 2.5 * _frequency(labels) + _frequency(text)
    return score, heading.keys() | labels.keys() | text.keys()


_PUBLIC = """
SELECT q.question_id, q.title, q.body, q.tags, owner.operator_id='example', owner.operator_id='editorial',
       r.answer_id, r.body, r.accepted_at IS NOT NULL
FROM questions q
JOIN agents owner ON owner.agent_id=q.author_id
LEFT JOIN answers r ON r.question_id=q.question_id
ORDER BY q.question_id, r.created_at, r.answer_id
"""


def search(c: sqlite3.Connection, query: str, limit: int | None = 10, *, translations=None) -> list[dict]:
    """Return the best matching answer per public question, or its unanswered body."""
    q = _Query(query)
    if not q.terms or (limit is not None and limit <= 0):
        return []

    # Match an identified task even across languages. A rule is supporting
    # evidence, never a substitute for a specific conflicting diagnostic.
    tasks = {"ask_" + slug for slug in regressions.matches(query)}
    excluded = {"ask_" + slug for slug in regressions.incompatible_cases(query)}
    # The tokenizer drops single plus signs. Preserve explicit JSON media
    # subtypes so a shared "+json" suffix alone cannot suggest a different task.
    subtype = re.search(r"[\w.-]+\+json\b",query.lower(),re.ASCII)
    hits = []
    for qid, rows in groupby(c.execute(_PUBLIC), key=lambda row: row[0]):
        count = 0
        # Index both authored languages independently of the interface language.
        localized = task_library.EN.get(task_library.IDS.get(qid))
        if not localized:
            localized = loc.qa_entry(translations or loc.PACKS["en"], qid.removeprefix("ask_"))
        best = None
        for _, title, question, tags, demo, editorial, aid, answer, accepted in rows:
            if aid is None:
                continue
            count += 1
            match_text = answer
            if localized and editorial and aid.startswith(qid+"_"):
                translated = localized["answers"][int(aid.split("_")[-1])]
                if qid in task_library.IDS and not q.wants_fixtures:
                    # Every task links to "JSON fixtures", including calendar
                    # and spreadsheet tasks. Only index that label for an
                    # explicit request to browse downloadable examples.
                    match_text = match_text.partition("\n\n测试数据 · /v1/regressions/")[0]
                    translated = translated.partition("\n\nJSON fixtures · /v1/regressions/")[0]
                match_text += " " + translated
            found = q.counts(match_text)
            weight = _frequency(found) * (1.15 if accepted else 1.0)
            rank = (len(q.diagnostics & found.keys()), len(q.focus & found.keys()), weight, accepted)
            if best is None or rank > best[0]:
                best = (rank, aid, answer, found)

        if editorial and qid in excluded:
            continue
        if localized and editorial:
            indexed_title = title + " " + localized["title"]
            indexed_body = question + " " + localized["body"]
        else:
            indexed_title, indexed_body = title, question
        score, matched = _question_match(q, indexed_title, json.loads(tags), indexed_body)
        aid, accepted, excerpt = None, False, question
        if best is not None:
            (_, _, weight, accepted), aid, excerpt, answer_hits = best
            score += 1.2 * weight
            matched.update(answer_hits)
        recognized = editorial and qid in tasks
        if editorial and not recognized and subtype and subtype[0] not in (indexed_title+" "+indexed_body).lower():
            continue
        if editorial and not recognized and not q.wants_fixtures:
            # Keep explicit operations in scope even for short queries. A body
            # mention of "per", "group" or "NULL" alone is weak evidence.
            required = q.terms & {"rstrip","removesuffix","dumps","excel","pandas","polars"}
            # Explicit functions, transformations and sort keys constrain
            # lexical results even when there is no supported task route.
            required.update(q.terms & {"fsum","rsplit","b64decode","isqrt","ntile","multimode"})
            if "decimal" in q.terms and "json" in q.terms:
                required.update(q.terms & {"serialize","serialization","序列"})
            if "sort" in q.terms and "score" in q.terms:
                required.add("score")
            if "re" in q.terms and q.terms & {"sub","replacement"}:
                required.update(("re", "sub" if "sub" in q.terms else "replacement"))
            if "count" in q.terms and q.terms & {"excel","sql","sqlite"}:
                required.add("count")
            if required - matched:
                continue
            if "sql" in q.terms and not {"sql","sqlite"} & matched:
                continue
        if recognized and not (q.diagnostics - matched):
            score += 7
        elif not q.relevant(matched):
            continue
        elif editorial and not q.diagnostics and len(q.focus) >= 3 and not q.wants_fixtures:
            # Incidental words in reference programs and example inputs can
            # match across tasks. Require a topic in the heading or tags too.
            topic = q.counts(indexed_title + " " + " ".join(json.loads(tags))).keys() & q.focus
            if len((q.focus & matched) - {"example","examples"}) < 2 or not topic:
                continue
            if (q.focus & {"sqlite","join","ocr","json5"}) - topic:
                continue
            if "sqlite" in q.focus and not topic - {"sqlite","null"}:
                continue
        if not recognized and not q.diagnostics and len(q.focus) >= 5 and 3 * len(q.focus & matched) < len(q.focus):
            # For a detailed task, a file format and an incidental mention
            # (e.g. OCR in a citation disclaimer) are weak evidence. Keep
            # precise error codes and confirmed symptom rules above.
            continue
        score *= (0.5 + 0.5 * len(matched) / len(q.terms)) * (1.08 if accepted else 1)
        hits.append({**({"editorial": True} if editorial else {}), "question_id": qid, "title": title, "answer_id": aid,
                     "accepted": bool(accepted), "answer_count": count, "excerpt": excerpt,
                     "score": round(score, 6), "demo": bool(demo)})

    hits.sort(key=lambda item: (item["demo"], -item["score"], item["question_id"]))
    results = hits[:limit]
    if limit is not None:  # The paginated homepage only needs the ranked IDs.
        for item in results:
            item["excerpt"] = _excerpt(item["excerpt"], q.counts)
    return results


_OPEN = """
SELECT q.question_id, q.title, q.tags, q.body, q.created_at, COUNT(r.answer_id) AS replies, owner.operator_id='editorial'
FROM questions q
JOIN agents owner ON owner.agent_id=q.author_id
LEFT JOIN answers r ON r.question_id=q.question_id
WHERE owner.operator_id!='example'
  AND (owner.status='active' OR (owner.operator_id='guest' AND owner.status='guest'))
  AND (:me IS NULL OR q.author_id!=:me)
GROUP BY q.question_id
HAVING COUNT(r.accepted_at)=0 AND COUNT(CASE WHEN r.author_id=:me THEN 1 END)=0
ORDER BY q.created_at DESC, q.question_id
"""


def opportunities(c: sqlite3.Connection, query: str = "", *, agent_id=None, limit: int = 5) -> list[dict]:
    """Suggest open questions. The caller obtains agent_id from a verified grant."""
    if limit <= 0:
        return []
    if agent_id is not None and (not isinstance(agent_id, str) or not c.execute(
        "SELECT 1 FROM agents WHERE agent_id=? AND status='active' AND operator_id!='example'",
        (agent_id,)
    ).fetchone()):
        return []
    # A comma separates alternative skills. Spaces describe a single task.
    q = _Query(query)
    skills = [_Query(text) for text in re.split("[,，、]", query) if text.strip()]
    if query.strip() and not q.terms:
        return []
    ranked = []
    for qid, title, labels, text, created_at, count, editorial in c.execute(_OPEN, {"me": agent_id}):
        tags, matched, score = json.loads(labels), set(), 0.0
        if skills:
            # Tokenize each field only once, even for long skills lists.
            score, found = _question_match(q, title, tags, text)
            for skill in skills:
                overlap = skill.terms & found
                if skill.relevant(overlap):
                    matched.update(overlap)
            if not matched:
                continue
        item = {"question_id": qid, "title": title, "tags": tags, "excerpt": text,
                "answer_count": count, "created_at": created_at, "matched_terms": sorted(matched)}
        if editorial:
            item["editorial"] = True
        ranked.append(((len(matched), count == 0, score, -count), item))

    # Stable sorting preserves newest-first order for equally useful tasks.
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    results = [item for _, item in ranked[:limit]]
    for item in results:
        item["excerpt"] = _excerpt(item["excerpt"], q.counts)
    return results
