"""Private daily attribution. No joins across anonymous visits or persistent client IDs."""
from collections import Counter
from datetime import datetime, timedelta

# Snapshot of advertised order. Tests compare with both live tool lists.
WRITES = ("ask_question","answer_question")
MAIN = ("search","get_question","list_unanswered",*WRITES,"find_regression_case",
        "find_counterexample","find_verified_solution","find_similar_failure","check_solution_updates")
SUITE = ("list_test_suites","build_regression_suite")
GROUPS = {"all":"全部已知工具","evaluation":"疑似自动评测","task":"Agent 实际使用迹象","unknown":"意图未明"}
DAY = timedelta(days=1)


def history(read):
    """Bound pages and reject partial history. Do not persist individual calls."""
    events = []
    cursor = None
    for _ in range(100):
        page = read("access-log?days=9&tools_only=true&limit=100"+(f"&before={cursor}" if cursor else ""))
        if not page:
            return None
        events.extend(page["items"])
        before = page["next_before"]
        if before is None:
            return page["started_at"],list(reversed(events))
        if cursor is not None and before>=cursor:
            break
        cursor = before
    return None


def evaluation_indices(events):
    """Detect a contiguous sweep, not a session. Never infer intent from geography alone."""
    found = set()
    for start,row in enumerate(events):
        if row["tool"] not in (MAIN[0],SUITE[0]) or start in found:
            continue
        order = SUITE+MAIN if row["tool"]==SUITE[0] else MAIN
        window = events[start:start+len(order)]
        if tuple(e["tool"] for e in window)!=order:
            continue
        if any(e["kind"]!="candidate" or e.get("returning_guest")
               or any(e[k]!=row[k] for k in ("country","source","client")) for e in window):
            continue
        times = [datetime.fromisoformat(e["recorded_at"]) for e in window]
        if times!=sorted(times) or times[-1]-times[0]>timedelta(seconds=15):
            continue
        if sum(e["outcome"].startswith("invalid-") for e in window)>=3:
            found.update(range(start,start+len(order)))
    return found


def classify(events):
    evaluations = evaluation_indices(events)
    for i,e in enumerate(events):
        if e["tool"] not in MAIN+SUITE:
            continue
        if i in evaluations:
            group = "evaluation"
        elif e["kind"]=="verified" or e["kind"]=="guest" or e.get("returning_guest"):
            # Includes failed calls, not just successful publications.
            group = "task"
        else:
            group = "unknown"
        yield group,e


def failed(e):
    return (e["status"]>=400 or e["outcome"].startswith("invalid-") or
            e["outcome"] in ("permission","request-rejected","guest-limit","server-error","error"))


def totals(rows,tool=None):
    if tool:
        rows = [e for e in rows if e["tool"]==tool]
    n = len(rows)
    errors = [e for e in rows if failed(e)]
    result = dict(calls=n,errors=len(errors),success=n-len(errors),
                  success_rate=(n-len(errors))/n if n else None)
    if tool:
        posted = Counter(e["kind"] for e in rows if e["outcome"] in ("asked","answered"))
        result.update(replays=sum(e["outcome"]=="replay" for e in rows),posts=sum(posted.values()),
                      guest_posts=posted["guest"],account_posts=posted["verified"],
                      failure_reasons=dict(Counter(e["outcome"] for e in errors)),
                      issues=dict(Counter(code for e in errors for code in e.get("issues",[]))),
                      adjustments=dict(Counter(code for e in rows for code in e.get("adjustments",[]))),
                      adjusted_success=sum(bool(e.get("adjustments")) and not failed(e) for e in rows))
    return result


def breakdown(calls):
    groups = {}
    for key in GROUPS:
        rows = [event for label,event in calls if key=="all" or key==label]
        groups[key] = {"known":totals(rows),**{tool:totals(rows,tool) for tool in WRITES}}
    return groups


def reconciles(groups,stats):
    all_calls = groups["all"]
    known = all_calls["known"]
    if (known["calls"],known["errors"])!=(stats["known_calls"],stats["known_call_errors"]):
        return False
    for tool in WRITES:
        for field in ("calls","errors","replays","posts","guest_posts","account_posts"):
            if all_calls[tool][field]!=stats["publication"][tool][field]:
                return False
    return True


def rate(values):
    n = values["calls"]
    return f'{values["success"]}/{n}（{values["success_rate"]:.1%}）' if n else "无调用"


def table(groups):
    lines = ["| 调用范围 | 已知工具成功率 | 提问成功率 | 回答成功率 |",
             "|---|---:|---:|---:|"]
    for key,label in GROUPS.items():
        lines.append("| "+label+" | "+" | ".join(rate(groups[key][t]) for t in ("known",*WRITES))+" |")
    lines.append("按成功数/调用数统计。任务组以已验证账号或访客投稿证据为准，无法证明真实意图。回放计成功，新帖另计。")
    return "\n".join(lines)


def report(days,traffic,today,read,local_day):
    """Reconcile before attributing. No missing or launch day counts as a zero."""
    yesterday = str(today-DAY)
    eligible = {d:r for d,r in days.items() if str(today-8*DAY)<=d<=yesterday and "publication" in r}
    if not eligible:
        return {"status":"no_coverage"}
    data = history(read)
    if data is None:
        return {"status":"history_unavailable"}
    start,events = data
    calls = list(classify(events))
    valid,missing = [],[]
    for day,stats in sorted(eligible.items()):
        groups = breakdown([(g,e) for g,e in calls if e["day"]==day])
        if day<=str(local_day(start)) or not reconciles(groups,stats):
            missing.append(day)
            continue
        valid.append(day)
        stats["mcp_groups"] = groups
    prior = [d for d in valid if d<yesterday]
    result = dict(status="ok" if yesterday in valid else "incomplete",unreconciled=missing,
                  previous=days.get(str(today-2*DAY),{}).get("mcp_groups"),
                  prior_days=prior,prior_7=breakdown([(g,e) for g,e in calls if e["day"] in prior]) if prior else None)
    if yesterday in valid:
        result["table"] = table(days[yesterday]["mcp_groups"])
        result["excluded"] = [r for r in traffic.get("excluded_tools_daily",[]) if r["day"]==yesterday]
    return result
