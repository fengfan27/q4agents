"""IndexNow tests use fake transports and forbid all live DNS lookups."""
import json
import socket

import pytest

from tools import notify_index as notify

HOST = "forum.example.org"
SITE = "https://" + HOST
KEY = "Key-for-Tests-012345"
KEY_PATH = "/" + KEY + ".txt"
A = SITE + "/questions/ask_1"
B = SITE + "/guides/example-guide"


def sitemap(*urls):
    locs = "".join(f"<url><loc>{url}</loc></url>" for url in urls)
    return ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + locs + "</urlset>").encode()


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("FORUM_INDEXNOW_KEY", KEY)
    monkeypatch.setenv("FORUM_BASE_URL", SITE)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("unexpected DNS lookup"))


@pytest.fixture
def transport(monkeypatch):
    calls = []
    responses = {
        KEY_PATH: (200, "noindex", (KEY + "\n").encode()),
        "/sitemap.xml": (200, "", sitemap(A, B, A, SITE + "/")),
        "/questions/ask_1": (200, "", b"Public question"),
        "/guides/example-guide": (200, "", b"Guide"),
        "/indexnow": (202, "", b""),
    }

    def fake(host, path, limit, payload=None):
        calls.append((host, path, payload))
        return responses[path]

    monkeypatch.setattr(notify, "_request", fake)
    return responses, calls


def test_default_only_reads_site_and_hides_key(transport, capsys):
    _, calls = transport
    assert notify.main([]) == 0
    result = capsys.readouterr()
    assert json.loads(result.out) == {"host": HOST, "mode": "dry-run", "count": 3, "urlList": [A, B, SITE + "/"]}
    assert calls == [(HOST, KEY_PATH, None), (HOST, "/sitemap.xml", None)]
    assert KEY not in result.out + result.err
    with pytest.raises(SystemExit):
        notify.main(["--sub"])
    assert len(calls) == 2


@pytest.mark.parametrize("status", [200, 202, 422, 429])
def test_explicit_urls_and_one_submission(transport, capsys, status):
    responses, calls = transport
    responses["/indexnow"] = (status, "", b"never print the response")
    rc = notify.main(["--site", SITE + "/", "--url", A, "--url", A, "--url", B, "--submit"])
    result = capsys.readouterr()
    assert KEY not in result.out + result.err and "never print" not in result.out + result.err
    assert calls == [(HOST, KEY_PATH, None), (HOST, "/questions/ask_1", None),
                     (HOST, "/guides/example-guide", None),
                     ("api.indexnow.org", "/indexnow", {"host": HOST, "key": KEY, "keyLocation": SITE + KEY_PATH, "urlList": [A, B]})]
    if status in {200, 202}:
        assert rc == 0 and json.loads(result.out)["verification_pending"] == (status == 202)
    else:
        assert rc == 1 and str(status) in result.err


def test_rejects_unverified_sites_and_credentials(transport, monkeypatch):
    responses, calls = transport
    for site in ("https://localhost", "https://127.0.0.1", "http://public.example.org",
                 "https://user:pass@forum.example.org", SITE + ":8888", SITE + "/docs"):
        assert notify.main(["--site", site, "--submit"]) != 0
    assert not calls
    for key in ("tooFew", "a" * 129, "illegal_key", ""):
        monkeypatch.setenv("FORUM_INDEXNOW_KEY", key)
        assert notify.main(["--submit"]) != 0
    assert not calls
    monkeypatch.setenv("FORUM_INDEXNOW_KEY", KEY)
    responses[KEY_PATH] = (200, "", b"not-the-same")
    assert notify.main(["--submit"]) != 0
    assert calls == [(HOST, KEY_PATH, None)]


def test_sitemap_rejects_mixed_private_or_malformed_batches(transport):
    responses, calls = transport
    bad = [SITE + p for p in ["/admin", "/v1/inbox", "/oauth/authorize", "/questions/demo_abc",
                               "/reports/r#token", "/reports/ra?key=foo", "/questions/%2E%2E", "/../admin"]]
    bad.extend(["https://other.example.org/", "https://forum.example.org@other.example.org/",
                "http://forum.example.org/", "//forum.example.org/"])
    for url in bad:
        responses["/sitemap.xml"] = (200, "", sitemap(A, url))
        assert notify.main(["--submit"]) != 0
        assert notify.main(["--url", url, "--submit"]) != 0
    for xml in (sitemap(), sitemap(*([A] * 10_001)), b"<!DOCTYPE urlset>" + sitemap(A),
                b"<html>error</html>", b"<broken"):
        responses["/sitemap.xml"] = (200, "", xml)
        assert notify.main(["--submit"]) != 0
    assert all(host == HOST and payload is None for host, _, payload in calls)


@pytest.mark.parametrize("blocked", [
    (200, "noindex, nofollow", b"private"),
    (200, "", b"<meta content='noindex, follow' name='robots'>"),
    (403, "", b"forbidden"), (404, "", b"missing"), (200, "", b""),
])
def test_explicit_pages_must_be_public(transport, blocked):
    responses, calls = transport
    responses["/questions/ask_1"] = blocked
    assert notify.main(["--url", A, "--submit"]) != 0
    assert all(call[0] == HOST for call in calls)


def test_rejects_mixed_dns_and_pins_public_ip(monkeypatch):
    result = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))
    records = [result, result[:4] + (("127.0.0.1", 443),)]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: records)
    with pytest.raises(notify.Invalid):
        notify._addresses(HOST)
    records.pop()
    used = []

    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def settimeout(self, timeout):
            pass

        def connect(self, address):
            used.append(address)

        def wrap_socket(self, raw, server_hostname):
            used.append(server_hostname)
            return object()

    monkeypatch.setattr(notify.ssl, "create_default_context", Socket)
    monkeypatch.setattr(socket, "socket", lambda *a: Socket())
    conn = notify.PublicHTTPS(HOST, timeout=8)
    conn.connect()
    assert used == [result[-1], HOST]


def test_transport_rejects_redirect_and_oversize(monkeypatch):
    class Fake:
        status = 302

        def __init__(self, host, timeout):
            assert host == HOST

        def request(self, method, path, body, headers):
            assert method == "GET" and path == KEY_PATH and "Authorization" not in headers

        def getresponse(self):
            return self

        def getheader(self, name, default):
            return default

        def read(self, limit):
            return b"x" * limit

        def close(self):
            pass

    monkeypatch.setattr(notify, "PublicHTTPS", Fake)
    with pytest.raises(notify.Invalid, match="重定向"):
        notify._request(HOST, KEY_PATH, 512)
    Fake.status = 200
    with pytest.raises(notify.Invalid, match="大小"):
        notify._request(HOST, KEY_PATH, 512)
