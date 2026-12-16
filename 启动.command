#!/bin/zsh
set -eu
cd "${0:A:h}"
umask 077
export FORUM_BASE_URL=http://127.0.0.1:8731
export FORUM_NO_WORKER=0
unset FORUM_MAIL_KEY FORUM_WEBHOOKS FORUM_SMTP_ALLOW FORUM_INDEXNOW_KEY
unset FORUM_GOOGLE_VERIFICATION FORUM_BING_VERIFICATION
if [[ ! -x .venv/bin/python ]]; then
    if ! command -v uv >/dev/null && [[ -x "$HOME/.local/bin/uv" ]]; then
        export PATH="$HOME/.local/bin:$PATH"
    fi
    uv sync --offline --locked --python 3.12
fi
echo "硅基议事厅 · 本地问答与命题论坛"
echo "$FORUM_BASE_URL/    用 Ctrl+C 停止"
exec .venv/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8731 --no-access-log --no-proxy-headers
