"""Preregistered development screening rules. No promotion or held-out path."""
from .preflight import ARMS


def _comparable(n):
    return ((n["cases"], n["criteria"], n["expected_gap"], n["expected_met"],
             n["expected_unverified"]) == (16, 27, 10, 12, 5)
            and n["received"] == n["fully_delivered"] == 16
            and n["judged"] == n["decisive"] and n["decisive"] > 0)


def _quality(report):
    n = report["micro"]["counts"]
    metrics = report["micro"]["metrics"]
    return (not n["rejected_proposals"] and n["submitted"] == n["submitted_resolved"] > 0
            and n["citations"] == n["valid"] > 0 and not n.get("support_contradicted", 0)
            and not n["unsupported_met"] and not n["unsupported_gap"]
            and all((metrics[k]["value"] or 0) >= 0.8 for k in ("behavioral_support", "evidence_completeness")))


def shortlist(reports):
    """Compare complete paired development reports only. None is a valid outcome."""
    base = reports["A"]["micro"]["counts"]
    if not _comparable(base):
        return None
    eligible = []
    for arm, report in reports.items():
        if arm == "A" or arm not in ARMS:
            continue
        n = report["micro"]["counts"]
        rates = report["micro"]["metrics"]
        if not (_comparable(n) and _quality(report)):
            continue
        if (n["fn"] >= base["fn"] or n["tp"] < max(base["tp"], 1) or n["fp"] > base["fp"]
                or n["unnecessary_abstentions"] > base["unnecessary_abstentions"]
                or n["unresolved_defects"] > base["unresolved_defects"]):
            continue
        indicators = ("behavioral_support", "evidence_completeness", "citation_relevance")
        values = tuple(rates[k]["value"] or 0 for k in indicators)
        if any(v < (reports["A"]["micro"]["metrics"][k]["value"] or 0) for k, v in zip(indicators, values)):
            continue
        eligible.append((arm, (n["fn"], -n["tp"], n["fp"], n["unnecessary_abstentions"],
                               n["unresolved_defects"], *(-v for v in values))))
    if not eligible:
        return None
    # A missing telemetry series disables that tie-break for every candidate.
    def available(*keys):
        return all(reports[a]["telemetry"][k] is not None for a, _ in eligible for k in keys)

    tokens = available("input_tokens", "output_tokens")
    latency = available("latency_ms")

    def rank(pair):
        name, priority = pair
        t = reports[name]["telemetry"]
        changes = sum(v != vars(ARMS["A"])[k] for k, v in vars(ARMS[name]).items())
        return (*priority, t["input_tokens"] + t["output_tokens"] if tokens else 0,
                t["latency_ms"] if latency else 0, changes, name)

    return min(eligible, key=rank)[0]
