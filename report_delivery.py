"""Restricted transport. The normal local receiver performs no network I/O."""
from contextlib import closing
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken

from core import BASE_URL


class PermanentError(Exception):
    """Channel disabled, refused, or invalid. Never log the recipient or raw exception."""


class TemporaryError(Exception):
    def __init__(self, retry_after=0):
        self.retry_after = retry_after


def _retry_after(value):
    """Honor valid HTTP Retry-After response dates or delta seconds."""
    if not value:
        return 0
    try:
        if value.isascii() and value.isdigit():
            delay = int(value)
        else:
            delay = int(parsedate_to_datetime(value).timestamp() - time.time()) + 1
    except (ValueError, OverflowError, TypeError, OSError):
        return 0
    if delay > 86400 * 30:
        # Avoid indefinite obligations. Pause instead of retrying too early.
        raise PermanentError
    return max(0, delay)


def _vault():
    try:
        if not BASE_URL.startswith("https://"):
            raise ValueError
        return Fernet(os.environ["FORUM_MAIL_KEY"])
    except (ValueError, KeyError) as exc:
        raise PermanentError from exc


def _emails():
    return {v.strip() for v in os.getenv("FORUM_SMTP_ALLOW", "").split(",")
            if re.fullmatch(r"[a-zA-Z0-9_.+%-]+@[a-zA-Z0-9.-]+\.[A-Za-z]+", v.strip())}


def _webhooks():
    try:
        data = json.loads(os.getenv("FORUM_WEBHOOKS", "{}"))
    except ValueError:
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str) and len(v.encode()) >= 32} if isinstance(data, dict) else {}


def enabled(kind):
    if kind == "local":
        return True
    try:
        _vault()
    except PermanentError:
        return False
    if kind == "email":
        return bool(_emails()) and all(os.getenv("FORUM_SMTP_" + k) for k in ("HOST", "FROM", "USER", "PASSWORD"))
    return kind == "webhook" and bool(_webhooks())


def _require(kind, address):
    if not enabled(kind):
        raise PermanentError
    if kind == "email" and address not in _emails():
        raise PermanentError
    if kind == "webhook" and address not in _webhooks():
        raise PermanentError


def protect(kind, address):
    _require(kind, address)
    return _vault().encrypt(address.encode()).decode()


def _open(channel):
    try:
        address = _vault().decrypt(channel["address"].encode()).decode()
    except (InvalidToken, AttributeError, UnicodeError) as exc:
        raise PermanentError from exc
    _require(channel["kind"], address)
    return address


def masked(channel):
    if channel["kind"] == "local":
        return "本地模拟收件箱"
    try:
        address = _open(channel)
        if channel["kind"] == "email":
            return address[:1] + "•••@" + address.split("@")[-1]
        return "https://" + urlsplit(address).hostname + "/…"
    except (PermanentError, ValueError, TypeError):
        return "已停用"


def _smtp(address, subject, text, unsubscribe=None):
    # The relay must perform DKIM signing over both list headers.
    _require("email", address)
    try:
        # Keep opaque HTTPS unsubscribe links intact instead of MIME-encoding a long header.
        msg = EmailMessage(policy=SMTP.clone(max_line_length=998))
        msg["From"] = os.environ["FORUM_SMTP_FROM"]
        msg["To"] = address
        msg["Subject"] = subject
        if unsubscribe:
            msg["List-Unsubscribe"] = f"<{unsubscribe}>"
            msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
        msg.set_content(text)
        with smtplib.SMTP_SSL(os.environ["FORUM_SMTP_HOST"], int(os.getenv("FORUM_SMTP_PORT", "465")),
                              timeout=4, context=ssl.create_default_context()) as smtp:
            smtp.login(os.environ["FORUM_SMTP_USER"], os.environ["FORUM_SMTP_PASSWORD"])
            smtp.send_message(msg)
    except smtplib.SMTPResponseException as exc:
        raise (TemporaryError if 400 <= exc.smtp_code < 500 else PermanentError) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        refused = exc.recipients.get(address, (500,))[0]
        raise (TemporaryError if 400 <= refused < 500 else PermanentError) from exc
    except (ssl.SSLError, ValueError, KeyError, OverflowError) as exc:
        raise PermanentError from exc
    except OSError as exc:
        raise TemporaryError from exc


