"""Offline reconciliation for one interrupted minimum screen. No live execution facility."""
from collections import Counter
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json
import os

import httpx

from benchmark import behavioral as scripts
from benchmark.controlled import evaluation, preflight
from benchmark.correctness.suite import digest, read
from benchmark.screening import runner, spec, transport
from benchmark.screening.spec import check
from reviewiq import behavioral, engine
from reviewiq.embed_snapshot import unique_fields

CHILD = "reviewiq-3h5c6b-minimum-01-continuation-01"
ORIGINAL_PIN = "d00174766acb3c71646806c81e691c40db93293b6b653b9d06e42c2eb3b3d27d"
ARCHIVE = {
    "journal.sqlite3": "0965a081dfe3e87b8a7bf32d8b6ca277e58b103549e3288e5dde6e098eb65340",
    "observations.json": "7e04f9530d628802d9e8aec3285d1c2d5b35109b6868d7a39dfeeff38a165e73",
    "results.json": "fdfcf4a09d2769a569c1253ab267cfe0a8bd1003c0c9cd5f98728f760d6a598b",
    "results.md": "5a22867ee322f1fa6fee4bff553ca8a7c55c0254694057121be8001a5d3267bd",
    "proposal.json": "e766b77a7ff02f1e78c21b6fc7a19a48c079f3ea58d10ce1813ff8b99ffbd63f",
}
REJECTION = "CHANGE_PROVENANCE_INVALID"
AMENDMENT = {
    "id": "minimum-01-provenance-only-v1",
    "continue_after": [
        "Committed, fully validated response including explicit model uncertainty",
        "Committed schema-valid ordered response with all references resolved and only "
        "criterion-level CHANGE_PROVENANCE_INVALID rejections retained as rejected/unknown",
    ],
    "stop": "Any other failure, interruption, ambiguous delivery, invalid envelope, model, schema, "
            "identity, assessment, integrity, budget, authorization or persistence error. No resume.",
    "scoring": "Keep original per-criterion validation, denominators and strict completion unchanged",
}


def verify_archive():
    # Fail before opening even a read-only SQLite connection on an unexpected WAL or hot journal.
    root = spec.LIVE
    check(set(root.parent.iterdir()) == {root} and not root.is_symlink())
    check({p.name for p in root.iterdir()} == ARCHIVE.keys() - {"proposal.json"})
    for name, expected in ARCHIVE.items():
        path = (spec.OUT if name == "proposal.json" else root) / name
        check(not path.is_symlink() and sha256(path.read_bytes()).hexdigest() == expected)


def structured(build, text):
    """Require the ordered array and its strict source models, including optional fields."""
    rows = json.loads(text, object_pairs_hook=unique_fields)
    gen = build.generation
    v6 = build.record["prompt_version"] == behavioral.VERSION
    model = engine.ProposedBehavioralAssessment if v6 else engine.ProposedAssessment
    count = len(gen.visible.pr.criteria)
    check(gen.schema == engine.assessment_schema(count, with_behavior=v6))
    check(isinstance(rows, list) and len(rows) == count)
    for number, row in enumerate(rows, 1):
        check(model.model_validate(row).criterion == number)
    return rows


def may_advance(exp, index, state, result):
    """Proposed sequencing only. Never changes a verdict or marks a rejection completed."""
    if state not in ("received", "rejected"):
        return False
    item = exp.design["requests"][index]
    build = exp.build(item)
    meta = result["telemetry"]
    response = evaluation.Response.model_validate(result["response"])
    check(response.request_sha256 == item["request_sha256"] and response.case == item["case"])
    check(response.http_status == meta["http_status"] == 200 and meta["finish_reason"] == "STOP")
    check(meta["requested_model"] == meta["returned_model"] == spec.MODEL)
    check(not response.judgments and (response.output_tokens is None or response.output_tokens <= exp.limits.output))
    check(meta["failure"] == (None if state == "received" else "incomplete_assessment"))
    rows = structured(build, response.text)
    for row in rows:
        anchor = row.get("finding", {}).get("anchor")
        if anchor is not None:
            line, error = build.generation.visible.resolve(anchor)
            check(not error and anchor in row["evidence"] and line.side == "head" and line.kind == "add")
    observation, audit = evaluation.validate(build, response)
    check(observation.generation == "received" and len(audit["outcomes"]) == len(rows))
    if state == "received":
        return evaluation._completed((response, observation, audit))
    rejected = [o for o in audit["outcomes"] if o["origin"] == "rejected"]
    return (0 < len(rejected) == audit["rejected_proposals"]
            and audit["submitted"] == audit["submitted_resolved"]
            and audit["breakdown"] == {REJECTION: len(rejected)}
            and all(o["origin"] in ("accepted", "model_unknown", "rejected") for o in audit["outcomes"])
            and all(o["status"] == "unknown" and o["rejection_codes"] == [REJECTION] for o in rejected))


