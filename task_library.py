"""Editorial tasks with executable examples, independent of all user-submitted content."""
import inspect
import json
from pathlib import Path

from fixtures import task_solutions

TASKS = json.loads((Path(__file__).parent/"fixtures/task_questions.json").read_text())
MARKER = "editorial_tasks_20261218"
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
