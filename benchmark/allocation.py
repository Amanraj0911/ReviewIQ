"""Offline paired allocation measurements. No credentials, providers, or model execution."""
import argparse
from collections import Counter
import difflib
import json
import os
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from unittest.mock import patch

from reviewiq import allocation, context_retrieval, persistent_prompt as prompt, review_context
from reviewiq.domain import PullRequest
from reviewiq.evidence import MAX_CATALOG_LINES
from reviewiq.index import source_lines
from . import behavioral as fixtures, compression
from .correctness.suite import Input, digest, load


POLICIES = (allocation.EXISTING, allocation.ADAPTIVE)


def example(base, head, criteria, renames=None):
    """Construct a patch and pins from synthetic snapshots, independent of measurements."""
    renames = renames or {}
    changes = []
    for path in sorted((set(base) - set(renames.values())) | set(head)):
        old = renames.get(path, path)
        diff = difflib.unified_diff(base.get(old, "").splitlines(), head.get(path, "").splitlines(), lineterm="")
        body = "\n".join(list(diff)[2:])
        if body:
            changes.append(dict(path=path, patch=body))
    return Input(repository_id=801, base=digest(base), head=digest(head), title="Review proposed changes",
                 criteria=[dict(criterion=i, text=t) for i, t in enumerate(criteria, 1)],
                 sources=dict(base=base, head=head), files=changes, previous_paths=renames, limitations=[])


def payment():
    method = """bool Begin(Payment payment) {
    if (payment.Exists) {
        if (payment.Pending) {
            return false;
        }
        return Policy.CanRetry(payment);
    }
    ledger.Record(payment);
    return true;
}
bool Unrelated() {
    return false;
}
"""
    caller = """bool Pay(Payment payment) {
    if (!Begin(payment)) {
        return false;
    }
    return gateway.Charge(payment);
}
"""
    policy = """static bool CanRetry(Payment payment) {
    return payment.Failed;
}
"""
    base = {"Ledger.cs": method, "Service.cs": caller, "Policy.cs": policy}
    head = base | {"Ledger.cs": method.replace("Policy.CanRetry(payment)", "false")}
    item = example(base, head, ["Reject previously successful duplicates.", "Reject pending duplicates.",
                                "Failed payments can be retried."])
    # Deliberately narrow, known hits. No information from the annotated spans is used in retrieval.
    hits = [("Service.cs", 5, 5), ("Policy.cs", 2, 2), ("Ledger.cs", 5, 7)]
    targets = [("Ledger.cs", 1, 10), ("Service.cs", 1, 6), ("Policy.cs", 1, 3)]
    return item, hits, targets


def competing():
    # Four distinct small methods compete with a retrieved, oversized body.
    gate = "def gate(x):\n    return x > 0\n"
    base = {"gate.py": gate, "long.py": "def large(x):\n" + "    x = increment(x)\n"*90 + "    return x\n"}
    hits, targets = [("long.py", 1, 48)], [("long.py", 1, 92)]
    for i in range(4):
        path = f"stage{i}.py"
        lines = [f"def stage{i}(event):"] + [
            f"    event = apply_rule_{j:02d}(event, account_configuration, request_context)" for j in range(23)
        ] + ["    return event"]
        base[path] = "\n".join(lines) + "\n"
        hits.append((path, 1, 25))
        targets.append((path, 1, 25))
    item = example(base, base | {"gate.py": gate.replace(">", ">=")},
                   ["Check all processing stages.", "Check that the boundary is accepted."])
    return item, hits, targets


class OfflineSearch(fixtures.ScriptedSearch):
    def __init__(self, sources, offers):
        super().__init__(sources)
        self.offers = offers
        self.calls = []

    def search(self, config, queries, pr, sha, text, options, seed):
        result = super().search(config, queries, pr, sha, text, options, seed)
        side = "base" if sha == pr.base else "head"
        hits = self.offers
        if isinstance(hits, dict):
            hits = hits.get((pr.criteria.index(text)+1, side), [])
        if hits is not None:
            result["results"] = [
                dict(path=path, start_line=a, end_line=b, rank=i, similarity=1/i,
                     text="\n".join(source_lines(self.sources[side][path])[a-1:b]))
                for i, (path, a, b) in enumerate(hits, 1)]
        self.calls.append((text, sha, digest(result)))
        return result


