"""Feasibility of the frozen evidence targets. Offline diagnostics only, separate from scores."""
import argparse
from hashlib import sha256
import sys

from benchmark.controlled.__main__ import offline

if __name__ == "__main__":
    sys.addaudithook(offline)

from benchmark import continuation, live_continuation, recovery
from benchmark.controlled import preflight
from . import spec
from .spec import check

OUT = spec.OUT.with_name("phase3h5c6b-final-audit")


def catalog(case, build):
    gen = build.generation
    refs = {}
    for ref in gen.visible.catalog.entries:
        line, error = gen.visible.resolve(ref)
        check(not error and ref in gen.prompt and line.repository_id == case.labels.repository_id)
        check(line.revision == getattr(case.labels, line.side))
        check(case.lines[line.side][line.path][line.line-1] == line.quote)
        refs[ref] = (line.side, line.path, line.line)
    check(len(set(refs.values())) == len(refs) == build.record["citable"])
    return refs


def alternatives(truth, cap, available, submitted=None):
    """Count distinct line coordinates, including both revisions. Preserve every OR alternative."""
    rows = []
    for spans in truth.alternatives:
        needed = set().union(*(span.points() for span in spans))
        missing = needed - available
        # All frozen targets include Head. Unknown must have no citations in either version.
        check(any(side == "head" for side, _, _ in needed))
        fits = len(needed) <= cap
        rows.append(dict(minimum=len(needed), coordinates=sorted(needed), fits_cap=fits,
                         unavailable=sorted(missing), reachable=fits and not missing,
                         visible_uncited=None if submitted is None else sorted((needed & available)-submitted)))
    return dict(criterion=truth.criterion, truth=truth.verdict, alternatives=rows,
                minimum=min(r["minimum"] for r in rows), fits_cap=any(r["fits_cap"] for r in rows),
                reachable=any(r["reachable"] for r in rows), decisive_truth=truth.verdict != "unverified")


def analyze(exp, report=None):
    """Use the development and supplemental inventories only. Never transfer answers between arms."""
    exp.verify()
    observed = {}
    if report is not None:
        for item in report["requests"]:
            key, arm = item["case"], item["arms"][0]
            check((key, arm) not in observed and item["request_sha256"] == exp.build(item).record["request_sha256"])
            observed[key, arm] = report["observations"]["responses"][item["request_sha256"]]
    cases = {}
    for suite in (exp.inventory.dev, exp.inventory.supplement):
        for key, case in suite.cases.items():
            builds = exp.builds[key]
            diff = preflight.differences(builds["A"].record, builds["C"].record)
            check(diff["dimensions"] == ["allocation_policy"])
            arms = {}
            for arm in "ABCE":
                build = builds[arm]
                refs = catalog(case, build)
                body = spec.serialize(build)
                sha = sha256(body).hexdigest()
                check(sha == build.record["request_sha256"] and build.record["admitted"])
                cap = build.generation.schema["items"]["properties"]["evidence"]["maxItems"]
                check(cap == 5)
                record = observed.get((key, arm))
                raw = continuation.structured(build, record["text"]) if record else None
                requirements = []
                for truth in case.labels.requirements:
                    row = raw[truth.criterion-1] if raw else None
                    cited = None
                    if row:
                        contrary = row.get("behavior", {}).get("counterevidence", [])
                        cited = {refs[k] for k in row["evidence"] + contrary}
                    entry = alternatives(truth, cap, set(refs.values()), cited)
                    if row:
                        entry.update(proposed=row["status"], submitted=sorted(cited))
                    requirements.append(entry)
                arms[arm] = dict(citable=len(refs), request_sha256=sha, request_bytes=len(body),
                                 cap=cap, observed=bool(record), requirements=requirements)
            cases[key] = dict(arms=arms, allocation_changes=diff["changed"])
    return dict(kind="Coordinate feasibility only. No scoring or judgments.", manifest_sha256=exp.manifest,
                observed_requests=len(observed), cases=cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", action="store_true", help="Include verified local recorded citations")
    args = parser.parse_args()
    exp = spec.Experiment()
    report = live_continuation.verified_archive(exp) if args.archive else None
    result = analyze(exp, report)
    check(OUT.resolve() == spec.ROOT/"test-results"/OUT.name)
    OUT.mkdir(exist_ok=True)
    path = OUT/("feasibility-recorded.json" if report else "feasibility.json")
    recovery.checkpoint(path, result)
    print(path.name, len(result["cases"]), "cases,", result["observed_requests"], "recorded requests")


if __name__ == "__main__":
    main()
