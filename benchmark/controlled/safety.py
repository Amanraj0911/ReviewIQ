"""Durable simulation only. This module has no transport, client or dispatch callback."""
from collections import Counter
from contextlib import contextmanager, closing
from copy import deepcopy
from dataclasses import asdict, dataclass
from decimal import Decimal
import sqlite3

from .plans import Prices, amount, extension, verify_plan
from .preflight import LIMIT, OUTPUT, digest, require

FAILURES = ("provider_failure", "timeout", "http_error", "invalid")
OUTCOMES = ("received", *FAILURES, "interrupt_before", "interrupt_after")


@dataclass(frozen=True)
class Caps:
    authorized: int = 0
    per_run: int = 0
    total: int = 0
    per_case: int = 0
    request_bytes: int = LIMIT - OUTPUT
    output_tokens: int = OUTPUT
    prices: Prices | None = None
    max_usd: str | None = None

    def __post_init__(self):
        for n in (self.authorized, self.per_run, self.total, self.per_case, self.request_bytes, self.output_tokens):
            require(type(n) is int and n >= 0, "Attempt and size caps must be nonnegative integers.")
        if self.max_usd is not None:
            require(self.prices and amount(self.max_usd) >= 0, "A cost cap needs both prices.")
        if self.prices:
            self.prices.cost(0, 0)


