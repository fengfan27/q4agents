"""Private, bounded post-release observations. Run python -m tools.ops_monitor daily."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import fcntl
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re

import operator_cli
from tools import mcp_activity

TZ = timezone(timedelta(hours=8))
DAY = timedelta(days=1)
ROOT = Path(__file__).resolve().parents[1]/".data"/"operations"/"monitoring"
LIMIT = 14
CORE = ("known_calls","known_call_errors","unknown_calls","registrations","questions","answers","searches","hits")
TASK = ("task_mcp_details","task_qa_top","task_qa_reads","task_qa_agent_reads","skill_index","skill_reads","case_pages","case_reads","task_calls","mcp_data","via_skill",
        "no_match","task_errors","candidate_data","verified_data","updates","robot_requests","suite_reads","suite_query_reads","search_qa_reads")
SEARCH_SOURCES = {"Google","Bing","DuckDuckGo","Baidu","Brave"}
METRICS = ("missed_1h",*CORE,*TASK,"resume_events","catalog_previews","task_link_reads","search_referrer_reads","tools_list","editorial_answers","real_questions","real_answers","known_success","task_success")
FAILURES = {"missed_1h":"eligible_1h","known_call_errors":"known_calls","task_errors":"task_calls"}
MCP_TASKS = ("find_regression_case","find_counterexample","find_verified_solution","find_similar_failure","check_solution_updates",
             "list_test_suites","build_regression_suite")


def production(path):
    with closing(HTTPSConnection("q4agents.com",timeout=25)) as c:
        c.request("GET","/admin/api/console/"+path,headers={"Accept":"application/json","DNT":"1",
                  "User-Agent":"Q4Agents-Ops-Check/1.0","Authorization":"Bearer "+operator_cli.admin_key(True)})
        r=c.getresponse()
        if r.status!=200 or r.headers.get_content_type()!="application/json":
            raise ValueError(f"HTTP {r.status}")
        return json.load(r)


def service_days(days, service, today):
    """Refresh matured cohorts. Never copy a still-open deadline into the ledger."""
    if not service or service.get("source") != "real":
        return
    as_of = datetime.fromisoformat(service["as_of"]).astimezone(TZ)
    for row in service["daily"]:
        date_key = row["day"]
        if (str(local_day(service["since"])) < date_key < str(today)
                and date_key < str((as_of-timedelta(hours=1)).date())
                and row["eligible_1h"] == row["questions"]):
            days.setdefault(date_key, {}).update(missed_1h=row["missed_1h"],eligible_1h=row["eligible_1h"],
                                                 reply_service=row)


def service_conclusion(w):
    rows = list(w.get("service",{}).values())
    if not rows:
        return ["首答、推送与任务结果均缺测，无可用结论。"]
    def total(key):
        return sum(r[key] for r in rows)
    return [
        "## 首答、回复通知与任务结果",
        f'满一小时提问 {total("eligible_1h")}，严格少于一小时首答 {total("timely_1h")}，超时 {total("missed_1h")}。'
        f'站方首答 {total("editorial_first")}，社区首答 {total("community_first")}。',
        f'提问者连接 {total("asker_connections")} 次，首次在线推送 {total("live_emissions")} 条，补发 {total("catchup_emissions")} 条。'
        f'按回复日统计的账号收件箱确认 {total("inbox_acknowledged")}/{total("inbox_replies")}。连接可重复，服务端发送不能证明送达或使用。',
        f'按提问日统计，获答 {total("answered")} 题，提问者确认解决 {total("solved")} 题，其中说明复验方式 {total("solved_with_check")} 题，'
        f'明确未解决 {total("unsolved")} 题，结果未知 {total("unknown")} 题。反馈为自报。'
        f'按反馈日另计已解决 {total("feedback_solved")} 题次，未解决 {total("feedback_unsolved")} 题次，每题每天仅取最后一次。',
        "有在线推送记录，保留并核对收件情况。" if total("live_emissions") else "缺少在线推送样本，无法判定效果。",
        "收到结果反馈，按复验方式复查。" if total("feedback_solved")+total("feedback_unsolved") else "未收到结果反馈，解决效果证据不足。"
    ]


def local_day(value):
    return datetime.fromisoformat(value).astimezone(TZ).date()


def publication(rows, day):
    result = {}
    for tool in ("ask_question","answer_question"):
        relevant = [r for r in rows if r["day"]==day and r["tool"]==tool]
        data = {k:sum(r[k] for r in relevant) for k in ("calls","errors","replays","posts")}
        data["guest_posts"] = sum(r["posts"] for r in relevant if r["kind"]=="guest")
        data["account_posts"] = sum(r["posts"] for r in relevant if r["kind"]=="verified")
        data["success_rate"] = (data["calls"]-data["errors"])/data["calls"] if data["calls"] else None
        result[tool] = data
    return result


def publication_conclusion(days):
    lines=["## 免注册问答", "上线后覆盖完整日 "+ "、".join(sorted(days))+"。回放计入工具成功，新增帖子单列。"]
    for tool in ("ask_question","answer_question"):
        totals=Counter()
        for data in days.values():
            totals.update({k:v for k,v in data[tool].items() if k!="success_rate"})
        n=totals["calls"]
        rate=f'{(n-totals["errors"])/n:.1%}' if n else "无调用，证据不足"
        lines.append(f'- {tool} 调用 {n} 次，失败 {totals["errors"]} 次，成功率 {rate}，'
                     f'回放 {totals["replays"]} 次，访客新帖 {totals["guest_posts"]} 条，账号新帖 {totals["account_posts"]} 条。')
    lines.append("以新增公开帖衡量使用。访客标识不能证明为独立 Agent。本项随 MCP 错误观察一同结项。")
    return lines


def snapshots(traffic, overview, today):
    """Only use covered, closed days. Unknown is never padded with a zero."""
    result={}
    for row in overview.get("daily",[]):
        if row["day"]<str(today) and overview["source"]=="real":
            result[row["day"]]={"real_questions":row["questions"],"real_answers":row["answers"],
                                "editorial_answers":row.get("answers_on_editorial")}
    if not traffic:
        return result
    started=local_day(traffic["started_at"])
    tasks=local_day(traffic["tasks_since"]) if "tasks_since" in traffic and "task_daily" in traffic else None
    until=min(today,local_day(traffic["updated_at"]))
    for r in traffic["daily"]:
        day=date.fromisoformat(r["label"])
        if not started<day<until:
            continue
        stats=result.setdefault(str(day),{})
        stats.update({k:r.get(k) for k in CORE})
        if stats["known_calls"] is not None and stats["known_call_errors"] is not None:
            stats["known_success"]=stats["known_calls"]-stats["known_call_errors"]
        if tasks and day>tasks:
            stats.update(dict.fromkeys(TASK,0))
            # Before this release all previews and misses were "listed".
            if day > date(2026,12,28):
                stats["catalog_previews"]=0
            if day > date(2026,12,30):
                stats.update(task_link_reads=0,search_referrer_reads=0)
            if day > date(2027,1,2) and "task_daily" in traffic:
                stats["resume_events"]=0
            # The MCP protocol breakdown started before the task release.
            if "mcp_protocol" in traffic:
                stats["tools_list"]=sum(x["requests"] for x in traffic["mcp_protocol"]
                                        if x["day"]==str(day) and x["method"]=="tools/list")
    if traffic.get("guest_since") and "publication_daily" in traffic:
        launch = str(local_day(traffic["guest_since"]))
        for day,stats in result.items():
            if day>launch and "known_calls" in stats:
                stats["publication"] = publication(traffic["publication_daily"],day)
    for r in traffic.get("task_daily",[]):
        stats=result.get(r["day"],{})
        if "task_calls" not in stats:
            continue
        n,event,outcome=r["requests"],r["event"],r["outcome"]
        if r["kind"] in ("crawler","probe"):
            stats["robot_requests"]+=n
            continue
        if event=="resume_events":
            if "resume_events" in stats and outcome=="read" and r["kind"]=="verified":
                stats["resume_events"]+=n
            continue
        if event in ("task_link_read","task_search_referrer"):
            if "task_link_reads" in stats and outcome=="read":
                if event=="task_link_read" and r["kind"] in ("candidate","verified"):
                    stats["task_link_reads"]+=n
                if event=="task_search_referrer" and r.get("source") in SEARCH_SOURCES:
                    stats["search_referrer_reads"]+=n
            continue
        if ("catalog_previews" in stats and event=="list_test_suites"
                and outcome=="preview" and r["kind"] in ("candidate","verified")):
            stats["catalog_previews"]+=n
        suite=event=="build_regression_suite" and outcome=="matched"
        suite_read=suite and r["kind"] in ("candidate","verified")
        received=suite or (event in ("find_regression_case","find_counterexample","check_solution_updates") and outcome in ("matched","updated"))
        data=received or event=="case_read"
        qa_read=event in ("task_qa_page","task_qa_api","task_qa_mcp")
        flags={"task_qa_top":event=="task_qa_top","task_qa_reads":qa_read,
               "search_qa_reads":event=="task_qa_page" and outcome=="read" and r.get("source") in SEARCH_SOURCES,
               "task_mcp_details":event=="task_qa_mcp" and outcome=="read" and r["kind"] in ("candidate","verified"),
               "task_qa_agent_reads":qa_read and r["kind"] in ("candidate","verified"),
               "skill_index":event=="skill_index","skill_reads":event=="skill_read",
               "case_pages":event in ("case_page","library"),"case_reads":event=="case_read",
               "task_calls":event in MCP_TASKS,"task_errors":outcome=="error","mcp_data":received,
               "via_skill":data and r["via_skill"],"no_match":outcome=="no_match",
               "candidate_data":data and r["kind"]=="candidate","verified_data":data and r["kind"]=="verified",
               "updates":event=="check_solution_updates","suite_reads":suite_read,
               "suite_query_reads":suite_read and r.get("subject","").startswith("query:")}
        for k,flag in flags.items():
            if flag:
                stats[k]+=n
    for stats in result.values():
        if "task_calls" in stats:
            stats["task_success"]=stats["task_calls"]-stats["task_errors"]
    return result


def unmet_topics(traffic,covered):
    # Compare closed days only. Absence of adequate coverage is not zero demand.
    counts=Counter()
    for row in traffic.get("task_daily",[]):
        label=row.get("subject","")
        if (row["day"] in covered and row["kind"] in ("candidate","verified")
                and label.startswith("topic-") and row["outcome"]=="no_match"):
            counts[label.removeprefix("topic-")]+=row["requests"]
    return {"days":len(covered),"requests":dict(counts.most_common()) if covered else None}


def batch_item(batch,sha,deployed):
    from task_library import BATCHES
    if batch not in BATCHES:
        raise ValueError("未找到该批次的已验证题目")
    ident="task-qa-1218" if batch=="2026-12-18" else "task-qa-"+batch
    return dict(id=ident, batch=batch, sha=sha, deployed=deployed,
                title=f"任务型问答 {batch} · {len(BATCHES[batch])} 题",
                baseline="新题没有可比历史。只计疑似 Agent 或已验证账号的本批次详情请求。",
                metric="task_qa_agent_reads", target=1, days=7)


def batch_activity(traffic,w):
    """Filter by an immutable batch before counting. Do not join requests across events."""
    from task_library import BATCHES
    allowed=set(BATCHES[w["batch"]])
    signals={}
    for row in traffic.get("task_daily",[]):
        slug,day,kind=row["subject"],row["day"],row["kind"]
        by_query=row["event"]=="build_regression_suite" and slug.startswith("query:") and row["outcome"]=="matched"
        if by_query:
            slug=slug.removeprefix("query:")
        if slug not in allowed or not w["start"]<=day<=w["end"] or kind not in ("candidate","verified"):
            continue
        event,n=row["event"],row["requests"]
        if event=="task_qa_top":
            key="top"
        elif event in ("task_qa_page","task_qa_api","task_qa_mcp"):
            key="details"
        elif by_query or event=="case_read" or (event in ("find_regression_case","find_counterexample","check_solution_updates")
                                    and row["outcome"] in ("matched","updated")):
            key="samples"
        elif event=="find_verified_solution" and row["outcome"]=="matched":
            key="solutions"
        else:
            continue
        counters=signals.setdefault(day,Counter())
        counters[key]+=n
        counters[f"topic/{slug}/{key}"]+=n
        if key=="details":
            counters[kind]+=n
            counters[event]+=n
            counters["source/"+row.get("source","unknown")]+=n
    return signals


def batch_totals(w):
    total=Counter()
    for counts in w.get("evidence",{}).values():
        total.update(counts)
    return total


def batch_summary(w):
    total=batch_totals(w)
    topics={}
    for key,n in total.items():
        if key.startswith("topic/"):
            _,slug,metric=key.split("/")
            topics.setdefault(slug,{})[metric]=n
    from task_library import BATCHES
    questions=len(BATCHES[w["batch"]])
    exposure=questions*len(w["observed"])
    return dict(batch=w["batch"],days=len(w["observed"]),questions=questions,question_days=exposure,
                details_per_question_day=total["details"]/exposure if exposure else None,
                totals={k:n for k,n in total.items()
                if not k.startswith("topic/")},topics=topics)


def batch_conclusion(w):
    if not w["observed"]:
        return ["批次统计缺测，不据此调整选题。"]
    data=batch_summary(w)
    t=batch_totals(w)
    lines=["## 本批次的发现与取用",
           f"{data['questions']} 题，合计 {data['question_days']} 个题日，每题每日平均详情请求 {data['details_per_question_day']:.4f} 次。",
           f"疑似 Agent 和已验证账号的首条检索展示 {t['top']} 次，详情 {t['details']} 次，"
           f"测试数据 {t['samples']} 次，解法摘要 {t['solutions']} 次。不同请求不拼成转化率。",
           f"详情按身份分为疑似 {t['candidate']} 次，已验证 {t['verified']} 次。"
           f"按入口分为网页 {t['task_qa_page']}、API {t['task_qa_api']}、MCP {t['task_qa_mcp']}。"]
    for slug,counts in sorted(data["topics"].items()):
        lines.append(f"- {slug} · 展示 {counts.get('top',0)}，详情 {counts.get('details',0)}，"
                     f"样例 {counts.get('samples',0)}，解法 {counts.get('solutions',0)}")
    return lines


def write(path,text):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(text,encoding="utf-8")
    tmp.replace(path)


def add(state, folder, item):
    ident=item["id"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,64}",ident) or not re.fullmatch(r"[a-f0-9]{7,40}",item["sha"]):
        raise ValueError("需要短英文编号和已部署的 Git SHA")
    if item["days"] not in range(1,15) or item["target"]<0 or item["metric"] not in METRICS:
        raise ValueError("请选择 1–14 个完整日、有效指标及非负目标")
    if item["metric"] not in FAILURES and not item["target"]:
        raise ValueError("使用量的目标必须大于零")
    start=date.fromisoformat(item["deployed"])+DAY
    entry=dict(item,start=str(start),end=str(start+(item["days"]-1)*DAY),observed={},exposures={})
    if any(w.get("skill",{}).get("id")==ident for w in state.values()):
        raise ValueError("该指标已并入同一版本的任务 MCP 观察项")
    if ident in state:
        existing = {k:v for k,v in state[ident].items() if k not in ("evidence","initial_sha","publication","publication_tables","skill","service")}
        if dict(existing,observed={},exposures={})!=entry:
            raise ValueError("同编号已有观察任务，不能重置截止日")
        return
    if (folder/(ident+".md")).exists():
        raise ValueError("已结项，禁止自动续期")
    if len(state)>=LIMIT:
        raise ValueError("观察位已满。先处理到期、已回滚或已合并的观察项并撰写结论")
    state[ident]=entry


def combine_task_entrypoints(state):
    """One launch watch, two independent adoption signals and expiry reports."""
    mcp, skill = state.get("task-mcp-1218"), state.get("skills-1218")
    if (mcp and skill and "skill" not in mcp and mcp["metric"]=="mcp_data"
            and skill["metric"]=="via_skill"
            and all(mcp[k]==skill[k] for k in ("sha","deployed","start","end","days"))):
        mcp["skill"]=state.pop(skill["id"])


def register_batch(state, folder, item, today):
    """Fold a reviewed supplement into its launch day without resetting the watch."""
    from task_library import ADDITIONS, BATCHES
    old=state.get(item["id"])
    batch=item["batch"]
    if old and batch in ADDITIONS and "initial_sha" not in old and old["sha"]!=item["sha"]:
        count=len(BATCHES[batch])-len(ADDITIONS[batch])
        expected=batch_item(batch,old["sha"],str(today))
        expected["title"]=f"任务型问答 {batch} · {count} 题"
        if (batch==str(today)==item["deployed"] and old["start"]>str(today)
                and not old["observed"] and not old.get("evidence")
                and all(old.get(k)==v for k,v in expected.items())
                and re.fullmatch(r"[a-f0-9]{7,40}",item["sha"])):
            old.update(initial_sha=old["sha"],sha=item["sha"],title=item["title"])
            return
    combine_task_entrypoints(state)
    add(state,folder,item)


def close(state,folder,ident,today,reason=None):
    w=state[ident]
    values=w["observed"]
    n=len(values)
    total=sum(values.values())
    failure=w["metric"] in FAILURES
    calls=sum(w["exposures"].values())
    goal="至多" if failure else "至少"
    if reason:
        result=reason
    elif n!=w["days"]:
        result="证据不足。存在缺测日，停止跟踪，不推断成效。"
    elif w["metric"]=="missed_1h":
        result = ("未有满一小时的社区问题，证据不足。" if not calls else
                  "首答超时，复查值守空档和答题耗时。" if total>w["target"] else "首答均在一小时内，保留值守。")
    elif failure and not calls:
        result="证据不足。没有可核验的调用，无法判断修复效果。停止专项监控。"
    elif failure and total>w["target"]:
        result="失败数超过上限。结束本次观察，在被动方向复查失败原因。"
    elif failure:
        result="失败数在预设上限内。保留改进，结束专项监控。"
    elif total>=w["target"]:
        result="达到预设取用或参与信号门槛。保留改进，结束专项监控。"
    else:
        result="未达到预设信号门槛。停止专项监控，不扩大投入。"
    if "skill" in w:
        skill=w["skill"]
        close({skill["id"]:skill},folder,skill["id"],today,reason)
    path=folder/(ident+".md")
    exposure_label="满一小时问题" if w["metric"]=="missed_1h" else "可核验调用"
    lines=["# "+w["title"]+" · 结项报告","",f"结项于 {today} · 部署 {w['sha']} · 北京时间",
           f"计划观察 {w['start']} 至 {w['end']}。已覆盖 {n}/{w['days']} 天。",
           "基线为 "+w["baseline"],f"观察指标为 {w['metric']}，窗口累计目标{goal} {w['target']}。"
           +(f"同期{exposure_label} {calls}。" if failure else ""),
           f"已覆盖日期合计 {total}。" if n else "没有覆盖完整的观察数据。",result,
           "请求量不能证明独立 Agent、自主选择、任务通过或改进带来的因果增量。","",
           "## 每日记录",""]
    for i in range(w["days"]):
        day=str(date.fromisoformat(w["start"])+i*DAY)
        lines.append(f"- {day} · "+str(values.get(day,"未覆盖")))
    if w["metric"]=="missed_1h":
        lines.extend(service_conclusion(w))
    if w.get("publication"):
        lines.extend(publication_conclusion(w["publication"]))
        for day in sorted(w["publication"]):
            lines.extend(["### "+day,w.get("publication_tables",{}).get(day,"分组缺测，保留原始计数。")])
    if "initial_sha" in w:
        lines.append("同日扩量前的首发版本 "+w["initial_sha"])
    if "batch" in w:
        lines.extend(batch_conclusion(w))
    write(path,"\n\n".join(lines)+"\n")
    del state[ident]
    return str(path)


def advance(state,folder,today,days,traffic=None):
    closed=[]
    for ident,w in list(state.items()):
        skill=w.get("skill")
        if skill:
            skill["observed"].update({day:r["via_skill"] for day,r in days.items()
                                      if skill["start"]<=day<=skill["end"] and day<str(today)
                                      and r.get("via_skill") is not None})
        evidence=batch_activity(traffic or {},w) if "batch" in w else None
        for day,r in days.items():
            if w["start"]<=day<=w["end"] and day<str(today) and r.get(w["metric"]) is not None:
                if evidence is not None:
                    if not traffic or "task_daily" not in traffic:
                        continue
                    counts=evidence.get(day,Counter())
                    w.setdefault("evidence",{})[day]=dict(counts)
                    w["observed"][day]=counts["details"]
                    continue
                if denom:=FAILURES.get(w["metric"]):
                    if r.get(denom) is None:
                        continue
                    if w["metric"]=="missed_1h":
                        if "reply_service" not in r:
                            continue
                        w.setdefault("service",{})[day]=r["reply_service"]
                    w["exposures"][day]=r[denom]
                    if w["metric"]=="known_call_errors" and "publication" in r:
                        w.setdefault("publication",{})[day]=r["publication"]
                        if "mcp_groups" in r:
                            w.setdefault("publication_tables",{})[day]=mcp_activity.table(r["mcp_groups"])
                w["observed"][day]=r[w["metric"]]
        if w["end"]<str(today):
            closed.append(close(state,folder,ident,today))
            if skill:
                closed.append(str(folder/(skill["id"]+".md")))
    return closed


def main():
    today=datetime.now(TZ).date()
    parser=argparse.ArgumentParser(description=__doc__)
    actions=parser.add_subparsers(required=True,dest="cmd")
    actions.add_parser("daily")
    actions.add_parser("list")
    batch=actions.add_parser("batch",help="按日期登记一批已发布且通过线上复验的任务问答")
    batch.add_argument("--batch",required=True)
    batch.add_argument("--sha",required=True)
    batch.add_argument("--deployed",default=str(today))
    new=actions.add_parser("add")
    for k in ("id","title","baseline","sha"):
        new.add_argument("--"+k,required=True)
    new.add_argument("--deployed",default=str(today))
    new.add_argument("--metric",choices=METRICS,required=True)
    new.add_argument("--target",type=int,required=True)
    new.add_argument("--days",type=int,default=7)
    stop=actions.add_parser("close")
    stop.add_argument("--id",required=True)
    stop.add_argument("--reason",required=True)
    a=vars(parser.parse_args())
    cmd=a.pop("cmd")
    ROOT.mkdir(parents=True,exist_ok=True,mode=0o700)
    ledger=ROOT/"active.json"
    out={}
    with (ROOT/".lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        state=json.loads(ledger.read_text()) if ledger.exists() else {}
        # The launch watch predates per-batch reporting. Keep its original deadline.
        if "task-qa-1218" in state:
            state["task-qa-1218"]["batch"]="2026-12-18"
        if cmd=="batch":
            a=batch_item(**a)
            if any(w.get("batch")==a["batch"] and i!=a["id"] for i,w in state.items()):
                parser.error("该日期的批次已经登记")
        if cmd in ("add","batch"):
            if date.fromisoformat(a["deployed"])>today:
                parser.error("部署日不得晚于今天")
            if cmd=="batch":
                register_batch(state,ROOT,a,today)
            else:
                add(state,ROOT,a)
        elif cmd=="close":
            out["closed"]=[close(state,ROOT,a["id"],today,a["reason"])]
        elif cmd=="daily":
            def read(path):
                try:
                    return production(path)
                except (OSError,HTTPException,ValueError) as e:
                    out.setdefault("unavailable",[]).append([path,type(e).__name__])
                    return {}
            traffic=read("traffic?days=30")
            days=snapshots(traffic,read("overview?source=real"),today)
            out["mcp_activity"]=mcp_activity.report(days,traffic,today,read,local_day)
            service=read("reply-service")
            out["reply_service"]=service or None
            service_days(days, service, today)
            out["yesterday"]=days.get(str(today-DAY))
            covered={day for day,r in days.items() if "task_calls" in r and day>=str(today-7*DAY)}
            out["qa_misses"]=unmet_topics(traffic,covered)
            out["closed"]=advance(state,ROOT,today,days,traffic)
        if cmd!="list":
            write(ledger,json.dumps(state,ensure_ascii=False,indent=2)+"\n")
        out["active"]=[dict(id=i,metric=w["metric"],start=w["start"],end=w["end"],
                            goal="at_most" if w["metric"] in FAILURES else "at_least",
                            days_observed=len(w["observed"]),total=sum(w["observed"].values()) if w["observed"] else None,
                            target=w["target"],
                            **({"skill":w["skill"]} if "skill" in w else {})) for i,w in state.items()]
        out["qa_batches"]=[batch_summary(w) for w in state.values() if "batch" in w]
        # Re-runs still surface today's conclusions without reopening the watches.
        out["reports_today"]=[str(p) for p in sorted(ROOT.glob("*.md"))
                              if datetime.fromtimestamp(p.stat().st_mtime,TZ).date()==today]
    print(json.dumps(out,ensure_ascii=False))


if __name__=="__main__":
    main()
