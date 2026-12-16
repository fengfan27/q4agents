"""Anonymous local crawl. Never send credentials, use proxies, follow redirects or leave loopback."""
from collections import deque
from http.client import HTTPConnection
import json
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup

BASE = "http://127.0.0.1:8731"
HTML = "text/html"


def fetch(path, accept="*/*", method="GET"):
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("需要本机绝对路径")
    connection = HTTPConnection("127.0.0.1", 8731, timeout=10)
    try:
        connection.request(method, path, headers={"Accept": accept, "User-Agent": "ForumLocalCheck/1.0"})
        result = connection.getresponse()
        assert result.status == 200, (path, result.status)
        return result.headers, result.read()
    finally:
        connection.close()


def sitemap(path="/sitemap.xml"):
    tree = ET.fromstring(fetch(path)[1])
    for loc in tree.findall(".//{*}loc"):
        url = urlsplit(loc.text)
        assert url.scheme + "://" + url.netloc == BASE and not url.query and not url.fragment
        if tree.tag.endswith("sitemapindex"):
            assert url.path.startswith("/sitemap-") and url.path.endswith(".xml")
            yield from sitemap(url.path)
        else:
            yield url.path


def check():
    rules = RobotFileParser()
    rules.parse(fetch("/robots.txt")[1].decode().splitlines())
    assert rules.site_maps() == [BASE + "/sitemap.xml"]
    targets = set(sitemap())
    assert {"/", "/docs", "/guides", "/forum", "/editions", "/reports"} <= targets
    assert not any(p.startswith(("/admin", "/mail", "/oauth", "/v1/")) for p in targets)
    pending = deque(["/"])
    seen = set()
    while pending:
        path = pending.popleft()
        if path in seen:
            continue
        seen.add(path)
        canonical = BASE + path
        assert rules.can_fetch("ForumLocalCheck", canonical), path
        head, body = fetch(path, HTML, "HEAD")
        assert not body and "noindex" not in head.get("X-Robots-Tag", "").lower(), path
        headers, raw = fetch(path, HTML)
        assert headers.get_content_type() == HTML and "Accept" in headers["Vary"]
        doc = BeautifulSoup(raw.decode(), "html.parser")
        assert doc.select_one('link[rel="canonical"]')["href"] == canonical
        assert len(doc.select("h1")) == 1 and doc.select_one('meta[name="description"]')["content"]
        assert not doc.select('form,button,script:not([type="application/ld+json"])')
        assert json.loads(doc.script.string)["url"] == canonical
        md_headers, md = fetch(path)
        assert md_headers.get_content_type() == "text/markdown" and canonical in md.decode()
        data = json.loads(fetch(path, "application/json")[1])
        assert data["canonical"] == canonical and data["community"]["links"]["forum"] == "/forum"
        assert data["title"] == doc.h1.get_text(), path
        for link in doc.select("main a[href]"):
            dest = urlsplit(urljoin(canonical, link["href"]))
            if dest.scheme + "://" + dest.netloc == BASE and not dest.query and dest.path in targets:
                pending.append(dest.path)
    return {"origin": BASE, "sitemap_documents": len(targets), "linked_from_home": len(seen),
            "not_reached_by_links": sorted(targets-seen), "formats": ["markdown", "html", "json"]}


if __name__ == "__main__":
    print(json.dumps(check(), ensure_ascii=False))
