"""Opt-in synchronous preparation. Only the public summary crosses the HTTP boundary."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
import re
from threading import Lock
from time import perf_counter
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from . import allocation, github_snapshot, incremental, preparation_inputs, review_context
from .chunking import Budget
from .connectors import RepositoryMismatch, configured
from .context_retrieval import Retrieval
from .embeddings import EmbeddingError, LocalProvider
from .embed_snapshot import manifest
from .knowledge import KnowledgeError, transaction
from .postgres import DatabaseConfig, DatabaseUnavailable
from .resilience import ProviderFailure
from .semantic import MAX_TOP_K


class PrepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    source: Literal["github"] = "github"
    number: int = Field(ge=1, le=999999999)
    strategy: Literal["semantic", "hybrid", "bm25"] = "semantic"
    top_k: int = Field(default=5, ge=1, le=MAX_TOP_K)


@dataclass(frozen=True)
class PreparedReview:
    context: review_context.ReviewContext
    summary: dict
    pin: preparation_inputs.RevisionPin


class PreparationError(Exception):
    def __init__(self, status, code, detail, **safe_fields):
        super().__init__(detail)
        self.status = status
        self.body = dict(status="failed", code=code, detail=detail, **safe_fields)


@contextmanager
def _measure(timings, stage):
    start = perf_counter()
    try:
        yield
    finally:
        timings[stage] = round(1000 * (perf_counter() - start), 3)


class CpuModels:
    """One initialized CPU runtime per application process. Never cache a failed load."""
    def __init__(self):
        self.lock = Lock()
        self.key = self.provider = None

    def get(self, budget, batch):
        directory = os.getenv("REVIEWIQ_KB_MODEL_DIR")
        if not directory:
            raise EmbeddingError("Missing model configuration.")
        key = directory, budget.maximum, batch
        with self.lock:
            if self.key == key:
                return self.provider, True
            provider = LocalProvider(directory, device="cpu", maximum=budget.maximum, batch_size=batch)
            _ = provider.identity
            self.key, self.provider = key, provider
            return provider, False


class _Unavailable:
    @property
    def identity(self):
        raise EmbeddingError("CPU provider unavailable.")


def _stored(config, pr, sha, provider, budget):
    """Return trusted source, acquisition record and compatible counts, or a cache miss."""
    with transaction(config, read_only=True) as kb:
        repo = kb.repository(pr.repository_id)
        if not repo:
            return None
        if (repo["provider"] != "github" or repo["external_id"] != pr.repository_id
                or f"{repo['owner']}/{repo['name']}".casefold() != pr.repo.casefold()):
            raise RepositoryMismatch()
        rev = kb.revision(repo["id"], sha)
        if not rev or rev["status"] != "complete":
            return None
        metadata = rev["metadata"]
        if (rev["sha"] != sha or rev["repository_id"] != repo["id"]
                or metadata.get("scope") != "github-source-v1"
                or not re.fullmatch("[0-9a-f]{40}", metadata.get("tree_sha", ""))
                or not isinstance(metadata.get("exclusions"), list)):
            raise PreparationError(409, "SNAPSHOT_CONFLICT", "Stored revision lacks compatible GitHub provenance.")
        sources = kb.sealed_sources(rev["id"])
        data = dict(external_id=pr.repository_id, owner=repo["owner"], name=repo["name"], sha=sha,
                    files=[dict(path=p, content=text) for p, text in sources.items()])
        manifest(data)
        counts = incremental.ready_counts(kb, rev["id"], sources, provider.identity, budget) if provider else None
        return data, metadata, counts


def _snapshot(client, config, pr, side, provider, budget, batch, timings):
    sha = getattr(pr, side)
    with _measure(timings, side + "_lookup"):
        stored = _stored(config, pr, sha, provider, budget)
    timings[side + "_acquire"] = timings[side + "_index"] = 0.0
    if stored:
        data, metadata, counts = stored
    else:
        if not provider:
            raise PreparationError(503, "MODEL_UNAVAILABLE", "A local CPU model is required for initial indexing.")
        with _measure(timings, side + "_acquire"):
            try:
                data, metadata = github_snapshot.acquire(client, pr.repository_id, sha)
            except KnowledgeError:
                raise PreparationError(502, "ACQUISITION_FAILED", "Cannot verify the GitHub snapshot.") from None
        if (data["external_id"] != pr.repository_id or data["sha"] != sha
                or f"{data['owner']}/{data['name']}".casefold() != pr.repo.casefold()):
            raise RepositoryMismatch()
        counts = None

    stats = dict(sha=sha, source_complete=True, source_reused=bool(stored), files=len(data["files"]),
                 excluded_files=len(metadata["exclusions"]), ready=False, generated=0, inference_calls=0,
                 reused_from_baseline=0, reused_within_target=0, existing_vectors=0, chunks_created=0)
    if counts is not None:
        chunks, vectors = counts
        stats.update(mode="already_ready", chunks=chunks, vectors=vectors, ready=True, existing_vectors=vectors)
        return stats
    if not provider:
        stats.update(mode="provider_unavailable", ready=None)
        return stats
    with _measure(timings, side + "_index"):
        try:
            report = incremental.index_snapshot(config, data, provider, budget=budget, batch_size=batch,
                                               metadata=metadata, baseline_sha=pr.base if side == "head" else None)
        except EmbeddingError:
            # The indexer seals source separately. Assembly rechecks both seals before issuing evidence.
            return dict(**stats, mode="embedding_failed", incomplete_reason="encoding_failed")
    for key in ("mode", "ready", "chunks", "vectors", "chunks_created", "generated", "inference_calls",
                "existing_vectors", "reused_from_baseline", "reused_within_target", "incomplete_reason",
                "boundaries_reused", "baseline_status"):
        if key in report:
            stats[key] = report[key]
    return stats


def _summary(ctx, pin, indexing, timings, model_state):
    report = ctx.report
    availability = report["availability"]
    warnings = set()
    if report["limitations"]:
        warnings.add("INPUT_LIMITATIONS")
    for row in indexing.values():
        if not row["ready"]:
            warnings.add(row.get("incomplete_reason", row["mode"]).upper())
    if availability["scope"] != "complete":
        warnings.update(set(availability["reason_codes"]) - {
            "HEAD_AVAILABLE", "MANDATORY_COMPLETE", "CANDIDATES_UNASSESSED", "SUPPORT_AVAILABLE"})
    status = {"complete": "prepared", "incomplete": "incomplete", "degraded": "degraded"}[availability["scope"]]
    # Show the scope of a preparation without returning source, model inputs or citable IDs.
    windows = [{k:window[k] for k in ("side", "path", "start", "end", "revision")}
               for window in ctx.catalog.excerpts]
    return dict(status=status, repository=dict(provider="github", external_id=pin.repository_id, name=ctx.pr.repo),
                title=pin.title, branch=pin.branch, target=pin.target, source_ranges=windows,
                changed_paths=[file.path for file in ctx.pr.files],
                number=pin.number, target_tip=pin.target_tip, comparison_base=ctx.pr.base, head=pin.head,
                issue=ctx.pr.key, criteria=report["criteria"], indexing=indexing, model=model_state,
                retrieval=dict(strategy=availability["strategy"], top_k=availability["top_k"],
                               query_encodings=report["retrieval"]["encoded"]),
                mandatory_complete=ctx.mandatory_complete, evidence_count=len(ctx.catalog.entries),
                availability=availability, budget=report["budget"], warnings=sorted(warnings), timings_ms=timings)


class PreparationService:
    def __init__(self, *, models=None, client_factory=None, allocation_policy=allocation.EXISTING):
        self.allocation_policy = allocation.policy(allocation_policy)
        self.models = models or CpuModels()
        self.client_factory = client_factory

    def prepare(self, request: PrepareRequest, *, expected_repository_id=None) -> PreparedReview:
        req = PrepareRequest.model_validate(request)
        settings = configured()
        if not settings["github"] or not settings["jira"]:
            raise PreparationError(422, "INPUT_CONFIGURATION", "Configure GitHub and Jira for preparation.")
        try:
            config = DatabaseConfig.from_env()
            budget = Budget.from_env()
            batch = int(os.getenv("REVIEWIQ_EMBED_BATCH", "8"))
            if not 1 <= batch <= 64:
                raise ValueError()
        except ValueError:
            raise PreparationError(503, "LOCAL_CONFIGURATION", "Check database and indexing settings.") from None
        if not config:
            raise PreparationError(503, "DATABASE_CONFIGURATION", "PostgreSQL is not configured.")
        try:
            factory = self.client_factory or httpx.Client
            with factory(timeout=45, follow_redirects=False) as client:
                return self._prepare(req, client, config, budget, batch, expected_repository_id)
        except ProviderFailure as error:
            raise PreparationError(502, "PROVIDER_FAILED", str(error), provider_error=error.diagnostic) from None
        except httpx.HTTPError:
            raise PreparationError(502, "PROVIDER_FAILED", "External provider unavailable.") from None
        except RepositoryMismatch:
            raise PreparationError(409, "REPOSITORY_MISMATCH", "Expected the same configured GitHub repository.") from None
        except preparation_inputs.RevisionConflict:
            raise PreparationError(409, "REVISION_CONFLICT", "PR or comparison changed. Refresh the PR.") from None
        except DatabaseUnavailable:
            raise PreparationError(503, "DATABASE_UNAVAILABLE", "PostgreSQL unavailable.") from None
        except KnowledgeError:
            raise PreparationError(409, "INDEX_CONFLICT", "Cannot verify stored source or embedding coverage.") from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            raise PreparationError(422, "INVALID_INPUTS", "Invalid PR, comparison, patch or Jira data.") from None
        except (RuntimeError, ImportError, OSError):
            raise PreparationError(500, "PREPARATION_FAILED", "Local preparation failed.") from None

    def _prepare(self, req, client, config, budget, batch, expected_repository_id):
        timings = {}
        with _measure(timings, "total"):
            with _measure(timings, "inputs"):
                inputs = preparation_inputs.fetch(client, req.number, expected_repository_id=expected_repository_id)
                pr = inputs.pr
            with _measure(timings, "model"):
                try:
                    provider, reused = self.models.get(budget, batch)
                    model_state = "reused" if reused else "initialized"
                except EmbeddingError:
                    provider, model_state = None, "unavailable"
            indexing = {side: _snapshot(client, config, pr, side, provider, budget, batch, timings)
                        for side in ("base", "head")}
            options = Retrieval(strategy=req.strategy, top_k=req.top_k, chunking=budget)
            with _measure(timings, "assembly"):
                diagnostics = {}
                try:
                    ctx = review_context.assemble(pr, config, provider or _Unavailable(), retrieval=options,
                                                  previous_paths=inputs.previous_paths, diagnostics=diagnostics,
                                                  allocation_policy=self.allocation_policy)
                except KnowledgeError:
                    raise PreparationError(409, "EVIDENCE_CONFLICT", "Cannot verify the pinned diff and sources.",
                                           **diagnostics) from None
            with _measure(timings, "recheck"):
                preparation_inputs.confirm(client, pr.repo, inputs.pin)
        return PreparedReview(ctx, _summary(ctx, inputs.pin, indexing, timings, model_state), inputs.pin)
