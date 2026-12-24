"""Sanitized observations. No transport, provider imports or prompt construction."""
from typing import Literal

from pydantic import Field, NonNegativeInt, model_validator

from .suite import Strict, digest


class Citation(Strict):
    repository_id: int
    side: Literal["base", "head"]
    revision: str
    path: str
    line: int
    quote_sha256: str


class Prediction(Strict):
    criterion: int = Field(gt=0)
    status: Literal["met", "gap", "unverified", "unknown", "rejected", "invalid", "missing"]
    origin: Literal["accepted", "model_unknown", "rejected", "missing"] | None = None
    citations: list[Citation] | None = None
    reason_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def consistent_origin(self):
        # A production fallback check can say unknown even after a rejection.
        allowed = {"accepted": ("met", "gap"), "model_unknown": ("unknown", "unverified"),
                   "rejected": ("unknown", "rejected"), "missing": ("unknown", "missing")}
        if self.origin and self.status not in allowed[self.origin]:
            raise ValueError("Verdict conflicts with its validation origin.")
        return self

    @property
    def outcome(self):
        if self.origin in ("missing", "rejected"):
            return self.origin
        return "unverified" if self.status == "unknown" else self.status


class Judgment(Strict):
    """Separate human annotation of a specific answer and its evidence."""
    criterion: int
    assessment_sha256: str
    support: Literal["supported", "partial", "contradicted", "insufficient"]


class Observation(Strict):
    generation: Literal["received", "provider_failure", "generation_failure", "skipped", "missing"]
    assessments: list[Prediction] = Field(default_factory=list)
    judgments: list[Judgment] = Field(default_factory=list)
    findings: int | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    latency_ms: float | None = Field(default=None, ge=0)
    http_status: int | None = Field(default=None, ge=100, le=599)

    @model_validator(mode="after")
    def canonical_order(self):
        self.assessments.sort(key=lambda a: a.criterion)
        self.judgments.sort(key=lambda j: j.criterion)
        return self


class Configuration(Strict):
    prompt: str | None = None
    model: str | None = None
    retrieval: str | None = None
    top_k: int | None = Field(default=None, ge=1)
    allocation: dict[str, NonNegativeInt] | None = None
    stage: Literal["proposed", "validated", "baseline"] = "validated"


class Run(Strict):
    schema_version: Literal["observations-v1"]
    dataset: str
    fingerprint: str
    split: Literal["all", "dev", "heldout"]
    case: str | None = None
    strategy: Literal["met", "gap", "unverified", "oracle", "recorded", "v4", "v5", "failure"]
    configuration: Configuration
    cases: dict[str, Observation]


def assessment_digest(suite, key, prediction):
    return digest([suite.fingerprint, key, prediction.model_dump(exclude_none=True)])


def baseline(suite, strategy, split="all", case=None):
    """Test controls only. Never share oracle predictions with a reviewer."""
    if strategy not in ("met", "gap", "unverified", "oracle"):
        raise ValueError("Unknown baseline.")
    cases = {}
    for key, item in suite.select(split, case).items():
        predictions = [Prediction(criterion=t.criterion, status=t.verdict if strategy == "oracle" else strategy)
                       for t in item.labels.requirements]
        cases[key] = Observation(generation="received", assessments=predictions,
                                 findings=sum(p.status == "gap" for p in predictions))
    return Run(schema_version="observations-v1", dataset=suite.version, fingerprint=suite.fingerprint,
               split=split, case=case, strategy=strategy, configuration=Configuration(stage="baseline"),
               cases=cases)


def indexed(rows, allowed):
    result = {row.criterion: row for row in rows}
    if len(rows) != len(result) or result.keys() - allowed:
        raise ValueError("Duplicate or foreign criterion.")
    return result


def validate_observation(suite, key, item, obs):
    expected = {t.criterion for t in item.labels.requirements}
    answers = indexed(obs.assessments, expected)
    judgments = indexed(obs.judgments, expected)
    if obs.generation != "received" and (answers or obs.findings):
        raise ValueError("Failed delivery cannot have assessments or findings.")
    for number, judgment in judgments.items():
        answer = answers.get(number)
        if (not answer or answer.status not in ("met", "gap") or not answer.reason_sha256
                or judgment.assessment_sha256 != assessment_digest(suite, key, answer)):
            raise ValueError("Unbound behavioral judgment.")
    return answers, judgments
