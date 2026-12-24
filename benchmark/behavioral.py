"""Offline contract exercises. No model outputs are sampled. Use --history for pinned local replay."""
import argparse
from collections import Counter
from copy import deepcopy
import hashlib
import json
import os
from unittest.mock import patch

from reviewiq import behavioral, connectors, engine, persistent_prompt as prompt, review_context
from reviewiq.domain import PullRequest
from reviewiq.embeddings import Identity
from reviewiq.preparation import PreparedReview
from reviewiq.preparation_inputs import RevisionPin

from .correctness.observations import Run
from .correctness.scoring import evaluate
from .correctness.suite import load

DEV = ("req-001", "req-002", "req-009", "req-013", "req-029")


class ScriptedSearch:
    """Offer whole files from these small synthetic snapshots in path order."""
    identity = Identity("offline", "fixture", 3, "words/fixture", {})

    def __init__(self, sources):
        self.sources = sources

    def count(self, text):
        return len(text.split())

    def search(self, config, queries, pr, sha, text, options, seed):
        files = self.sources["head" if sha == pr.head else "base"]
        hits = [dict(path=path, text=source.removesuffix("\n"), start_line=1,
                     end_line=len(source.splitlines()), rank=i, similarity=1/i)
                for i, (path, source) in enumerate(sorted(files.items())[:options.top_k], 1)]
        return dict(repository=dict(provider="github", owner="synthetic", name="example",
                                    external_id=pr.repository_id), sha=sha,
                    strategy=options.chunking.strategy(self.identity.tokenizer),
                    model=dict(name=self.identity.name, version=self.identity.revision, dimensions=3),
                    results=hits)


def prepared(ctx, tip):
    pr = ctx.pr
    pin = RevisionPin(pr.repository_id, pr.number, tip, pr.head, pr.target, pr.branch, pr.title, len(pr.files))
    return PreparedReview(ctx, {}, pin)


def development(item):
    """Only accepts the separate, model-visible input object."""
    pr = PullRequest(repo="synthetic/example", repository_id=item.repository_id, number=1, branch="topic",
                     base=item.base, head=item.head, title=item.title, key="REQ-1", summary=item.title,
                     criteria=[c.text for c in item.criteria], limitations=item.limitations,
                     files=[f.model_dump() for f in item.files])
    search = ScriptedSearch(item.sources)
    with (patch.object(review_context, "_snapshots", return_value=item.sources),
          patch("reviewiq.context_retrieval._search", side_effect=search.search)):
        ctx = review_context.assemble(pr, None, search, previous_paths=item.previous_paths,
                                      review_id="offline-" + item.head)
    return prepared(ctx, item.base)


def refs(ctx):
    return {(line.side, line.path, line.line): ref for ref, line in ctx.catalog.entries.items()}


def answer(number, status, condition, effect, expected, observed, after, evidence, *,
           before=None, change="uncompared", contrary=(), reason=None):
    relation = {"met": "matches", "gap": "conflicts", "unknown": "unclear"}[status]
    facts = dict(condition=condition, effect=effect, expected=expected, observed=observed, after=after,
                 change=change, relation=relation, counterevidence=list(contrary),
                 sufficiency="insufficient" if status == "unknown" else "sufficient")
    if before:
        facts["before"] = before
    return dict(criterion=number, status=status, reason=reason or after, evidence=evidence, behavior=facts)


def scripts(key, ctx):
    """Handwritten development answers, independent of the label file."""
    ids = refs(ctx)

    def head(path, line):
        return ids["head", path, line]

    def old(path, line):
        return ids["base", path, line]

    if key in ("req-001", "req-002"):
        veto = key == "req-001"
        citations = [old("Queue.cs", 6), head("Queue.cs", 6), head("Queue.cs", 2), head("Queue.cs", 3)]
        first = answer(1, "met", "Previously completed job", "Worker runs again", "absent", "absent",
                       "Start rejects the job before Run.", citations, change="replaced",
                       before="The policy refused completed work.")
        second = answer(2, "gap" if veto else "met", "Existing failed job resubmitted", "Worker runs",
                        "occurs", "absent" if veto else "occurs",
                        "Start rejects all repeats before Run." if veto else "The inline exception reaches Run.",
                        citations + ([head("Rule.cs", 2)] if veto else [head("Queue.cs", 7)]),
                        before="The helper admitted failed jobs.", change="replaced")
        if veto:
            second["finding"] = dict(title="Retain eligibility for failed work", anchor=head("Queue.cs", 6))
        return [first, second]
    if key == "req-009":
        row = answer(1, "gap", "Booking is active", "Confirmation stores Confirmed", "described", "described",
                     "Success stores Waiting despite the test expectation.",
                     [old("Booking.cs", 3), head("Booking.cs", 2), head("Booking.cs", 3), head("Booking.cs", 4)],
                     before="Success stored Confirmed.", change="replaced", contrary=[head("BookingTests.cs", 4)])
        row["finding"] = dict(title="Set the confirmed state before returning success")
        return [row]
    if key == "req-013":
        return [answer(1, "unknown", "A failed job is resubmitted", "Worker runs", "occurs", "unknown",
                       "Retry entry point and caller are unavailable.", [])]
    if key == "req-029":
        row = answer(1, "gap", "Room acquisition fails", "Confirm the room", "absent", "occurs",
                     "The nonempty failure token takes the caller's success branch.",
                     [old("rooms.py", 2), head("rooms.py", 2), head("schedule.py", 4), head("schedule.py", 5)],
                     before="False suppressed confirmation.", change="replaced")
        row["finding"] = dict(title="Check the lock result before confirming a booking")
        return [row, answer(2, "unknown", "Booking confirmed", "Notify within one minute", "described",
                            "unknown", "Notification code and timing are unavailable.", [])]
    raise ValueError("No script for this case.")


