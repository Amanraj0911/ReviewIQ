"""Search a complete, explicitly embedded GitHub revision using exact cosine distance."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import sys
from time import perf_counter

from dotenv import load_dotenv

from .chunking import Budget
from .embeddings import EmbeddingError, LocalProvider, Provider, normalized
from .knowledge import KnowledgeError, content_bytes, git_path, transaction, validate_chunk
from .postgres import DatabaseConfig, DatabaseUnavailable

MAX_TOP_K = 50


def validate_request(external_id, sha, query, top_k, path):
    if type(external_id) is not int or not 0 < external_id < 2**63:
        raise KnowledgeError("Invalid GitHub repository ID.")
    if not isinstance(sha, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", sha):
        raise KnowledgeError("Expected a full commit SHA.")
    if not isinstance(query, str) or not query.strip():
        raise KnowledgeError("Query must contain text.")
    content_bytes(query)
    if type(top_k) is not int or not 1 <= top_k <= MAX_TOP_K:
        raise KnowledgeError(f"Expected top-K between 1 and {MAX_TOP_K}.")
    if path is not None:
        content_bytes(git_path(path))


def query_vector(provider, query, dimensions):
    batch = provider.encode([query])
    if not isinstance(batch, list) or len(batch) != 1 or not isinstance(batch[0], list):
        raise EmbeddingError("Invalid query embedding batch.")
    try:
        return normalized(batch[0], dimensions)
    except OverflowError:
        raise EmbeddingError("Invalid query embedding magnitude.") from None


def similarity(distance):
    if not math.isfinite(distance) or not 0 <= distance <= 2:
        raise KnowledgeError("Invalid cosine distance.")
    return 1.0 - distance


def _verified_hit(rank, row):
    validate_chunk(row["source"], row["start_line"], row["end_line"], row["text"])
    return dict(rank=rank, similarity=similarity(row["distance"]), chunk_id=row["chunk_id"],
                path=git_path(row["path"]), start_line=row["start_line"],
                end_line=row["end_line"], text=row["text"])


def resolve_scope(kb, external_id, sha, identity, strategy):
    repo = kb.repository(external_id)
    if repo is None:
        raise KnowledgeError("Unknown GitHub repository.")
    revision = kb.revision(repo["id"], sha)
    if revision is None:
        raise KnowledgeError("Unknown repository revision.")
    model = kb.model(identity.name, identity.revision, identity.dimensions, identity.config)
    if model is None:
        raise KnowledgeError("No compatible registered embedding model.")
    repository = dict(provider=repo["provider"], external_id=repo["external_id"],
                      owner=repo["owner"], name=repo["name"])
    return revision["id"], dict(repository=repository, sha=revision["sha"], strategy=strategy, model=model)


def search(config: DatabaseConfig, provider: Provider, external_id: int, sha: str, query: str,
           *, budget=Budget(), top_k=5, path=None):
    """Return verified hits with shared repository, revision, strategy and model provenance."""
    validate_request(external_id, sha, query, top_k, path)
    if config is None:
        raise DatabaseUnavailable("PostgreSQL is not configured.")
    identity = provider.identity
    strategy = budget.strategy(identity.tokenizer)
    start = perf_counter()
    vector = query_vector(provider, query, identity.dimensions)
    encoded = perf_counter()
    with transaction(config, read_only=True) as kb:
        revision_id, scope = resolve_scope(kb, external_id, sha, identity, strategy)
        rows = kb.cosine_matches(revision_id, strategy, scope["model"]["id"], vector, top_k, path)
    elapsed = perf_counter() - encoded
    results = [_verified_hit(rank, row) for rank, row in enumerate(rows, 1)]
    return dict(**scope, results=results,
                encode_seconds=encoded - start, database_seconds=elapsed)


def search_parser(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--repo-id", required=True, type=int, help="Stable GitHub numeric ID")
    parser.add_argument("--sha", required=True, help="Full immutable commit SHA")
    parser.add_argument("--query", required=True)
    parser.add_argument("--top-k", type=int, default=5, help=f"1 to {MAX_TOP_K} (default 5)")
    parser.add_argument("--path", help="Exact repository-relative Git path")
    return parser


def run_cli(parser, retrieve, argv):
    args = parser.parse_args(argv)
    try:
        load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        config = DatabaseConfig.from_env()
        directory = os.getenv("REVIEWIQ_KB_MODEL_DIR")
        if not directory:
            raise EmbeddingError("Set REVIEWIQ_KB_MODEL_DIR to the pinned local model directory.")
        budget = Budget.from_env()
        provider = LocalProvider(directory, device="cpu", maximum=budget.maximum)
        report = retrieve(config, provider, args, budget)
        print(json.dumps(dict(report, load_seconds=provider.load_seconds), allow_nan=False))
        return 0
    except (KnowledgeError, EmbeddingError, DatabaseUnavailable) as error:
        print(str(error), file=sys.stderr)
    except (ValueError, OSError):
        print("Invalid local configuration or I/O failure.", file=sys.stderr)
    return 1


def main(argv=None):
    def retrieve(config, provider, args, budget):
        return search(config, provider, args.repo_id, args.sha, args.query,
                      budget=budget, top_k=args.top_k, path=args.path)

    return run_cli(search_parser(__doc__), retrieve, argv)


if __name__ == "__main__":
    raise SystemExit(main())
