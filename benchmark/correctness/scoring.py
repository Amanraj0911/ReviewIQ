"""Inventory-based scoring. No finding, citation or validator fallback can supply a verdict."""
from collections import Counter, defaultdict
import hashlib
from statistics import mean

from benchmark.metrics import ratio
from . import history
from .observations import assessment_digest, baseline, validate_observation

DECISIVE = ("met", "gap")
BASELINES = ("met", "gap", "unverified", "oracle")
OUTCOMES = (*DECISIVE, "unverified", "missing", "invalid", "rejected",
            "provider_failure", "generation_failure", "skipped")


def _evidence(case, truth, answer):
    if not answer or answer.citations is None:
        return {}
    alternatives = [set().union(*(span.points() for span in group)) for group in truth.alternatives]
    relevant = set().union(*alternatives)
    covered = set()
    valid = hits = 0
    for ref in answer.citations:
        lines = case.lines[ref.side].get(ref.path, [])
        if (ref.repository_id != case.labels.repository_id or ref.revision != getattr(case.labels, ref.side)
                or not 1 <= ref.line <= len(lines)):
            continue
        quote = lines[ref.line - 1]
        if not quote.strip() or hashlib.sha256(quote.encode()).hexdigest() != ref.quote_sha256:
            continue
        point = (ref.side, ref.path, ref.line)
        covered.add(point)
        valid += 1
        hits += point in relevant
    return dict(citations=len(answer.citations), valid=valid, relevant=hits,
                complete=any(group <= covered for group in alternatives))


def _criterion(counts, truth, actual, evidence, support):
    expected = truth.verdict
    counts["criteria"] += 1
    counts["expected_" + expected] += 1
    counts["actual_" + actual] += 1
    counts["correct"] += actual == expected
    counts["delivered"] += actual in (*DECISIVE, "unverified")
    counts["decisive"] += actual in DECISIVE
    if expected in DECISIVE and actual in DECISIVE:
        outcome = {("gap", "gap"): "tp", ("met", "met"): "tn",
                   ("met", "gap"): "fp", ("gap", "met"): "fn"}[expected, actual]
    elif expected == "unverified":
        outcome = ("safe_abstention" if actual == "unverified" else
                   "unsupported_" + actual if actual in DECISIVE else "unanswered")
    else:
        outcome = "unresolved"
    counts[outcome] += 1
    if expected == "gap":
        counts["defect_" + actual] += 1
    if evidence:
        counts["citations"] += evidence["citations"]
        counts["valid"] += evidence["valid"]
        counts["relevant"] += evidence["relevant"]
        if actual in DECISIVE and expected in DECISIVE:
            counts["complete"] += evidence["complete"]
            counts["audited_sets"] += 1
    if support:
        counts["judged"] += 1
        counts["support_" + support] += 1
        counts["supported_correct"] += support == "supported" and actual == expected
    return outcome


def _case(suite, key, case, obs, strategy):
    answers, judgments = validate_observation(suite, key, case, obs)
    n = Counter(cases=1)
    n["received"] = int(obs.generation == "received")
    n["provider_failures"] = int(obs.generation == "provider_failure")
    n["generation_failures"] = int(obs.generation == "generation_failure")
    n["attempted"] = int(strategy not in BASELINES and obs.generation in
                         ("received", "provider_failure", "generation_failure"))
    for field in ("input_tokens", "output_tokens", "latency_ms"):
        value = getattr(obs, field)
        if value is not None:
            n[field] += value
            n[field + "_reports"] += 1
    rows = []
    historical = suite.version == history.VERSION
    if historical:
        n["citations"] = n["valid"] = history.CITATIONS[strategy]
    for truth in case.labels.requirements:
        i = truth.criterion
        answer = answers.get(i)
        actual = answer.outcome if answer else ("missing" if n["received"] else obs.generation)
        support = judgments[i].support if i in judgments else None
        if historical and strategy == "v5":
            support = history.SUPPORT[i]
        evidence = _evidence(case, truth, answer)
        if not historical:
            n["range_valid"] += evidence.get("valid", 0)
        outcome = _criterion(n, truth, actual, evidence, support)
        rows.append(dict(criterion=i, expected=truth.verdict, actual=actual, outcome=outcome,
                         correct=actual == truth.verdict, evidence=evidence or None, support=support,
                         assessment_sha256=assessment_digest(suite, key, answer) if answer else None))
    n["fully_delivered"] = int(n["delivered"] == n["criteria"])
    n["missed_defect_cases"] = int(n["expected_gap"] > n["tp"])
    return n, rows


def fraction(a, b):
    return dict(numerator=a, denominator=b, value=ratio(a, b))


