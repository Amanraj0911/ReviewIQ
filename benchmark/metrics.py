"""Score validated verdicts and findings against independently authored locations."""
from collections import Counter


def ratio(n, d):
    return n / d if d else None


def reference_counts(raw, catalog):
    counts = Counter()
    for item in raw:
        refs = item.get("evidence") if isinstance(item, dict) else None
        if isinstance(refs, list):
            counts["references"] += len(refs)
            counts["valid_ids"] += sum(isinstance(ref, str) and ref in catalog.entries for ref in refs)
    return counts["references"],counts["valid_ids"]


def score_case(labels, checks, findings, diagnostics, docs, references):
    counts = Counter()
    outcomes = []
    for path, line in labels["retrieval_targets"]:
        counts["targets"] += 1
        counts["retrieved"] += any(d["path"] == path and d["start"] <= line <= d["end"] for d in docs[:5])
    if checks is None:
        return counts, outcomes
    counts["received"] = diagnostics["received"]
    counts["accepted"] = diagnostics["accepted"]
    counts["rejected_items"] = diagnostics["rejected"]
    counts["references"],counts["valid_ids"] = references
    by_id = {f["criterion"]: f for f in findings}
    for i, (label, check) in enumerate(zip(labels["requirements"], checks, strict=True), 1):
        expected, actual = label["verdict"], check["status"]
        origin = "accepted"
        if actual == "unknown":
            if i in diagnostics["model_unknown"]:
                origin = "explicit_unknown"
            elif i in diagnostics["missing"]:
                origin = "missing"
            else:
                origin = "rejected"
        counts[origin + "_criteria"] += 1
        counts["criteria"] += 1
        counts["unknown"] += actual == "unknown"
        counts["correct"] += actual == expected and origin in {"accepted", "explicit_unknown"}
        finding = by_id.get(i)
        locations = {(r["path"], r["line"]) for r in check["evidence"] if r["side"] == "head"}
        if finding and finding["placement"] == "inline":
            locations.add((finding["path"], finding["line"]))
        matched = bool(finding and label["defect"] and locations.intersection(map(tuple,label["locations"])))
        counts["tp"] += matched
        counts["fp"] += bool(finding) and not matched
        counts["fn"] += bool(label["defect"]) and not matched
        counts["negative"] += expected == "met"
        counts["false_alarm"] += expected == "met" and bool(finding)
        outcomes.append(dict(criterion=i, expected=expected, actual=actual, origin=origin,
                             known_defect=label["defect"], matched_defect=matched))
    return counts, outcomes


def summarize(counts, mode):
    result = {"retrieval_recall_at_5":ratio(counts["retrieved"],counts["targets"])}
    if mode != "offline":
        result.update(acceptance=ratio(counts["accepted"],counts["received"]),
                      evidence_validity=ratio(counts["valid_ids"],counts["references"]),
                      unknown_rate=ratio(counts["unknown"],counts["criteria"]))
    if mode == "live":
        tp, fp, fn = (counts[key] for key in ("tp","fp","fn"))
        result.update(accuracy=ratio(counts["correct"],counts["criteria"]),
                      precision=ratio(tp,tp+fp), recall=ratio(tp,tp+fn),
                      f1=ratio(2*tp,2*tp+fp+fn),
                      false_positive_rate=ratio(counts["false_alarm"],counts["negative"]),
                      false_negative_rate=ratio(fn,tp+fn))
    return result
