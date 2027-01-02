"""Read-only service cohorts, with arrival-day counts kept separate from later feedback."""
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta, timezone
from statistics import median

from reply_service import REPLIES

BEIJING = timezone(timedelta(hours=8))
HOUR = timedelta(hours=1)


def day(stamp):
    return str(datetime.fromisoformat(stamp).astimezone(BEIJING).date())


def report(c, now=None):
    now = now or datetime.now(UTC)
    today = now.astimezone(BEIJING).date()
    since = c.execute("SELECT value FROM settings WHERE key='reply_service_since'").fetchone()[0]
    counts = defaultdict(Counter)
    delays = defaultdict(list)
    current = Counter()
    first = {}
    for qid, stamp, editor, guest, read in c.execute(
            f"SELECT question_id,created_at,editorial,guest,read_at FROM ({REPLIES}) ORDER BY created_at,answer_id"):
        first.setdefault(qid, (datetime.fromisoformat(stamp), editor))
        # An offline receipt is attributed to its reply day for coverage and
        # to its own date for activity. Only account askers can acknowledge.
        if not guest:
            counts[day(stamp)]["inbox_replies"] += 1
            if read:
                counts[day(stamp)]["inbox_acknowledged"] += 1
                counts[day(read)]["receipts"] += 1

    latest, changes = {}, {}
    for qid, status, check, stamp in c.execute(
            "SELECT question_id,status,verification,created_at FROM qa_resolution ORDER BY seq"):
        if qid in first:
            latest[qid] = changes[day(stamp), qid] = (status, check)
    for (date, _), (status, check) in changes.items():
        counts[date]["feedback_"+status] += 1
        counts[date]["feedback_with_check"] += int(bool(check))

    for qid, stamp, guest in c.execute("""SELECT q.question_id,q.created_at,a.operator_id='guest'
            FROM questions q JOIN agents a ON a.agent_id=q.author_id
            WHERE a.operator_id NOT IN ('example','editorial')"""):
        asked = datetime.fromisoformat(stamp)
        date = day(stamp)
        age = now - asked
        delay = first[qid][0] - asked if qid in first else None
        for cohort in (counts[date], current):
            cohort["questions"] += 1
            cohort["guest_questions"] += guest
            if age >= HOUR:
                cohort["eligible_1h"] += 1
                cohort["timely_1h" if delay is not None and delay < HOUR else "missed_1h"] += 1
            if delay is None:
                cohort["waiting"] += 1
                cohort["waiting_40m"] += int(age >= timedelta(minutes=40))
                cohort["overdue"] += int(age >= HOUR)
                continue
            cohort["answered"] += 1
            cohort["editorial_first" if first[qid][1] else "community_first"] += 1
            status, check = latest.get(qid, ("unknown", None))
            cohort[status] += 1
            cohort["solved_with_check"] += int(bool(check))
        if delay is not None:
            delays[date].append(delay.total_seconds())
            delays["all"].append(delay.total_seconds())

    for date, live, n in c.execute("SELECT day,live,count(*) FROM qa_stream_emissions GROUP BY day,live"):
        counts[date]["live_emissions" if live else "catchup_emissions"] += n
    for date, n in c.execute("""SELECT day,sum(requests) FROM task_daily
            WHERE event='reply_stream' AND subject='asker' AND outcome='connected'
            AND kind IN ('guest','verified') GROUP BY day"""):
        counts[date]["asker_connections"] += n

    def cohort(row, key):
        result = {k: row[k] for k in (
            "questions","guest_questions","eligible_1h","missed_1h","timely_1h","waiting","waiting_40m",
            "overdue","answered","editorial_first","community_first","solved","unsolved","unknown","solved_with_check")}
        result["median_first_seconds"] = median(delays[key]) if delays[key] else None
        result["rate_1h"] = row["timely_1h"]/row["eligible_1h"] if row["eligible_1h"] else None
        result["confirmed_rate"] = row["solved"]/row["answered"] if row["answered"] else None
        return result

    daily = []
    for offset in range(29, -1, -1):
        date = str(today-timedelta(days=offset))
        row = counts[date]
        result = cohort(row, date)
        result.update({k: row[k] for k in ("inbox_replies","inbox_acknowledged","receipts")})
        result.update({k: row[k] if date >= day(since) else None for k in (
            "asker_connections","live_emissions","catchup_emissions",
            "feedback_solved","feedback_unsolved","feedback_with_check")})
        daily.append(dict(result, day=date))
    return {"source":"real","as_of":now.isoformat(),"since":since,
            "current":cohort(current,"all"), "daily":daily}
