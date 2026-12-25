"""Single-use, separately authorized suffix of the frozen minimum screening experiment."""
import argparse
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import json
import logging
import sqlite3
import sys
from time import perf_counter_ns, sleep

import httpx

from benchmark import continuation as reconciliation
from benchmark.controlled import evaluation
from benchmark.correctness.suite import digest, read
from benchmark.screening import journal, runner, spec, transport
from benchmark.screening.spec import check

PIN = "c706a9ee8866b5bf1b925f303ad4ef97579f585c5ab8797d795c8fcfdb60acb2"
POLICY = "minimum-01-provenance-only-v1"
OUT = spec.OUT.with_name("phase3h5c6b-continuation")
LIVE = OUT / reconciliation.CHILD
PROPOSAL = spec.OUT.with_name("phase3h5c6b-audit") / "proposal.json"
CHILD_JOURNAL_SHA256 = "46124c6f21fe38dfada11261724701739fc1f619bc0ecdb2032125f42ea09c23"
COMBINED_SHA256 = "14d6460bdc14a5117433cc2d7257d11b5f9152fbd0f0c58b3c5bc6da29534d7d"


@dataclass(frozen=True)
class Consent:
    experiment: str
    fingerprint: str
    amendment: str
    attempts: int


def verify(exp):
    plan = reconciliation.proposal(exp)
    check(plan == read(PROPOSAL) and plan["authorization_sha256"] == PIN == digest(plan["terms"]))
    return plan["terms"]


def _eligible(exp, index, state, result):
    # A response may have been committed before a stricter sequencing check failed.
    # Keep that response intact even if the approved policy refuses to advance.
    try:
        return reconciliation.may_advance(exp, index, state, result)
    except (ValueError, KeyError, TypeError, IndexError, RecursionError):
        return False


def _rows(db, exp, terms, source):
    check(db.execute("SELECT * FROM claim").fetchall() == [
        (reconciliation.CHILD, PIN, POLICY, source, 10, terms["budget"]["used_usd"])])
    rows = db.execute("SELECT * FROM requests ORDER BY position").fetchall()
    check(len(rows) <= terms["continuation_limit"] and len(rows)+2 <= terms["cumulative_limit"])
    for offset, (position, sha, case, usd, state, encoded) in enumerate(rows):
        item = terms["queue"][offset]
        check(position == item["position"] == offset+3 and sha == item["request_sha256"])
        check(case == item["case"] and usd == item["reserve_usd"] == str(exp.reservation(offset+2)))
        check(state in (*journal.FINAL, "reserved", "dispatching") and (state in journal.FINAL) == (encoded is not None))
        if encoded is not None:
            result = json.loads(encoded)
            check(result["response"]["request_sha256"] == sha and result["response"]["case"] == case)
        if offset+1 < len(rows):
            check(encoded is not None and _eligible(exp, offset+2, state, result))
    return rows


def _read(directory, exp, terms, source):
    with closing(sqlite3.connect(journal._uri(directory, "ro"), uri=True)) as db:
        db.execute("BEGIN")
        rows = _rows(db, exp, terms, source)
    for position, _, _, _, state, encoded in rows:
        if encoded is not None:
            journal.verify_result(exp, position-1, state, encoded)
    return rows


def _spent(terms, rows):
    return Decimal(terms["budget"]["used_usd"]) + sum(Decimal(r[3]) for r in rows)