def assemble(item, policy, offers=None, budget=review_context.ContextBudget()):
    """Time optional allocation alone. Capture the actual ordered search results for parity."""
    pr = PullRequest(repo="synthetic/example", repository_id=item.repository_id, number=1, branch="topic",
                     base=item.base, head=item.head, title=item.title, key="REQ-1", summary=item.title,
                     criteria=[c.text for c in item.criteria], limitations=item.limitations,
                     files=[f.model_dump() for f in item.files])
    provider = OfflineSearch(item.sources, offers)
    times = []

    def timed(fn):
        def measure(*args):
            start = perf_counter_ns()
            value = fn(*args)
            times.append(perf_counter_ns()-start)
            return value
        return measure

    control = review_context._Selection
    with (patch.object(review_context, "_snapshots", return_value=item.sources),
          patch.object(context_retrieval, "_search", side_effect=provider.search),
          patch.object(control, "surrounding", timed(control.surrounding)),
          patch.object(control, "support", timed(control.support)),
          patch.object(allocation, "allocate", timed(allocation.allocate))):
        ctx = review_context.assemble(pr, None, provider, previous_paths=item.previous_paths,
                                      budget=budget, allocation_policy=policy, review_id="offline-"+item.head)
    return ctx, provider.calls, sum(times)/1e6


def _check(ok):
    if not ok:
        raise ValueError("Offline allocation integrity or replay mismatch.")


def _coverage(truths, coords):
    return [any(all(span.points() <= coords for span in spans) for spans in t.alternatives) for t in truths]


def _blocks(targets, coords):
    status = Counter()
    for path, start, end in targets:
        for side in ("base", "head"):
            mask = [(side, path, n) in coords for n in range(start, end+1)]
            status["complete" if all(mask) else "partial" if any(mask) else "absent"] += 1
            status["internal_holes"] += sum(not hit and any(mask[:i]) and any(mask[i+1:])
                                             for i, hit in enumerate(mask))
    return dict(status)


def _requests(ctx, tokenizer):
    prep = fixtures.prepared(ctx, ctx.pr.base)
    results = []
    for version in compression.VERSIONS:
        for fmt in compression.FORMATS:
            gen = prompt.build(prep, version=version, evidence_format=fmt)
            row, payload = compression._measure(gen, version, fmt, tokenizer)
            expected, _ = prompt._evidence(ctx)
            _check(payload["evidence"] == expected and gen.visible.catalog.entries == ctx.catalog.entries)
            _check(gen == prompt.build(prep, version=version, evidence_format=fmt))
            results.append(dict(**row, admitted=row["remaining"] >= 0))
    return results


def _measure(ctx, item, truths, targets, tokenizer):
    data = ctx.report
    rows = data["evidence"]
    coords = {(r["side"], r["path"], r["line"]) for r in rows}
    _check(len(coords) == len(rows) and ctx.mandatory_complete)
    for r in rows:
        side, path, n = r["side"], r["path"], r["line"]
        _check(r["quote"] == source_lines(item.sources[side][path])[n-1]
               and r["revision"] == getattr(item, side) and r["repository_id"] == item.repository_id
               and bool(r["ref_id"]) == bool(r["quote"].strip()))
        if r["ref_id"]:
            _check(ctx.resolve(r["ref_id"])[1] is None)
    selected, offered = set(), set()
    occurrences = 0
    coverage = []
    for search in data["retrieval"]["searches"]:
        side = search["side"]
        hits = [(side, h["path"], n) for h in search["hits"] for n in range(h["start"], h["end"]+1)]
        visible = coords.intersection(hits)
        occurrences += sum(k in coords for k in hits)
        selected.update(visible)
        offered.update(hits)
        coverage.append(dict(criterion=search["criterion"], side=side,
                             offered=len(set(hits)), selected=len(visible)))
    budget, spent = data["budget"]["limits"], data["budget"]["used"]
    _check(spent["total"] == sum(1+len(r["quote"].encode()) for r in rows) <= budget["total"])
    _check(len(rows)+len(data["hunks"]) <= MAX_CATALOG_LINES)
    return dict(unique_lines=len(rows), citable=len(ctx.catalog.entries),
                base=sum(k[0] == "base" for k in coords), head=sum(k[0] == "head" for k in coords),
                mandatory=sum(r["role"] == "changed" for r in rows),
                labeled_coverage=_coverage(truths, coords), independent_blocks=_blocks(targets, coords),
                selected_hit_lines=len(selected), offered_lines=len(offered), coverage=coverage,
                duplicate_occurrences_avoided=occurrences-len(selected),
                allocated=spent, remaining_bytes=budget["total"]-spent["total"],
                utilization_pct=round(100*spent["total"]/budget["total"], 2),
                allocation=data.get("allocation"), serialized=_requests(ctx, tokenizer))


