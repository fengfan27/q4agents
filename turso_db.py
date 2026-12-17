"""Transaction-scoped SQLite access over Turso's SQL HTTP pipeline."""
from contextlib import contextmanager, suppress
from functools import lru_cache
import logging
import os
import sqlite3
from urllib.parse import urlsplit

import httpx


class DatabaseError(Exception):
    """Remote storage is unavailable or rejected a statement."""


@lru_cache(maxsize=1)
def _client():
    return httpx.Client(timeout=8, headers={"Authorization": "Bearer " + os.environ["TURSO_AUTH_TOKEN"]})


def _endpoint(url):
    parsed = urlsplit(url)
    if (parsed.scheme not in ("https", "libsql") or not parsed.hostname
            or not parsed.hostname.endswith(".turso.io") or parsed.username or parsed.port not in (None, 443)):
        raise DatabaseError("Unexpected Turso endpoint")
    return f"https://{parsed.hostname}/v2/pipeline"


def _encode(value):
    if value is None:
        return {"type": "null"}
    if isinstance(value, int):
        return {"type": "integer", "value": str(int(value))}
    if isinstance(value, float):
        return {"type": "float", "value": value}
    if isinstance(value, str):
        return {"type": "text", "value": value}
    raise TypeError("Unsupported SQL parameter")


def _decode(cell):
    if cell["type"] == "integer":
        return int(cell["value"])
    return cell.get("value")


def _statement(sql, params=()):
    stmt = {"sql": sql}
    if isinstance(params, dict):
        stmt["named_args"] = [{"name": k, "value": _encode(v)} for k, v in params.items()]
    elif params:
        stmt["args"] = [_encode(v) for v in params]
    return {"type": "execute", "stmt": stmt}


class Row(tuple):
    """Support positional iteration, name lookups and dict(row), as with sqlite3.Row."""
    def keys(self):
        return self.columns.keys()

    def __getitem__(self, key):
        return super().__getitem__(self.columns[key] if isinstance(key, str) else key)


class Cursor:
    def __init__(self, result):
        self.columns = {col["name"]: i for i, col in enumerate(result["cols"])}
        self.rows = iter(result["rows"])
        self.rowcount = result["affected_row_count"]

    def __iter__(self):
        return self

    def __next__(self):
        row = Row(map(_decode, next(self.rows)))
        row.columns = self.columns
        return row

    def fetchone(self):
        return next(self, None)

    def fetchall(self):
        return list(self)


class Connection:
    def __init__(self):
        self.url = _endpoint(os.environ["TURSO_DATABASE_URL"])
        self.baton = None

    def pipeline(self, requests, *, close=False, timeout=8):
        # A baton pins subsequent calls to the very same transaction. Never
        # replay a write after an ambiguous network failure.
        data = {"requests": requests}
        if self.baton:
            data["baton"] = self.baton
        if close:
            requests.append({"type": "close"})
        try:
            response = _client().post(self.url, json=data, timeout=timeout)
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise DatabaseError(type(exc).__name__) from None
        self.baton = payload.get("baton")
        if not close and not self.baton:
            raise DatabaseError("Turso connection closed early")
        if payload.get("base_url"):
            self.url = _endpoint(payload["base_url"])
        results = payload["results"]
        if len(results) != len(requests):
            raise DatabaseError("Incomplete pipeline response")
        for item in results:
            if item["type"] != "ok":
                # Never log bound parameters, SQL error text or connection strings.
                code = item.get("error", {}).get("code", "statement_error")
                raise DatabaseError(code)
        return results

    def execute(self, sql, parameters=()):
        result = self.pipeline([_statement(sql, parameters)])[0]
        return Cursor(result["response"]["result"])

    def executemany(self, sql, rows):
        statements = [_statement(sql, params) for params in rows]
        for index in range(0, len(statements), 50):
            self.pipeline(statements[index:index+50])

    def schema(self, script):
        # Trigger bodies contain semicolons. Let SQLite identify full statements.
        statements, current = [], ""
        for line in script.splitlines(keepends=True):
            current += line
            if sqlite3.complete_statement(current):
                statements.append(_statement(current))
                current = ""
        if current.strip():
            raise ValueError("Incomplete database schema")
        self.pipeline(statements)


@contextmanager
def transaction(write):
    db = Connection()
    try:
        db.pipeline([_statement("PRAGMA foreign_keys=ON"),
                     _statement("BEGIN IMMEDIATE" if write else "BEGIN")])
        yield db
        db.pipeline([_statement("COMMIT")], close=True)
    except BaseException as exc:
        if isinstance(exc, DatabaseError):
            logging.getLogger(__name__).warning("Turso: %s", exc)
        if db.baton:
            with suppress(DatabaseError):
                db.pipeline([_statement("ROLLBACK")], close=True)
        raise


def write_metrics(statements):
    """One bounded, non-retried pipeline after the forum transaction has closed."""
    Connection().pipeline([_statement(sql,args) for sql,args in statements],close=True,timeout=2)
