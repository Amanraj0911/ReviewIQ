"""Shared input contract and strict parsing of GitHub unified patches."""
import re
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class Patch(BaseModel):
    path: str = Field(min_length=1, max_length=400)
    patch: str = Field(min_length=1, max_length=60000)


class PullRequest(BaseModel):
    repo: str = Field(min_length=1, max_length=180)
    repository_id: int | None = Field(default=None, gt=0)
    number: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=300)
    branch: str = Field(min_length=1, max_length=300)
    target: str = Field(default="main", max_length=300)
    base: str = Field(default="", max_length=64)
    head: str = Field(default="", max_length=64)
    key: str = Field(pattern=r"^[A-Z][A-Z0-9_]*-\d+$", max_length=80)
    summary: str = Field(min_length=1, max_length=500)
    description: str = Field(default="", max_length=10000)
    criteria: list[str] = Field(min_length=1, max_length=15)
    files: list[Patch] = Field(min_length=1, max_length=40)
    sources: dict[str, str] = Field(default_factory=dict, max_length=150)
    limitations: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode="after")
    def bounded(self):
        if len({p.path for p in self.files}) != len(self.files):
            raise ValueError("Duplicate patch path.")
        if any(not c.strip() or len(c) > 1500 for c in self.criteria):
            raise ValueError("Supply 1–1500 characters per criterion.")
        if sum(len(p.patch) for p in self.files) > 80000:
            raise ValueError("Diff exceeds 80,000 characters. Split this PR.")
        if sum(map(len, self.sources.values())) > 2_000_000:
            raise ValueError("Source snapshot exceeds 2 million characters.")
        return self


class ReviewRequest(BaseModel):
    source: Literal["demo", "fixed", "github", "manual"] = "demo"
    number: int | None = Field(default=None, ge=1, le=999999999)
    data: PullRequest | None = None
    use_ai: bool = False
    use_context: bool = True


HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@.*")


def parse_patch(patch: Patch):
    rows = []
    old = new = remaining_old = remaining_new = 0
    old_end = new_end = 0
    for raw in patch.patch.splitlines():
        hunk = HEADER.fullmatch(raw)
        if hunk:
            if remaining_old or remaining_new:
                raise ValueError("Incomplete diff hunk.")
            old, remaining_old, new, remaining_new = map(int, hunk.groups("1"))
            # Nonempty ranges are 1-based. An empty range starts after the
            # indicated line. Compare both as zero-based half-open intervals.
            old_start = old - int(remaining_old > 0)
            new_start = new - int(remaining_new > 0)
            if old_start < old_end or new_start < new_end:
                raise ValueError("Invalid, overlapping or unordered diff coordinates.")
            if not remaining_old and not remaining_new:
                raise ValueError("Empty diff hunk.")
            old_end = old_start + remaining_old
            new_end = new_start + remaining_new
            rows.append(dict(kind="hunk", text=raw, old=None, new=None))
            continue
        if raw == r"\ No newline at end of file":
            continue
        if not rows or not raw or raw[0] not in " +-":
            raise ValueError("Expected a unified diff starting with @@.")
        add, delete = raw[0] == "+", raw[0] == "-"
        rows.append(dict(kind="add" if add else "del" if delete else "same",
                         text=raw[1:], old=None if add else old, new=None if delete else new))
        if not add:
            remaining_old -= 1
            old += 1
        if not delete:
            remaining_new -= 1
            new += 1
        if min(remaining_old, remaining_new) < 0:
            raise ValueError("Unexpected extra diff lines.")
    if not rows or remaining_old or remaining_new:
        raise ValueError("Patch is incomplete.")
    return dict(path=patch.path, rows=rows)
