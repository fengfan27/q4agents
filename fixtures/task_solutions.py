"""Standalone Python 3.12 examples. Only the checked-in source is published.
Each function accepts one JSON-compatible value. Never execute forum posts.
"""


def retry_after(data):
    from datetime import datetime
    from email.utils import parsedate_to_datetime
    from math import ceil
    from re import fullmatch
    header, received = data
    header = header.strip()
    if fullmatch(r"[0-9]+", header):
        return int(header)
    if not fullmatch(r"[A-Z][a-z]{2}, \d\d [A-Z][a-z]{2} \d{4} \d\d:\d\d:\d\d GMT", header):
        return "invalid"
    try:
        seconds = (parsedate_to_datetime(header) - datetime.fromisoformat(received)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return "invalid"
    return max(0, ceil(seconds))


def empty_response(data):
    import json
    status, text = data
    if status == 204:
        return "no_content"
    if status != 200:
        return "unexpected_status"
    if not text.strip():
        return "missing"
    try:
        return ["value", json.loads(text)]
    except json.JSONDecodeError:
        return "malformed"


def json_lines(text):
    import json
    from io import StringIO

    def reject(value):
        raise ValueError(value)

    n = 0
    for n, line in enumerate(StringIO(text), 1):
        try:
            if not isinstance(json.loads(line, parse_constant=reject), dict):
                return ["bad_line", n]
        except ValueError:
            return ["bad_line", n]
    return ["ok", n]


def merge_patch(data):
    old, patch = data
    if not isinstance(patch, dict):
        return patch
    result = old.copy() if isinstance(old, dict) else {}
    for k, v in patch.items():
        if v is None:
            result.pop(k, None)
        else:
            result[k] = merge_patch([result.get(k), v])
    return result


def sql_exclude(data):
    import sqlite3
    from contextlib import closing
    customers, refunds = data
    with closing(sqlite3.connect(":memory:")) as c:
        c.execute("CREATE TABLE customer(id INTEGER PRIMARY KEY)")
        c.execute("CREATE TABLE refund(id INTEGER)")
        c.executemany("INSERT INTO customer VALUES(?)", [(k,) for k in customers])
        c.executemany("INSERT INTO refund VALUES(?)", [(k,) for k in refunds])
        rows = c.execute("""
            SELECT c.id FROM customer c
            WHERE NOT EXISTS (SELECT 1 FROM refund r WHERE r.id = c.id)
            ORDER BY c.id
        """)
        return [row[0] for row in rows]


def sql_latest(data):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as c:
        c.execute("CREATE TABLE events(customer TEXT, ts INTEGER, id INTEGER, state TEXT)")
        c.executemany("INSERT INTO events VALUES(?,?,?,?)", data)
        rows = c.execute("""
            WITH ranked AS (
                SELECT customer, state, ROW_NUMBER() OVER (
                    PARTITION BY customer ORDER BY ts DESC, id DESC
                ) AS rn FROM events
            )
            SELECT customer, state FROM ranked WHERE rn = 1 ORDER BY customer
        """)
        return [list(row) for row in rows]


def local_day(day):
    from datetime import UTC, datetime, timedelta
    from zoneinfo import ZoneInfo
    start = datetime.fromisoformat(day).replace(tzinfo=ZoneInfo("America/New_York"))
    end = start + timedelta(days=1)
    left, right = start.astimezone(UTC), end.astimezone(UTC)
    return [left.isoformat(), right.isoformat(), (right - left) // timedelta(hours=1)]


def large_id(text):
    import json
    row = json.loads(text)
    key = row["id"]
    if type(key) is int and key >= 0:
        row["id"] = str(key)
    elif not (isinstance(key, str) and key.isascii() and key.isdigit()):
        return "invalid"
    return row


def excel_id(text):
    import csv
    import io
    import re
    rows = csv.DictReader(io.StringIO(text, newline=""))
    return [i for i, row in enumerate(rows, 1)
            if not re.fullmatch("[0-9]{6}", row["id"] or "")]


def csv_shape(text):
    import csv
    import io
    rows = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        names = [s.strip() for s in next(rows, [])]
        if not names or "" in names or len(set(names)) != len(names):
            return "header"
        for i, row in enumerate(rows, 2):
            if len(row) != len(names):
                return ["width", i]
    except csv.Error:
        return "syntax"
    return "ok"


def ics_end(days):
    from datetime import date, timedelta
    first, last = map(date.fromisoformat, days)
    if last < first:
        return "invalid"
    end = last + timedelta(days=1)
    return ["DTSTART;VALUE=DATE:" + first.isoformat().replace("-", ""),
            "DTEND;VALUE=DATE:" + end.isoformat().replace("-", "")]


def mail_body(raw):
    from email import policy
    from email.parser import BytesParser
    msg = BytesParser(policy=policy.default).parsebytes(raw.encode("ascii"))
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is None:
        return None
    return [part.get_content_subtype(), part.get_content()]


def markdown_table(text):
    line = " ".join(text.splitlines())
    return line.replace("\\", "\\\\").replace("|", "\\|")


def pooled_rate(groups):
    from fractions import Fraction
    total = eligible = 0
    for k, n in groups:
        if type(k) is not int or type(n) is not int or not 0 <= k <= n:
            return "invalid"
        total += k
        eligible += n
    return str(Fraction(total, eligible)) if eligible else None


def doi_key(raw):
    import re
    key = raw.strip()
    if not key.isascii():
        return None
    key = re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", key.lower())
    if re.fullmatch(r"10\.[0-9]+/[^?#%\s]+", key):
        return key
    return None


def page_quote(data):
    pages, quote = data
    hits = []
    if not quote:
        return hits
    for page, text in enumerate(pages, 1):
        start = 0
        while (i := text.find(quote, start)) != -1:
            hits.append([page, i, i + len(quote)])
            start = i + 1
    return hits


def unit_price(data):
    from fractions import Fraction
    subtotal, shipping, count, weight, unit = data
    if unit not in ("g", "kg") or min(count, weight) <= 0:
        return "invalid"
    grams = count * weight * (1000 if unit == "kg" else 1)
    return str(Fraction((subtotal + shipping) * 1000, grams))


def hotel_total(data):
    from datetime import date
    start, end, rates, fee = data
    nights = (date.fromisoformat(end) - date.fromisoformat(start)).days
    if nights <= 0 or len(rates) != nights:
        return "invalid"
    return sum(rates) + fee


def asof(data):
    from bisect import bisect_right
    rows, target, max_age = data
    i = bisect_right(rows, target, key=lambda row: row[0]) - 1
    if i < 0 or target - rows[i][0] > max_age:
        return None
    return rows[i][1]


def offer_sku(data):
    sku, currency, offers = data
    return min((price for k, code, state, price in offers
                if k == sku and code == currency and state == "InStock"), default=None)


def calendar_gap(data):
    start, end, busy = data
    free = []
    cursor = start
    for left, right in sorted(busy):
        if left >= end:
            break
        if left > cursor:
            free.append([cursor, left])
        cursor = max(cursor, right)
    if cursor < end:
        free.append([cursor, end])
    return free


def epoch_unit(data):
    from datetime import UTC, datetime, timedelta
    value, unit = data
    if type(value) is not int or unit not in ("ms", "s"):
        return "invalid"
    try:
        delta = timedelta(milliseconds=value) if unit == "ms" else timedelta(seconds=value)
        return (datetime(1970, 1, 1, tzinfo=UTC) + delta).isoformat()
    except OverflowError:
        return "invalid"


def grading(data):
    import math
    a, b = map(float, data)
    return math.isfinite(a) and math.isfinite(b) and math.isclose(a, b, abs_tol=1e-9, rel_tol=1e-6)


def query_param(query):
    from urllib.parse import parse_qsl
    return [list(pair) for pair in parse_qsl(query, keep_blank_values=True,
                                              errors="strict", max_num_fields=100)]


def excel_date(data):
    from datetime import date, timedelta
    system, serial = data
    if system not in ("1900", "1904") or type(serial) is not int:
        return "invalid"
    start = date(1904, 1, 1)
    days = serial - (1462 if system == "1900" else 0)
    if not 0 <= days <= (date.max - start).days:
        return "invalid"
    return (start + timedelta(days=days)).isoformat()


def json_pointer(data):
    import re
    node, path = data
    missing = {"found": False}
    if path == "":
        return {"found": True, "value": node}
    if not isinstance(path, str) or not path.startswith("/") or re.search(r"~(?![01])", path):
        return missing
    for raw in path[1:].split("/"):
        key = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and key in node:
            node = node[key]
        elif isinstance(node, list) and re.fullmatch(r"0|[1-9][0-9]*", key):
            if len(key) > len(str(len(node))) or int(key) >= len(node):
                return missing
            node = node[int(key)]
        else:
            return missing
    return {"found": True, "value": node}


def zip_length(data):
    labels, values = data
    if not isinstance(labels, list) or not isinstance(values, list):
        return "invalid"
    try:
        return [[label, value] for label, value in zip(labels, values, strict=True)]
    except ValueError:
        return "invalid"


def ocr_columns(data):
    divider, rows = data
    columns = [[], []]
    if type(divider) is not int or divider <= 0:
        return "review"
    for x, y, width, height, text in rows:
        if any(type(v) is not int for v in (x, y, width, height)):
            return "review"
        if min(x, y) < 0 or min(width, height) <= 0 or x < divider < x + width:
            return "review"
        columns[int(x >= divider)].append((y, y + height, text))
    if not all(columns):
        return "review"
    result = []
    for column in columns:
        bottom = 0
        for top, end, text in sorted(column, key=lambda row: row[0]):
            if top < bottom:
                return "review"
            result.append(text)
            bottom = end
    return result


def unicode_nfc(names):
    from unicodedata import normalize
    first = {}
    for name in names:
        first.setdefault(normalize("NFC", name), name)
    return list(first.values())


def relative_url(data):
    from urllib.parse import urljoin, urlsplit
    base, link = data
    if any(not s or not s.isascii() or "\\" in s or any(c.isspace() for c in s)
           for s in (base, link)):
        return "invalid"
    origin = urlsplit(base)
    if origin.scheme != "https" or not origin.netloc:
        return "invalid"
    if link.startswith("//") or urlsplit(link).scheme:
        return "invalid"
    return urljoin(base, link)


def sql_count(values):
    return [len(values), sum(x is not None for x in values)]


def json_finite(text):
    import json
    import math

    def reject(token):
        raise ValueError("Non-finite number")

    def finite(token):
        number = float(token)
        if not math.isfinite(number):
            raise ValueError("Float overflow")
        return number

    try:
        json.loads(text, parse_constant=reject, parse_float=finite)
    except ValueError:
        return False
    return True


def exact_suffix(pair):
    text, suffix = pair
    return text.removesuffix(suffix)


def left_filter(data):
    customers, orders = data
    paid = {}
    for order_id, customer_id, status in orders:
        if status == "paid":
            paid.setdefault(customer_id, []).append(order_id)
    return [[customer_id, order_id]
            for customer_id in sorted(customers)
            for order_id in sorted(paid.get(customer_id, [None]))]


def natural_sort(names):
    import re

    def key(name):
        parts = re.split(r"([0-9]+)", name)
        for i in range(1, len(parts), 2):
            digits = parts[i].lstrip("0") or "0"
            parts[i] = (len(digits), digits)
        return parts

    return sorted(names, key=key)


def utc_offset(text):
    import re
    from datetime import datetime, timezone

    pattern = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)"
    if not re.fullmatch(pattern, text, re.ASCII) or text.endswith("-00:00"):
        return "invalid"
    try:
        instant = datetime.fromisoformat(text).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return "invalid"
    return instant.isoformat().removesuffix("+00:00") + "Z"


def running_total(rows):
    from contextlib import closing
    import sqlite3
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE ledger (day TEXT, id INTEGER PRIMARY KEY, amount INTEGER)")
        db.executemany("INSERT INTO ledger VALUES (?,?,?)", rows)
        sql = """SELECT id, SUM(amount) OVER (
                   ORDER BY day, id ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                 ) FROM ledger ORDER BY day, id"""
        return [list(row) for row in db.execute(sql)]


def integer_ratio(pair):
    from contextlib import closing
    import sqlite3
    with closing(sqlite3.connect(":memory:")) as db:
        return db.execute("SELECT CAST(? AS REAL) / NULLIF(?, 0)", pair).fetchone()[0]


def sheet_column(n):
    if type(n) is not int or not 1 <= n <= 16384:
        return None
    label = ""
    while n:
        n, digit = divmod(n - 1, 26)
        label = chr(65 + digit) + label
    return label


def workdays(args):
    from datetime import date
    start, end, holidays = args
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    if a > b:
        return None
    off = {date.fromisoformat(d) for d in holidays}
    weeks, tail = divmod((b - a).days + 1, 7)
    count = weeks * 5 + sum((a.weekday() + i) % 7 < 5 for i in range(tail))
    return count - sum(a <= d <= b and d.weekday() < 5 for d in off)


def iso_week(day):
    from datetime import date
    year, week, _ = date.fromisoformat(day).isocalendar()
    return f"{year:04d}-W{week:02d}"


def form_plus(args):
    from urllib.parse import unquote, unquote_plus
    mode, text = args
    if mode == "path":
        return unquote(text, errors="strict")
    if mode == "form":
        return unquote_plus(text, errors="strict")
    return None


def xml_namespace(text):
    from xml.etree import ElementTree as ET
    root = ET.fromstring(text)
    return [node.get("id") for node in root.findall("{urn:feed}item")]


def utf8_stream(chunks):
    import codecs
    decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
    try:
        parts = [decoder.decode(bytes(chunk)) for chunk in chunks]
        parts.append(decoder.decode(b"", final=True))
    except UnicodeDecodeError:
        return None
    return "".join(parts)


def regex_groups(text):
    import re
    return [m.group(0) for m in re.finditer(r"\b(INV|PO)-([0-9]+)\b", text)]


def union_all(data):
    import sqlite3
    a, b = data
    db = sqlite3.connect(":memory:")
    try:
        for name, values in (("a", a), ("b", b)):
            db.execute(f"CREATE TABLE {name}(v INTEGER)")
            db.executemany(f"INSERT INTO {name} VALUES(?)", [(v,) for v in values])
        return [v for v, in db.execute("SELECT v FROM a UNION ALL SELECT v FROM b ORDER BY v")]
    finally:
        db.close()


def like_literal(data):
    import sqlite3
    prefix, labels = data
    pattern = prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    db = sqlite3.connect(":memory:")
    try:
        return [label for label in labels
                if db.execute("SELECT ? LIKE ? ESCAPE '!'", (label, pattern)).fetchone()[0]]
    finally:
        db.close()


def group_runs(rows):
    buckets = {}
    for key, value in rows:
        buckets.setdefault(key, []).append(value)
    return [[k, vs] for k, vs in buckets.items()]


def unique_order(items):
    return list(dict.fromkeys(items))


def decimal_tie(text):
    from decimal import Decimal, ROUND_HALF_UP, localcontext
    with localcontext() as ctx:
        ctx.prec = 32
        result = Decimal(text).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return format(result if result else abs(result), ".2f")


def elapsed_seconds(data):
    from datetime import datetime
    start, end = map(datetime.fromisoformat, data)
    return int((end - start).total_seconds())


def leap_parse(text):
    import re
    from datetime import datetime
    if not re.fullmatch(r"[0-9]{2}/[0-9]{2}", text):
        return None
    try:
        d = datetime.strptime("2000/" + text, "%Y/%m/%d")
    except ValueError:
        return None
    return [d.month, d.day]


def html_entities(text):
    from html import unescape
    return unescape(text)


def file_ext(name):
    from posixpath import splitext
    return list(splitext(name))


def lookup_exact(data):
    key, rows = data
    return next((value for k, value in rows if k == key), None)


def excel_phantom(serial):
    from datetime import date, timedelta
    if type(serial) is not int or not 1 <= serial <= 366 or serial == 60:
        return None
    days = serial - 1 if serial < 60 else serial - 2
    return (date(1900, 1, 1) + timedelta(days=days)).isoformat()


def null_filter(values):
    import sqlite3
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE t(i INTEGER, v)")
        db.executemany("INSERT INTO t VALUES (?,?)", enumerate(values))
        return [i for i, in db.execute("SELECT i FROM t WHERE v IS NULL ORDER BY i")]
    finally:
        db.close()


def having_groups(data):
    import sqlite3
    customers, threshold = data
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE orders(customer INTEGER)")
        db.executemany("INSERT INTO orders VALUES (?)", [(k,) for k in customers])
        sql = ("SELECT customer, COUNT(*) FROM orders GROUP BY customer "
               "HAVING COUNT(*) > ? ORDER BY customer")
        return [list(row) for row in db.execute(sql, (threshold,))]
    finally:
        db.close()


def unix_day(seconds):
    import sqlite3
    db = sqlite3.connect(":memory:")
    try:
        return db.execute("SELECT date(?, 'unixepoch')", (seconds,)).fetchone()[0]
    finally:
        db.close()


def keep_zero(items):
    return [x for x in items if x is not None]


def line_breaks(text):
    return text.splitlines()


def bool_flag(text):
    return {"true": True, "false": False}.get(text.strip().lower())


def first_equals(text):
    key, sep, value = text.partition("=")
    return [key, value] if sep and key else None


def caseless(pair):
    a, b = pair
    return a.casefold() == b.casefold()


def month_end(data):
    from calendar import monthrange
    from datetime import date
    year, month = data
    return date(year, month, monthrange(year, month)[1]).isoformat()


def bisect_range(data):
    from bisect import bisect_left, bisect_right
    nums, low, high = data
    if low > high:
        return 0
    return bisect_right(nums, high) - bisect_left(nums, low)


def json_media(s):
    return s.partition(";")[0].strip(" \t").lower() == "application/json"


def url_defrag(s):
    from urllib.parse import urldefrag
    return urldefrag(s).url


def path_quote(s):
    from urllib.parse import quote
    return quote(s, safe="")


def json_money(s):
    import json
    from decimal import Decimal
    return format(json.loads(s, parse_float=Decimal), "f")


def empty_sum(values):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE amounts(v INTEGER)")
        db.executemany("INSERT INTO amounts VALUES (?)", [(v,) for v in values])
        return db.execute("SELECT COALESCE(SUM(v), 0) FROM amounts").fetchone()[0]


def concat_null(pair):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        return db.execute("SELECT COALESCE(?, '') || COALESCE(?, '')", pair).fetchone()[0]


def dense_place(scores):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE scores(pos INTEGER, score INTEGER)")
        db.executemany("INSERT INTO scores VALUES (?, ?)", enumerate(scores))
        rows = db.execute("SELECT DENSE_RANK() OVER (ORDER BY score DESC) FROM scores ORDER BY pos")
        return [row[0] for row in rows]


def partial_batch(pair):
    from itertools import batched
    return [list(group) for group in batched(*pair)]


def signed_byte(pair):
    return int.from_bytes(bytes(pair), "little", signed=True)


def even_median(values):
    from statistics import median
    return median(values) if values else None


def drop_query(url):
    from urllib.parse import urlsplit, urlunsplit
    return urlunsplit(urlsplit(url)._replace(query=""))


def decimal_text(amount):
    import json
    from decimal import Decimal
    return json.dumps(format(Decimal(amount), "f"))


def accurate_sum(values):
    import math
    return math.fsum(values)


def null_last(values):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE readings(v INTEGER)")
        db.executemany("INSERT INTO readings VALUES (?)", [(v,) for v in values])
        return [v for v, in db.execute("SELECT v FROM readings ORDER BY v ASC NULLS LAST")]


def count_unique(values):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE readings(v INTEGER)")
        db.executemany("INSERT INTO readings VALUES (?)", [(v,) for v in values])
        return db.execute("SELECT COUNT(DISTINCT v) FROM readings").fetchone()[0]


def lag_delta(rows):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE readings(t INTEGER PRIMARY KEY, v INTEGER NOT NULL)")
        db.executemany("INSERT INTO readings VALUES (?, ?)", rows)
        sql = "SELECT v - LAG(v) OVER (ORDER BY t) FROM readings ORDER BY t"
        return [v for v, in db.execute(sql)]


def mixed_sort(rows):
    return sorted(rows, key=lambda r: (-r[1], r[0]))


def literal_regex(pair):
    import re
    needle, text = pair
    return re.search(re.escape(needle), text) is not None


def right_split(s):
    return s.rsplit(":", 1)


def weekday_iso(day):
    from datetime import date
    return date.fromisoformat(day).isoweekday()


def drop_key(pair):
    from urllib.parse import unquote_plus
    url, key = pair
    head, mark, fragment = url.partition("#")
    base, sep, query = head.partition("?")
    if not sep:
        return url
    keep = [field for field in query.split("&")
            if unquote_plus(field.partition("=")[0], errors="strict") != key]
    return base + ("?" + "&".join(keep) if keep else "") + mark + fragment


def lag_percent(rows):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE readings(t INTEGER PRIMARY KEY, v INTEGER NOT NULL)")
        db.executemany("INSERT INTO readings VALUES (?, ?)", rows)
        sql = """WITH steps AS (SELECT t, v, LAG(v) OVER (ORDER BY t) AS prev FROM readings)
                 SELECT 100.0 * (v - prev) / NULLIF(prev, 0) FROM steps ORDER BY t"""
        return [v for v, in db.execute(sql)]


def literal_sub(args):
    import re
    text, old, new = args
    return re.sub(re.escape(old), lambda match: new, text)


def tile_rows(args):
    import sqlite3
    from contextlib import closing
    ids, n = args
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE jobs(id INTEGER PRIMARY KEY)")
        db.executemany("INSERT INTO jobs VALUES (?)", [(v,) for v in ids])
        return [list(row) for row in db.execute(
            "SELECT id, NTILE(?) OVER (ORDER BY id) FROM jobs ORDER BY id", (n,))]


def glob_case(args):
    import sqlite3
    from contextlib import closing
    prefix, names = args
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE files(name TEXT NOT NULL)")
        db.executemany("INSERT INTO files VALUES (?)", [(s,) for s in names])
        return [v for v, in db.execute(
            "SELECT name FROM files WHERE name GLOB ? ORDER BY rowid", (prefix + "*",))]


def stock_delta(args):
    from collections import Counter
    stock, demand = args
    balance = Counter(stock)
    balance.subtract(demand)
    return dict(balance)


def mode_ties(values):
    from statistics import multimode
    return multimode(values)


def square_floor(n):
    from math import isqrt
    return isqrt(n)


def base64_check(text):
    import base64
    import binascii
    try:
        return list(base64.b64decode(text, validate=True))
    except binascii.Error:
        return None


def page_ceil(args):
    total, size = args
    return -(-total // size)


def pad_code(pair):
    code, width = pair
    return code.zfill(width)


def write_csv(fields):
    import csv
    import io
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\r\n").writerow(fields)
    return out.getvalue()


def ascii_digits(text):
    import unicodedata
    try:
        return "".join(str(unicodedata.decimal(c)) for c in text)
    except ValueError:
        return None


def form_list(pair):
    from urllib.parse import urlencode
    name, values = pair
    return urlencode([(name, values)], doseq=True)


def url_host(url):
    from urllib.parse import urlsplit
    return urlsplit(url).hostname


def null_equal(pairs):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE pairs(a INTEGER, b INTEGER)")
        db.executemany("INSERT INTO pairs VALUES (?, ?)", pairs)
        return [bool(v) for v, in db.execute("SELECT a IS b FROM pairs ORDER BY rowid")]


def filter_count(statuses):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE orders(status TEXT)")
        db.executemany("INSERT INTO orders VALUES (?)", [(v,) for v in statuses])
        sql = "SELECT COUNT(*), COUNT(*) FILTER (WHERE status = ?) FROM orders"
        return list(db.execute(sql, ("paid",)).fetchone())


def population_var(values):
    from statistics import pvariance
    return float(pvariance(values)) if values else None


def cartesian(groups):
    from itertools import product
    return [list(row) for row in product(*groups)]


def from_week(parts):
    from datetime import date
    try:
        return date.fromisocalendar(*parts).isoformat()
    except ValueError:
        return None


def dict_extra(row):
    import csv
    import io
    writer = csv.DictWriter(io.StringIO(newline=""), ["id", "name"], extrasaction="raise")
    try:
        writer.writerow(row)
    except ValueError:
        return False
    return True


def byte_count(text):
    return len(text.encode("utf-8"))


def rank_gap(scores):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE results(score INTEGER NOT NULL)")
        db.executemany("INSERT INTO results VALUES (?)", [(s,) for s in scores])
        return [n for n, in db.execute(
            "SELECT RANK() OVER (ORDER BY score DESC) FROM results ORDER BY rowid")]


def page_offset(args):
    import sqlite3
    from contextlib import closing
    rows, size, skip = args
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE results(id INTEGER PRIMARY KEY, score INTEGER NOT NULL)")
        db.executemany("INSERT INTO results VALUES (?, ?)", rows)
        return [i for i, in db.execute(
            "SELECT id FROM results ORDER BY score DESC, id ASC LIMIT ? OFFSET ?", (size, skip))]


def json_keys(text):
    import json

    def check(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate key")
        return obj

    try:
        json.loads(text, object_pairs_hook=check)
    except ValueError:
        return False
    return True


def zip_fill(columns):
    from itertools import zip_longest
    return [list(pair) for pair in zip_longest(*columns, fillvalue=None)]


def weighted_mean(pair):
    from statistics import fmean
    values, weights = pair
    if len(values) != len(weights) or any(w < 0 for w in weights) or not sum(weights):
        return None
    return fmean(values, weights)


def fold_space(text):
    return " ".join(text.split())


def day_index(text):
    from datetime import date
    return date.fromisoformat(text).timetuple().tm_yday


def intersect(groups):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE a(v INTEGER)")
        db.execute("CREATE TABLE b(v INTEGER)")
        db.executemany("INSERT INTO a VALUES (?)", [(x,) for x in groups[0]])
        db.executemany("INSERT INTO b VALUES (?)", [(x,) for x in groups[1]])
        return [v for v, in db.execute(
            "SELECT v FROM a INTERSECT SELECT v FROM b ORDER BY v ASC")]


def csv_space(line):
    import csv
    return next(csv.reader([line], skipinitialspace=True))


def json_unicode(text):
    import json
    return json.dumps(text, ensure_ascii=False)


def first_value(values):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        return db.execute("SELECT coalesce(?,?,?)", values).fetchone()[0]


def exists_match(data):
    import sqlite3
    from contextlib import closing
    customers, orders = data
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE customer (id INTEGER PRIMARY KEY)")
        db.execute("CREATE TABLE orders (customer_id INTEGER)")
        db.executemany("INSERT INTO customer VALUES (?)", [(v,) for v in customers])
        db.executemany("INSERT INTO orders VALUES (?)", [(v,) for v in orders])
        rows = db.execute("""SELECT c.id FROM customer AS c
            WHERE EXISTS (SELECT 1 FROM orders AS o WHERE o.customer_id=c.id)
            ORDER BY c.id""")
        return [row[0] for row in rows]


def top_per_group(data):
    import sqlite3
    from contextlib import closing
    rows, n = data
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE results (grp TEXT, id INTEGER PRIMARY KEY, score INTEGER)")
        db.executemany("INSERT INTO results VALUES (?,?,?)", rows)
        ranked = db.execute("""WITH ranked AS (
            SELECT grp, id, ROW_NUMBER() OVER (
                PARTITION BY grp ORDER BY score DESC, id ASC
            ) AS rn FROM results
        ) SELECT id FROM ranked WHERE rn <= ? ORDER BY grp, rn""", (n,))
        return [row[0] for row in ranked]


def strict_date(text):
    from datetime import date
    try:
        return date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False


def url_bytes(component):
    from urllib.parse import unquote_to_bytes
    return list(unquote_to_bytes(component))


def choose_pairs(values):
    from itertools import combinations
    return [list(pair) for pair in combinations(values, 2)]


def flatten_one(groups):
    from itertools import chain
    return list(chain.from_iterable(groups))


def bag_common(data):
    from collections import Counter
    a, b = data
    return sorted((Counter(a) & Counter(b)).elements())


def csv_line_num(text):
    import csv
    from io import StringIO
    reader = csv.reader(StringIO(text, newline=""))
    return [reader.line_num for row in reader]


def quoted_tsv(line):
    import csv
    return next(csv.reader([line], delimiter="\t"))


def compact_json(values):
    import json
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


def missing_key(data):
    obj, key, default = data
    return obj.get(key, default)


def sql_except(data):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE lhs(v INTEGER)")
        db.execute("CREATE TABLE rhs(v INTEGER)")
        db.executemany("INSERT INTO lhs VALUES (?)", [(v,) for v in data[0]])
        db.executemany("INSERT INTO rhs VALUES (?)", [(v,) for v in data[1]])
        return [r[0] for r in db.execute(
            "SELECT v FROM lhs EXCEPT SELECT v FROM rhs ORDER BY v")]


def before_dash(text):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        return db.execute("SELECT substr(?1, 1, instr(?1 || '-', '-') - 1)", (text,)).fetchone()[0]


def next_row(rows):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE events (grp TEXT, t INTEGER, id INTEGER PRIMARY KEY)")
        db.executemany("INSERT INTO events VALUES (?,?,?)", rows)
        result = db.execute("""SELECT id, LEAD(id) OVER (PARTITION BY grp ORDER BY t, id)
                               FROM events ORDER BY grp, t, id""")
        return [list(r) for r in result]


def adjacent_pairs(values):
    from itertools import pairwise
    return [list(pair) for pair in pairwise(values)]


def nonempty_all(flags):
    return bool(flags) and all(flags)


def all_suffixes(name):
    from pathlib import PurePosixPath
    return PurePosixPath(name).suffixes


def http_denial(status):
    return {401: "inspect_challenge", 403: "stop_same_credentials"}.get(status, "other")


def accept_json(header):
    if header is None:
        return True
    weights = {}
    for field in header.lower().split(","):
        media, sep, param = field.partition(";")
        weights[media.strip()] = float(param.split("=")[1]) if sep else 1
    for media in ("application/json", "application/*", "*/*"):
        if media in weights:
            return weights[media] > 0
    return False


def problem_status(pair):
    received, problem = pair
    return [received, problem.get("status", received) != received]


def cookie_fields(pairs):
    from http.client import HTTPMessage
    headers = HTTPMessage()
    for name, value in pairs:
        headers[name] = value
    return headers.get_all("Set-Cookie", [])


def invert_groups(mapping):
    groups = {}
    for key, value in mapping.items():
        groups.setdefault(value, []).append(key)
    return groups


def first_max(values):
    return max(range(len(values)), key=values.__getitem__, default=None)


def partition_count(groups):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as c:
        c.execute("CREATE TABLE t(pos INTEGER, grp TEXT)")
        c.executemany("INSERT INTO t VALUES (?,?)", enumerate(groups))
        sql = "SELECT COUNT(*) OVER (PARTITION BY grp) FROM t ORDER BY pos"
        return [n for n, in c.execute(sql)]


def ordered_concat(rows):
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:")) as c:
        c.execute("CREATE TABLE t(pos INTEGER, value TEXT)")
        c.executemany("INSERT INTO t VALUES (?,?)", rows)
        return c.execute("SELECT group_concat(value, '|' ORDER BY pos) FROM t").fetchone()[0]


def split_captures(text):
    import re
    return re.split(r"([,;])", text)


def dedent_block(text):
    import textwrap
    return textwrap.dedent(text)