def reconcile(exp):
    """Read the two immutable entries directly. Never use completed-parent reuse."""
    verify_archive()
    exp.verify()
    original = read(spec.OUT / "proposal.json")
    check(exp.pin == ORIGINAL_PIN == original["approval_sha256"] and exp.terms() == original["terms"])
    report = runner.inspect(exp)
    check(report["external_attempts"] == len(report["requests"]) == 2 and report["pending"] == 10)
    check(report["remaining_dispatch_permission"] == 0 and report["source"] == "recorded")
    observations = report["observations"]
    responses = observations["responses"]
    check(set(responses) == {r["request_sha256"] for r in exp.design["requests"][:2]})
    for index, state in enumerate(("received", "rejected")):
        request = report["requests"][index]
        check((request["position"], request["attempt"], request["state"]) == (index+1, 1, state))
        data = dict(response=responses[request["request_sha256"]], telemetry=request["telemetry"])
        check(may_advance(exp, index, state, data))
    check(observations == read(spec.LIVE / "observations.json") and report == read(spec.LIVE / "results.json"))
    verify_archive()
    return report


def inventory(exp):
    """Independently count UTF-8 bytes and charge each full output allowance."""
    exp.verify()
    check(exp.pin == ORIGINAL_PIN)
    rows, costs = [], []
    for index, item in enumerate(exp.design["requests"]):
        body = spec.serialize(exp.build(item))
        exp.check_wire(index, body)
        usd = (Decimal("0.30") * len(body) + Decimal("2.50") * 8192) / 1_000_000
        check(usd == exp.reservation(index))
        costs.append(usd)
        rows.append(dict(**deepcopy(item), position=index+1, reserve_usd=str(usd)))
    counts = Counter(r["case"] for r in rows)
    check(all(n <= exp.limits.case_cap(k) for k, n in counts.items()))
    total = sum(costs)
    check(total <= Decimal(exp.limits.max_usd))
    budget = dict(used_usd=str(sum(costs[:2])), remaining_usd=str(sum(costs[2:])),
                  cumulative_usd=str(total), headroom_usd=str(Decimal(exp.limits.max_usd)-total),
                  used_bytes=sum(map(len, exp.bodies[:2])), remaining_bytes=sum(map(len, exp.bodies[2:])))
    return rows, budget


def proposal(exp):
    report = reconcile(exp)
    rows, budget = inventory(exp)
    check(report["reserved_usd"] == budget["used_usd"])
    responses = report["observations"]["responses"]
    for row in rows[:2]:
        response = responses[row["request_sha256"]]
        row.update(observation_sha256=digest(response), text_sha256=sha256(response["text"].encode()).hexdigest(),
                   state=report["requests"][row["position"]-1]["state"])
    registry = preflight.registry()
    terms = dict(experiment=CHILD, original=deepcopy(exp.terms()), original_approval_sha256=exp.pin,
                 archive_sha256=ARCHIVE.copy(), observation_bundle_sha256=digest(report["observations"]),
                 charged=rows[:2], queue=rows[2:], budget=budget, amendment=deepcopy(AMENDMENT),
                 configurations={k: registry["arms"][k] for k in "ABCE"},
                 cumulative_limit=12, continuation_limit=10, per_request=1, sequential=True,
                 initial_idle_seconds=65, wait_after_commit_seconds=6,
                 scope="Existing ReviewIQ free tier only, frozen synthetic inputs, no billing or model changes, "
                       "no other provider operations, one exclusive child claim, no retries or fallback")
    return dict(terms=terms, authorization_sha256=digest(terms), authorized_attempts=0, external_requests=0)


def mock_pin(plan):
    # Disjoint from both the old approval and any future continuation authorization.
    return digest(["offline rehearsal only", plan["authorization_sha256"]])