class Simulation:
    """One immutable plan per new directory. Only explicit resume can reopen it."""
    def __init__(self, directory, plan, caps=Caps(), *, resume=False, prior=None):
        verify_plan(plan)
        self.plan = deepcopy(plan)
        self.history = ()
        requests = plan["requests"]
        if prior is not None:
            requests = extension(prior.plan, plan)
            # Only the incremental authorization can change. All experiment-wide limits survive.
            require(asdict(caps) | {"authorized": 0} == asdict(prior.caps) | {"authorized": 0},
                    "Cannot change cumulative limits, prices or per-run caps on extension.")
            self.history = prior._completed_history()
        self.queue = tuple((r["request_sha256"], r["case"], r["request_bytes"], r["output_tokens"])
                           for r in requests)
        require(len({r[0] for r in self.queue}) == len(self.queue))
        self.caps = caps
        self.pin = digest(["simulation-v2", plan["plan_sha256"], plan["protocol_sha256"], asdict(caps),
                           prior.pin if prior else None, self.history])
        self.path = directory / "simulation.sqlite3"
        if prior is not None:
            # One successor per journal. A separate exclusive claim leaves its directory untouched.
            root = prior.path.parent.resolve()
            require(not self.path.resolve().is_relative_to(root))
            claim = root.with_name(root.name+".extension")
            identity = digest([self.pin, str(self.path.resolve())])
            if resume:
                require(claim.read_text(encoding="ascii") == identity)
            else:
                require(not directory.exists())
                with claim.open("x", encoding="ascii") as stream:
                    stream.write(identity)
        if not resume:
            directory.mkdir(exist_ok=False)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("CREATE TABLE experiment (pin TEXT PRIMARY KEY, stopped TEXT)")
                db.execute("INSERT INTO experiment VALUES (?, NULL)", (self.pin,))
                db.execute("""CREATE TABLE attempts (position INTEGER PRIMARY KEY, request TEXT UNIQUE,
                           run TEXT, state TEXT, reserved_usd TEXT)""")
        self.status()

    def _completed_history(self):
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            require(db.execute("SELECT pin, stopped FROM experiment").fetchall() == [(self.pin, None)])
            rows = self._read(db)
            require(len(rows) == len(self.queue) and all(r[3] == "received" for r in rows),
                    "Cannot extend an interrupted or unsuccessful simulation.")
        return self.history + tuple((sha, self.queue[i][1], run, reserve) for i, sha, run, _, reserve in rows)

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.path.resolve().as_uri()+"?mode=rw", uri=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            require(db.execute("SELECT pin FROM experiment").fetchall() == [(self.pin,)],
                    "Resume requires the original plan, prices and limits.")
            yield db

    def _read(self, db):
        rows = db.execute("SELECT * FROM attempts ORDER BY position").fetchall()
        require(len(rows) <= len(self.queue))
        for i, (pos, request, run, state, reserved) in enumerate(rows):
            require(i == pos and request == self.queue[i][0] and run and reserved == self._reserve(i))
            require(state == "received" or (i == len(rows)-1 and state in (*FAILURES, "sent", "reserved")))
        return rows

    def _reserve(self, index):
        prices = self.caps.prices
        # Model one input token per byte for reservations. This cannot guarantee a provider bill.
        return str(prices.cost(*self.queue[index][2:])) if prices else None

    def status(self):
        with self._transaction() as db:
            rows = self._read(db)
            states = Counter(r[3] for r in rows)
            stop, = db.execute("SELECT stopped FROM experiment").fetchone()
            sent = len(rows)-states["reserved"]
            prior = len(self.history)
            spent = sum(Decimal(r[4]) for r in rows) if self.caps.prices else None
            remaining = min(self.caps.authorized-len(rows), self.caps.total-prior-len(rows), len(self.queue)-len(rows))
            return dict(simulated=True, pin=self.pin, caps=asdict(self.caps), stopped=stop,
                        committed_slots=len(rows), simulated_transmissions=sent, reused=prior,
                        cumulative_transmissions=prior+sent, planned_unique=prior+len(self.queue),
                        remaining_authorized_capacity=0 if stop or states["reserved"] or states["sent"] else remaining,
                        pending_requests=len(self.queue)-len(rows), complete=states["received"] == len(self.queue),
                        simulated_successes=states["received"], states=states, runs=Counter(r[2] for r in rows),
                        pending=bool(states["reserved"] or states["sent"]), external_attempts=0,
                        reserved_usd=str(spent) if spent is not None else None,
                        cumulative_reserved_usd=str(self._prior_cost()+spent) if spent is not None else None,
                        actual_usd=None)

    def _prior_cost(self):
        return sum(Decimal(r[3]) for r in self.history)

    def stop(self):
        with self._transaction() as db:
            db.execute("UPDATE experiment SET stopped='manual' WHERE stopped IS NULL")

    def _check(self, rows, run, index):
        caps = self.caps
        if rows and rows[-1][3] != "received":
            return "unresolved"
        if index == len(self.queue):
            return "complete"
        _, key, size, output = self.queue[index]
        if index >= caps.authorized:
            return "authorization"
        if len(self.history)+index >= caps.total:
            return "total"
        if sum(r[2] == run for r in self.history) + sum(r[2] == run for r in rows) >= caps.per_run:
            return "per_run"
        if sum(q[1] == key for q in self.history + self.queue[:index]) >= caps.per_case:
            return "per_case"
        if size > caps.request_bytes or size + output > LIMIT:
            return "request_bytes"
        if output > caps.output_tokens or output != OUTPUT:
            return "output_tokens"
        if caps.max_usd is not None:
            used = self._prior_cost() + sum(Decimal(r[4]) for r in rows)
            if used + Decimal(self._reserve(index)) > amount(caps.max_usd):
                return "max_usd"
        return None

    def step(self, run, request, outcome="received"):
        """No retries. A crash on either side of the simulated send leaves an occupied slot."""
        require(type(run) is str and run.strip() and outcome in OUTCOMES)
        with self._transaction() as db:
            stopped, = db.execute("SELECT stopped FROM experiment").fetchone()
            rows = self._read(db)
            index = len(rows)
            reason = stopped or self._check(rows, run, index)
            if reason:
                return reason
            require(request == self.queue[index][0], "Duplicate or out-of-order request.")
            db.execute("INSERT INTO attempts VALUES (?,?,?,'reserved',?)",
                       (index, request, run, self._reserve(index)))
        if outcome == "interrupt_before":
            return outcome
        with self._transaction() as db:
            require(db.execute("""UPDATE attempts SET state='sent' WHERE request=? AND state='reserved'
                               AND (SELECT stopped FROM experiment) IS NULL""", (request,)).rowcount == 1)
        if outcome == "interrupt_after":
            return outcome
        with self._transaction() as db:
            require(db.execute("UPDATE attempts SET state=? WHERE request=? AND state='sent'",
                               (outcome, request)).rowcount == 1)
            if outcome in FAILURES:
                db.execute("UPDATE experiment SET stopped=?", (outcome,))
        return outcome
