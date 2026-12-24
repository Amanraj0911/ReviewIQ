"""Opt-in evidence preparation for sealed PR revisions. Never performs generation."""
from collections import Counter
from dataclasses import asdict, dataclass
from itertools import groupby, zip_longest
import re
from types import MappingProxyType
from uuid import uuid4

from . import allocation
from .changes import verify_changes
from .context_retrieval import Retrieval, collect
from .domain import PullRequest
from .embeddings import EmbeddingError, Provider
from .evidence import Catalog, Line, MARKERS, MAX_CATALOG_LINES, reference_id
from .evidence_policy import EvidenceError, availability
from .index import MAX_CHARS, MAX_LINES
from .knowledge import KnowledgeError, transaction
from .postgres import DatabaseConfig, DatabaseUnavailable
from .semantic import validate_request


@dataclass(frozen=True)
class ContextBudget:
    """UTF-8 bytes including one LF per whole line. Radius is measured in lines."""
    changed: int = 12000
    base: int = 6000
    head: int = 6000
    surrounding: int = 4000
    total: int = 28000
    radius: int = 2

    def __post_init__(self):
        for name, value in asdict(self).items():
            if type(value) is not int or not 0 <= value <= (20 if name == "radius" else 524288):
                raise ValueError(f"Invalid context limit for {name}.")


@dataclass(frozen=True)
class ReviewContext:
    pr: PullRequest
    catalog: Catalog
    report: dict
    mandatory_complete: bool  # Keep the validation gate independent of mutable diagnostics.

    def resolve(self, ref):
        """Resolve only the immutable lines issued by this assembly."""
        line = self.catalog.entries.get(ref) if isinstance(ref, str) else None
        if (not line or self.catalog.review_id != self.report["review_id"]
                or reference_id(self.catalog.review_id, line) != ref):
            return None, "INVALID_EVIDENCE_ID"
        if line.repo != self.pr.repo or line.repository_id != self.pr.repository_id:
            return None, "SOURCE_MISMATCH"
        if line.side not in ("base", "head") or line.revision != getattr(self.pr, line.side):
            return None, "REVISION_MISMATCH"
        if line.source_type == "diff":
            prefix, kind = ("R", "del") if line.side == "base" else ("D", "add")
            if line.kind != kind or not re.fullmatch(prefix + r"[1-9]\d*", line.id):
                return None, "INVALID_SOURCE_ROLE"
        elif (line.source_type != "repository" or line.kind not in ("same", "excerpt")
              or not re.fullmatch(r"S[1-9]\d*", line.id)):
            return None, "INVALID_SOURCE_ROLE"
        return line, None


def _snapshots(config, pr):
    if config is None:
        raise DatabaseUnavailable("PostgreSQL is not configured.")
    with transaction(config, read_only=True) as kb:
        repo = kb.repository(pr.repository_id)
        if (not repo or repo["external_id"] != pr.repository_id or repo["provider"] != "github"
                or f"{repo['owner']}/{repo['name']}".casefold() != pr.repo.casefold()):
            raise EvidenceError("INVALID_PROVENANCE", "Repository identity mismatch.")
        sources = {}
        for side in ("base", "head"):
            sha = getattr(pr, side)
            rev = kb.revision(repo["id"], sha)
            if not rev or rev["status"] != "complete":
                raise EvidenceError("SNAPSHOT_UNAVAILABLE", f"Unavailable or unsealed {side} revision.",
                                    side=side, revision=sha)
            if rev["repository_id"] != repo["id"] or rev["sha"] != sha:
                raise EvidenceError("INVALID_PROVENANCE", "Revision mismatch.", side=side, revision=sha)
            try:
                sources[side] = kb.sealed_sources(rev["id"])
            except KnowledgeError as exc:
                raise EvidenceError("SNAPSHOT_UNAVAILABLE", "Missing or incomplete sealed source manifest.",
                                    side=side, revision=sha) from exc
    return sources