def challenges(rows):
    wrong_met = deepcopy(rows)
    wrong_met[1].pop("finding")
    wrong_met[1].update(status="met", reason="The retry remains available.")
    wrong_gap = deepcopy(rows)
    wrong_gap[0].update(status="gap", reason="Repeated completion is a violation.")
    matching = deepcopy(wrong_met)
    matching[1]["behavior"]["relation"] = "matches"
    invented = deepcopy(matching)
    invented[1]["behavior"].update(observed="occurs", after="The worker runs through the policy.")
    return dict(wrong_met=wrong_met, wrong_gap=wrong_gap, false_match=matching, invented_facts=invented)


def measure(prep):
    versions = {}
    data = None
    for version in (prompt.VERSION, behavioral.VERSION):
        generation = prompt.build(prep, version=version)
        payload = json.loads(generation.prompt.split("\nDATA\n", 1)[1])
        if payload.pop("version") != version or (data is not None and payload != data):
            raise ValueError("The control payload changed.")
        data = payload
        size = generation.size
        body = connectors.generation_body(generation.prompt, generation.schema, size["output_tokens"])
        wire = prompt._json(body).encode()
        if len(wire) != size["request_bytes"]:
            raise ValueError("Request size mismatch.")
        versions[version] = dict(**size, schema_bytes=len(prompt._json(generation.schema).encode()),
                                 remaining=size["limit"] - size["estimated_units"],
                                 request_sha256=hashlib.sha256(wire).hexdigest())
    return versions


def adapt(rows, v6):
    """Project a scripted response onto the selected contract without modifying it."""
    values = deepcopy(rows)
    if not v6:
        for row in values:
            row["evidence"] += row.pop("behavior")["counterevidence"]
    return values


def score(suite, key, ctx, rows, v6):
    values = adapt(rows, v6)
    diag = {}
    checks, findings, _ = engine.validate_persistent(ctx, values, with_behavior=v6, diagnostics=diag)
    predictions = [dict(criterion=c["criterion"], status=c["status"], origin=o["origin"])
                   for c, o in zip(checks, diag["outcomes"], strict=True)]
    run = Run(schema_version="observations-v1", dataset=suite.version, fingerprint=suite.fingerprint,
              split="dev", case=key, strategy="recorded",
              configuration=dict(prompt=behavioral.VERSION if v6 else prompt.VERSION),
              cases={key: dict(generation="received", assessments=predictions, findings=len(findings))})
    result = evaluate(suite, run)
    counts = result["micro"]["counts"]
    return dict(outcomes=[r["outcome"] for r in result["cases"][key]["criteria"]],
                accepted=diag["accepted"], explicit_unknown=diag["model_unknown"], rejected=diag["breakdown"],
                correct=counts["correct"], findings=len(findings), tp=counts["tp"], fn=counts["fn"],
                unresolved_defects=counts["unresolved_defects"])


def experiment():
    suite = load()
    cases = {}
    for key in DEV:
        prep = development(suite.select("dev", key)[key].review_input)
        ctx = prompt.build(prep, version=behavioral.VERSION).visible
        valid = scripts(key, ctx)
        probes = {"consistent": valid}
        if key == "req-001":
            probes.update(challenges(valid))
        cases[key] = dict(size=measure(prep), probes={
            name: {v: score(suite, key, ctx, rows, v == "v6") for v in ("v5", "v6")}
            for name, rows in probes.items()})
    tally = Counter(o for c in cases.values() for o in c["probes"]["consistent"]["v6"]["outcomes"])
    return dict(kind="scripted validator probes only", dataset=suite.fingerprint, split="dev",
                correct_scripts=tally, cases=cases)


