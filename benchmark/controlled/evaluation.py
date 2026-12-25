"""Keep recorded inputs, production validation and independent scoring separate."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from itertools import combinations
import json
from typing import Literal
from unittest.mock import patch

from pydantic import Field, model_validator

from benchmark import behavioral as scripts, compression, allocation
from benchmark.correctness import history, observations as obs, scoring
from benchmark.correctness.suite import Strict, Suite, digest
from reviewiq import behavioral, connectors, engine, persistent_prompt, persistent_review
from reviewiq.preparation import PreparationError

from . import plans
from .plans import amount
from .preflight import ARMS, MODEL, differences, fixed_limits, manifest_id, require
from .selection import shortlist


class Response(Strict):
    case: str
    request_sha256: str | None = None
    outcome: Literal["received", "provider_failure", "http_error", "timeout", "skipped", "missing", "interrupt_before", "interrupt_after"]
    text: str | None = None
    judgments: list[obs.Judgment] = Field(default_factory=list)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    latency_ms: float | None = Field(default=None, ge=0)
    http_status: int | None = Field(default=None, ge=100, le=599)
    billed_usd: str | None = None

    @model_validator(mode="after")
    def consistent(self):
        require((self.text is not None) == (self.outcome == "received"))
        if self.http_status is not None:
            require((200 <= self.http_status < 300) == (self.outcome == "received"))
        if self.billed_usd is not None:
            amount(self.billed_usd)
        return self


class Bundle(Strict):
    source: Literal["scripted", "recorded"]
    manifest_sha256: str
    responses: dict[str, Response]
    plan: str | None = None
    plan_sha256: str | None = None
    protocol_sha256: str | None = None
    registry_sha256: str | None = None
    provenance_sha256: str | None = None
    parent: dict | None = None
    parent_sha256: str | None = None


def _binding(design, source):
    pins = {k: design[k] for k in ("manifest_sha256", "plan_sha256", "protocol_sha256", "registry_sha256")}
    return dict(plan=design["name"], source=source, **pins, provenance_sha256=digest([source, pins]))


def mock(builds, manifest, *, plan=None):
    design = plans.design(plan or "full", builds, manifest)
    responses = {}
    for request in design["requests"]:
        key, sha, arm = request["case"], request["request_sha256"], request["arms"][0]
        ctx = builds[key][arm].generation.visible
        if key in scripts.DEV:
            rows = scripts.scripts(key, ctx)
        else:
            rows = [scripts.answer(i, "unknown", "Review condition", "Review effect", "described",
                                   "unknown", "No scripted interpretation.", [])
                    for i in range(1, len(ctx.pr.criteria)+1)]
        raw = scripts.adapt(rows, ARMS[arm].version == behavioral.VERSION)
        responses[sha] = dict(case=key, outcome="received", text=json.dumps(raw, ensure_ascii=False))
        if plan is not None:
            responses[sha]["request_sha256"] = sha
    if plan is None:  # Original 6A bundle format, always strict full inventory.
        return dict(source="scripted", manifest_sha256=manifest, responses=responses)
    return dict(**_binding(design, "scripted"), responses=responses)


def _submitted(rows, ctx):
    counts = Counter(submitted=0, submitted_resolved=0)
    for row in rows:
        if not isinstance(row, dict):
            continue
        behavior = row.get("behavior")
        refs = [row.get("evidence")]
        if isinstance(behavior, dict):
            refs.append(behavior.get("counterevidence"))
        for group in refs:
            if isinstance(group, list):
                for ref in group:
                    counts["submitted"] += 1
                    counts["submitted_resolved"] += int(ctx.resolve(ref)[1] is None)
    return counts


def _prediction(check, outcome):
    facts = check.get("behavior") or {}
    refs = check["evidence"] + facts.get("counterevidence", [])
    citations = [obs.Citation(repository_id=r["repository_id"], revision=r["revision"], side=r["side"],
                              path=r["path"], line=r["line"], quote_sha256=sha256(r["quote"].encode()).hexdigest())
                 for r in refs]
    return obs.Prediction(criterion=check["criterion"], status=check["status"], origin=outcome["origin"],
                          citations=citations, reason_sha256=digest([check["reason"], facts]))


def validate(build, response):
    require(response.case == build.record["case"])
    telemetry = response.model_dump(include={"latency_ms", "input_tokens", "output_tokens", "http_status"})
    audit = dict(outcome=response.outcome, submitted=0, submitted_resolved=0, rejected_proposals=0)
    if response.outcome != "received":
        kind = {"skipped": "skipped", "missing": "missing", "interrupt_before": "skipped",
                "interrupt_after": "missing"}.get(response.outcome, "provider_failure")
        return obs.Observation(generation=kind, judgments=response.judgments, **telemetry), audit

    gen = build.generation
    try:
        # Reuse the exact response envelope parser with its sole I/O boundary replaced.
        with patch.object(connectors, "generate", return_value=response.text):
            raw = persistent_review._generate(None, gen, {"request": {}})
    except PreparationError as error:
        if error.body["code"] != "INVALID_GENERATION":
            raise
        audit["outcome"] = "invalid"
        return obs.Observation(generation="generation_failure", judgments=response.judgments, **telemetry), audit

    audit.update(_submitted(raw, gen.visible))
    diagnostics = {}
    checks, findings, rejected = engine.validate_persistent(
        gen.visible, raw, diagnostics=diagnostics, with_behavior=build.record["prompt_version"] == behavioral.VERSION)
    predictions = [_prediction(c, o) for c, o in zip(checks, diagnostics["outcomes"], strict=True)]
    audit.update(rejected_proposals=rejected, breakdown=diagnostics["breakdown"], outcomes=diagnostics["outcomes"])
    return obs.Observation(generation="received", assessments=predictions, findings=len(findings),
                           judgments=response.judgments, **telemetry), audit


def _f1(summary):
    n, metrics = summary["counts"], summary["metrics"]
    twice = 2*n["tp"]
    resolved = twice + n["fp"] + n["fn"]
    metrics["resolved_f1"] = scoring.fraction(twice, resolved)
    metrics["end_to_end_defect_f1"] = scoring.fraction(twice, resolved + n["unresolved_defects"])
    return summary


def _report(dataset, arm, builds, entries, prices):
    cases, audits = {}, {}
    bills = []
    totals = Counter()
    for key in dataset.cases:
        build = builds[key][arm]
        sha = build.record["request_sha256"]
        if sha in entries:
            response, cases[key], audit = entries[sha]
            bills.append(response.billed_usd)
        else:
            # An internal denominator marker only. Never persist it as an observation or an attempt.
            cases[key] = obs.Observation(generation="skipped")
            audit = dict(outcome="pending", submitted=0, submitted_resolved=0, rejected_proposals=0)
            bills.append(None)
        audits[key] = dict(**audit, request_sha256=sha)
        totals.update({k: audit[k] for k in ("submitted", "submitted_resolved", "rejected_proposals")})
        totals["request_bytes"] += build.record["request_bytes"]
        totals["input_proxy"] += (build.record["request_bytes"]+3)//4
        totals["output_reserve"] += build.record["output_tokens"]
    config = obs.Configuration(prompt=ARMS[arm].version, model=MODEL, retrieval="semantic", top_k=5)
    run = obs.Run(schema_version="observations-v1", dataset=dataset.version, fingerprint=dataset.fingerprint,
                  split="dev", strategy="recorded", configuration=config, cases=cases)
    report = scoring.evaluate(dataset, run)
    for key, item in report["cases"].items():
        _f1(item)
        item["request_state"] = audits[key]["outcome"]
    micro = _f1(report["micro"])
    n, metrics = micro["counts"], micro["metrics"]
    n.update(totals)
    n["unnecessary_abstentions"] = n["actual_unverified"] - n["safe_abstention"]
    n["incorrect_approvals"] = n["fn"]
    metrics["provider_delivery"] = scoring.fraction(n["received"] + n["generation_failures"], n["cases"])
    metrics["usable_responses"] = scoring.fraction(n["received"], n["cases"])
    metrics["submitted_validity"] = scoring.fraction(n["submitted_resolved"], n["submitted"])
    telemetry = {k: n.get(k) if n.get(k+"_reports") == n["cases"] else None
                 for k in ("input_tokens", "output_tokens", "latency_ms")}
    estimate = prices.cost(n["input_proxy"], n["output_reserve"]) if prices else None
    if prices and telemetry["input_tokens"] is not None and telemetry["output_tokens"] is not None:
        estimate = prices.cost(telemetry["input_tokens"], telemetry["output_tokens"])
    return dict(dataset=dataset.version, fingerprint=dataset.fingerprint, scoring=report["scoring"],
                micro=micro, cases=report["cases"], validation=audits, telemetry=telemetry,
                estimated_usd=None if estimate is None else str(estimate),
                billed_usd=None if None in bills else str(sum(map(amount, bills))))


def _subset(dataset, keys):
    return Suite(dataset.version, dataset.fingerprint, {k: dataset.cases[k] for k in keys})


def _paired(reports, dataset, builds, entries, prices):
    """Compare only the intersection of delivered pairs. Keep planned denominators in arm reports."""
    pairs = {}
    for a, b in combinations(reports, 2):
        diffs = {key: differences(builds[key][a].record, builds[key][b].record) for key in dataset.cases}
        if len(next(iter(diffs.values()))["dimensions"]) != 1:
            continue
        keys = [k for k in dataset.cases if all(reports[x]["cases"][k]["generation"] == "received"
                                                for x in (a, b))]
        if not keys:
            continue
        if len(keys) == len(dataset.cases):
            left, right = reports[a], reports[b]
        else:
            paired = _subset(dataset, keys)
            left, right = (_report(paired, arm, builds, entries, prices) for arm in (a, b))
        result = scoring.compare(left, right)
        del result["left"], result["right"]
        result.update(paired_cases=len(keys), planned_cases=len(dataset.cases),
                      distinct_request_pairs=sum(diffs[k]["changed"]["request"] for k in keys))
        for row in result["criteria"]:
            changed = diffs[row["case"]]["changed"]
            row.update(shared_observation=not changed["request"], different_lines=changed["coordinates"])
        pairs[a+b] = result
    return pairs


def _check_manifest(inventory, builds, design):
    records = [b.record for case in builds.values() for b in case.values()]
    require(manifest_id(inventory, records) == design["manifest_sha256"], "Rebuilt request manifest mismatch.")
    require((inventory.dev.fingerprint, inventory.supplement.fingerprint) ==
            (inventory.metadata["fingerprint"], inventory.metadata["supplemental_sha256"]))
    for item in design["requests"]:
        arms = builds[item["case"]]
        canonical = arms[item["arms"][0]].generation
        for name in item["arms"]:
            gen = arms[name].generation
            body = connectors.generation_body(gen.prompt, gen.schema, gen.size["output_tokens"])
            require(sha256(persistent_prompt._json(body).encode()).hexdigest() == item["request_sha256"]
                    and gen.visible.catalog.entries == canonical.visible.catalog.entries,
                    "Request or alias catalog drift.")


def _completed(entry):
    _, observation, audit = entry
    return (observation.generation == "received" and not audit["rejected_proposals"]
            and audit["submitted"] == audit["submitted_resolved"]
            and all(a.origin in ("accepted", "model_unknown") for a in observation.assessments))


def _load(builds, manifest, design, data, *, legacy=False):
    """Validate provenance and each unique response before expanding any aliases."""
    bundle = Bundle.model_validate(data)
    require(bundle.manifest_sha256 == manifest, "Different request manifest.")
    expected = {r["request_sha256"]: r for r in design["requests"]}
    if legacy:
        require(set(data) == {"source", "manifest_sha256", "responses"} and bundle.responses.keys() == expected.keys(),
                "Legacy bundles require the complete original inventory.")
    else:
        require(all(getattr(bundle, k) == v for k, v in _binding(design, bundle.source).items()),
                "Different plan, protocol, provenance or configuration registry.")
    entries = {}
    require((bundle.parent is None) == (bundle.parent_sha256 is None))
    if bundle.parent is not None:
        parent = bundle.parent
        require(parent.get("source") == bundle.source and digest(parent) == bundle.parent_sha256,
                "Imported observation provenance mismatch.")
        require(parent.get("plan") in plans.DESIGNS, "Parent needs an explicit plan.")
        previous = plans.design(parent["plan"], builds, manifest)
        plans.extension(previous, design)
        entries, _ = _load(builds, manifest, previous, parent)
        require(len(entries) == previous["unique"] and all(map(_completed, entries.values())),
                "Only completed, successfully validated prior plans can be reused.")
    reused = set(entries)
    for sha, response in bundle.responses.items():
        require(sha in expected and sha not in entries, "Unexpected or duplicate request.")
        item = expected[sha]
        require(response.case == item["case"] and (response.request_sha256 == sha or
                (legacy and response.request_sha256 is None)), "Different request or case identity.")
        build = builds[item["case"]][item["arms"][0]]
        entries[sha] = (response, *validate(build, response))
    return entries, reused


def import_completed(inventory, builds, manifest, target, previous, expected_sha256):
    """Start a fresh extension bound to a verified copy of the original observations."""
    require(digest(previous) == expected_sha256, "Unexpected source observations.")
    design = plans.design(target, builds, manifest)
    data = dict(**_binding(design, previous["source"]), responses={}, parent=deepcopy(previous),
                parent_sha256=expected_sha256)
    # Includes judgment validation against the target dataset and the original assessment.
    rescore(inventory, builds, manifest, data, plan=target)
    return data


def _progress(design, entries, reused, source):
    states = Counter(a["outcome"] for _, _, a in entries.values())
    completed = sum(map(_completed, entries.values()))
    pending = [r["request_sha256"] for r in design["requests"] if r["request_sha256"] not in entries]
    shared = sum(len(r["arms"])-1 for r in design["requests"] if r["request_sha256"] in entries)
    # A scripted fixture has no transmission history, regardless of the outcome being tested.
    transmitted = (len(entries) - states["interrupt_before"] - states["skipped"]) if source == "recorded" else 0
    inherited = len(reused) if source == "recorded" else 0
    complete = completed == design["unique"]
    return dict(planned_unique=design["unique"], completed=completed, pending=len(pending),
                missing=states["missing"], failed_attempts=sum(states[k] for k in ("http_error", "provider_failure",
                                                                                 "timeout", "invalid")),
                ambiguous_or_interrupted=states["interrupt_before"]+states["interrupt_after"]+states["timeout"],
                invalid_responses=states["invalid"], incomplete_assessments=states["received"]-completed,
                states=dict(states), shared_observations=shared, planned_aliases=design["slots"]-design["unique"],
                reused=len(reused), new_authorized_attempts=0, remaining_authorized_capacity=0,
                imported_historical_attempts=inherited, new_transmissions=transmitted-inherited,
                total_historical_attempts=transmitted, complete=complete,
                status="partial" if not complete else "screening" if design["name"] == "minimum" else "complete"), pending


def _costs(design, entries, reused, prices):
    def aggregate(rows):
        size = sum(r["request_bytes"] for r in rows)
        inputs = sum((r["request_bytes"]+3)//4 for r in rows)
        outputs = sum(r["output_tokens"] for r in rows)
        def measured(key):
            values = [getattr(entries[r["request_sha256"]][0], key) if r["request_sha256"] in entries else None
                      for r in rows]
            if None in values or not rows:
                return None
            return str(sum(map(amount, values))) if key == "billed_usd" else sum(values)
        return dict(requests=len(rows), input_proxy=inputs, output_ceiling=outputs,
                    estimated_usd=str(prices.cost(inputs, outputs)) if prices else None,
                    reservation_usd=str(prices.cost(size, outputs)) if prices else None,
                    reported_input_tokens=measured("input_tokens"), reported_output_tokens=measured("output_tokens"),
                    billed_usd=measured("billed_usd"))
    rows = design["requests"]
    return dict(reused=aggregate([r for r in rows if r["request_sha256"] in reused]),
                incremental=aggregate([r for r in rows if r["request_sha256"] not in reused]),
                cumulative=aggregate(rows))


def rescore(inventory, builds, manifest, data, prices=None, *, plan=None):
    design = plans.design(plan or "full", builds, manifest)
    _check_manifest(inventory, builds, design)
    legacy = plan is None and "plan" not in data
    entries, reused = _load(builds, manifest, design, data, legacy=legacy)
    progress, pending = _progress(design, entries, reused, data["source"])
    result = dict(**_binding(design, data["source"]), observations_sha256=digest(data),
                  parent_sha256=data.get("parent_sha256"), unique_observations=len(entries),
                  external_attempts=0, scoring="requirements-v1", paired={}, progress=progress,
                  pending_requests=pending, costs=_costs(design, entries, reused, prices))
    for group, dataset in (("dev", inventory.dev), ("supplemental", inventory.supplement)):
        cohort = design["populations"][group]
        subset = _subset(dataset, cohort["cases"])
        result[group] = {a: _report(subset, a, builds, entries, prices) for a in cohort["arms"]}
        result["paired"][group] = _paired(result[group], subset, builds, entries, prices)
        if group == "dev":
            result["development_controls"] = {
                name: _f1(scoring.evaluate(subset, obs.baseline(subset, name, split="dev"))["micro"])
                for name in scoring.BASELINES}
    eligible = (progress["status"] == "complete" and not legacy and data["source"] == "recorded")
    result["development_shortlist"] = shortlist(result["dev"]) if eligible else None
    return result


def history_replay():
    # Pinned in the earlier compression measurements. Only A had an observed answer.
    pins = {"A": compression.HISTORICAL[persistent_prompt.VERSION],
            "B": "3c52dc78ef45d84bf662ba1cbd43378b37496a1465a04f031bead502f0a6f448",
            "E": compression.HISTORICAL[behavioral.VERSION],
            "F": "b33018b28e5e0da820025e65019263b8b084750b75122bd5b1d82ec81d28d6ea"}
    with fixed_limits():
        audit = allocation.historical()
        require((audit["missing"], audit["candidate_coordinates"]) == (150, 485))
        prepared, _, _, _ = scripts.historical_inputs()
        for name, sha in pins.items():
            arm = ARMS[name]
            gen = persistent_prompt.build(prepared, version=arm.version, evidence_format=arm.format)
            metrics, _ = compression._measure(gen, arm.version, arm.format, None)
            require(metrics["request_sha256"] == sha)
    return dict(source="archived", observed="A", request_sha256=pins, unavailable=list("CDGH"),
                allocation=audit, external_attempts=0, artifact_sha256=history.PINS,
                scores={k: scoring.evaluate(history.suite(), history.recorded(k, local=True))
                        for k in ("failure", "v5")})
