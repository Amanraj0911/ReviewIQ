"""Audit and rehearse the frozen minimum suffix offline. There is no execute option."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from benchmark.controlled.__main__ import offline

if __name__ == "__main__":
    sys.addaudithook(offline)

from benchmark import continuation as c, recovery
from benchmark.controlled import evaluation
from benchmark.correctness.suite import digest, read
from benchmark.correctness import scoring
from benchmark.screening import spec
from benchmark.screening.spec import check

OUT = spec.OUT.with_name("phase3h5c6b-audit")


def catalog(build, case):
    visible = build.generation.visible
    result = {}
    for ref in visible.catalog.entries:
        line, error = visible.resolve(ref)
        check(not error and ref in build.generation.prompt)
        check(line.repository_id == case.labels.repository_id and line.revision == getattr(case.labels, line.side))
        check(case.lines[line.side][line.path][line.line-1] == line.quote)
        result[ref] = dict(side=line.side, path=line.path, line=line.line, kind=line.kind,
                           revision=line.revision, quote=line.quote)
    return result


def controls(build, case, response, refs):
    """One-variable validator probes on copies. Never add them to an observation bundle."""
    rows = c.structured(build, response["text"])
    base, = [ref for ref, line in refs.items() if line["kind"] == "del"]
    caller = [ref for ref, line in refs.items() if line["side"] == "head"
              and line["path"] == "Queue.cs" and line["line"] in (2, 3)]
    check(len(caller) == 2 and base in rows[1]["evidence"] and base not in rows[0]["evidence"])

    def probe(data):
        value = evaluation.Response.model_validate(dict(response, text=json.dumps(data)))
        obs, audit = evaluation.validate(build, value)
        return [dict(**outcome, evidence=scoring._evidence(case, truth, prediction))
                for outcome, truth, prediction in zip(audit["outcomes"], case.labels.requirements,
                                                      obs.assessments, strict=True)]

    primary, secondary, missing = (deepcopy(rows) for _ in range(3))
    primary[0]["evidence"].append(base)
    secondary[0]["behavior"]["counterevidence"].append(base)
    missing[1]["evidence"].remove(base)
    full = deepcopy(primary)
    for row in full:
        row["evidence"].extend(caller)
    return dict(only_add_base_to_ac1=probe(primary), base_as_counterevidence_only=probe(secondary),
                remove_base_from_ac2=probe(missing), add_base_and_caller_path=probe(full))


def diagnose(exp, report):
    case = exp.inventory.dev.cases["req-001"]
    results = []
    for item in report["requests"]:
        arm = item["arms"][0]
        build = exp.build(item)
        refs = catalog(build, case)
        record = report["observations"]["responses"][item["request_sha256"]]
        raw = c.structured(build, record["text"])
        score = report["scores"]["dev"][arm]
        outcomes = score["validation"]["req-001"]["outcomes"]
        criteria = score["cases"]["req-001"]["criteria"]
        for row, truth, outcome, criterion in zip(raw, case.labels.requirements, outcomes, criteria, strict=True):
            ids = row["evidence"] + row.get("behavior", {}).get("counterevidence", [])
            points = {(refs[k]["side"], refs[k]["path"], refs[k]["line"]) for k in ids}
            alternatives = [set().union(*(s.points() for s in group)) for group in truth.alternatives]
            results.append(dict(arm=arm, criterion=truth.criterion, proposed=row["status"],
                                validation=outcome, expected=truth.verdict, schema_valid=True,
                                submitted=ids, resolved=len(ids), label_hits=len(points & set.union(*alternatives)),
                                missing_by_alternative=[sorted(a-points) for a in alternatives],
                                scored=criterion))
        if arm == "E":
            probes = controls(build, case, record, refs)
    return dict(original_assessments=results, verified_catalog=refs, diagnostic_copies_only=probes,
                provider_failures=report["scores"]["progress"]["failed_attempts"],
                ambiguous=report["scores"]["progress"]["ambiguous_or_interrupted"],
                independent_adjudication=None)


def rehearse(exp, plan):
    with TemporaryDirectory() as tmp:
        log = c.Rehearsal(exp, Path(tmp)/"offline", c.mock_pin(plan))
        handoffs = []

        def handle(request):
            index = len(handoffs)+2
            exp.check_wire(index, request.content)
            handoffs.append(sha256(request.content).hexdigest())
            return c.mock_response(c.scripted(exp, index))

        events = log.run(handle)
        check(handoffs == [item["request_sha256"] for item in plan["terms"]["queue"]])
        result = c.combined(log)
        check(result["simulated"] == handoffs)
        result["virtual_waits_seconds"] = [e["simulated_wait_seconds"] for e in events if e["event"] == "reserved"]
        return result


def markdown(plan):
    t = plan["terms"]
    budget = t["budget"]
    lines = [
        "# Minimum screening continuation proposal", "",
        "**Inactive. Zero additional attempts authorized.**", "",
        f'Proposed ID `{t["experiment"]}`  ',
        f'Authorization SHA-256 `{plan["authorization_sha256"]}`  ',
        f'Parent `{t["original"]["experiment"]}`  ',
        f'Original manifest `{t["original"]["manifest_sha256"]}`', "",
        "The digest covers the canonical JSON of `terms` in proposal.json, including the original pins, "
        "raw artifact hashes, separate recorded observation hashes, charged prefix, exact queue and amendment.", "",
        "## Proposed sequencing amendment", "",
        f'**{t["amendment"]["id"]}** permits advancing after either of these outcomes.', "",
        *["- " + rule for rule in t["amendment"]["continue_after"]], "",
        "Stop on any other error or uncertainty. Preserve every rejection and the original scoring rules. "
        "No model or candidate changes. The original experiment remains stopped.", "",
        "## Frozen order", "",
        "| Position | Case | Arm | Bytes | Reserve USD | Request SHA-256 |",
        "|---|---|---|---|---|---|",
    ]
    for row in t["queue"]:
        lines.append(f'| {row["position"]} | {row["case"]} | {row["arms"][0]} | {row["request_bytes"]} '
                     f'| {row["reserve_usd"]} | `{row["request_sha256"]}` |')
    lines += ["", f'Two attempts charged at USD {budget["used_usd"]}. At most ten additional attempts '
              f'at USD {budget["remaining_usd"]} for {budget["remaining_bytes"]:,} input bytes '
              f'plus ten full output allowances. Cumulative USD {budget["cumulative_usd"]} '
              f'leaves USD {budget["headroom_usd"]} below the USD 0.30 ceiling.', "",
              "Use only the original synthetic bodies and existing ReviewIQ free tier for gemini-3.5-flash-lite. "
              "One attempt per request, 12 cumulative. Keep 8,192 output tokens and the 45-second timeout. "
              "Wait 65 seconds initially and six seconds after each durable result before starting the next. "
              "No retries, redirects, substitutions, discovery, outside providers or billing changes.", "",
              "A future live implementation must verify fresh explicit consent for this fingerprint, recheck the "
              "original archive and all caps, then claim one fixed, independent directory exclusively. "
              "Any existing claim or uncertain state blocks a restart. This rehearsal has no live entry point.", ""]
    return "\n".join(lines)


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    exp = spec.Experiment()
    plan = c.proposal(exp)
    evidence = diagnose(exp, c.reconcile(exp))
    mock = rehearse(exp, plan)
    check(plan == c.proposal(exp))
    check(OUT.resolve() == spec.ROOT / "test-results" / OUT.name)
    OUT.mkdir(exist_ok=True)
    # Replaying the diagnostics must never overwrite an already approved proposal.
    for name, data in (("proposal.json", plan), ("diagnostics.json", evidence), ("mock-summary.json", mock)):
        path = OUT/name
        if path.exists():
            check(digest(read(path)) == digest(data))
        else:
            recovery.checkpoint(path, data)
    if not (OUT/"proposal.md").exists():
        recovery.atomic_write(OUT/"proposal.md", markdown(plan))
    print("Offline only. Additional external attempts 0. Mock handoffs", len(mock["simulated"]))
    print("Proposed fingerprint", plan["authorization_sha256"])


if __name__ == "__main__":
    main()