class Child:
    """No reopen constructor. A leftover directory always exhausts the exclusive claim."""

    def __init__(self, exp, directory, consent, *, scripted):
        self.exp, self.directory, self.consent = exp, directory, consent
        self.source = "scripted" if scripted else "recorded"
        self.terms = verify(exp)
        self._guard()
        self.ready = False
        self.snapshot = []
        directory.mkdir(parents=True, exist_ok=False)
        with closing(sqlite3.connect(directory/"journal.sqlite3")) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE claim (id TEXT PRIMARY KEY, pin TEXT, amendment TEXT, source TEXT,
                        attempts INTEGER, previous_usd TEXT)""")
            db.execute("INSERT INTO claim VALUES (?,?,?,?,?,?)", (reconciliation.CHILD, PIN, POLICY, self.source,
                                                                 10, self.terms["budget"]["used_usd"]))
            db.execute("""CREATE TABLE requests (position INTEGER PRIMARY KEY CHECK(position BETWEEN 3 AND 12),
                        sha TEXT NOT NULL UNIQUE, case_id TEXT, reserved_usd TEXT, state TEXT, result TEXT)""")
        self.ready = True
        self.next_allowed = perf_counter_ns() + self.terms["initial_idle_seconds"] * 10**9

    def _guard(self):
        plan = read(PROPOSAL)
        check(digest(self.terms) == PIN == plan["authorization_sha256"] and self.terms == plan["terms"])
        check(self.terms["amendment"] == reconciliation.AMENDMENT)
        check(self.terms["original"] == self.exp.terms())
        reconciliation.verify_archive()
        self.exp.verify()
        if self.source == "recorded":
            check(self.directory == LIVE == LIVE.resolve())
            check(self.consent == Consent(reconciliation.CHILD, PIN, POLICY, 10)
                  and type(self.consent.attempts) is int)
        else:
            check(self.source == "scripted" and self.consent is None)
            check(not self.directory.resolve().is_relative_to(OUT.resolve()))
            check(not self.directory.resolve().is_relative_to(spec.OUT.resolve()))

    @contextmanager
    def _write(self):
        with closing(sqlite3.connect(journal._uri(self.directory, "rw"), uri=True)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            check(_rows(db, self.exp, self.terms, self.source) == self.snapshot)
            yield db
            updated = _rows(db, self.exp, self.terms, self.source)
        self.snapshot = updated

    def _available(self, prior, index):
        caps, terms = self.exp.limits, self.terms
        check(2 <= index == len(prior)+2 < min(terms["cumulative_limit"], caps.total, caps.per_run))
        check(len(prior) < terms["continuation_limit"])
        if prior:
            last = prior[-1]
            check(last[5] is not None and _eligible(self.exp, index-1, last[4], json.loads(last[5])))
        row = terms["queue"][index-2]
        seen = terms["charged"] + terms["queue"][:len(prior)]
        check(row["position"] == index+1 and all(r["request_sha256"] != row["request_sha256"] for r in seen))
        check(sum(r["case"] == row["case"] for r in seen) < caps.case_cap(row["case"]))
        check(_spent(terms, prior) + self.exp.reservation(index) <= Decimal(caps.max_usd))
        check(self.source == "scripted" or perf_counter_ns() >= self.next_allowed)

    def reserve(self, index):
        check(self.ready)
        self.ready = False
        self._guard()
        with self._write() as db:
            self._available(self.snapshot, index)
            row = self.terms["queue"][index-2]
            db.execute("INSERT INTO requests VALUES (?,?,?,?,'reserved',NULL)",
                       (index+1, row["request_sha256"], row["case"], row["reserve_usd"]))

    def dispatch(self, index, body):
        self._guard()
        self.exp.check_wire(index, body)
        with self._write() as db:
            self._available(self.snapshot[:-1], index)
            check(db.execute("""UPDATE requests SET state='dispatching'
                              WHERE position=? AND state='reserved'""", (index+1,)).rowcount == 1)

    def finish(self, index, state, result):
        check(state in journal.FINAL)
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
        with self._write() as db:
            check(db.execute("""UPDATE requests SET state=?, result=?
                              WHERE position=? AND state='dispatching'""",
                             (state, encoded, index+1)).rowcount == 1)
        self.next_allowed = perf_counter_ns() + self.terms["wait_after_commit_seconds"] * 10**9
        rows = _read(self.directory, self.exp, self.terms, self.source)
        check(rows == self.snapshot)
        self.ready = _eligible(self.exp, index, state, json.loads(rows[-1][5]))


def _drive(log, handler=None):
    live = log.source == "recorded"
    check(live == (handler is None) and not log.snapshot and log.ready)
    log._guard()
    key = runner._gemini_key() if live else "offline-child-fixture"
    for index in range(2, 12):
        if live:
            sleep(log.terms["initial_idle_seconds"] if index == 2 else log.terms["wait_after_commit_seconds"])
        log.reserve(index)
        channel = runner._network_transport() if live else httpx.MockTransport(handler)
        state = transport.send(log, index, key, channel)
        check(log.snapshot[-1][4] == state)
        if live:
            print(f"Position {index+1} committed. State {state}. Policy passed {log.ready}.", flush=True)
        if not log.ready:
            break


def execute(consent):
    previous = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        log = Child(spec.Experiment(), LIVE, consent, scripted=False)
        print("Exclusive child claim committed. Waiting 65 seconds before first handoff.", flush=True)
        _drive(log)
        return log.ready and len(log.snapshot) == 10
    finally:
        logging.disable(previous)


def inspect(exp, directory=LIVE, *, scripted=False):
    """Reconcile only the exact prefix with the child. No completed-parent import or new permissions."""
    check((directory.resolve() == LIVE) == (not scripted))
    terms = verify(exp)
    parent = reconciliation.reconcile(exp)
    source = "scripted" if scripted else "recorded"
    rows = _read(directory, exp, terms, source)
    bundle = dict(**evaluation._binding(exp.design, source), responses=deepcopy(parent["observations"]["responses"]))
    details = deepcopy(parent["requests"])
    for position, sha, case, usd, state, encoded in rows:
        item = exp.design["requests"][position-1]
        if encoded is None:
            outcome = "interrupt_before" if state == "reserved" else "interrupt_after"
            result = dict(response=dict(case=case, request_sha256=sha, outcome=outcome), telemetry={})
        else:
            result = json.loads(encoded)
        check(sha not in bundle["responses"])
        bundle["responses"][sha] = result["response"]
        details.append(dict(**item, position=position, attempt=int(state != "reserved"), state=state,
                            reserved_usd=usd, telemetry=result["telemetry"],
                            policy_passed=_eligible(exp, position-1, state, result)))
    scores = evaluation.rescore(exp.inventory, exp.builds, exp.manifest, bundle, exp.limits.prices, plan="minimum")
    check(all(bundle["responses"][k] == v for k, v in parent["observations"]["responses"].items()))
    reconciliation.verify_archive()
    charged = sum(r["attempt"] for r in details[2:])
    return dict(experiment=reconciliation.CHILD, approval_sha256=PIN, amendment=POLICY,
                parent_sha256=terms["observation_bundle_sha256"], source=source, historical_attempts=2,
                child_attempts=0 if scripted else charged, mock_attempts=charged if scripted else 0,
                cumulative_attempts=2 if scripted else 2+charged, remaining_permission=0,
                cumulative_reserved_usd=str(_spent(terms, rows)), requests=details, observations=bundle, scores=scores)


def verified_archive(exp):
    """Read the closed experiment without replacing either copy of the recorded evidence."""
    combined = OUT/"combined.json"
    database = LIVE/"journal.sqlite3"
    for path in (database, combined):
        check(path.resolve() == path)
    check(set(LIVE.iterdir()) == {database})
    check(sha256(database.read_bytes()).hexdigest() == CHILD_JOURNAL_SHA256)
    check(sha256(combined.read_bytes()).hexdigest() == COMBINED_SHA256)
    report = inspect(exp)
    check(report == read(combined))
    check(sha256(database.read_bytes()).hexdigest() == CHILD_JOURNAL_SHA256)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify")
    commands.add_parser("inspect")
    run = commands.add_parser("execute", allow_abbrev=False)
    run.add_argument("--experiment", required=True)
    run.add_argument("--approve", required=True)
    run.add_argument("--amendment", required=True)
    run.add_argument("--attempts", type=int, required=True)
    args = parser.parse_args()
    if args.command == "execute":
        try:
            success = execute(Consent(args.experiment, args.approve, args.amendment, args.attempts))
        except (Exception, KeyboardInterrupt):
            print("Halted. Check the claim and journal offline. Do not restart.", flush=True)
            return 1
        return 0 if success else 1

    from benchmark.controlled.__main__ import offline
    sys.addaudithook(offline)
    exp = spec.Experiment()
    if args.command == "verify":
        terms = verify(exp)
        check(LIVE == LIVE.resolve() and not LIVE.exists() and not LIVE.is_symlink())
        print(terms["experiment"], PIN, len(terms["queue"]), terms["budget"])
    else:
        report = verified_archive(exp)
        print(report["cumulative_attempts"], report["cumulative_reserved_usd"], report["scores"]["progress"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