def compare(item, offers=None, targets=(), truths=(), *, tokenizer=None, repeats=3,
            budget=review_context.ContextBudget()):
    item.verified_lines()
    results = {}
    for policy in POLICIES:
        ctx, calls, first = assemble(item, policy, offers, budget)
        _check(len(calls) == 2*len(item.criteria))
        times = [first]
        for _ in range(repeats-1):
            other, again, elapsed = assemble(item, policy, offers, budget)
            _check(calls == again and ctx == other)
            times.append(elapsed)
        mandatory = [r for r in ctx.report["evidence"] if r["role"] == "changed"]
        if policy == allocation.EXISTING:
            baseline = (mandatory, calls, ctx.report["budget"]["limits"])
        _check(baseline == (mandatory, calls, ctx.report["budget"]["limits"]))
        results[policy] = dict(**_measure(ctx, item, truths, targets, tokenizer),
                               median_allocation_ms=round(median(times), 4))
    return dict(policies=results, mandatory_equal=True, deterministic=True, calls_per_assembly=len(calls),
                candidates_sha256=digest(calls), limits=baseline[2])


def historical():
    """Inspect archived coordinates only. Never fill missing rows with reconstructed text."""
    root = Path(__file__).resolve().parents[1] / "test-results/phase3h5b-attempt2"
    audit = json.loads((root / "audit.json").read_bytes())["preparation"]
    prep, _, _, control = fixtures.historical_inputs()
    for version in compression.VERSIONS:
        _check(control["size"][version]["request_sha256"] == compression.HISTORICAL[version])
    visible = {(r["side"], r["path"], r["line"]) for r in prep.context.report["evidence"]}
    hits = {(s["side"], h["path"], n) for s in audit["searches"] for h in s["hits"]
            for n in range(h["start"], h["end"]+1)}
    budget = audit["summary"]["budget"]
    return dict(reallocation=False, reason="omitted_source_unavailable", visible=len(visible),
                candidate_coordinates=len(hits), missing=len(hits-visible), used=budget["used"],
                unused=budget["limits"]["total"]-budget["used"]["total"], controls=compression.HISTORICAL,
                recorded_v5=control["historical_v5"])


def experiment(*, history=False, local_tokens=False):
    suite = load()
    tokenizer, token_version = compression._tokenizer() if local_tokens else (None, None)
    with patch.dict(os.environ, REVIEWIQ_PERSISTENT_BUDGET="131072", REVIEWIQ_PERSISTENT_OUTPUT_TOKENS="8192"):
        dev = {key: compare(case.review_input, truths=case.labels.requirements, tokenizer=tokenizer)
               for key, case in suite.select("dev").items()}
        pressure = {key: compare(case.review_input, truths=case.labels.requirements, tokenizer=tokenizer,
                                 budget=review_context.ContextBudget(total=256))
                    for key, case in suite.select("dev").items()}
        _check(all(v["candidates_sha256"] == pressure[k]["candidates_sha256"] for k, v in dev.items()))
        cases = {name: compare(*fixture(), tokenizer=tokenizer)
                 for name, fixture in (("payment", payment), ("competing", competing))}
        report = dict(dataset=suite.fingerprint, split="dev", dev=dev, pressure=pressure, synthetic=cases,
                      tokenizers=token_version, trials=3, live_requests=0)
        if history:
            report["historical"] = historical()
    return report