class _Selection:
    def __init__(self, lines, limits):
        self.lines = lines
        self.limits = limits
        self.used = dict(changed=0, base=0, head=0, surrounding=0, total=0)
        self.selected = {}
        self.headers = 0
        self.excluded = Counter()
        self.overlaps = Counter()

    def text(self, key):
        side, path, number = key
        return self.lines[side][path][number-1]

    def reserve(self, role, keys, *, pooled=False):
        """Reserve an entire hunk or optional unit. Only optional partitions may lend bytes."""
        mandatory = role == "changed"
        size = sum(len(self.text(key).encode("utf8")) + 1 for key in keys)
        limit = None
        if (mandatory or not pooled) and self.used[role] + size > getattr(self.limits, role):
            limit = role
        elif self.used["total"] + size > self.limits.total:
            limit = "total"
        elif len(self.selected) + self.headers + len(keys) + mandatory > MAX_CATALOG_LINES:
            limit = "catalog"
        elif any(len(self.text(key)) > MAX_CHARS for key in keys):
            limit = "line_length"
        if limit:
            if not pooled:
                self.excluded[role + "/" + limit] += len(keys)
            return limit
        self.headers += mandatory
        self.used[role] += size
        self.used["total"] += size
        self.selected.update(dict.fromkeys(keys, role))
        return None

    def surrounding(self):
        changes = list(self.selected)
        for distance in range(1, self.limits.radius+1):
            for side, path, line in changes:
                for index in (line-distance, line+distance):
                    key = side, path, index
                    if 1 <= index <= len(self.lines[side][path]) and key not in self.selected:
                        self.reserve("surrounding", [key])

    def support(self, searches):
        # Rank first, then one line per criterion and side per turn within that rank.
        for search in searches:
            search.update(reused_lines=0, exclusions=Counter())
        for rank in range(max((len(s["hits"]) for s in searches), default=0)):
            queues = []
            for search in searches:
                if rank < len(search["hits"]):
                    hit = search["hits"][rank]
                    queues.append((search, _coordinates(search["side"], hit)))
            for turn in zip_longest(*(coords for _, coords in queues)):
                for (search, _), key in zip(queues, turn):
                    if key is None:
                        continue
                    if key in self.selected:
                        self.overlaps[key[0]] += 1
                        search["reused_lines"] += 1
                    else:
                        reason = self.reserve(key[0], [key])
                        if reason:
                            search["exclusions"][reason] += 1


def _coordinates(side, hit):
    for line in range(hit["start"], hit["end"]+1):
        yield side, hit["path"], line


def _windows(selection):
    # Regroup selected optional lines without bridging a gap, side or file boundary.
    keys = sorted(k for k, role in selection.selected.items() if role != "changed")
    for _, group in groupby(keys, key=lambda k: k[:2]):
        window, size = [], 0
        for key in group:
            cost = len(selection.text(key)) + 1
            if window and (key[2] != window[-1][2]+1 or len(window) == MAX_LINES
                           or size + cost - 1 > MAX_CHARS):
                yield window
                window, size = [], 0
            window.append(key)
            size += cost
        if window:
            yield window


def _catalog(pr, review_id, selection, included):
    entries, refs, evidence, diffs, excerpts = {}, {}, [], [], []

    def issue(key, source_id, kind):
        side, path, number = key
        text = selection.text(key)
        role = selection.selected[key]
        line = Line(pr.repo, pr.repository_id, path, number, text,
                    "diff" if role == "changed" else "repository", source_id,
                    kind, side, getattr(pr, side))
        ref = reference_id(review_id, line) if text.strip() else None
        if key in refs or ref in entries:
            raise KnowledgeError("Ambiguous evidence identity.")
        refs[key] = ref
        if ref:
            entries[ref] = line
        evidence.append(dict(ref_id=ref, role="support" if role in ("base", "head") else role,
                             **asdict(line)))
        return f"{ref or '.'} {text}"

    for hunk in included:
        rows = [hunk.header]
        for key in hunk.changes:
            prefix, kind = ("R", "del") if key[0] == "base" else ("D", "add")
            rows.append(MARKERS[kind] + issue(key, prefix + str(hunk.file_number), kind))
        diffs.append(dict(path=hunk.head_path, base_path=hunk.base_path, lines=tuple(rows)))
    for i, window in enumerate(_windows(selection), 1):
        side, path, start = window[0]
        rows = tuple(issue(key, f"S{i}", "same" if selection.selected[key] == "surrounding"
                           else "excerpt") for key in window)
        excerpts.append(dict(path=path, side=side, revision=getattr(pr, side),
                             start=start, end=window[-1][2], lines=rows))
    return Catalog(review_id, MappingProxyType(entries), tuple(diffs), tuple(excerpts)), refs, evidence


