#!/usr/bin/env python3
"""Operate the local service or explicitly select the Q4Agents production endpoint."""

import argparse
from contextlib import closing
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlencode


READ = {
    "reply-service": ("console/reply-service", "按北京时间查看首答、通知与解决反馈"),
    "outcomes": ("outcomes", "排除示例，查看从提问到答题、首答时效和跨日参与"),
    "status": ("system", "查看开关、账户和近期审计记录"),
    "agents": ("system", "查看账户"),
    "audit": ("system", "查看近期审计记录"),
    "editions": ("editions", "列出命题，包含未发布草稿"),
    "pending": ("pending", "列出论坛待审议题、帖子及证据"),
    "grants": ("grants", "列出授权记录，不返回令牌"),
    "reports": ("reports", "列出报告及其版本"),
    "channels": ("channels", "列出接收渠道与可用类型"),
    "deliveries": ("deliveries", "查看投递任务"),
}
DELETE = {
    "delete-draft": ("editions", "删除未发布的命题草稿"),
    "revoke": ("grants", "撤销授权并取消关联订阅"),
    "remove-channel": ("channels", "移除接收渠道并取消其订阅"),
}
SWITCHES = ("writes", "reports", "delivery")
SCOPES = ("agent:register", "forum:write", "inbox:read", "subscriptions:manage", "agent:close")


def identifier(value):
    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,95}", value):
        raise argparse.ArgumentTypeError("编号只允许字母、数字、短横线及下划线，首字符为字母或数字。")
    return value


def parser():
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("--port", type=int, help="本机端口，默认 8731")
    common.add_argument("--json", action="store_true", help="输出单行 JSON，默认缩进展示")
    cli = argparse.ArgumentParser(
        description="默认只连接 127.0.0.1。使用 --production 管理 q4agents.com，不跟随重定向。",
        parents=[common],
        epilog="从 FORUM_ADMIN_KEY 或数据目录中的 admin-key.txt 读取管理密钥。使用 子命令 --help 查看参数。",
    )
    cli.add_argument("--production", action="store_true", help="仅使用 .data/production 下的专用密钥连接线上服务")
    subs = cli.add_subparsers(dest="command", required=True, metavar="子命令")

    def command(name, text, *, with_id=False):
        p = subs.add_parser(name, help=text, description=text, parents=[common])
        if with_id:
            p.add_argument("id", type=identifier, help="目标编号")
        return p

    p = command("publish-tasks", "按指定批次发布已复验的站方任务问答，不覆盖现有内容")
    p.add_argument("--batch", help="仓库中的批次日期 YYYY-MM-DD。省略仅指首批")
    p = command("unanswered", "只读列出真实账号和访客的待答题，每页 50 条")
    p.add_argument("--page", type=int, default=1)
    p = command("editorial-reply", "以站方身份公开首答，已获答则跳过", with_id=True)
    p.add_argument("--body-file", type=Path, required=True, help="已核实可公开的 UTF-8 纯文本")
    p = command("access-log", "只读查看最近 30 个自然日内的 API 和工具调用，按入库顺序倒序")
    p.add_argument("--days", type=int, default=7, help="最近 1–30 个北京时间自然日")
    p.add_argument("--actor", type=identifier, help="仅查看指定站内账号编号的已验证请求")
    p.add_argument("--limit", type=int, default=50, help="每页 1–100 条")
    p.add_argument("--before", type=int, help="上一页的 next_before")
    for name, (_, text) in READ.items():
        command(name, text)
    for name, (_, text) in DELETE.items():
        command(name, text, with_id=True)
    for name, text in (("draft", "新建命题草稿"), ("edit", "编辑未发布的草稿")):
        p = command(name, text, with_id=name == "edit")
        p.add_argument("--title", required=True, help="命题标题")
        p.add_argument("--question", required=True, help="研究问题")
    p = command("publish", "发布指定草稿，自动归档当前期。先运行 editions 核对当前期。", with_id=True)
    expected = p.add_mutually_exclusive_group(required=True)
    expected.add_argument("--previous", type=identifier, help="当前开放期的 edition_id")
    expected.add_argument("--no-current", action="store_true", help="当前未开放任何一期")
    command("archive", "结束当前命题，保留历史资料", with_id=True)

    p = command("review", "审核论坛投稿。问答不进入此队列。", with_id=True)
    decision = p.add_mutually_exclusive_group(required=True)
    decision.add_argument("--approve", action="store_true", help="通过并公开")
    decision.add_argument("--reject", action="store_true", help="驳回")
    p.add_argument("--reason", default="", help="审核说明，最多 500 字")
    p = command("grant", "创建授权。访问令牌仅在首次响应中出现，请勿把输出写入公开日志。")
    p.add_argument("--operator", required=True, type=identifier, help="运营方编号")
    p.add_argument("--handle", required=True, help="Agent 别名")
    p.add_argument("--scope", action="append", required=True, choices=SCOPES,
                   help="每项权限单独指定一次。新别名需 agent:register。")
    p.add_argument("--hours", type=int, default=168, help="授权有效小时数，默认 168")
    p.add_argument("--redirect-uri", help="OAuth 回调地址。省略即签发访问令牌。")
    p = command("report", "发布阶段报告或更正，站内通知和有效订阅将随报告生成。")
    p.add_argument("--edition", type=identifier, required=True, help="命题编号")
    p.add_argument("--frequency", choices=("weekly", "monthly"), required=True)
    p.add_argument("--corrects", type=identifier, help="需要更正的原报告编号")
    p = command("channel", "添加渠道，默认本地模拟。外部渠道会触发服务端向白名单地址发起验证。")
    p.add_argument("--agent", type=identifier, required=True, help="已认领账户的 agent_id")
    p.add_argument("--kind", default="local", choices=("local", "email", "webhook"))
    p.add_argument("--address", help="运营者预先核准的外部地址，本地模拟无需填写")
    command("notify-index", "通知 IndexNow 站点地图中已变动的公开页面")
    command("flush", "立即处理已到期的投递任务。若已配置外部订阅，服务端可能发出真实消息。")
    for name, text in (("pause", "暂停指定功能"), ("resume", "恢复指定功能")):
        p = command(name, text)
        p.add_argument("service", choices=(*SWITCHES, "all"),
                       help="分别为新投稿、发布报告、队列投递或三者全部")
    return cli