def markdown(report):
    out = ["# Offline allocation comparison", "",
           "Each case has one candidate fingerprint and identical mandatory rows, pins and limits. "
           "Determinism excludes timing. Times are medians of three optional selections in milliseconds. "
           "All hits are scripted. No provider or model was called. Local counts, if enabled, use Jina.", "",
           "## Frozen development inputs", "",
           "The pressure run lowers only the total raw limit to 256 bytes for both policies.", "",
           "| Run | Policy | ACs with a full labeled alternative | Lines | Bytes | Median of case medians (ms) |",
           "|---|---|---|---|---|---|"]
    for group in ("dev", "pressure"):
        for policy in POLICIES:
            rows = [case["policies"][policy] for case in report[group].values()]
            coverage = [value for r in rows for value in r["labeled_coverage"]]
            out.append(f"| {group} | {policy} | {sum(coverage)}/{len(coverage)} | {sum(r['unique_lines'] for r in rows)} | "
                       f"{sum(r['allocated']['total'] for r in rows)} | {median(r['median_allocation_ms'] for r in rows):.4f} |")
    out += ["", "## Per input", "",
            "The three block columns use separately annotated synthetic ranges. A dash means no such labels. "
            "JSON includes candidate and request hashes, coverage per criterion and revision, capacity, "
            "selection limits and admission for each version and format.", "",
            "| Input | Policy | Base | Head | Mandatory | Full | Partial | Missing | Duplicate occurrences avoided | "
            "Raw B | Unused B | Redistributed B | V5 rows B | V5 grouped B | V6 rows B | V6 grouped B | ms |",
            "|"+"---|"*17]
    pressure = {"pressure " + key: value for key, value in report["pressure"].items()}
    for name, case in (report["dev"] | pressure | report["synthetic"]).items():
        for policy, m in case["policies"].items():
            blocks = m["independent_blocks"]
            out.append("| " + " | ".join(map(str, [name, policy, m["base"], m["head"], m["mandatory"],
                       *[blocks.get(k, 0) if blocks else "-" for k in ("complete", "partial", "absent")],
                       m["duplicate_occurrences_avoided"], m["allocated"]["total"], m["remaining_bytes"],
                       (m["allocation"] or {}).get("redistributed_bytes", 0),
                       *[r["request_bytes"] for r in m["serialized"]], m["median_allocation_ms"]])) + " |")
    if "historical" in report:
        h = report["historical"]
        out += ["", f"The archive lacks source for {h['missing']} of {h['candidate_coordinates']} hit coordinates. "
                "Both uncompressed control hashes match. No historical reallocation was simulated."]
    return "\n".join(out) + "\n"


def coverage_audit(report):
    """Compare the exact same labeled criterion in the two runs and both policies."""
    categories = {(True, True): "both", (True, False): "existing_only",
                  (False, True): "adaptive_only", (False, False): "neither"}
    rows, counts = [], {}
    for group in ("dev", "pressure"):
        totals = dict.fromkeys(categories.values(), 0)
        for case, result in report[group].items():
            control, adaptive = (result["policies"][p]["labeled_coverage"] for p in POLICIES)
            for criterion, pair in enumerate(zip(control, adaptive, strict=True), 1):
                category = categories[pair]
                totals[category] += 1
                rows.append(dict(run=group, case=case, criterion=criterion, category=category))
        counts[group] = totals
    return dict(counts=counts, rows=rows)


def _audit(report, original):
    _check(original["dataset"] == report["dataset"])
    for group in ("dev", "pressure", "synthetic"):
        _check(original[group].keys() == report[group].keys())
        for key, case in report[group].items():
            before = original[group][key]
            _check(case["candidates_sha256"] == before["candidates_sha256"] and case["limits"] == before["limits"])
            control = case["policies"][allocation.EXISTING]
            old = before["policies"][allocation.EXISTING]
            _check(control["allocated"] == old["allocated"] and control["mandatory"] == old["mandatory"])
            _check([r["request_sha256"] for r in control["serialized"]] ==
                   [r["request_sha256"] for r in old["serialized"]])
    previous, current = coverage_audit(original), coverage_audit(report)
    lines = ["## Per-criterion evidence coverage", "",
             "| Run | Case | Criterion | Original comparison | Follow-up comparison |",
             "|---|---|---|---|---|"]
    for a, b in zip(previous["rows"], current["rows"], strict=True):
        _check((a["run"], a["case"], a["criterion"]) == (b["run"], b["case"], b["criterion"]))
        lines.append(f"| {b['run']} | {b['case']} | {b['criterion']} | {a['category']} | {b['category']} |")
    report["coverage_audit"] = dict(original=previous, followup=current)
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--local-tokens", action="store_true")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--out", action="store_true")
    output.add_argument("--audit", action="store_true", help="Compare with saved measurements and write only to phase3h5c5-audit")
    args = parser.parse_args()
    report = experiment(history=args.history, local_tokens=args.local_tokens)
    summary = markdown(report)
    if args.out or args.audit:
        root = Path(__file__).resolve().parents[1] / "test-results/phase3h5c5"
        if args.audit:
            original = json.loads((root / "measurements.json").read_bytes())
            summary += "\n" + _audit(report, original)
            root = root.with_name("phase3h5c5-audit")
        root.mkdir(parents=True, exist_ok=True)
        (root / "measurements.json").write_text(json.dumps(report, indent=2, allow_nan=False)+"\n", encoding="utf8")
        (root / "measurements.md").write_text(summary, encoding="utf8")
    print(summary)


if __name__ == "__main__":
    main()
