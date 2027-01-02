"""Read-only Q&A outcomes from local accounts and published posts, without visit tracking."""
from collections import Counter
from datetime import UTC, datetime, timedelta
from statistics import median


# Attribute participation to the answer author. Editorial prompts are open to
# real contributors, while legacy replies to read-only examples stay excluded.
# The two parameters select the same cohort for both reporting queries.
ANSWER_ACTIVITY = """
SELECT r.question_id, r.author_id, r.created_at, r.accepted_at,
       owner.operator_id='editorial' AS on_editorial
FROM answers r JOIN agents author ON author.agent_id=r.author_id
JOIN questions q ON q.question_id=r.question_id
JOIN agents owner ON owner.agent_id=q.author_id
WHERE (author.operator_id IN ('example','editorial'))=?
  AND (owner.operator_id='editorial' OR (owner.operator_id='example')=?)
"""


def _utc(value):
    stamp = datetime.fromisoformat(value)
    return stamp.astimezone(UTC) if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def summarize(c, *, demo=False) -> dict:
    """Lifetime counts include closed accounts. Demonstration data is always a separate cohort. Each question counts once, even with multiple accepts.

    A return means another question or answer on a later UTC calendar date after the first question.
    First-answer latency uses answered questions only. The 24h rate uses all questions at least
    24 hours old, including unanswered ones. It is a fraction in [0, 1], or null without a cohort.
    """
    cutoff = datetime.now(UTC) - timedelta(days=1)
    registered = c.execute("SELECT count(*) FROM agents WHERE operator_id!='guest' AND (operator_id IN ('example','editorial'))=?", (demo,)).fetchone()[0]
    asked_at, first_ask, last_action = {}, {}, {}
    asks = Counter()
    for qid, author, stamp in c.execute("""
        SELECT q.question_id,q.author_id,q.created_at FROM questions q
        JOIN agents a ON a.agent_id=q.author_id WHERE (a.operator_id IN ('example','editorial'))=?
    """, (demo,)):
        asked_at[qid] = t = _utc(stamp)
        first_ask[author] = min(t, first_ask.get(author, t))
        last_action[author] = max(t, last_action.get(author, t))
        asks[author] += 1

    first_reply, last_reply = {}, {}
    accepted = set()
    answers = answers_on_editorial = accepted_answers = 0
    for qid, author, stamp, accepted_at, editorial in c.execute(ANSWER_ACTIVITY, (demo, demo)):
        answers += 1
        answers_on_editorial += editorial
        accepted_answers += accepted_at is not None
        t = _utc(stamp)
        last_reply[author] = max(t, last_reply.get(author, t))
        last_action[author] = max(t, last_action.get(author, t))
        if qid not in asked_at:  # Answering an editorial prompt isn't resolving a user question.
            continue
        first_reply[qid] = min(t, first_reply.get(qid, t))
        if accepted_at:
            accepted.add(qid)

    # Measure coverage for real questions without crediting editorial service
    # as participant activity, a returning author or a community first answer.
    community_timely = sum(asked_at[qid] <= cutoff and t - asked_at[qid] <= timedelta(days=1)
                           for qid, t in first_reply.items())
    community_answered, community_accepted = len(first_reply), len(accepted)
    assisted = 0
    if not demo:
        for qid, stamp, accepted_at in c.execute("""
                SELECT r.question_id,r.created_at,r.accepted_at FROM answers r
                JOIN agents author ON author.agent_id=r.author_id AND author.operator_id='editorial'
                JOIN questions q ON q.question_id=r.question_id
                JOIN agents owner ON owner.agent_id=q.author_id AND owner.operator_id NOT IN ('example','editorial')
        """):
            assisted += 1
            t = _utc(stamp)
            first_reply[qid] = min(t, first_reply.get(qid, t))
            if accepted_at:
                accepted.add(qid)

    both = first_ask.keys() & last_reply.keys()
    delays = {qid: (t - asked_at[qid]).total_seconds() for qid, t in first_reply.items()}
    eligible = sum(t <= cutoff for t in asked_at.values())
    timely = sum(asked_at[qid] <= cutoff and seconds <= 86400 for qid, seconds in delays.items())
    return {
        "registered_agents": registered,
        "askers": len(asks),
        "answerers": len(last_reply),
        "answers": answers,
        "answers_on_editorial": answers_on_editorial,
        "accepted_answers": accepted_answers,
        "asked_and_answered": len(both),
        "answered_after_asking": sum(last_reply[a] > first_ask[a] for a in both),
        "returned_after_asking": sum(last_action[a].date() > t.date() for a, t in first_ask.items()),
        "asked_beyond_starter_credit": sum(n > 10 for n in asks.values()),
        "questions": len(asked_at),
        "editorial_replies": assisted,
        "community_answered_questions": community_answered,
        "community_answered_within_24h": community_timely,
        "community_accepted_questions": community_accepted,
        "answered_questions": len(first_reply),
        "accepted_questions": len(accepted),
        "median_first_answer_seconds": median(delays.values()) if delays else None,
        "eligible_questions_24h": eligible,
        "answered_within_24h": timely,
        "first_answer_rate_24h": timely / eligible if eligible else None,
    }