def historical_inputs():
    """Rehydrate only the transmitted catalog for a pinned local development observation."""
    from dataclasses import asdict
    from types import MappingProxyType
    from reviewiq.evidence import Catalog, Line, reference_id
    from .correctness import history as controls

    controls.recorded("v5", local=True)
    directory = controls.ROOT / "test-results/phase3h5b-attempt2"
    r = json.loads((directory / "report.json").read_text(encoding="utf8"))
    files, evidence, entries, changed = [], [], {}, []
    markers = {"hunk": "", "add": "+", "del": "-", "same": " "}
    for f in r["files"]:
        patch_text = "\n".join(markers[row["kind"]] + row["text"] for row in f["rows"])
        files.append(dict(path=f["path"], patch=patch_text))
    pr = PullRequest.model_validate({k: r[k] for k in PullRequest.model_fields if k in r} | {"files": files})

    def issue(side, path, n, quote, source, role, kind):
        line = Line(pr.repo, pr.repository_id, path, n, quote, "diff" if role == "changed" else "repository",
                    source, kind, side, getattr(pr, side))
        ref = reference_id(r["id"], line) if quote.strip() else None
        if ref:
            entries[ref] = line
        evidence.append(dict(ref_id=ref, role=role, **asdict(line)))

    for i, f in enumerate(r["files"], 1):
        for row in f["rows"]:
            if row["kind"] in ("add", "del"):
                old = row["kind"] == "del"
                side, n = ("base", row["old"]) if old else ("head", row["new"])
                changed.append((side, f["path"], n))
                issue(side, f["path"], n, row["text"], ("R" if old else "D")+str(i), "changed", row["kind"])
    for window in r["context"]:
        side, path = window["side"], window["path"]
        for n, quote in enumerate(window["text"].split("\n"), window["start"]):
            near = any((s, p) == (side, path) and abs(i - n) <= 2 for s, p, i in changed)
            issue(side, path, n, quote, window["id"], "surrounding" if near else "support",
                  "same" if near else "excerpt")
    catalog = Catalog(r["id"], MappingProxyType(entries), (), ())
    report = dict(review_id=r["id"], evidence=evidence, availability=r["diagnostics"]["availability"],
                  hunks=[dict(base_path=files[0]["path"], head_path=files[0]["path"], changes=changed)])
    prep = prepared(review_context.ReviewContext(pr, catalog, report, r["mandatory_complete"]), r["target_tip"])
    size = measure(prep)
    if size[prompt.VERSION]["request_sha256"] != "1a46ae667cf48aec5445da84f1d5fff89a60d33822944902361c1f6820754354":
        raise ValueError("Cannot reproduce original v5 dispatch.")
    proposals = (directory / "proposals.json").read_bytes()
    if hashlib.sha256(proposals).hexdigest() != "714b9073ef11ed71a4f6d0358e456478d3e49ad194f572da15f22ba78702d0c8":
        raise ValueError("The archived proposal record has changed.")
    original = [dict(criterion=c["criterion"], reason=c["reason"], status=c["status"],
                     evidence=[ref["id"] for ref in c["citations"]]) for c in json.loads(proposals)]
    checks, findings, rejected = engine.validate_persistent(prompt.build(prep).visible, original)
    if checks != r["checks"] or findings or rejected:
        raise ValueError("Historical validation changed.")

    ctx = prompt.build(prep, version=behavioral.VERSION).visible
    ids = refs(ctx)
    store = files[0]["path"]
    caller = store.replace("PaymentStore.cs", "PaymentService.cs")
    supporting = [ids["base", store, 33], ids["head", store, 33], ids["head", caller, 8],
                  ids["head", caller, 10], ids["head", caller, 14]]
    condition = "Same identifier and amount after failure, explicit retry"
    effect = "Reach another gateway attempt"
    gap = answer(3, "gap", condition, effect, "occurs", "absent",
                 "The unconditional rejection exits the caller before the gateway.", supporting,
                 before="A retryable state passed the conditional guard.", change="replaced")
    wrong = dict(gap, status="met", reason="Retry remains operational.")
    invented = answer(3, "met", condition, effect, "occurs", "occurs",
                      "The policy runs and dispatches another attempt.", original[2]["evidence"])
    unsure = answer(3, "unknown", condition, effect, "occurs", "unknown",
                    "I cannot establish whether the caller retries.", [])
    gap["finding"] = dict(title="Restore the conditional retry path", anchor=supporting[1])
    scripted = dict(wrong_verdict=wrong, invented_facts=invented, supported_gap=gap, uncertain=unsure)
    control = dict(size=size, historical_v5=dict(status=[c["status"] for c in checks],
                   citations=sum(len(c["evidence"]) for c in checks), findings=len(findings)))
    return prep, original, scripted, control


def history():
    prep, _, scripted, control = historical_inputs()
    ctx = prompt.build(prep, version=behavioral.VERSION).visible
    probes = {}
    for name, row in scripted.items():
        diag = {}
        results, issues, _ = engine.validate_persistent(ctx, [row], with_behavior=True, diagnostics=diag)
        probes[name] = dict(diag["outcomes"][2], proposed=row["status"], findings=len(issues),
                            detected=results[2]["status"] == "gap")
    return dict(**control, synthetic_v6_ac3_only=probes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true")
    args = parser.parse_args()
    with patch.dict(os.environ, REVIEWIQ_PERSISTENT_BUDGET="131072", REVIEWIQ_PERSISTENT_OUTPUT_TOKENS="8192"):
        results = experiment()
        if args.history:
            results["local_replay"] = history()
    print(json.dumps(results, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
