"""Request-local catalog of the complete lines visible to the review model."""
import base64
import hashlib
import json
from dataclasses import dataclass
from pathlib import PureWindowsPath
from types import MappingProxyType
from typing import Mapping

from .domain import parse_patch
from .index import MAX_CHARS, MAX_EXCERPTS, MAX_LINES, source_lines

MAX_CATALOG_LINES = 4096
MARKERS = {"add": "+", "same": "=", "del": "-"}


def repository_path(path):
    relative = PureWindowsPath(path)
    return bool(relative.parts) and not relative.anchor and ".." not in relative.parts


@dataclass(frozen=True)
class Line:
    repo: str
    repository_id: int | None
    path: str
    line: int
    quote: str
    source_type: str
    id: str  # D/R/S source ID used by saved reports and dashboard navigation
    kind: str
    side: str
    revision: str | None


@dataclass(frozen=True)
class Catalog:
    review_id: str
    entries: Mapping[str, Line]
    diffs: tuple
    excerpts: tuple


def reference_id(review_id, line):
    """Short, case-sensitive labels. Membership in the issued map is authoritative."""
    data = json.dumps([review_id, line.repo, line.repository_id, line.path, line.side,
                       line.revision, line.id, line.kind, line.line, line.quote], ensure_ascii=False)
    digest = hashlib.blake2s(data.encode(), digest_size=8).digest()
    return "E" + base64.urlsafe_b64encode(digest).decode().rstrip("=")


def build_catalog(pr, files, context, *, review_id, expected_side):
    """Visit diff rows first, so a matching excerpt preserves added-line eligibility."""
    if not review_id or expected_side not in ("head", "base"):
        raise ValueError("Missing review scope or invalid snapshot side.")
    if len(context) > MAX_EXCERPTS:
        raise ValueError("Repository excerpt budget exceeded.")
    if sum(len(f["rows"]) for f in files) + sum(d["text"].count("\n")+1 for d in context) > MAX_CATALOG_LINES:
        raise ValueError("Evidence catalog exceeds 4096 input lines. Split this review.")

    if files != [parse_patch(patch) for patch in pr.files]:
        raise ValueError("SOURCE_MISMATCH")

    entries, coordinates, originals = {}, {}, {}
    diffs, excerpts = [], []

    def tag(line):
        if not repository_path(line.path):
            raise ValueError("INVALID_EVIDENCE_PATH")
        if not line.quote.strip() or len(line.quote) > MAX_CHARS:
            return ". " + line.quote
        # A deletion is from the merge base, which can differ from a base snapshot.
        key = (line.path, line.side, line.revision, line.line, line.kind == "del")
        if key in coordinates:
            ref = coordinates[key]
            previous = entries[ref]
            if previous.quote != line.quote or line.source_type == "diff":
                raise ValueError("AMBIGUOUS_EVIDENCE")
        else:
            ref = reference_id(review_id, line)
            if ref in entries:
                raise ValueError("AMBIGUOUS_EVIDENCE")
            coordinates[key] = ref
            entries[ref] = line
        return ref + " " + line.quote

    for number, file in enumerate(files, 1):
        rows = []
        for row in file["rows"]:
            kind = row["kind"]
            if kind == "hunk":
                rows.append(row["text"])
                continue
            old = kind == "del"
            # The diff's merge base may differ from the target branch tip.
            line = Line(pr.repo, pr.repository_id, file["path"], row["old" if old else "new"],
                        row["text"], "diff", ("R" if old else "D")+str(number), kind,
                        "base" if old else "head", None if old else (pr.head or None))
            rows.append(MARKERS[kind] + tag(line))
        diffs.append(dict(path=file["path"], lines=tuple(rows)))

    revision = (pr.head if expected_side == "head" else pr.base) or None
    for rank, doc in enumerate(context, 1):
        if doc["id"] != f"S{rank}":
            raise ValueError("AMBIGUOUS_EVIDENCE")
        if doc.get("side") != expected_side or doc.get("revision") != revision:
            raise ValueError("REVISION_MISMATCH")
        path = doc["path"]
        if path not in pr.sources:
            raise ValueError("SOURCE_UNAVAILABLE")
        if path not in originals:
            originals[path] = source_lines(pr.sources[path])
        start, end = doc["start"], doc["end"]
        if len(doc["text"]) > MAX_CHARS or end-start+1 > MAX_LINES:
            raise ValueError("Repository excerpt budget exceeded.")
        if (not 1 <= start <= end <= len(originals[path])
                or "\n".join(originals[path][start-1:end]) != doc["text"]):
            raise ValueError("ORIGINAL_SOURCE_MISMATCH")
        rows = tuple(tag(Line(pr.repo, pr.repository_id, path, i, originals[path][i-1],
                              "repository", doc["id"], "excerpt", expected_side, revision))
                     for i in range(start, end+1))
        excerpts.append(dict(path=path, side=expected_side, lines=rows))
    return Catalog(review_id, MappingProxyType(entries), tuple(diffs), tuple(excerpts))