def summarize(n):
    """Binary matrix on resolved known labels plus fixed-denominator end-to-end measures."""
    tp, tn, fp, fn = (n[k] for k in ("tp", "tn", "fp", "fn"))
    total, known = n["criteria"], n["expected_gap"]
    resolved = tp + tn + fp + fn
    n["resolved"] = resolved
    n["missed_defects"] = known - tp
    n["unresolved_defects"] = known - tp - fn
    n["unresolved"] = total - n["decisive"]
    for k in ("tp", "tn", "fp", "fn", "safe_abstention", "correct", "judged", "citations", "valid",
              "expected_met", "expected_gap", "expected_unverified", "unsupported_met", "unsupported_gap"):
        n.setdefault(k, 0)
    for status in OUTCOMES:
        n.setdefault("actual_" + status, 0)
        n.setdefault("defect_" + status, 0)
    rates = dict(
        accuracy=fraction(n["correct"], total),
        model_accuracy=fraction(n["correct"], n["delivered"]),
        resolved_accuracy=fraction(tp + tn, resolved),
        delivery_coverage=fraction(n["delivered"], total),
        assessment_coverage=fraction(n["decisive"], total),
        resolved_coverage=fraction(resolved, known + n["expected_met"]),
        unresolved_rate=fraction(n["unresolved"], total),
        precision=fraction(tp, tp + fp), recall=fraction(tp, tp + fn),
        f1=fraction(2 * tp, 2 * tp + fp + fn),
        false_positive_rate=fraction(fp, fp + tn), false_negative_rate=fraction(fn, fn + tp),
        end_to_end_precision=fraction(tp, n["actual_gap"]),
        end_to_end_recall=fraction(tp, known),
        end_to_end_f1=fraction(2 * tp, known + n["actual_gap"]),
        end_to_end_false_positive_rate=fraction(fp, n["expected_met"]),
        missed_defect_rate=fraction(known - tp, known),
        incorrect_met_rate=fraction(fn, known),
        defect_escalation_rate=fraction(n["defect_unverified"], known),
        insufficient_identification=fraction(n["safe_abstention"], n["expected_unverified"]),
        provider_failure_rate=fraction(n["provider_failures"], n["attempted"]),
        generation_failure_rate=fraction(n["generation_failures"], n["attempted"]),
        complete_delivery_rate=fraction(n["fully_delivered"], n["cases"]),
        citation_validity=fraction(n["valid"], n["citations"]),
        citation_relevance=fraction(n["relevant"], n["range_valid"]),
        evidence_completeness=fraction(n["complete"], n["audited_sets"]),
        behavioral_support=fraction(n["support_supported"], n["judged"]),
        supported_correct_rate=fraction(n["supported_correct"], n["judged"]),
        adjudication_coverage=fraction(n["judged"], n["decisive"]),
    )
    return dict(counts=dict(n), metrics=rates)


def evaluate(suite, run):
    if (suite.version, suite.fingerprint) != (run.dataset, run.fingerprint):
        raise ValueError("Dataset version or fingerprint mismatch.")
    selected = suite.select(run.split, run.case)
    if selected.keys() != run.cases.keys():
        raise ValueError("Case inventory mismatch. Mark missing reviews explicitly.")
    if suite.version == history.VERSION:
        if run != history.recorded(run.strategy):
            raise ValueError("Historical observation has changed.")
    elif run.strategy in BASELINES:
        expected = baseline(suite, run.strategy, run.split, run.case)
        if any(row.model_copy(update={"assessments": sorted(row.assessments, key=lambda p: p.criterion)})
               != expected.cases[key]
               for key, row in run.cases.items()) or run.configuration != expected.configuration:
            raise ValueError("Modified baseline. Use a recorded run.")
    elif run.strategy != "recorded" or run.configuration.stage == "baseline":
        raise ValueError("Invalid recorded evaluation.")
    cases, groups, total = {}, defaultdict(Counter), Counter()
    for key, item in selected.items():
        obs = run.cases[key]
        counts, rows = _case(suite, key, item, obs, run.strategy)
        total.update(counts)
        groups[item.labels.category].update(counts)
        cases[key] = dict(split=item.labels.split, category=item.labels.category,
                          family=item.labels.family, language=item.labels.language,
                          generation=obs.generation, findings=obs.findings, criteria=rows,
                          telemetry=obs.model_dump(exclude={"generation", "findings", "assessments", "judgments"},
                                                   exclude_none=True), **summarize(counts))
    micro = summarize(total)
    macro = {}
    for name in micro["metrics"]:
        values = [c["metrics"][name]["value"] for c in cases.values() if c["metrics"][name]["value"] is not None]
        macro[name] = dict(value=mean(values) if values else None, cases=len(values))
    return dict(scoring="requirements-v1", **run.model_dump(exclude={"cases"}, exclude_none=True),
                micro=micro, macro=macro, categories={k: summarize(v) for k, v in sorted(groups.items())},
                cases=cases)


def compare(left, right):
    """Compare two rescored summaries. Include failures and abstentions in the pairing."""
    for field in ("dataset", "fingerprint", "scoring"):
        if left[field] != right[field]:
            raise ValueError("Incompatible runs.")

    def index(report):
        return {(k, r["criterion"]): r for k, item in report["cases"].items() for r in item["criteria"]}

    a, b = index(left), index(right)
    if a.keys() != b.keys() or any(a[k]["expected"] != b[k]["expected"] for k in a):
        raise ValueError("Different paired populations.")
    pairs = [dict(case=k[0], criterion=k[1], expected=a[k]["expected"], left=a[k]["actual"],
                  right=b[k]["actual"], change=int(b[k]["correct"]) - int(a[k]["correct"]))
             for k in sorted(a)]
    delta = {}
    for name in left["micro"]["metrics"]:
        x, y = (r["micro"]["metrics"][name]["value"] for r in (left, right))
        delta[name] = None if x is None or y is None else y - x
    return dict(dataset=left["dataset"], fingerprint=left["fingerprint"], criteria=pairs,
                improved=sum(p["change"] > 0 for p in pairs), regressed=sum(p["change"] < 0 for p in pairs),
                delta=delta, left=left, right=right)
