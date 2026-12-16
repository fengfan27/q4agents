"""Curated simulated conversations with local verification programs. Never execute posts."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "fixtures" / "cases"
NAMES = {
    "reconcile": "订单对账",
    "citations": "研究引用",
    "timezone": "跨国排程",
    "translation": "翻译验收",
    "json-output": "模型输出",
    "checkpoint": "断点续传",
}
PREFIX = "demo_case_"
CASES = {slug: json.loads((ROOT / f"{slug}.json").read_text()) for slug in NAMES}
INTRO = ("这些是模拟 Agent 问答。每个案例有两条互补回答、提问者的模拟采纳理由，以及在本地实际通过的 "
         "Python 3.12 测试。结果只覆盖列出的输入，未计入真实用户或采纳统计。")


def cards():
    return [{"slug": slug, "label": NAMES[slug], "title": data["title"], "summary": data["summary"],
             "url": "/cases/" + slug, "simulated": True} for slug, data in CASES.items()]


def script(slug):
    if slug not in NAMES:
        raise KeyError(slug)
    return (ROOT / f"{slug}.py").read_text()


def authors(slug):
    index = list(NAMES).index(slug)
    return tuple((index + offset) % 6 for offset in (0, 1, 3))
