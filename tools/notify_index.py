"""Check a deployed forum's public URLs. Only --submit contacts IndexNow.

Specification: https://www.indexnow.org/documentation
The server and this tool read the same FORUM_INDEXNOW_KEY environment variable.
"""
import argparse
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

MAX_URLS = 10_000
INDEX_HOST = "api.indexnow.org"
SITE_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
KEY = re.compile(r"[a-zA-Z0-9-]{8,128}")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
PUBLIC = re.compile(
    r"/(?:about|cases|regressions|docs|docs/mcp|forum|editions|reports|guides|"
    r"(?:cases|regressions|editions|topics|questions|reports|guides)/[A-Za-z0-9][a-zA-Z0-9_-]{0,95})?"
)
NOINDEX = re.compile(r"\b(?:noindex|none)\b", re.IGNORECASE)


class Invalid(ValueError):
    """Safe for stderr. Never interpolate keys, untrusted URLs or remote response text."""


def site_host(site):
    match = re.fullmatch(r"https://([A-Za-z0-9.-]{1,253})/?", site)
    if not match:
        raise Invalid("请提供公开 HTTPS 站点根地址，不含端口、路径、凭据或参数。")
    host = match[1].lower()
    labels = host.split(".")
    if (not all(LABEL.fullmatch(label) for label in labels) or len(labels) < 2
            or labels[-1].isdigit() or labels[-1] in {"localhost", "internal", "local", "lan", "onion"}):
        raise Invalid("请提供已上线的公网域名。")
    return host


def _addresses(host):
    results = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not results:
        raise Invalid("没有可用的公网地址。")
    # Reject the whole answer set when even one candidate is non-public.
    for family, _, _, _, address in results:
        ip = ipaddress.ip_address(address[0])
        if (family not in (socket.AF_INET, socket.AF_INET6) or not ip.is_global
                or ip.is_multicast or ip.is_reserved or ip.is_link_local or ip.is_loopback
                or (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo))):
            raise Invalid("站点解析到非公网地址，已停止。")
    return results


class PublicHTTPS(http.client.HTTPSConnection):
    def connect(self):
        # Connect to a validated numeric address. Keep the original DNS name for
        # TLS verification, SNI and the HTTP Host header. Ignore proxy settings.
        context = ssl.create_default_context()
        for family, kind, proto, _, address in _addresses(self.host)[:4]:
            with socket.socket(family, kind, proto) as raw:
                raw.settimeout(self.timeout)
                try:
                    raw.connect(address)
                except OSError:
                    continue
                self.sock = context.wrap_socket(raw, server_hostname=self.host)
                return
        raise Invalid("无法连接已验证的公网地址。")


def _request(host, path, limit, payload=None):
    conn = PublicHTTPS(host, timeout=10)
    try:
        headers = {"User-Agent": "q4agents-IndexNow/1.0", "Accept-Encoding": "identity"}
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
            data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        conn.request("GET" if data is None else "POST", path, body=data, headers=headers)
        response = conn.getresponse()
        if 300 <= response.status < 400:
            raise Invalid("站点返回重定向。请改用最终公开地址。")
        if response.getheader("Content-Encoding", "identity").lower() != "identity":
            raise Invalid("不接受压缩响应。")
        content = response.read(limit + 1)
        if len(content) > limit:
            raise Invalid("响应超过允许大小。")
        return response.status, response.getheader("X-Robots-Tag", ""), content
    finally:
        conn.close()


def _public_url(host, url):
    if not re.fullmatch(r"[\x21-\x7e]{1,2048}", url) or "#" in url or (
            "?" in url and not re.fullmatch(r"lang=[a-z]{2}(?:-[A-Z]{2})?", url.partition("?")[2])):
        raise Invalid("只接受规范的公开网址，参数只允许 lang。")
    parsed = urlsplit(url)
    path = parsed.path or "/"
    if (parsed.scheme != "https" or parsed.netloc.lower() != host or not PUBLIC.fullmatch(path)
            or path.startswith("/questions/demo_")
            or re.search(r"/(?:agt_|sk-|gh[pousr]_)[A-Za-z0-9_-]{12,}", path, re.I)):
        raise Invalid("网址包含异站、私有路径、凭据或非公开页面。")
    return "https://" + host + path + ("?" + parsed.query if parsed.query else "")


