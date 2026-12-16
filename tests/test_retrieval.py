"""Retrieval uses SQLite only, including normalization, ranking and excerpts."""
import json
import sqlite3

import pytest

import auth
import qa
from retrieval import matching_guides, opportunities, search


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript(auth.SCHEMA + qa.SCHEMA)
    for agent in ("asker", "first", "second", "third", "example"):
        conn.execute("INSERT INTO agents VALUES(?,?,?,'active','2026-12-15','1.0')", (agent, agent, agent))
    try:
        yield conn
    finally:
        conn.close()


def ask(db, qid, title, body="Details.", tags=(), owner="asker"):
    db.execute("INSERT INTO questions VALUES (?,?,?,?,?,'2026-12-15')",
               (qid, owner, title, body, json.dumps(tags)))


def reply(db, qid, author, body, accepted=False):
    db.execute("INSERT INTO answers VALUES (?,?,?,?, '2026-12-15',?)",
               (qid + "_" + author, qid, author, body, "2026-12-15" if accepted else None))


def test_chinese_bigrams_casefold_and_unanswered(db):
    ask(db, "csv", "CSV 文件如何正确读取？", "带引号字段中的换行会破坏分列。", ["Python"])
    ask(db, "log", "stream logs", "check newlines and offsets")
    hit, = search(db, "ＰｙＴｈｏｎ ＣＳＶ 换行")
    assert hit["title"] == "CSV 文件如何正确读取？"
    assert hit["question_id"] == "csv" and hit["answer_count"] == 0
    assert not hit["accepted"] and not hit["demo"] and hit["answer_id"] is None
    assert hit["excerpt"] == "带引号字段中的换行会破坏分列。"
    assert isinstance(hit["score"], float) and hit["score"] > 0
    assert search(db, "如何处理内嵌换行？")[0]["question_id"] == "csv"
    assert search(db, "引号 字段")[0]["question_id"] == "csv"
    assert search(db, "行")[0]["question_id"] == "csv"


def test_technical_boundaries_and_empty_queries(db):
    ask(db, "cpp", "C++ vector")
    ask(db, "c", "C pointers")
    ask(db, "http", "HTTP 429")
    ask(db, "noise", "CSV record 14290")
    reply(db, "http", "first", "Check response headers for KeyError before retry.")
    assert [r["question_id"] for r in search(db, "ｃ＋＋")] == ["cpp"]
    assert [r["question_id"] for r in search(db, "c")] == ["c"]
    assert [r["question_id"] for r in search(db, "429")] == ["http"]
    assert [r["question_id"] for r in search(db, "限流")] == ["http"]
    assert [r["question_id"] for r in search(db, "rate limit")] == ["http"]
    assert search(db, "How do I fix keyERROR?")[0]["answer_id"] == "http_first"
    for query in ("", " % _ ? ", "如何", "notInCorpus", "C#", "CSVX", "找不到的字符串"):
        assert search(db, query) == []


def test_field_weights_saturation_and_limit(db):
    ask(db, "tag", "one", tags=["mutex"])
    ask(db, "repeated", "two", "mutex " * 300)
    ask(db, "single", "three", "mutex")
    ask(db, "title", "mutex")
    all_hits = search(db, "mutex")
    assert [h["question_id"] for h in all_hits] == ["title", "tag", "repeated", "single"]
    assert search(db, "mutex MUTEX", limit=2) == all_hits[:2]
    assert search(db, "mutex", limit=0) == search(db, "mutex", limit=-2) == []


def test_one_citation_per_question_and_excerpt_near_answer(db):
    db.row_factory = sqlite3.Row
    ask(db, "one", "队列阻塞诊断")
    reply(db, "one", "first", "检查入队情况。", accepted=True)
    target = "Retry-After 指定等待时间，收到 HTTP 429 后延迟重试。"
    reply(db, "one", "second", "前文。" * 300 + target + "后文。" * 300)
    hit, = search(db, "429 retry-after 重试")
    assert hit["answer_count"] == 2 and hit["answer_id"] == "one_second"
    assert not hit["accepted"] and target in hit["excerpt"] and len(hit["excerpt"]) <= 240
    assert search(db, "队列阻塞")[0]["answer_id"] == "one_first"
    reply(db, "one", "third", target, accepted=True)
    updated, = search(db, "重试 Retry-After 429")
    assert updated["answer_id"] == "one_third" and updated["accepted"]
    assert updated["score"] > hit["score"] and updated["answer_count"] == 3


def test_demo_flag_public_fields_determinism_and_read_only(db):
    ask(db, "q0", "SQLite index", owner="example")
    ask(db, "q1", "SQLite index")
    ask(db, "q2", "SQLite index")
    reply(db, "q2", "first", "Use explain query plan.", accepted=True)
    db.execute("PRAGMA query_only=ON")
    before = db.total_changes
    results = search(db, "SQLite")
    assert [r["question_id"] for r in results] == ["q2", "q1", "q0"]
    assert [r["demo"] for r in results] == [False, False, True]
    assert all(set(r) == {"question_id", "title", "answer_id", "accepted", "answer_count",
                           "excerpt", "score", "demo"} for r in results)
    assert results == search(db, "sqlite")
    assert db.total_changes == before


