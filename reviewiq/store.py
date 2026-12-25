"""Local, single-user history and Git blob cache."""
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def database():
    root = Path(os.getenv("REVIEWIQ_DATA", ".data"))
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root/"reviewiq.db", timeout=10)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS reports (id TEXT PRIMARY KEY, body TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS blobs (key TEXT PRIMARY KEY, body TEXT)")
            yield db
    finally:
        db.close()


def remember(report):
    with database() as db:
        body = json.dumps(report)
        inserted = db.execute("INSERT INTO reports VALUES (?,?) ON CONFLICT(id) DO NOTHING", (report["id"], body))
        if not inserted.rowcount:
            saved = db.execute("SELECT body FROM reports WHERE id=?", (report["id"],)).fetchone()
            if saved[0] != body:
                raise sqlite3.IntegrityError("Conflicting immutable report.")
            return
        db.execute("DELETE FROM reports WHERE rowid NOT IN "
                   "(SELECT rowid FROM reports ORDER BY rowid DESC LIMIT 30)")


def recent():
    with database() as db:
        for (body,) in db.execute("SELECT body FROM reports ORDER BY rowid DESC"):
            r = json.loads(body)
            item = {k:r[k] for k in ("id","repo","number","title","engine","created","source",
                                     "workflow","status","preparation_status","head") if k in r}
            item["issues"] = len(r["findings"])
            if r.get("checks"):
                item["gaps"] = sum(c.get("status") == "gap" for c in r["checks"])
                item["unverified"] = sum(c.get("status") not in ("met","gap") for c in r["checks"])
            yield item


def lookup(key):
    with database() as db:
        row = db.execute("SELECT body FROM reports WHERE id=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None


def cached_blob(key, load):
    with database() as db:
        row = db.execute("SELECT body FROM blobs WHERE key=?", (key,)).fetchone()
        if row:
            return row[0]
    body = load()
    with database() as db:
        db.execute("INSERT OR REPLACE INTO blobs VALUES (?,?)", (key, body))
        db.execute("DELETE FROM blobs WHERE rowid NOT IN "
                   "(SELECT rowid FROM blobs ORDER BY rowid DESC LIMIT 500)")
    return body