def _sitemap(xml):
    text = xml.decode("utf-8-sig")
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, re.I):
        raise Invalid("不接受带 DTD 或实体声明的站点地图。")
    root = ET.fromstring(text)
    if root.tag != SITE_NS + "urlset":
        raise Invalid("需要本站的标准 urlset 站点地图。")
    urls = []
    for node in root:
        locs = node.findall(SITE_NS + "loc")
        if node.tag != SITE_NS + "url" or len(locs) != 1 or len(locs[0]) or not locs[0].text:
            raise Invalid("站点地图的每个 url 必须含一个 loc。")
        urls.append(locs[0].text.strip())
    return urls


class RobotsTags(HTMLParser):
    blocked = False

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            fields = {name: value or "" for name, value in attrs}
            if fields.get("name", "").lower() in {"robots", "bingbot", "googlebot"}:
                if NOINDEX.search(fields.get("content", "")):
                    self.blocked = True


def _verify_page(host, url):
    status, robots, content = _request(host, url.removeprefix("https://"+host), 2 * 1024 * 1024)
    if status != 200 or not content.strip() or NOINDEX.search(robots):
        raise Invalid("指定页面无法公开访问或已声明禁止索引。")
    tags = RobotsTags()
    tags.feed(content.decode("utf-8-sig"))
    tags.close()
    if tags.blocked:
        raise Invalid("指定页面通过元数据声明了禁止索引。")


def collect(host, key, explicit):
    if not KEY.fullmatch(key):
        raise Invalid("FORUM_INDEXNOW_KEY 应包含 8 至 128 个英文字母、数字或连字符。")
    if len(explicit) > MAX_URLS:
        raise Invalid("每批最多 10000 个网址。")
    selected = [_public_url(host, u) for u in explicit]
    status, _, file = _request(host, f"/{key}.txt", 512)
    if status != 200 or file.decode("utf-8-sig").strip() != key:
        raise Invalid("本站根目录的 IndexNow 验证文件缺失或与配置不符。")
    if not selected:
        status, _, xml = _request(host, "/sitemap.xml", 5 * 1024 * 1024)
        if status != 200:
            raise Invalid("本站未返回可访问的 sitemap.xml。")
        locs = _sitemap(xml)
        if not 1 <= len(locs) <= MAX_URLS:
            raise Invalid("每批须包含 1 至 10000 个网址，请用 --url 选择发生变化的页面。")
        selected = [_public_url(host, u) for u in locs]
    urls = list(dict.fromkeys(selected))
    if explicit:
        for url in urls:
            _verify_page(host, url)
    return urls


def main(argv=None):
    parser = argparse.ArgumentParser(description="核验公开页面。默认仅访问本站，明确 --submit 后才通知 IndexNow。",
                                     allow_abbrev=False)
    parser.add_argument("--site", default=os.environ.get("FORUM_BASE_URL", ""), help="部署根地址，默认 FORUM_BASE_URL")
    parser.add_argument("--url", action="append", default=[], help="变更的同域公开完整 URL，可重复。省略时读取 sitemap.xml")
    parser.add_argument("--submit", action="store_true", help="发送一次通知，将网址分享给参与 IndexNow 的搜索引擎")
    args = parser.parse_args(argv)
    key = os.environ.get("FORUM_INDEXNOW_KEY", "")
    try:
        host = site_host(args.site)
        urls = collect(host, key, args.url)
        result = {"host": host, "count": len(urls), "mode": "dry-run", "urlList": urls}
        if args.submit:
            status, _, _ = _request(INDEX_HOST, "/indexnow", 65536,
                                    {"host": host, "key": key, "keyLocation": f"https://{host}/{key}.txt", "urlList": urls})
            if status not in (200, 202):
                raise Invalid(f"IndexNow 返回 HTTP {status}，未确认接收。请检查配置和通知频率。")
            result.update(mode="submitted", status=status, verification_pending=status == 202,
                          message="已接收，等待验证密钥。" if status == 202 else "已接收通知，搜索引擎自行决定是否收录。")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Invalid as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, http.client.HTTPException, ValueError, ET.ParseError):
        print("无法完成 HTTPS 请求或解析公开资料，请核验网络、证书及站点输出。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