class Rehearsal:
    """Single-use local simulation. Immutable events in a fresh disposable directory."""

    def __init__(self, exp, directory, approval):
        self.plan = proposal(exp)
        check(approval == mock_pin(self.plan))
        check(not directory.resolve().is_relative_to(spec.OUT.resolve()))
        self.exp, self.directory = exp, directory
        self.events = []
        self.next_index = 2
        self.spent = Decimal(self.plan["terms"]["budget"]["used_usd"])
        directory.mkdir(exist_ok=False)
        self._append(dict(event="mock_claim", mock_pin=approval, external_authority=0))
        self.state = "ready"

    def _verify(self):
        verify_archive()
        check(self.exp.pin == ORIGINAL_PIN == digest(self.exp.terms()))
        check(digest(self.plan["terms"]) == self.plan["authorization_sha256"])
        check(len(list(self.directory.iterdir())) == len(self.events))
        for path, fingerprint in self.events:
            check(sha256(path.read_bytes()).hexdigest() == fingerprint)
        check(read(self.events[0][0])["mock_pin"] == mock_pin(self.plan))

    def _append(self, data):
        path = self.directory / f"{len(self.events):02}.json"
        encoded = json.dumps(data, sort_keys=True, allow_nan=False).encode()
        # A failed transition leaves the claim and any previous charge in place.
        self.state = "halted"
        with path.open("xb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        self.events.append((path, sha256(encoded).hexdigest()))

    def reserve(self, index):
        self._verify()
        t = self.plan["terms"]
        check(self.state == "ready" and self.next_index == index and 2 <= index < t["cumulative_limit"])
        check(index-2 < t["continuation_limit"])
        item = t["queue"][index-2]
        current = self.exp.design["requests"][index]
        check(item["position"] == index+1 and item["request_sha256"] == current["request_sha256"])
        charge = self.exp.reservation(index)
        check(self.spent + charge <= Decimal(self.exp.limits.max_usd))
        wait = t["initial_idle_seconds"] if index == 2 else t["wait_after_commit_seconds"]
        self._append(dict(event="reserved", simulated_wait_seconds=wait, **item))
        self.spent += charge
        self.state = "reserved"

    def dispatch(self, index, body):
        self._verify()
        check(self.state == "reserved" and self.next_index == index)
        self.exp.verify()
        self.exp.check_wire(index, body)
        self._append(dict(event="dispatching", position=index+1, request_sha256=sha256(body).hexdigest()))
        self.state = "dispatching"

    def finish(self, index, state, result):
        self._verify()
        check(self.state == "dispatching" and self.next_index == index)
        self._append(dict(event="result", position=index+1, state=state, result=result))
        self._verify()
        if may_advance(self.exp, index, state, read(self.events[-1][0])["result"]):
            self.next_index += 1
            self.state = "ready"

    def run(self, handler):
        check(self.next_index == 2 and self.state == "ready")
        for index in range(2, 12):
            self.reserve(index)
            transport.send(self, index, "inert-mock-only", httpx.MockTransport(handler))
            if self.state != "ready":
                break
        self._verify()
        return [read(path) for path, _ in self.events]


def scripted(exp, index):
    check(2 <= index < 12)
    item = exp.design["requests"][index]
    build = exp.build(item)
    ctx, key = build.generation.visible, item["case"]
    if key in scripts.DEV:
        rows = scripts.scripts(key, ctx)
    else:
        rows = [scripts.answer(i, "unknown", "Review condition", "Review effect", "described",
                               "unknown", "No scripted interpretation.", [])
                for i in range(1, len(ctx.pr.criteria)+1)]
    return scripts.adapt(rows, build.record["prompt_version"] == behavioral.VERSION)


def mock_response(rows):
    return httpx.Response(200, json=dict(modelVersion=spec.MODEL, candidates=[
        dict(finishReason="STOP", content=dict(parts=[dict(text=json.dumps(rows))]))]))


def combined(log):
    """Re-score in memory only. Never export a promotable mixed observation bundle."""
    log._verify()
    exp = log.exp
    check(log.next_index == 12 and log.state == "ready" and log.plan == proposal(exp))
    parent = read(spec.LIVE / "observations.json")
    responses = deepcopy(parent["responses"])
    simulated = []
    for path, _ in log.events:
        event = read(path)
        if event["event"] != "result":
            continue
        index = len(responses)
        check(event["position"] == index+1 and may_advance(exp, index, event["state"], event["result"]))
        result = event["result"]["response"]
        sha = result["request_sha256"]
        check(sha not in responses)
        simulated.append(sha)
        responses[sha] = result
    check(len(simulated) == 10 and len(responses) == 12)
    bundle = dict(**evaluation._binding(exp.design, "scripted"), responses=responses)
    scores = evaluation.rescore(exp.inventory, exp.builds, exp.manifest, bundle, exp.limits.prices, plan="minimum")
    check(all(responses[k] == v for k, v in parent["responses"].items()))
    verify_archive()
    return dict(kind="Mixed offline harness check only", historical_attempts=2, new_external_attempts=0,
                historical=list(parent["responses"]), simulated=simulated, simulated_cumulative_usd=str(log.spent),
                scripted_scorer_progress=scores["progress"],
                original_case={arm: scores["dev"][arm]["cases"]["req-001"] for arm in "AE"},
                scoring=scores["scoring"], validation={group: {k: v["validation"] for k, v in scores[group].items()}
                                                       for group in ("dev", "supplemental")})