def _link_hits(searches, refs):
    for search in searches:
        for hit in search["hits"]:
            keys = list(_coordinates(search["side"], hit))
            hit["refs"] = [refs[k] for k in keys if refs.get(k)]
            hit["excluded_lines"] = sum(k not in refs for k in keys)


def assemble(pr: PullRequest, config: DatabaseConfig, provider: Provider, *,
             retrieval=Retrieval(), budget=ContextBudget(), previous_paths=None, review_id=None,
             diagnostics=None, allocation_policy=allocation.EXISTING):
    """Prepare a new review from pinned, preindexed data. Ignore request-local sources."""
    pr = PullRequest.model_validate(pr.model_dump(exclude={"sources"}))
    try:
        result = _assemble(pr, config, provider, retrieval, budget, previous_paths, review_id,
                           allocation.policy(allocation_policy))
    except (KnowledgeError, DatabaseUnavailable) as exc:
        if diagnostics is not None:
            diagnostics["availability"] = availability(pr, retrieval, failure=exc)
        raise
    if diagnostics is not None:
        diagnostics["availability"] = result.report["availability"]
    return result


def _assemble(pr, config, provider, retrieval, budget, previous_paths, review_id, allocation_policy):
    for sha in (pr.base, pr.head):
        validate_request(pr.repository_id, sha, pr.criteria[0], retrieval.top_k, None)
    pr.base, pr.head = pr.base.lower(), pr.head.lower()
    if pr.base == pr.head:
        raise KnowledgeError("Distinct base and head revisions required.")
    if review_id is None:
        review_id = uuid4().hex
    if not isinstance(review_id, str) or not review_id.strip():
        raise ValueError("Missing review scope.")
    sources = _snapshots(config, pr)
    lines, hunks, omitted = verify_changes(pr, sources, previous_paths or {})
    selection = _Selection(lines, budget)
    included, manifest = [], []
    for hunk in hunks:
        reason = selection.reserve("changed", hunk.changes)
        manifest.append(dict(**asdict(hunk), excluded_by=reason))
        if not reason:
            included.append(hunk)

    adaptive = allocation_policy == allocation.ADAPTIVE
    if len(included) == len(hunks):
        if not adaptive:
            selection.surrounding()
        diagnostics = collect(config, provider, pr, sources, hunks, retrieval)
        if adaptive:
            allocation_report = allocation.allocate(selection, hunks, diagnostics["searches"])
        else:
            selection.support(diagnostics["searches"])
    else:
        diagnostics = dict(options=asdict(retrieval), searches=[], error="mandatory_budget", encoded=0)
        if adaptive:
            allocation_report = allocation.allocate(selection, [], [])
            allocation_report["skipped"] = "mandatory_budget"

    catalog, refs, evidence = _catalog(pr, review_id, selection, included)
    searches = diagnostics["searches"]
    _link_hits(searches, refs)
    try:
        tokens = sum(provider.count(row["quote"]) for row in evidence) if "error" not in diagnostics else None
    except EmbeddingError:
        tokens = None
        diagnostics["token_estimate_unavailable"] = True
    changes_complete = not omitted and len(included) == len(hunks)
    support_complete = bool(searches) and all(
        s["status"] == "ok" and all(not h["excluded_lines"] for h in s["hits"]) for s in searches)
    report = dict(review_id=review_id, repo=pr.repo, repository_id=pr.repository_id,
                  number=pr.number, base=pr.base, head=pr.head, key=pr.key,
                  criteria=[dict(id=i, text=c) for i, c in enumerate(pr.criteria, 1)],
                  hunks=manifest, evidence=evidence, retrieval=diagnostics,
                  budget=dict(limits=asdict(budget), used=selection.used, unit="utf8_bytes_with_lf",
                              local_line_tokens=tokens, excluded=selection.excluded),
                  deduplicated_support_lines=selection.overlaps, unrepresented_paths=omitted,
                  limitations=list(pr.limitations), changes_complete=changes_complete,
                  surrounding_complete=len(included) == len(hunks) and not any(
                      k.startswith("surrounding/") for k in selection.excluded),
                  support_complete=support_complete,
                  complete=changes_complete and support_complete and not pr.limitations)
    if adaptive:
        report["allocation"] = allocation_report
    report["availability"] = availability(pr, retrieval, report=report, catalog=catalog)
    return ReviewContext(pr, catalog, report, changes_complete)
