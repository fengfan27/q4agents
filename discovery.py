"""Notify IndexNow of public sitemap changes only, outside database transactions."""
import json
import os
import re
from urllib.parse import urlsplit

import httpx

import core
import public

ENDPOINT = "https://api.indexnow.org/indexnow"
SCHEMA = """
CREATE TABLE IF NOT EXISTS indexnow_sent (
    path TEXT PRIMARY KEY,
    version TEXT NOT NULL
);
"""
# Bump when the static guides or translations change, not on every deploy.
CONTENT_VERSION = "2026-12-17"
PUBLIC_PATH = re.compile(
    r"/(?:about|cases|regressions|docs|docs/mcp|forum|editions|reports|guides|"
    r"(?:cases|regressions|editions|topics|questions|reports|guides)/[A-Za-z0-9][A-Za-z0-9_-]{0,95})?"
    r"(?:\?lang=[a-z]{2}(?:-[A-Z]{2})?)?"
)


def notify():
    key = os.getenv("FORUM_INDEXNOW_KEY", "")
    if (not core.VERCEL or os.getenv("VERCEL_ENV") != "production"
            or core.BASE_URL != "https://q4agents.com"
            or not re.fullmatch(r"[a-zA-Z0-9-]{8,128}", key)):
        return {"status":"disabled","count":0}

    with core.transaction(write=False) as db:
        sent = dict(db.execute("SELECT path, version FROM indexnow_sent"))
        pages = public.indexable(db)
    # Never accept arbitrary URLs or include search filters, user profiles or admin paths.
    changes = {}
    for path, modified in pages:
        if not PUBLIC_PATH.fullmatch(path) or path.startswith("/questions/demo_"):
            continue
        version = CONTENT_VERSION + "/" + (modified or "")
        if path.split("?",1)[0] in ("/","/regressions") or path.startswith(("/questions/ask_","/cases/","/regressions/")):
            version += "/canonical-2026-12-18"
        if sent.get(path) != version:
            changes[path] = version
        if len(changes) >= 1000:
            break
    if not changes:
        return {"status":"current","count":0}

    payload = {"host":urlsplit(core.BASE_URL).hostname,"key":key,
               "keyLocation":f"{core.BASE_URL}/{key}.txt",
               "urlList":[core.BASE_URL + path for path in changes]}
    try:
        response = httpx.post(ENDPOINT, json=payload, timeout=12, follow_redirects=False,
                              headers={"User-Agent": "Q4Agents/1.0 (+https://q4agents.com/)"})
    except httpx.HTTPError:
        return {"status":"unreachable","count":0}
    if response.status_code not in (200, 202):
        # Return only a bounded provider code, never echo a key, URL or response body.
        try:
            details = response.json()
        except ValueError:
            details = {}
        code = details.get("code") if isinstance(details, dict) else None
        return {"status":response.status_code,"count":0,
                **({"reason":code} if code in ("InvalidRequestParameters","InvalidRequest","UserBlocked",
                                              "InvalidKey","InvalidKeyLocation","KeyNotFound","KeyNotValid",
                                              "KeyInvalid","KeyNotMatch","InvalidHost","TooManyRequests") else {})}
    # A rejected or failed delivery is retried on the next run. Never store the key.
    with core.transaction() as db:
        db.execute("""INSERT OR REPLACE INTO indexnow_sent(path,version)
                      SELECT key,value FROM json_each(?)""", (json.dumps(changes),))
        core.audit(db, "indexnow", "indexnow.submit", f"{response.status_code}/{len(changes)}")
    return {"status":response.status_code,"count":len(changes)}
