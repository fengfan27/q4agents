"""Offline sync with transactional page checkpoints, restart and duplicate delivery."""
import sqlite3
from contextlib import closing

pages = [
    [("A", 1, "alpha"), ("B", 1, "old")],
    [("B", 2, "new"), ("C", 1, "gamma")],
    [("A", 1, "alpha"), ("D", 1, "delta")],
]
with closing(sqlite3.connect(":memory:")) as db:
    db.executescript("""
    CREATE TABLE target(id TEXT PRIMARY KEY, version INTEGER, value TEXT);
    CREATE TABLE state(singleton INTEGER PRIMARY KEY CHECK(singleton=1), next_page INTEGER);
    INSERT INTO state VALUES(1, 0);
    """)
    def position():
        return db.execute("SELECT next_page FROM state").fetchone()[0]

    def sync(page, fail=False):
        with db:
            db.executemany("""INSERT INTO target VALUES(?,?,?)
                ON CONFLICT(id) DO UPDATE SET version=excluded.version, value=excluded.value
                WHERE excluded.version>target.version""", pages[page])
            if fail:
                raise RuntimeError("simulated interruption")
            db.execute("UPDATE state SET next_page=? WHERE next_page=?", (page+1, page))

    sync(0)
    try:
        sync(1, fail=True)
    except RuntimeError:
        pass
    assert position() == 1
    assert db.execute("SELECT value FROM target WHERE id='B'").fetchone() == ("old",)
    assert db.execute("SELECT count(*) FROM target").fetchone()[0] == 2
    while position() < len(pages):
        sync(position())
    sync(0)
    assert position() == 3
    assert db.execute("SELECT * FROM target ORDER BY id").fetchall() == [
        ("A",1,"alpha"),("B",2,"new"),("C",1,"gamma"),("D",1,"delta")]
print("6 input rows, 4 unique records, B=new, next_page=3")