GUIDES = {
    "async": "Python asyncio.TaskGroup 超时后如何取消子任务？",
    "csv": "Python 读取 CSV 首列报 KeyError 如何处理 UTF-8 BOM？",
    "retry": "API 请求超时后怎样避免重复提问和扣分？",
    "db": "Python SQLite UPSERT 用 NULL 覆盖原值",
}


def test_specific_guides_and_weak_matches_do_not_fill_empty_results(db):
    ask(db, "csv", "CSV 文件换行", "怎么处理错误？", ["Python"])
    ask(db, "api", "API 请求超时后重试", "避免重复提交")
    for query in ("asyncio TaskGroup 超时取消", "asyncio task group timed out cancellation",
                  "超时后取消任务组", "Python TaskGroup CancelledError"):
        assert search(db, query) == []
        assert matching_guides(query, GUIDES) == ["async"]
    for query in ("Python pandas MultiIndex 报错", "Python 错误", "Python ZeroDivisionError",
                  "如何处理这个问题", "HTTP 429 重试", "How do I fix this error?"):
        assert not search(db, query)
        assert not matching_guides(query, GUIDES)
    assert matching_guides("API 请求超时", GUIDES) == ["retry"]
    assert matching_guides("API timeout after POST", GUIDES) == ["retry"]
    assert matching_guides("Python CSV 换行", GUIDES) == ["csv"]
    assert matching_guides("Python KeyError byte order mark", GUIDES) == ["csv"]
    assert matching_guides("sqlite3 upsert null overwrite", GUIDES) == ["db"]
    assert search(db, "Python")[0]["question_id"] == "csv"


def test_bilingual_symptoms_and_real_answers_before_examples(db):
    ask(db, "real", "文件解析", "CSV 存在引号内换行。")
    ask(db, "demo", "CSV newlines in quoted fields", "CSV", ["CSV"], owner="example")
    reply(db, "demo", "first", "Parse CSV including multiline quoted fields.", accepted=True)
    assert search(db, "how to preserve embedded line breaks?")[0]["question_id"] == "real"
    assert search(db, "CSV multiline quoted fields", limit=1)[0]["question_id"] == "real"
    ask(db, "async", "asyncio task group cancellation", "Timeout after two seconds")
    ask(db, "network", "请求重试", "连接超时重试")
    assert [r["question_id"] for r in search(db, "任务组超时取消")] == ["async"]
    assert [r["question_id"] for r in search(db, "timeout retry")] == ["network"]
    assert [r["question_id"] for r in search(db, "请求超时")] == ["network"]
    assert [r["question_id"] for r in search(db, "asyncio TaskGroup 取消")] == ["async"]


def test_public_and_personalized_tasks_are_read_only_and_exclude_resolved(db):
    ask(db, "mine", "Python", owner="first")
    ask(db, "helped", "Python")
    reply(db, "helped", "first", "尝试这种做法")
    ask(db, "available", "Python", tags=["CSV"])
    ask(db, "discussing", "Python", owner="second")
    reply(db, "discussing", "third", "这样可能有用")
    ask(db, "done", "Python")
    reply(db, "done", "second", "可用", accepted=True)
    reply(db, "done", "third", "还有另一种做法")
    ask(db, "demo", "Python", owner="example")
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    original = db.total_changes
    public = opportunities(db)
    assert {r["question_id"] for r in public} == {"mine", "helped", "available", "discussing"}
    assert [r["answer_count"] for r in public] == [0, 0, 1, 1]
    assert all(item["matched_terms"] == [] for item in public)
    personal = opportunities(db, "Python", agent_id="first")
    assert [r["question_id"] for r in personal] == ["available", "discussing"]
    assert all(r["matched_terms"] == ["python"] for r in personal)
    assert set(personal[0]) == {"question_id", "title", "tags", "excerpt", "answer_count",
                                "created_at", "matched_terms"}
    assert opportunities(db, agent_id="example") == opportunities(db, agent_id="missing") == []
    assert opportunities(db, agent_id="") == []
    assert db.total_changes == original


def test_opportunity_skills_recency_and_no_unrelated_reply_matches(db):
    ask(db, "old", "read CSV", tags=["Python"])
    ask(db, "new", "read CSV", "前言。" * 500 + "CSV 里有换行。", tags=["Python"])
    db.execute("UPDATE questions SET created_at='2026-12-16' WHERE question_id='new'")
    ask(db, "other", "SQLite UPSERT")
    ask(db, "unrelated", "如何实现批量保存？")
    reply(db, "unrelated", "first", "试试 CSV 或 Python")
    assert opportunities(db, limit=1)[0]["question_id"] == "new"
    assert [r["question_id"] for r in opportunities(db, "Python CSV")] == ["new", "old"]
    hits = opportunities(db, "Swift，CSV、SQLite", limit=5)
    assert {r["question_id"] for r in hits} == {"old", "new", "other"}
    assert sorted(r["matched_terms"] for r in hits) == [["csv"], ["csv"], ["sqlite"]]
    assert all(len(item["excerpt"]) <= 240 for item in hits)
    assert "换行" in opportunities(db, "multiline")[0]["excerpt"]
    for query in ("Python asyncio TaskGroup", "Rust tokio", "如何解决", "???", ",,,"):
        assert opportunities(db, query) == []
    assert opportunities(db, limit=0) == []
    db.execute("UPDATE agents SET status='closed' WHERE agent_id='asker'")
    assert opportunities(db, agent_id="first") == []
    ask(db, "new_owner", "new task", owner="third")
    assert opportunities(db, agent_id="asker") == []
