"""Source-free availability diagnostics. Ranking never decides an assessment."""
from collections import Counter
import math

from .knowledge import KnowledgeError
from .postgres import DatabaseUnavailable


class EvidenceError(KnowledgeError):
    """A failed integrity check with a safe code and optional source coordinates."""

    def __init__(self, code, message, *, attempted=(), **location):
        super().__init__(message)
        self.code = code
        self.location = location
        self.attempted = {(s["criterion"], s["side"]): _side(s, issued=False) for s in attempted}


def _scores(hit):
    # Branch metadata may contain source identifiers. Only pass through numeric scores.
    scores = dict(rank=hit["rank"], score=hit["score"])
    for branch in ("lexical", "semantic", "dependency"):
        value = hit["branches"].get(branch, {}).get("score")
        if type(value) in (int, float) and math.isfinite(value):
            scores[branch] = value
    return scores


def _side(search, *, issued=True):
    status, hits = search["status"], search["hits"]
    refs = {ref for hit in hits for ref in hit["refs"]} if issued else set()
    omitted = sum(h["excluded_lines"] for h in hits) if issued else 0
    codes = []
    if status == "ok":
        codes.append("CANDIDATES_UNASSESSED")
        if issued:
            codes.append("SUPPORT_AVAILABLE" if refs else "NO_CITABLE_SUPPORT")
        else:
            codes.append("SUPPORT_DISCARDED")
    elif status == "empty":
        codes.append("NO_MATCHES")
    elif status == "not_run":
        codes.append("SUPPORT_NOT_RUN")
    else:
        codes.extend(["SUPPORT_UNAVAILABLE", status.upper()])
    if omitted:
        bounded = search.get("exclusions", {}).get("window_limit", 0)
        if bounded:
            codes.append("SUPPORT_WINDOW_LIMIT")
        if omitted > bounded:
            codes.append("BUDGET_EXHAUSTED")
    return dict(status=status, reason_codes=codes, candidate_count=len(hits),
                selected_candidates=sum(bool(h["refs"]) for h in hits) if issued else 0,
                selected_evidence=len(refs), omitted_lines=omitted,
                exclusions=dict(search.get("exclusions", {})),
                reused_lines=search.get("reused_lines", 0),
                scores=[_scores(hit) for hit in hits])


def _scope(complete, counts, degraded):
    if not complete:
        return "incomplete"
    return "degraded" if degraded or not counts["head"] else "complete"


def availability(pr, options, *, report=None, catalog=None, failure=None):
    """Project only counts, codes, score values and necessary exclusion coordinates."""
    complete = bool(report and report["changes_complete"])
    counts = Counter(line.side for line in catalog.entries.values()) if catalog else Counter()
    common = ["MANDATORY_COMPLETE" if complete else "MANDATORY_INCOMPLETE"]
    excluded = []
    searches = {}
    error = "not_run"
    degraded = False
    if failure:
        if isinstance(failure, EvidenceError):
            common.append(failure.code)
            searches = failure.attempted
            if failure.location:
                excluded.append(dict(reason=failure.code, **failure.location))
        else:
            common.append("DATABASE_UNAVAILABLE" if isinstance(failure, DatabaseUnavailable)
                          else "INVALID_PROVENANCE")
    else:
        for hunk in report["hunks"]:
            if hunk["excluded_by"]:
                excluded.append(dict(reason="BUDGET_EXHAUSTED", limit=hunk["excluded_by"],
                                     file_number=hunk["file_number"], hunk=hunk["number"],
                                     coordinates=hunk["changes"]))
        if excluded:
            common.append("BUDGET_EXHAUSTED")
        if report["unrepresented_paths"]:
            common.append("UNREPRESENTED_CHANGES")
            excluded.extend(dict(path=p, reason="UNREPRESENTED_CHANGES")
                            for p in report["unrepresented_paths"])
        if report["limitations"]:
            common.append("INPUT_LIMITATIONS")
            degraded = True
        if not report["surrounding_complete"] and report["retrieval"].get("error") != "mandatory_budget":
            common.extend(["SURROUNDING_TRUNCATED", "BUDGET_EXHAUSTED"])
            degraded = True
        searches = {(s["criterion"], s["side"]): _side(s) for s in report["retrieval"]["searches"]}
        if report["retrieval"].get("error") == "provider_unavailable":
            error = "provider_unavailable"

    if counts["head"]:
        common.append("HEAD_AVAILABLE")
    elif counts["base"]:
        common.append("HISTORICAL_ONLY")
    else:
        common.append("NO_CITABLE_EVIDENCE")
    # The catalog is shared. A search's selected references describe attribution,
    # not an exclusive list of IDs a criterion is permitted to cite.
    shared = dict(mandatory_complete=complete, verified_head=counts["head"],
                  verified_base=counts["base"], strategy=options.strategy, top_k=options.top_k,
                  seeded=options.seeded)
    criteria = []
    overall = set(common)
    for i in range(1, len(pr.criteria)+1):
        sides = {side: searches.get((i, side)) or _side(dict(status=error, hits=[]))
                 for side in ("base", "head")}
        codes = set(common)
        partial = degraded
        for side in sides.values():
            codes.update(side["reason_codes"])
            if side["status"] != "ok" or not side["selected_evidence"] or side["omitted_lines"]:
                partial = True
        overall.update(codes)
        criteria.append(dict(criterion=i, **shared, **sides, reason_codes=sorted(codes),
                             scope=_scope(complete, counts, partial)))
    selected = sum(e["role"] == "changed" for e in report["evidence"]) if report else 0
    omitted = sum(len(h["changes"]) for h in report["hunks"] if h["excluded_by"]) if report else 0
    return dict(**shared, mandatory_selected=selected, mandatory_omitted_by_budget=omitted,
                scope=_scope(complete, counts, any(c["scope"] != "complete" for c in criteria)),
                reason_codes=sorted(overall), affected=excluded, criteria=criteria)


def outcomes(count, accepted, explicit_unknown, reported, rejections):
    """Preserve per-criterion origins even when detailed rejection logs are capped."""
    result = []
    for i in range(1, count+1):
        if i in explicit_unknown:
            origin = "model_unknown"
        elif i in accepted:
            origin = "accepted"
        elif i in reported:
            origin = "rejected"
        else:
            origin = "missing"
        result.append(dict(criterion=i, origin=origin, status=accepted.get(i, {}).get("status", "unknown"),
                           rejection_codes=sorted(rejections.get(i, ()))))
    return result
