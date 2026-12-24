"""Check both sides of unified patches against a pair of sealed source maps."""
from dataclasses import dataclass

from .domain import HEADER, parse_patch
from .index import source_lines
from .knowledge import KnowledgeError, git_path


@dataclass(frozen=True)
class Hunk:
    file_number: int
    number: int
    base_path: str
    head_path: str
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    changes: tuple  # (side, path, one-based line) in patch order

    @property
    def header(self):
        return f"@@ -{self.old_start},{self.old_count} +{self.new_start},{self.new_count} @@"


def _verify_patch(patch, number, old_path, lines):
    path = patch.path
    before = lines["base"].get(old_path, [])
    after = lines["head"].get(path, [])
    rows = parse_patch(patch)["rows"]
    old = new = pos = 0
    hunks = []
    while pos < len(rows):
        coords = tuple(map(int, HEADER.fullmatch(rows[pos]["text"]).groups("1")))
        a, removed, b, added = coords
        # A zero-length interval starts *after* the indicated line.
        left, right = a - int(removed > 0), b - int(added > 0)
        if (left + removed > len(before) or right + added > len(after)
                or before[old:left] != after[new:right]):
            raise KnowledgeError("Patch coordinates or unchanged gap conflict with snapshots.")
        pos += 1
        changes = []
        while pos < len(rows) and rows[pos]["kind"] != "hunk":
            row = rows[pos]
            if row["old"] is not None and before[row["old"]-1] != row["text"]:
                raise KnowledgeError("Patch conflicts with original source.")
            if row["new"] is not None and after[row["new"]-1] != row["text"]:
                raise KnowledgeError("Patch conflicts with proposed source.")
            if row["kind"] == "del":
                changes.append(("base", old_path, row["old"]))
            elif row["kind"] == "add":
                changes.append(("head", path, row["new"]))
            pos += 1
        if not changes:
            raise KnowledgeError("Expected a changed line in every hunk.")
        hunks.append(Hunk(number, len(hunks)+1, old_path, path, *coords, tuple(changes)))
        old, new = left + removed, right + added
    if before[old:] != after[new:]:
        raise KnowledgeError("Patch omits source changes after the last hunk.")
    return hunks


def verify_changes(pr, sources, previous_paths):
    """A PR merge base can differ from the branch tip. Require actual line agreement."""
    lines = {side: {git_path(p): source_lines(s) if s else [] for p, s in files.items()}
             for side, files in sources.items()}
    paths = {git_path(p.path) for p in pr.files}
    if previous_paths.keys() - paths:
        raise KnowledgeError("Rename metadata outside the supplied diff.")
    hunks, covered = [], set()
    for number, patch in enumerate(pr.files, 1):
        path = patch.path
        old = git_path(previous_paths.get(path, path))
        if old != path and (old not in lines["base"] or path not in lines["head"]
                            or old in lines["head"] or path in lines["base"] or old in paths | covered):
            raise KnowledgeError("Ambiguous rename or unavailable rename source.")
        covered.update((old, path))
        hunks.extend(_verify_patch(patch, number, old, lines))
    before, after = lines["base"], lines["head"]
    unrepresented = sorted(p for p in (before.keys() | after.keys()) - covered
                           if before.get(p) != after.get(p))
    return lines, hunks, unrepresented
