"""Criterion-scoped supporting searches. No fallback to another revision or retriever."""
from dataclasses import asdict, dataclass
import math

from . import hybrid, semantic
from .chunking import Budget
from .embeddings import EmbeddingError
from .evidence_policy import EvidenceError
from .knowledge import KnowledgeError, validate_chunk
from .postgres import DatabaseUnavailable


@dataclass(frozen=True)
class Retrieval:
    strategy: str = "semantic"
    top_k: int = 5
    seeded: bool = False
    chunking: Budget = Budget()

    def __post_init__(self):
        if self.strategy not in ("semantic", "hybrid", "bm25"):
            raise ValueError("Unknown persistent retrieval strategy.")
        if type(self.top_k) is not int or not 1 <= self.top_k <= semantic.MAX_TOP_K:
            raise ValueError("Invalid retrieval limit.")
        if type(self.seeded) is not bool or (self.seeded and self.strategy != "hybrid"):
            raise ValueError("Only hybrid retrieval accepts changed-file context.")
        if not isinstance(self.chunking, Budget):
            raise ValueError("Invalid chunking strategy.")


class _Queries:
    """Cache raw query batches only for this provider and assembly."""
    def __init__(self, provider):
        self.provider = provider
        self.identity = provider.identity
        self.cache = {}

    def encode(self, texts):
        key = tuple(texts)
        if key not in self.cache:
            self.cache[key] = self.provider.encode(texts)
        return self.cache[key]

    def count(self, text):
        return self.provider.count(text)


def _search(config, queries, pr, sha, text, options, seed):
    args = config, queries, pr.repository_id, sha, text
    if options.strategy == "semantic":
        return semantic.search(*args, budget=options.chunking, top_k=options.top_k)
    bm25 = options.strategy == "bm25"
    ranking = hybrid.Ranking(top_k=options.top_k, depth=max(20, options.top_k),
                             semantic=0 if bm25 else 1, dependency=0 if bm25 else 1)
    return hybrid.search(*args, budget=options.chunking, ranking=ranking, seed_path=seed)


def _verified_hits(result, pr, sha, sources, identity, options):
    repo, model = result["repository"], result["model"]
    if (repo["external_id"] != pr.repository_id or repo["provider"] != "github"
            or f"{repo['owner']}/{repo['name']}".casefold() != pr.repo.casefold()
            or result["sha"] != sha or result["strategy"] != options.chunking.strategy(identity.tokenizer)
            or (model["name"], model["version"], model["dimensions"]) !=
               (identity.name, identity.revision, identity.dimensions)
            or len(result["results"]) > options.top_k):
        raise KnowledgeError("Retrieval scope mismatch.")
    hits = []
    for rank, row in enumerate(result["results"], 1):
        path, start, end = row["path"], row["start_line"], row["end_line"]
        if path not in sources or row["rank"] != rank:
            raise KnowledgeError("Invalid retrieved path or rank.")
        validate_chunk(sources[path], start, end, row["text"])
        if options.strategy == "semantic":
            score = row["similarity"]
        elif options.strategy == "bm25":
            score = row["branches"]["lexical"]["score"]
        else:
            score = row["fused_score"]
        if not math.isfinite(score):
            raise KnowledgeError("Invalid retrieval score.")
        hits.append(dict(rank=rank, score=score, path=path, start=start, end=end,
                         branches=row.get("branches", {})))
    return hits


def collect(config, provider, pr, sources, hunks, options):
    searches = []
    try:
        queries = _Queries(provider)
    except EmbeddingError:
        return dict(options=asdict(options), searches=[], error="provider_unavailable", encoded=0)
    seeds = {"base": None, "head": None}
    if options.seeded:
        for side in seeds:
            paths = (getattr(h, side + "_path") for h in hunks)
            seeds[side] = next((p for p in paths if sources[side].get(p, "").strip()), None)
    for i, criterion in enumerate(pr.criteria, 1):
        for side, seed in seeds.items():
            sha = getattr(pr, side)
            search = dict(criterion=i, side=side, revision=sha, seed_path=seed, hits=[])
            searches.append(search)
            try:
                result = _search(config, queries, pr, sha, criterion, options, seed)
            except DatabaseUnavailable:
                search["status"] = "database_unavailable"
            except EmbeddingError:
                search["status"] = "encoding_failed"
            except KnowledgeError as exc:
                search["status"] = {
                    "No compatible registered embedding model.": "model_incompatible",
                    "Incomplete embedding coverage for this revision, strategy and model.": "incomplete_coverage",
                }.get(str(exc), "retrieval_unavailable")
            else:
                try:
                    hits = _verified_hits(result, pr, sha, sources[side], queries.identity, options)
                except KnowledgeError as exc:
                    search["status"] = "invalid_provenance"
                    raise EvidenceError("INVALID_PROVENANCE", "Unverified supporting evidence.",
                                        attempted=searches, criterion=i, side=side, revision=sha) from exc
                search.update(status="ok" if hits else "empty", hits=hits)
    return dict(options=asdict(options), searches=searches, encoded=len(queries.cache),
                model=asdict(queries.identity))