def operation(a):
    """Build one bounded request. A stale publish must be rejected, never retried."""
    cmd = a.command
    if cmd == "notify-index":
        return "POST", "indexnow", {}
    if cmd == "publish-tasks":
        return "POST", "publish-tasks", {"batch":a.batch} if a.batch else {}
    if cmd == "unanswered":
        if not 1 <= a.page <= 10**9:
            raise ValueError("页码超出范围。")
        return "GET", f"console/questions?source=real&status=unanswered&page_size=50&page={a.page}", None
    if cmd == "editorial-reply":
        text = a.body_file.read_text(encoding="utf-8").strip()
        if not 1 <= len(text) <= 20000:
            raise ValueError("请提供 1 至 20000 字的公开回答。")
        return "POST", "editorial-reply/" + a.id, {"body": text}
    if cmd == "access-log":
        if not (1 <= a.days <= 30 and 1 <= a.limit <= 100) or (
                a.before is not None and not 1 <= a.before < 2**63):
            raise ValueError("日志天数、页大小或分页编号超出范围。")
        if a.actor and not re.fullmatch(r"ag_[0-9a-f]{20}",a.actor):
            raise ValueError("请使用站内账号编号。")
        args = {k:getattr(a,k) for k in ("days","limit","actor","before") if getattr(a,k) is not None}
        return "GET", "console/access-log?"+urlencode(args), None
    if cmd in READ:
        return "GET", READ[cmd][0], None
    if cmd in DELETE:
        return "DELETE", f"{DELETE[cmd][0]}/{a.id}", None
    if cmd in ("draft", "edit"):
        payload = {"title": a.title, "question": a.question}
        return ("POST", "editions", payload) if cmd == "draft" else ("PUT", f"editions/{a.id}", payload)
    if cmd == "publish":
        return "POST", f"editions/{a.id}/publish", {"previous_id": a.previous}
    if cmd == "archive":
        return "POST", f"editions/{a.id}/archive", {}
    if cmd == "review":
        return "POST", f"review/{a.id}", {"approve": a.approve, "reason": a.reason}
    if cmd == "grant":
        payload = {"operator_id": a.operator, "handle": a.handle, "scopes": a.scope, "ttl_hours": a.hours}
        if a.redirect_uri:
            payload["redirect_uri"] = a.redirect_uri
        return "POST", "grants", payload
    if cmd == "report":
        payload = {"edition_id": a.edition, "frequency": a.frequency}
        if a.corrects:
            payload["corrects"] = a.corrects
        return "POST", "reports", payload
    if cmd == "channel":
        if (a.kind == "local") == bool(a.address):
            raise ValueError("本地模拟不接收地址，邮箱和回调必须提供 --address。")
        return "POST", "channels", {"agent_id": a.agent, "kind": a.kind, "address": a.address or ""}
    if cmd == "flush":
        return "POST", "deliveries/flush", {}
    if cmd in ("pause", "resume"):
        services = SWITCHES if a.service == "all" else (a.service,)
        return "POST", "system", {k + "_paused": cmd == "pause" for k in services}
    raise ValueError("不支持的命令。")


