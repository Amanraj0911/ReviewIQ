"""Index a bounded source manifest or pinned GitHub commit with an optional baseline."""
import argparse
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import sys
from time import perf_counter

from dotenv import load_dotenv
import httpx

from .chunking import Budget, Chunk, plan
from .embed_snapshot import manifest, read_manifest, seal
from .embeddings import EmbeddingError, LocalProvider, Provider, normalized
from .github_snapshot import acquire
from .index import source_lines
from .knowledge import KnowledgeError, transaction, validate_chunk
from .postgres import DatabaseConfig, DatabaseUnavailable
from .resilience import ProviderFailure


def compare(before, after):
    """Compare path -> exact decoded source, keeping relocation hints separate from counts."""
    common = before.keys() & after.keys()
    added = sorted(after.keys() - before.keys())
    deleted = sorted(before.keys() - after.keys())
    unchanged = sorted(path for path in common if before[path] == after[path])
    modified = sorted(common - set(unchanged))
    relocations = [dict(previous=old, current=new) for old in deleted for new in added
                   if before[old] and before[old] == after[new]]
    return dict(unchanged=unchanged, modified=modified, added=added, deleted=deleted,
                equivalent_locations=relocations)


def _check_baseline(sha, target):
    if sha is None:
        return None
    if not isinstance(sha, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", sha):
        raise KnowledgeError("Expected a full baseline commit SHA.")
    if sha.lower() == target.lower():
        raise KnowledgeError("Baseline and target must be distinct revisions.")
    return sha.lower()


def _stored_vector(value, dimensions):
    vector = json.loads(value)
    if len(vector) != dimensions or not math.isclose(math.hypot(*vector), 1.0, abs_tol=1e-5):
        raise KnowledgeError("Stored embedding has invalid dimensions or normalization.")
    return vector


@dataclass
class Inventory:
    sources: dict
    chunks: dict = field(default_factory=dict)
    vectors: dict = field(default_factory=dict)
    reason: str = "no_baseline"


def _load_complete(kb, revision_id, strategy, model_id, dimensions, sources):
    """Verify the sealed baseline or ready target, including continuity across overlaps."""
    inventory = Inventory(sources, reason="compatible")
    for row in kb.index_entries(revision_id, strategy, model_id):
        path = row["path"]
        chunk = Chunk(row["ordinal"], row["start_line"], row["end_line"], row["content"])
        validate_chunk(sources[path], chunk.start, chunk.end, chunk.text)
        chunks = inventory.chunks.setdefault(path, [])
        previous_end = chunks[-1].end if chunks else 0
        if chunk.ordinal != len(chunks) or chunk.start > previous_end + 1 or chunk.end <= previous_end:
            raise KnowledgeError("Inconsistent stored chunk coverage.")
        chunks.append(chunk)
        if model_id is not None:
            if row["vector"] is None:
                raise KnowledgeError("Missing stored vector.")
            inventory.vectors.setdefault(chunk.text, _stored_vector(row["vector"], dimensions))
    for path, source in sources.items():
        chunks = inventory.chunks.get(path, [])
        if source.strip() and (not chunks or chunks[-1].end != len(source_lines(source))):
            raise KnowledgeError("Incomplete stored source coverage.")
    return inventory


def ready_counts(kb, revision_id, sources, identity, budget):
    """Check a sealed GitHub snapshot without opening a write transaction."""
    model = kb.model(identity.name, identity.revision, identity.dimensions, identity.config)
    strategy = budget.strategy(identity.tokenizer)
    if not model or not kb.embedding_ready(revision_id, strategy, model["id"]):
        return None
    selection = revision_id, strategy, model["id"]
    _load_complete(kb, *selection, identity.dimensions, sources)
    return kb.embedding_counts(*selection)


def _baseline(config, external_id, sha, identity, strategy):
    if sha is None:
        return Inventory({})
    with transaction(config, read_only=True) as kb:
        repo = kb.repository(external_id)
        revision = kb.revision(repo["id"], sha) if repo else None
        if not revision or revision["status"] != "complete":
            raise KnowledgeError("Baseline must be a sealed revision of this repository.")
        revision_id = revision["id"]
        sources = kb.source_map(revision_id)
        model = kb.model(identity.name, identity.revision, identity.dimensions, identity.config)
        if model and kb.embedding_ready(revision_id, strategy, model["id"]):
            return _load_complete(kb, revision_id, strategy, model["id"], identity.dimensions, sources)
        # The same tokenizer and budgets can still supply boundaries under a different model.
        covered = kb.covered_model(revision_id, strategy)
        if covered and kb.embedding_ready(revision_id, strategy, covered["model_id"]):
            inventory = _load_complete(kb, revision_id, strategy, None, identity.dimensions, sources)
            inventory.reason = "boundaries_only"
            return inventory
        return Inventory(sources, reason="no_compatible_coverage")


def _plan_target(sources, baseline, changes, provider, budget):
    plans, excluded = {}, []
    reused = total = 0
    for path, source in sources.items():
        if path in changes["unchanged"] and path in baseline.chunks:
            chunks = baseline.chunks[path]
            reused += len(chunks)
        else:
            chunks, skipped = plan(path, source, provider.count, budget)
            if skipped:
                excluded.append(dict(path=path, lines=skipped))
        total += len(chunks)
        if total > 2048:
            raise KnowledgeError("Snapshot chunk limit exceeded.")
        plans[path] = chunks
    return plans, excluded, total, reused


def _write_chunks(kb, revision, strategy, model, plans, dimensions):
    """Collect outstanding target IDs by exact input, including repeats within this revision."""
    existing = {(row["path"], row["ordinal"]): row
                for row in kb.index_entries(revision, strategy, model)}
    pending, available = {}, {}
    created = present = 0
    for path, chunks in plans.items():
        file = kb.file(revision, path)
        for chunk in chunks:
            row = existing.pop((path, chunk.ordinal), None)
            if row is None:
                chunk_id = kb.put_chunk(file["id"], strategy, chunk.ordinal, chunk.start, chunk.end, chunk.text)
                created += 1
            else:
                if (row["start_line"], row["end_line"], row["content"]) != (chunk.start, chunk.end, chunk.text):
                    raise KnowledgeError("Stored chunk conflicts with target plan.")
                chunk_id = row["id"]
                if row["vector"] is not None:
                    available[chunk.text] = _stored_vector(row["vector"], dimensions)
                    present += 1
                    continue
            pending.setdefault(chunk.text, []).append(chunk_id)
    if existing:
        raise KnowledgeError("Unexpected chunks outside target plan.")
    return pending, available, created, present


def _fill_vectors(kb, model, pending, available, baseline, provider, batch_size, report):
    missing = []
    for text, ids in pending.items():
        if text in available:
            vector = available[text]
            report["reused_within_target"] += len(ids)
        elif text in baseline.vectors:
            vector = baseline.vectors[text]
            report["reused_from_baseline"] += len(ids)
        else:
            missing.append(text)
            continue
        for chunk_id in ids:
            kb.put_embedding(chunk_id, model, vector)

    for offset in range(0, len(missing), batch_size):
        texts = missing[offset:offset + batch_size]
        start = perf_counter()
        vectors = provider.encode(texts)
        report["encode_seconds"] += perf_counter() - start
        report["inference_calls"] += 1
        if len(vectors) != len(texts):
            raise EmbeddingError("Incorrect embedding batch length.")
        for text, vector in zip(texts, vectors):
            vector = normalized(vector, report["model"]["dimensions"])
            for chunk_id in pending[text]:
                kb.put_embedding(chunk_id, model, vector)
            report["reused_within_target"] += len(pending[text]) - 1
            report["generated"] += 1


def index_snapshot(config, data, provider: Provider, *, baseline_sha=None, budget=Budget(),
                   batch_size=8, metadata=None):
    """Seal a complete input, then commit target chunks, vectors and coverage atomically."""
    start = perf_counter()
    if type(batch_size) is not int or not 1 <= batch_size <= 64:
        raise KnowledgeError("Invalid pipeline batch size.")
    files = manifest(data)
    sources = {path: row["content"] for path, row in files.items()}
    sha = data["sha"].lower()
    baseline_sha = _check_baseline(baseline_sha, sha)
    load_start = perf_counter()
    identity = provider.identity
    loaded = perf_counter()
    strategy = budget.strategy(identity.tokenizer)
    baseline = _baseline(config, data["external_id"], baseline_sha, identity, strategy)
    changes = compare(baseline.sources, sources)
    revision = seal(config, data, files, metadata=metadata)
    report = dict(repository=dict(provider="github", external_id=data["external_id"],
                                  owner=data["owner"], name=data["name"]),
                  sha=sha, baseline_sha=baseline_sha, revision_id=revision,
                  acquisition=metadata or dict(scope="explicit_manifest", exclusions=[]),
                  baseline_status=baseline.reason, strategy=strategy,
                  file_counts={key: len(changes[key]) for key in ("unchanged", "modified", "added", "deleted")},
                  changes=changes, blank_files=[p for p, text in sources.items() if not text.strip()],
                  excluded_lines=[], chunks_created=0, boundaries_reused=0, chunks_planned=0,
                  reused_from_baseline=0, reused_within_target=0, existing_vectors=0,
                  generated=0, inference_calls=0, encode_seconds=0.0, planning_seconds=0.0,
                  model_init_seconds=loaded-load_start)

    with transaction(config) as kb:
        kb.lock_revision(revision)
        args = (identity.name, identity.revision, identity.dimensions, identity.config)
        model = kb.model(*args)
        if model is None:
            model = dict(id=kb.register_model(*args), name=identity.name,
                         version=identity.revision, dimensions=identity.dimensions)
        report["model"] = model
        selection = (revision, strategy, model["id"])
        if kb.embedding_ready(*selection):
            _load_complete(kb, *selection, identity.dimensions, sources)
            report["mode"] = "already_ready"
            report["existing_vectors"] = kb.embedding_counts(*selection)[1]
        else:
            report["mode"] = "incremental" if baseline.chunks else "full"
            planning = perf_counter()
            plans, skipped, expected, reused = _plan_target(sources, baseline, changes, provider, budget)
            report.update(planning_seconds=perf_counter()-planning, excluded_lines=skipped,
                          boundaries_reused=reused, chunks_planned=expected-reused)
            pending, available, created, present = _write_chunks(kb, *selection, plans, identity.dimensions)
            report.update(chunks_created=created, existing_vectors=present)
            _fill_vectors(kb, model["id"], pending, available, baseline, provider, batch_size, report)
            if kb.embedding_counts(*selection) != (expected, expected):
                raise KnowledgeError("Generated and persisted coverage differ.")
            if expected and not skipped:
                kb.record_coverage(*selection, expected)
        report["chunks"], report["vectors"] = kb.embedding_counts(*selection)
        report["ready"] = kb.embedding_ready(*selection)
        if not report["ready"]:
            report["incomplete_reason"] = "oversized_lines" if report["excluded_lines"] else "no_chunks"
    report["reused"] = report["reused_from_baseline"] + report["reused_within_target"]
    report["total_seconds"] = perf_counter() - start
    report["storage_and_validation_seconds"] = (report["total_seconds"] - report["model_init_seconds"]
                                                - report["planning_seconds"] - report["encode_seconds"])
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--manifest", type=Path, help="Local Phase 3C JSON manifest")
    source.add_argument("--github", action="store_true", help="Read configured GitHub repository")
    parser.add_argument("--repo-id", type=int, help="Expected GitHub repository ID")
    parser.add_argument("--sha", help="Full GitHub target commit SHA")
    parser.add_argument("--baseline", help="Full sealed baseline SHA in the same repository")
    args = parser.parse_args(argv)
    if args.github and (args.repo_id is None or args.sha is None):
        parser.error("--github requires --repo-id and --sha")
    if args.manifest and (args.repo_id is not None or args.sha is not None):
        parser.error("Local manifests supply their own repository ID and SHA.")
    try:
        load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        config = DatabaseConfig.from_env()
        if config is None:
            raise KnowledgeError("PostgreSQL is not configured.")
        directory = os.getenv("REVIEWIQ_KB_MODEL_DIR")
        if not directory:
            raise EmbeddingError("Set REVIEWIQ_KB_MODEL_DIR to the pinned local model directory.")
        budget = Budget.from_env()
        batch_size = int(os.getenv("REVIEWIQ_EMBED_BATCH", "8"))
        provider = LocalProvider(directory, device="cpu", maximum=budget.maximum, batch_size=batch_size)
        start = perf_counter()
        metadata = None
        if args.github:
            _check_baseline(args.baseline, args.sha)
            with httpx.Client() as client:
                data, metadata = acquire(client, args.repo_id, args.sha)
        else:
            data = read_manifest(args.manifest)
        acquisition_seconds = perf_counter() - start
        report = index_snapshot(config, data, provider, baseline_sha=args.baseline,
                                budget=budget, batch_size=batch_size, metadata=metadata)
        print(json.dumps(dict(report, acquisition_seconds=acquisition_seconds), allow_nan=False))
        return 0 if report["ready"] else 2
    except (KnowledgeError, EmbeddingError, DatabaseUnavailable, ProviderFailure) as error:
        print(str(error), file=sys.stderr)
    except (ValueError, OSError, RecursionError, httpx.HTTPError):
        print("Invalid manifest, provider response or local configuration.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
