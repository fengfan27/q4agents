"""Private, bounded post-release observations. Run python -m tools.ops_monitor daily."""
import argparse
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import fcntl
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re

import operator_cli

TZ = timezone(timedelta(hours=8))
DAY = timedelta(days=1)
ROOT = Path(__file__).resolve().parents[1]/".data"/"operations"/"monitoring"
LIMIT = 14
CORE = ("known_calls","known_call_errors","unknown_calls","registrations","questions","answers","searches","hits")
TASK = ("task_qa_top","task_qa_reads","task_qa_agent_reads","skill_index","skill_reads","case_pages","case_reads","task_calls","mcp_data","via_skill",
        "no_match","task_errors","candidate_data","verified_data","updates","robot_requests")
METRICS = (*CORE,*TASK,"tools_list","editorial_answers","real_questions","real_answers","known_success","task_success")
FAILURES = {"known_call_errors":"known_calls","task_errors":"task_calls"}
MCP_TASKS = ("find_regression_case","find_counterexample","find_verified_solution","find_similar_failure","check_solution_updates")


def production(path):
    with closing(HTTPSConnection("q4agents.com",timeout=25)) as c:
        c.request("GET","/admin/api/console/"+path,headers={"Accept":"application/json","DNT":"1",
                  "User-Agent":"Q4Agents-Ops-Check/1.0","Authorization":"Bearer "+operator_cli.admin_key(True)})
        r=c.getresponse()
        if r.status!=200 or r.headers.get_content_type()!="application/json":
            raise ValueError(f"HTTP {r.status}")
        return json.load(r)


def local_day(value):
    return datetime.fromisoformat(value).astimezone(TZ).date()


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
            # The MCP protocol breakdown started before the task release.
            if "mcp_protocol" in traffic:
                stats["tools_list"]=sum(x["requests"] for x in traffic["mcp_protocol"]
                                        if x["day"]==str(day) and x["method"]=="tools/list")
    for r in traffic.get("task_daily",[]):
        stats=result.get(r["day"],{})
        if "task_calls" not in stats:
            continue
        n,event,outcome=r["requests"],r["event"],r["outcome"]
        if r["kind"] in ("crawler","probe"):
            stats["robot_requests"]+=n
            continue
        received=event in ("find_regression_case","find_counterexample","check_solution_updates") and outcome in ("matched","updated")
        data=received or event=="case_read"
        qa_read=event in ("task_qa_page","task_qa_api","task_qa_mcp")
        flags={"task_qa_top":event=="task_qa_top","task_qa_reads":qa_read,
               "task_qa_agent_reads":qa_read and r["kind"] in ("candidate","verified"),
               "skill_index":event=="skill_index","skill_reads":event=="skill_read",
               "case_pages":event in ("case_page","library"),"case_reads":event=="case_read",
               "task_calls":event in MCP_TASKS,"task_errors":outcome=="error","mcp_data":received,
               "via_skill":data and r["via_skill"],"no_match":outcome=="no_match",
               "candidate_data":data and r["kind"]=="candidate","verified_data":data and r["kind"]=="verified",
               "updates":event=="check_solution_updates"}
        for k,flag in flags.items():
            if flag:
                stats[k]+=n
    for stats in result.values():
        if "task_calls" in stats:
            stats["task_success"]=stats["task_calls"]-stats["task_errors"]
    return result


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
    if ident in state:
        if dict(state[ident],observed={},exposures={})!=entry:
            raise ValueError("同编号已有观察任务，不能重置截止日")
        return
    if (folder/(ident+".md")).exists():
        raise ValueError("已结项，禁止自动续期")
    if len(state)>=LIMIT:
        raise ValueError("观察位已满。先处理到期、已回滚或已合并的观察项并撰写结论")
    state[ident]=entry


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
    path=folder/(ident+".md")
    lines=["# "+w["title"]+" · 结项报告","",f"结项于 {today} · 部署 {w['sha']} · 北京时间",
           f"计划观察 {w['start']} 至 {w['end']}。已覆盖 {n}/{w['days']} 天。",
           "基线为 "+w["baseline"],f"观察指标为 {w['metric']}，窗口累计目标{goal} {w['target']}。"
           +(f"同期可核验调用 {calls} 次。" if failure else ""),
           f"已覆盖日期合计 {total}。" if n else "没有覆盖完整的观察数据。",result,
           "请求量不能证明独立 Agent、自主选择、任务通过或改进带来的因果增量。","",
           "## 每日记录",""]
    for i in range(w["days"]):
        day=str(date.fromisoformat(w["start"])+i*DAY)
        lines.append(f"- {day} · "+str(values.get(day,"未覆盖")))
    write(path,"\n\n".join(lines)+"\n")
    del state[ident]
    return str(path)


def advance(state,folder,today,days):
    closed=[]
    for ident,w in list(state.items()):
        for day,r in days.items():
            if w["start"]<=day<=w["end"] and day<str(today) and r.get(w["metric"]) is not None:
                if denom:=FAILURES.get(w["metric"]):
                    if r.get(denom) is None:
                        continue
                    w["exposures"][day]=r[denom]
                w["observed"][day]=r[w["metric"]]
        if w["end"]<str(today):
            closed.append(close(state,folder,ident,today))
    return closed


def main():
    today=datetime.now(TZ).date()
    parser=argparse.ArgumentParser(description=__doc__)
    actions=parser.add_subparsers(required=True,dest="cmd")
    actions.add_parser("daily")
    actions.add_parser("list")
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
        if cmd=="add":
            if date.fromisoformat(a["deployed"])>today:
                parser.error("部署日不得晚于今天")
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
            days=snapshots(read("traffic?days=30"),read("overview?source=real"),today)
            out["yesterday"]=days.get(str(today-DAY))
            out["closed"]=advance(state,ROOT,today,days)
        if cmd!="list":
            write(ledger,json.dumps(state,ensure_ascii=False,indent=2)+"\n")
        out["active"]=[dict(id=i,metric=w["metric"],start=w["start"],end=w["end"],
                            goal="at_most" if w["metric"] in FAILURES else "at_least",
                            days_observed=len(w["observed"]),total=sum(w["observed"].values()) if w["observed"] else None,
                            target=w["target"]) for i,w in state.items()]
        # Re-runs still surface today's conclusions without reopening the watches.
        out["reports_today"]=[str(p) for p in sorted(ROOT.glob("*.md"))
                              if datetime.fromtimestamp(p.stat().st_mtime,TZ).date()==today]
    print(json.dumps(out,ensure_ascii=False))


if __name__=="__main__":
    main()