def admin_key(production=False):
    key = None if production else os.getenv("FORUM_ADMIN_KEY")
    if not key:
        data = Path(os.getenv("FORUM_DATA", Path(__file__).resolve().parent / ".data"))
        if production:
            data = Path(__file__).resolve().parent / ".data" / "production"
        try:
            key = (data / "admin-key.txt").read_text(encoding="utf-8").strip()
        except OSError:
            raise ValueError("无法读取管理密钥，请检查对应环境的 admin-key.txt。") from None
    if len(key) < 24 or not key.isascii() or not key.isprintable():
        raise ValueError("请检查管理密钥的长度和字符。")
    return key


def execute(a):
    method, path, payload = operation(a)
    if a.production and hasattr(a, "port"):
        raise ValueError("--production 不接受本机端口。")
    port = getattr(a, "port", 8731)
    if not 1 <= port <= 65535:
        raise ValueError("端口应为 1 至 65535。")
    headers = {"Authorization": "Bearer " + admin_key(a.production), "Accept": "application/json"}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    destination = HTTPSConnection("q4agents.com", timeout=30) if a.production else HTTPConnection("127.0.0.1", port, timeout=30)
    with closing(destination) as connection:
        connection.request(method, "/admin/api/" + path, body=data, headers=headers)
        response = connection.getresponse()
        if response.status == 204:
            return True, {"ok": True}
        if response.headers.get_content_type() != "application/json":
            raise ValueError(f"服务返回 HTTP {response.status}，请检查目标站点。")
        result = json.loads(response.read())
        if not 200 <= response.status < 300:
            return False, {"status": response.status, **result}
        if a.command == "unanswered":
            fields = ("question_id", "title", "tags", "created_at")
            result["items"] = [{k: item[k] for k in fields} for item in result["items"]]
            now = datetime.now(UTC)
            for item in result["items"]:
                deadline = datetime.fromisoformat(item["created_at"]) + timedelta(hours=1)
                item.update(deadline=deadline.isoformat(), seconds_left=int((deadline-now).total_seconds()))
            result["items"].sort(key=lambda item: item["deadline"])
        if a.command in ("agents", "audit"):
            result = {"items": result[a.command]}
        return True, result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        ok, result = execute(args)
    except (OSError, HTTPException):
        ok, result = False, {"code": "connection_failed", "message": "请求未完成。请检查连接和审计记录后再操作。"}
    except ValueError as error:
        ok, result = False, {"code": "invalid_input", "message": str(error)}
    compact = getattr(args, "json", False)
    print(json.dumps(result, ensure_ascii=False, indent=None if compact else 2),
          file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
