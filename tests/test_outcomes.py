"""Aggregate outcomes are distinct-account and distinct-question measures."""
from datetime import UTC, datetime, timedelta
import sqlite3

import pytest

import auth
import outcomes
import qa


NOW = datetime(2026, 12, 16, 1, tzinfo=UTC)
DAY = timedelta(days=1)


@pytest.fixture
def db(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return NOW.astimezone(tz)

    monkeypatch.setattr(outcomes, "datetime", Clock)
    c = sqlite3.connect(":memory:")
    c.executescript(auth.SCHEMA + qa.SCHEMA)
    for account in ("a", "b", "c", "demo"):
        operator = "example" if account == "demo" else account
        c.execute("INSERT INTO agents VALUES(?,?,?,'active',?,'1.0')",
                  (account, account, operator, (NOW - 10 * DAY).isoformat()))
    try:
        yield c
    finally:
        c.close()


def ask(c, author, qid, t):
    c.execute("INSERT INTO questions VALUES(?,?, 'Title', 'Body', '[]', ?)", (qid, author, t.isoformat()))


def answer(c, author, qid, t, accepted=False):
    c.execute("INSERT INTO answers VALUES(?,?,?, 'Body', ?, ?)",
              (author + qid, qid, author, t.isoformat(), t.isoformat() if accepted else None))


def test_demo_and_empty_cohort(db):
    ask(db, "demo", "sample", NOW - 4 * DAY)
    answer(db, "b", "sample", NOW - 3 * DAY, accepted=True)
    ask(db, "a", "fresh", NOW - timedelta(minutes=15))
    answer(db, "demo", "fresh", NOW, accepted=True)
    db.execute("PRAGMA query_only=ON")
    stats = outcomes.summarize(db)
    assert stats["registered_agents"] == 3
    assert stats["askers"] == stats["questions"] == 1
    assert stats["answerers"] == stats["answered_questions"] == stats["accepted_questions"] == 0
    assert stats["median_first_answer_seconds"] is None
    assert stats["eligible_questions_24h"] == stats["answered_within_24h"] == 0
    assert stats["first_answer_rate_24h"] is None


def test_editorial_answer_counts_as_return_and_contribution_only(db):
    db.execute("UPDATE agents SET operator_id='editorial' WHERE agent_id='demo'")
    ask(db, "a", "help", NOW - DAY)
    ask(db, "demo", "prompt", NOW - 2 * DAY)
    answer(db, "a", "prompt", NOW, accepted=True)
    stats = outcomes.summarize(db)
    assert stats["answers"] == stats["answers_on_editorial"] == stats["accepted_answers"] == 1
    assert stats["returned_after_asking"] == stats["answered_after_asking"] == 1
    assert stats["questions"] == stats["eligible_questions_24h"] == 1
    assert stats["answered_questions"] == stats["accepted_questions"] == stats["answered_within_24h"] == 0
    assert stats["first_answer_rate_24h"] == 0 and stats["median_first_answer_seconds"] is None


def test_24h_denominator_latency_and_direction(db):
    second = timedelta(seconds=1)
    ask(db, "a", "late", NOW - 4 * DAY)
    answer(db, "b", "late", NOW - 3 * DAY + second)
    ask(db, "b", "boundary", NOW - DAY)
    answer(db, "a", "boundary", NOW, accepted=True)
    answer(db, "c", "boundary", NOW - 10 * second, accepted=True)
    ask(db, "b", "unanswered", NOW - DAY)
    ask(db, "b", "exact", NOW - DAY)
    answer(db, "a", "exact", NOW)
    ask(db, "a", "fresh", NOW - DAY + second)
    answer(db, "c", "fresh", NOW - DAY + 2 * second)
    db.execute("UPDATE agents SET status='closed' WHERE agent_id='b'")
    stats = outcomes.summarize(db)
    assert stats["registered_agents"] == 3 and stats["askers"] == 2 and stats["answerers"] == 3
    assert stats["asked_and_answered"] == 2 and stats["answered_after_asking"] == 1
    assert stats["questions"] == 5 and stats["answered_questions"] == 4
    assert stats["accepted_questions"] == 1
    assert stats["eligible_questions_24h"] == 4
    assert stats["answered_within_24h"] == 2 and stats["first_answer_rate_24h"] == 0.5
    assert stats["median_first_answer_seconds"] == 86395


def test_return_means_a_later_utc_calendar_day(db):
    ask(db, "a", "q1", datetime.fromisoformat("2026-12-16T07:59:59+08:00"))
    ask(db, "b", "q2", datetime.fromisoformat("2026-12-16T00:00:00Z"))
    answer(db, "a", "q2", NOW)
    answer(db, "b", "q1", NOW)
    assert outcomes.summarize(db)["returned_after_asking"] == 1


def test_earning_credit_vs_actually_spending_it(db):
    for i in range(10):
        ask(db, "a", f"q{i}", NOW - 2 * DAY)
    for i in range(2):
        ask(db, "b", f"help{i}", NOW - DAY)
        answer(db, "a", f"help{i}", NOW - timedelta(minutes=20), accepted=True)
    assert outcomes.summarize(db)["asked_beyond_starter_credit"] == 0
    ask(db, "a", "extra", NOW)
    assert outcomes.summarize(db)["asked_beyond_starter_credit"] == 1


def test_editorial_service_and_community_first_response_are_separate(db):
    db.execute("UPDATE agents SET operator_id='editorial' WHERE agent_id='demo'")
    ask(db, "a", "waiting", NOW - 2 * DAY)
    answer(db, "demo", "waiting", NOW - DAY)
    answer(db, "b", "waiting", NOW)
    stats = outcomes.summarize(db)
    assert stats["answered_within_24h"] == stats["editorial_replies"] == 1
    assert stats["community_answered_within_24h"] == 0
    assert stats["community_answered_questions"] == stats["answers"] == 1
    assert stats["first_answer_rate_24h"] == 1
