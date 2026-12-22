"""Editorial tasks with executable examples, independent of all user-submitted content."""
from datetime import date
from difflib import SequenceMatcher
import inspect
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit

from fixtures import task_solutions

ROOT = Path(__file__).parent / "fixtures"
FIRST = "2026-12-18"


def normalized(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in text if c.isalnum())


def similar(title, titles):
    value = normalized(title)
    for old in titles:
        other = normalized(old)
        if value == other:
            return True
        if min(len(value), len(other)) >= 12 and min(len(value),len(other)) >= .8 * max(len(value),len(other)):
            if SequenceMatcher(None, value, other, autojunk=False).ratio() >= .92:
                return True
    return False


def no_duplicates(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate key in task collection")
    return data


def load_batches(root, *, additions=None):
    tasks = {}
    batches = {}
    titles, intents, vectors_seen = set(), set(), set()
    reserved = set()
    for file in (root / "regressions").glob("v[0-9]*.json"):
        reserved.update(json.loads(file.read_text()))
    files = [(FIRST,root/"task_questions.json")]
    files.extend((path.stem,path) for path in sorted((root/"task_batches").glob("*.json")))
    # A same-day supplement has its own immutable publication marker. Keep
    # both manifests in one dated cohort for discovery, checks and monitoring.
    extras = root/"task_additions"
    files.extend((path.stem,path) for path in sorted(extras.glob("*.json")))
    for batch, path in files:
        extra = path.parent == extras
        if (date.fromisoformat(batch).isoformat()!=batch or batch<FIRST
                or extra != (batch in batches) or (extra and batch==FIRST)):
            raise ValueError(f"Invalid or duplicate task batch {batch}")
        records = json.loads(path.read_text(),object_pairs_hook=no_duplicates)
        if not isinstance(records,dict) or not records:
            raise ValueError(f"Empty batch {batch}")
        for slug, row in records.items():
            if not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*",slug) or len(slug)>64 or slug in tasks or slug in reserved:
                raise ValueError(f"Invalid or duplicate case ID {slug}")
            headings = {normalized(row[lang]["title"]) for lang in ("zh","en")}
            intent = normalized(row.get("intent",slug))
            signature = tuple(sorted(json.dumps(t,sort_keys=True) for t in row["tests"]))
            if not intent or intent in intents or signature in vectors_seen or titles.intersection(headings):
                raise ValueError(f"Duplicate task, title or assertions for {slug}")
            if batch != FIRST:
                check_daily(slug,row)
            tasks[slug] = row
            intents.add(intent)
            vectors_seen.add(signature)
            titles.update(headings)
        if extra and additions is not None:
            additions[batch] = tuple(records)
        batches[batch] = batches.get(batch,()) + tuple(records)
    return tasks, batches


def check_daily(slug,row):
    reference = urlsplit(row["source"])
    queries = row["queries"]
    inputs = {json.dumps(t["input"],sort_keys=True) for t in row["tests"] if "expect" in t}
    if (not row["intent"].strip() or reference.scheme!="https" or not reference.hostname or reference.username
            or len(inputs)<3 or len(inputs)!=len(row["tests"])
            or len({normalized(q) for q in queries})<3 or any(not q.strip() or len(q)>200 for q in queries)
            or not any(q.isascii() for q in queries) or not any(re.search(r"[一-鿿]",q) for q in queries)
            or any(not row[k].strip() for k in ("scope","failure","assumption"))
            or any(not row[lang][k].strip() for lang in ("zh","en") for k in ("title","question","answer"))):
        raise ValueError(f"Missing verification or discovery data for {slug}")


ADDITIONS = {}
TASKS, BATCHES = load_batches(ROOT, additions=ADDITIONS)
IDS = {"ask_"+slug:slug for slug in TASKS}


def implementation(slug):
    # Only authored, version-controlled functions, never code supplied by callers.
    return getattr(task_solutions, slug.replace("-", "_"))


def build(slug, language):
    entry = TASKS[slug]
    text = entry[language]
    zh = language == "zh"
    fn = implementation(slug)
    program = inspect.getsource(fn).rstrip()+"\n\n"
    for t in entry["tests"]:
        program += f"assert {fn.__name__}({t['input']!r}) == {t['expect']!r}\n"
    first = entry["tests"][0]
    def compact(value):
        return json.dumps(value, ensure_ascii=False, separators=(",",":"))
    body = text["question"] + "\n\n" + ("最小输入" if zh else "Example input") + "\n" + compact(first["input"])
    answer = "\n\n".join([
        text["answer"],
        ("上述输入的预期输出" if zh else "Expected output for that input")+"\n"+compact(first["expect"]),
        ("复验范围仅限以下断言" if zh else "Verification is limited to the assertions below")+" · Python 3.12",
        "```python\n"+program+"```",
        ("参考资料" if zh else "Reference")+" · "+entry["source"],
        ("测试数据" if zh else "JSON fixtures")+" · /v1/regressions/"+slug+"?version=1",
    ])
    return dict(title=text["title"], body=body, answers=[answer])


ZH = {slug:build(slug,"zh") for slug in TASKS}
EN = {slug:build(slug,"en") for slug in TASKS}


def vectors():
    return {key:dict(title=row["en"]["title"],title_zh=row["zh"]["title"],
                     assumption=row["assumption"],failure=row["failure"],scope=row["scope"],
                     fix=row["en"]["answer"],reference="/questions/ask_"+key+"?lang=en",
                     source_url=row["source"],tests=row["tests"]) for key,row in TASKS.items()}


def mark(request, question_id, event):
    if question_id in IDS:
        request.state.task_signal = (event, IDS[question_id], "read", 0)
