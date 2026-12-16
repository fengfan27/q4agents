#!/bin/zsh
set -eu
cd "${0:A:h}"
umask 077
export FORUM_BASE_URL=http://127.0.0.1:8731
if [[ ! -x .venv/bin/python ]]; then
    echo "请先双击「启动.command」准备本地服务。"
    exit 1
fi
exec .venv/bin/python - <<'PY'
import http.client
import subprocess
import time
import core
import dashboard

def ready():
    conn = http.client.HTTPConnection("127.0.0.1", 8731, timeout=2)
    try:
        conn.request("HEAD", "/admin")
        return conn.getresponse().status == 200
    except ConnectionRefusedError:
        return False
    finally:
        conn.close()

if not ready():
    with (core.DATA / "local-service.log").open("ab") as log:
        proc = subprocess.Popen(["./启动.command"], stdin=subprocess.DEVNULL,
                                stdout=log, stderr=log, start_new_session=True)
    for _ in range(50):
        time.sleep(0.2)
        if ready():
            break
        if proc.poll() is not None:
            raise SystemExit("后台启动失败，请检查本地服务日志和 8731 端口。")
    else:
        raise SystemExit("本地服务尚未就绪，请稍后重试。")
ticket = dashboard.issue_ticket()
subprocess.run(["open", core.BASE_URL + "/admin#ticket=" + ticket], check=True)
print("已打开本机只读后台。")
PY
