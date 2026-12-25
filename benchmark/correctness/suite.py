"""Versioned synthetic PRs and independent source-grounded answer keys."""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from reviewiq.changes import verify_changes
from reviewiq.domain import PullRequest
from reviewiq.embed_snapshot import manifest, unique_fields

ROOT = Path(__file__).parent
VERSION = "requirements-v1"
FINGERPRINT = "2f5bc8b57a47b9d79a18e6a540755050bc5ab8baf4f2d77220f482492ee32fe4"
SPLITS = ("dev", "heldout")


def digest(data):
    canonical = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf8"), object_pairs_hook=unique_fields)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Criterion(Strict):
    criterion: int = Field(gt=0)
    text: str = Field(pattern=r"\S")


class Change(Strict):
    path: str
    patch: str


class Input(Strict):
    repository_id: int
    base: str
    head: str
    title: str = Field(pattern=r"\S")
    criteria: list[Criterion]
    sources: dict[Literal["base", "head"], dict[str, str]]
    files: list[Change]
    previous_paths: dict[str, str]
    limitations: list[str]

    def verified_lines(self):
        if [c.criterion for c in self.criteria] != list(range(1, len(self.criteria)+1)):
            raise ValueError("Criteria must be distinct, numbered from one in ticket order.")
        if self.base == self.head or set(self.sources) != {"base", "head"}:
            raise ValueError("Two distinct snapshots required.")
        for side, files in self.sources.items():
            sha = getattr(self, side)
            if sha != digest(files):
                raise ValueError("Source and revision differ.")
            manifest(dict(external_id=self.repository_id, owner="synthetic", name="fixture", sha=sha,
                          files=[dict(path=p, content=s) for p, s in files.items()]))
        pr = PullRequest(repo=f"synthetic/r{self.repository_id}", repository_id=self.repository_id,
                         number=1, branch="topic", title=self.title, key="REQ-1", summary=self.title,
                         base=self.base, head=self.head, criteria=[c.text for c in self.criteria],
                         files=[f.model_dump() for f in self.files], limitations=self.limitations)
        lines, hunks, omitted = verify_changes(pr, self.sources, self.previous_paths)
        if omitted or not hunks:
            raise ValueError("Incomplete patch coverage.")
        return lines


class Span(Strict):
    side: Literal["base", "head"]
    path: str
    start: int = Field(gt=0)
    end: int = Field(gt=0)

    def points(self):
        return {(self.side, self.path, i) for i in range(self.start, self.end+1)}


class Truth(Strict):
    criterion: int = Field(gt=0)
    verdict: Literal["met", "gap", "unverified"]
    explanation: str = Field(pattern=r"\S")
    behavior: str = Field(pattern=r"\S")
    alternatives: list[list[Span]]


class Labels(Strict):
    split: Literal["dev", "heldout"]
    family: str = Field(pattern=r"^[a-z0-9-]+$")
    category: str = Field(pattern=r"^[a-z0-9-]+$")
    domain: str = Field(pattern=r"\S")
    language: Literal["C#", "Python"]
    repository_id: int
    base: str
    head: str
    requirements: list[Truth]


@dataclass
class Case:
    labels: Labels
    lines: dict
    # Only this object is suitable for a future review input. No split or labels.
    review_input: Input | None


@dataclass
class Suite:
    version: str
    fingerprint: str
    cases: dict[str, Case]

    def select(self, split="all", case=None):
        rows = {key: row for key, row in sorted(self.cases.items())
                if split in ("all", row.labels.split) and case in (None, key)}
        if not rows:
            raise ValueError("Empty or unknown selection.")
        return rows


def _validate_truth(item, gold, lines):
    if (gold.repository_id, gold.base, gold.head) != (item.repository_id, item.base, item.head):
        raise ValueError("Answer key has a different revision or repository.")
    gold.requirements.sort(key=lambda t: t.criterion)
    if [v.criterion for v in gold.requirements] != [c.criterion for c in item.criteria]:
        raise ValueError("Duplicate or missing criterion label.")
    for truth in gold.requirements:
        if not truth.alternatives:
            raise ValueError("Missing synthetic evidence labels.")
        if truth.verdict == "unverified" and not any(s.strip() for s in item.limitations):
            raise ValueError("State what evidence was unavailable.")
        for spans in truth.alternatives:
            if not spans:
                raise ValueError("Empty evidence alternative.")
            for span in spans:
                body = lines[span.side].get(span.path, [])
                if not (span.start <= span.end <= len(body)) or not all(
                        line.strip() for line in body[span.start-1:span.end]):
                    raise ValueError("Invalid source range.")
    # Reject embedded answer annotations and copied explanations as well as extra fields.
    visible = json.dumps(item.model_dump(), ensure_ascii=False).casefold()
    if (re.search(r'\b(?:verdict|ground[_ ]truth|expected(?:[_ ](?:label|verdict))?|answer|ac\d+)'
                  r'[\s"\\:=_-]+(?:met|gap|unknown|unverified)\b', visible)
            or any(value.casefold() in visible for t in gold.requirements
                   for value in (t.explanation, t.behavior))):
        raise ValueError("Answer data in review input.")


def validate(inputs, labels):
    if not inputs or inputs.keys() != labels.keys():
        raise ValueError("Input and label identities differ.")
    cases, owners = {}, {}
    for key in sorted(inputs):
        if not re.fullmatch(r"req-\d{3}", key):
            raise ValueError("Invalid case identity.")
        item = Input.model_validate(inputs[key])
        gold = Labels.model_validate(labels[key])
        lines = item.verified_lines()
        _validate_truth(item, gold, lines)
        # Ignore whitespace, filenames and identifier renames in duplicate change checks.
        skeleton = []
        for side in ("base", "head"):
            files = item.sources[side].values()
            skeleton.append(sorted(re.sub(r"\s+", "", re.sub(r"\b[A-Za-z_]\w*", "v", s)) for s in files))
        for group in (("family", gold.family), ("repository", item.repository_id),
                      ("change", digest(skeleton)), ("head", item.head), ("base", item.base)):
            if owners.setdefault(group, gold.split) != gold.split:
                raise ValueError("Cross-split overlap.")
        cases[key] = Case(gold, lines, item)
    if {c.labels.split for c in cases.values()} != set(SPLITS):
        raise ValueError("Both splits required.")
    ordered = {key: item.labels.model_dump() for key, item in cases.items()}
    return Suite(VERSION, digest([VERSION, inputs, ordered]), cases)


def load():
    suite = validate(read(ROOT / "inputs.json"), read(ROOT / "labels.json"))
    if suite.fingerprint != FINGERPRINT:
        raise ValueError("Frozen dataset changed. Review the version and fingerprint.")
    return suite
