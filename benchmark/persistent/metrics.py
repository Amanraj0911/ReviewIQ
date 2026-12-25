"""Macro retrieval metrics over unique source targets and fixed result slots."""
from math import ceil, log2
from statistics import mean, median


def summary(values):
    values = sorted(values)
    if not values:
        return None
    return dict(n=len(values), median=median(values), p95=values[ceil(.95 * len(values)) - 1])


def dcg(grades):
    return sum((2 ** grade - 1) / log2(rank + 1) for rank, grade in enumerate(grades, 1))


def score(gold, observation, k):
    if type(k) is not int or k < 1:
        raise ValueError("Expected a positive integer cutoff.")
    if any(gold[key] != observation[key] for key in ("external_id", "sha")):
        raise ValueError("Ranking belongs to another revision or repository.")
    hits = observation["hits"][:k]
    targets = {(path, start, end): grade for path, start, end, grade in gold["targets"]}
    if (len(targets) != len(gold["targets"]) or
            any(type(g) is not int or g not in (1, 2) for g in targets.values())):
        raise ValueError("Expected unique source ranges with grades 1 or 2.")
    result = dict(returned=len(hits), tokens=sum(hit["tokens"] for hit in hits),
                  bytes=sum(hit["bytes"] for hit in hits))
    if not targets:
        return dict(**result, irrelevant=len(hits))
    # Both coordinate sets are scoped to the repository and revision checked above.
    relevant_chunks = set()
    found = set()
    grades = []
    for hit in hits:
        path, first, last = hit["path"], hit["start_line"], hit["end_line"]
        matches = {(p, start, end) for p, start, end in targets
                   if p == path and first <= start <= end <= last}
        if matches:
            relevant_chunks.add((path, first, last))
        # One grade per rank. Each positive grade consumes a distinct target,
        # so the descending target grades bound every possible ranking.
        grades.append(max((targets[t] for t in matches - found), default=0))
        found.update(matches)
    ideal = sorted(targets.values(), reverse=True)[:k]
    return dict(**result, grades=grades, recall=len(found)/len(targets), precision=len(relevant_chunks)/k,
                hit_rate=int(bool(found)), rr=next((1/r for r, g in enumerate(grades, 1) if g), 0),
                ndcg=dcg(grades)/dcg(ideal))


def aggregate(labels, rows, k):
    cases = {key: score(labels[key], rows[key], k) for key in sorted(rows)}
    positives = [r for r in cases.values() if "grades" in r]
    negatives = [r["irrelevant"] for r in cases.values() if "irrelevant" in r]
    metrics = {name: mean(r[name] for r in positives) if positives else None
               for name in ("recall", "precision", "hit_rate", "rr", "ndcg")}
    metrics["mrr"] = metrics.pop("rr")
    return dict(cases=cases, macro=metrics, positives=len(positives),
                absent=dict(n=len(negatives), nonempty=sum(map(bool, negatives)), hits=sum(negatives)),
                context={name: summary(r[name] for r in cases.values())
                         for name in ("tokens", "bytes", "returned")})


def choose(dev):
    """Equal emphasis on coverage, early graded gains and first discovery at five."""
    def utility(name):
        m = dev[name]["macro"]
        return mean([m["recall"], m["ndcg"], m["mrr"]])
    return max(dev, key=utility)  # First configured arm wins exact ties.