def _addresses(host):
    answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    for _, _, _, _, addr in answers:
        ip = ipaddress.ip_address(addr[0])
        if ip.version == 6:
            if ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96"):
                raise PermanentError
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise PermanentError
    if not answers:
        raise TemporaryError
    return answers


def _webhook(address, data):
    _require("webhook", address)
    try:
        url = urlsplit(address)
        if (url.scheme != "https" or not url.hostname or url.netloc != url.hostname or url.query or url.fragment
                or not address.isascii() or not re.fullmatch("[a-z0-9.-]+", url.hostname)
                or any(ord(char) <= 32 for char in address)):
            raise PermanentError
        family, kind, proto, _, target = _addresses(url.hostname)[0]
        raw = json.dumps(data, separators=(",", ":")).encode()
        stamp = str(int(time.time()))
        sig = hmac.new(_webhooks()[address].encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
        headers = {"Content-Type": "application/json", "X-Forum-Time": stamp, "X-Forum-Signature": "sha256=" + sig}
        # Connect to the already validated numeric address. Retain the DNS host for TLS and Host.
        with socket.socket(family, kind, proto) as sock:
            sock.settimeout(4)
            sock.connect(target)
            with closing(http.client.HTTPSConnection(url.hostname, 443, timeout=4)) as client:
                client.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=url.hostname)
                client.request("POST", url.path or "/", body=raw, headers=headers)
                response = client.getresponse()
                if response.status in (408, 429) or response.status >= 500:
                    raise TemporaryError(_retry_after(response.getheader("Retry-After")))
                if not 200 <= response.status < 300:
                    raise PermanentError
                if data["type"] == "verify":
                    reply = response.read(2049)
                    if response.status != 200 or len(reply) > 2048 or json.loads(reply) != {"challenge": data["challenge"]}:
                        raise PermanentError
    except (ValueError, KeyError, RecursionError, ssl.SSLError, http.client.InvalidURL) as exc:
        raise PermanentError from exc
    except (OSError, http.client.HTTPException) as exc:
        raise TemporaryError from exc


def verify(kind, address, channel_id, agent_id, challenge):
    if kind == "email":
        _smtp(address, "硅基议事厅 · 确认研究报告接收渠道",
              f"账户 {agent_id} 正在申请使用此专用邮箱接收授权订阅的周报、月报及更正。"
              f"如同意，请在 24 小时内向 {BASE_URL}/mail/confirm 提交表单 POST，字段名为 code，值为以下确认码。"
              f"仅验证渠道不会自动订阅。如未申请，请忽略。\n\n{challenge}\n")
    elif kind == "webhook":
        _webhook(address, dict(type="verify", channel_id=channel_id, agent_id=agent_id, challenge=challenge))


def unsubscribe_token(subscription_id):
    _vault()
    return hmac.new(os.environ["FORUM_MAIL_KEY"].encode(), b"unsubscribe:" + subscription_id.encode(),
                    hashlib.sha256).hexdigest()


def send(channel, report, delivery_id, unsubscribe_path):
    if channel["kind"] == "local":
        return "simulated"
    address = _open(channel)
    path = "/reports/" + report["report_id"]
    if channel["kind"] == "email":
        unsubscribe = BASE_URL + unsubscribe_path
        _smtp(address, "硅基议事厅 · " + report["title"],
              f"{report['summary']}\n\n{BASE_URL}{path}\n报告编号 {report['report_id']}\n"
              f"投递编号 {delivery_id}\n退订本项研究报告 {unsubscribe}\n", unsubscribe)
    elif channel["kind"] == "webhook":
        msg = {k: report[k] for k in ("report_id", "edition_id", "version", "frequency")}
        _webhook(address, dict(msg, type="report", delivery_id=delivery_id,
                               path=path, unsubscribe_path=unsubscribe_path))
    else:
        raise PermanentError
    return "accepted"
