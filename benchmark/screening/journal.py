"""Exclusive experiment claim and irreversible request transitions."""
from contextlib import closing, contextmanager
from decimal import Decimal
import json
import sqlite3

from benchmark.controlled import evaluation
from benchmark.controlled.plans import amount
from reviewiq.embed_snapshot import unique_fields
from .spec import LIVE, MODEL, check

FINAL = ("received", "rejected", "invalid", "timeout", "http_error", "provider_failure")


def verify_result(exp, index, state, encoded):
    """Check a persisted delivery against the request and its actual parser outcome."""
    check(state in FINAL)
    result = json.loads(encoded, object_pairs_hook=unique_fields)
    response = evaluation.Response.model_validate(result["response"])
    item, meta = exp.design["requests"][index], result["telemetry"]
    check(response.case == item["case"] and response.request_sha256 == item["request_sha256"])
    check(meta["requested_model"] == MODEL and not response.judgments)
    for key in ("latency_ms", "input_tokens", "output_tokens"):
        check(meta[key] == getattr(response, key))
    if state in ("http_error", "provider_failure", "timeout"):
        check(response.outcome == state and meta["failure"])
        return result
    check(response.outcome == "received" and response.http_status == meta["http_status"])
    observation, audit = evaluation.validate(exp.build(item), response)
    if observation.generation == "generation_failure":
        check(state == "invalid" and meta["failure"])
    elif evaluation._completed((response, observation, audit)):
        check(state == "received" and meta["failure"] is None)
    else:
        check(state == "rejected" and meta["failure"] == "incomplete_assessment")
    return result


def _verify_rows(exp, rows):
    check(len(rows) <= len(exp.bodies))
    for index, (position, sha, key, reserved, state, result) in enumerate(rows):
        item = exp.design["requests"][index]
        check((position, sha, key) == (index, item["request_sha256"], item["case"]))
        check(Decimal(reserved) == exp.reservation(index))
        check(state == "received" or index == len(rows)-1)
        check((result is None) == (state in ("reserved", "dispatching")))
        if result is not None:
            verify_result(exp, index, state, result)


def _rows(db, exp, source):
    check(db.execute("SELECT pin, source, authorized FROM experiment").fetchall() == [(exp.pin, source, 12)])
    rows = db.execute("SELECT * FROM requests ORDER BY position").fetchall()
    _verify_rows(exp, rows)
    return rows


def _uri(directory, mode):
    return (directory/"journal.sqlite3").resolve().as_uri()+"?mode="+mode


def read(directory, exp, source):
    """No restart or update facility. A crash leaves its last committed state in place."""
    exp.verify()
    with closing(sqlite3.connect(_uri(directory, "ro"), uri=True)) as db:
        db.execute("BEGIN")
        return _rows(db, exp, source)


class Journal:
    def __init__(self, directory, exp, approval, source):
        exp.authorize(approval)
        check(source in ("scripted", "recorded") and (directory.resolve() == LIVE.resolve()) == (source == "recorded"))
        # A second process loses the exclusive claim even if the first crashes before database initialization.
        directory.mkdir(parents=True, exist_ok=False)
        self.directory, self.exp, self.approval, self.source = directory, exp, approval, source
        with closing(sqlite3.connect(directory/"journal.sqlite3")) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("CREATE TABLE experiment (pin TEXT PRIMARY KEY, source TEXT, authorized INTEGER)")
            db.execute("INSERT INTO experiment VALUES (?,?,?)", (exp.pin, source, approval.attempts))
            db.execute("""CREATE TABLE requests (position INTEGER PRIMARY KEY, sha TEXT NOT NULL UNIQUE,
                       case_id TEXT, reserved_usd TEXT, state TEXT, result TEXT)""")

    @contextmanager
    def _write(self):
        with closing(sqlite3.connect(_uri(self.directory, "rw"), uri=True)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db, _rows(db, self.exp, self.source)

    def _available(self, rows, index):
        caps = self.exp.limits
        item = self.exp.design["requests"][index]
        check(index == len(rows) < min(self.approval.attempts, caps.per_run, caps.total))
        check(all(r[4] == "received" and r[1] != item["request_sha256"] for r in rows))
        check(sum(r[2] == item["case"] for r in rows) < caps.case_cap(item["case"]))
        check(sum(Decimal(r[3]) for r in rows) + self.exp.reservation(index) <= amount(caps.max_usd))

    def reserve(self, index):
        self.exp.authorize(self.approval)
        item = self.exp.design["requests"][index]
        with self._write() as (db, rows):
            self._available(rows, index)
            db.execute("INSERT INTO requests VALUES (?,?,?,?,'reserved',NULL)",
                       (index, item["request_sha256"], item["case"], str(self.exp.reservation(index))))

    def dispatch(self, index, wire):
        self.exp.authorize(self.approval)
        self.exp.check_wire(index, wire)
        with self._write() as (db, rows):
            self._available(rows[:-1], index)
            check(db.execute("""UPDATE requests SET state='dispatching'
                               WHERE position=? AND state='reserved'""", (index,)).rowcount == 1)

    def finish(self, index, state, result):
        check(state in FINAL)
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
        with self._write() as (db, rows):
            check(db.execute("""UPDATE requests SET state=?, result=?
                               WHERE position=? AND state='dispatching'""", (state, encoded, index)).rowcount == 1)
