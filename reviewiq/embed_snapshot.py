"""Process one bounded, explicitly supplied snapshot with a local provider."""
import argparse
import json
from pathlib import Path
import re

from dotenv import load_dotenv

from .chunking import Budget, plan
from .embeddings import EmbeddingError, LocalProvider, Provider, normalized
from .knowledge import KnowledgeError, content_bytes, git_path, transaction
from .postgres import DatabaseConfig, DatabaseUnavailable


def manifest(data):
    if not isinstance(data, dict) or set(data) != {"external_id","owner","name","sha","files"}:
        raise KnowledgeError("Invalid snapshot fields.")
    if (type(data["external_id"]) is not int or not 0 < data["external_id"] < 2**63
            or any(not isinstance(data[k], str) or not 1 <= len(data[k].strip()) <= 255 for k in ("owner","name"))
            or not isinstance(data["sha"], str) or not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", data["sha"])
            or not isinstance(data["files"], list) or len(data["files"]) > 32):
        raise KnowledgeError("Invalid snapshot identity or file count.")
    files, total, lines = {}, 0, 0
    for row in data["files"]:
        if not isinstance(row, dict) or set(row) not in ({"path","content"},{"path","content","language"}):
            raise KnowledgeError("Invalid snapshot file fields.")
        path = git_path(row["path"])
        content_bytes(path)
        size = len(content_bytes(row["content"]))
        total += size
        lines += row["content"].count("\n")+1
        if (path in files or len(path)>512 or size>131072 or total>524288 or lines>8192
                or ("language" in row and not isinstance(row["language"], str))):
            raise KnowledgeError("Duplicate path or snapshot limit exceeded.")
        files[path] = row
    return dict(sorted(files.items()))


def seal(config, data, files, *, metadata=None):
    with transaction(config) as kb:
        repo = kb.put_repository(data["external_id"], data["owner"], data["name"])
        existing = kb.revision(repo, data["sha"])
        if existing and metadata is not None and existing["metadata"] != metadata:
            raise KnowledgeError("Sealed acquisition metadata differs.")
        revision = existing["id"] if existing else kb.put_revision(repo, data["sha"], metadata)
        kb.lock_revision(revision)
        if kb.eligible(revision):
            if kb.file_paths(revision) != files.keys():
                raise KnowledgeError("Sealed source manifest differs.")
            for path, row in files.items():
                stored = kb.file(revision, path)
                if stored["content"] != row["content"] or ("language" in row and row["language"] != stored["language"]):
                    raise KnowledgeError("Sealed source data differs.")
        else:
            run = kb.start_run(revision)
            for path, row in files.items():
                kb.put_file(run, path, row["content"], row.get("language"))
            kb.complete_run(run, list(files))
    return revision


def process(config, data, provider: Provider, budget=Budget(), batch_size=8):
    if type(batch_size) is not int or not 1 <= batch_size <= 64:
        raise KnowledgeError("Invalid pipeline batch size.")
    files = manifest(data)
    revision = seal(config, data, files)
    identity = provider.identity
    strategy = budget.strategy(identity.tokenizer)
    blank = [i for i, row in enumerate(files.values()) if not row["content"].strip()]
    excluded, generated, expected = [], 0, 0
    with transaction(config) as kb:
        kb.lock_revision(revision)
        model = kb.register_model(identity.name, identity.revision, identity.dimensions, identity.config)
        if kb.embedding_ready(revision, strategy, model):
            chunks, vectors = kb.embedding_counts(revision, strategy, model)
            return dict(ready=True, revision_id=revision, model_id=model, strategy=strategy,
                        chunks=chunks, vectors=vectors, generated=0, excluded=[], blank_files=blank)
        pending = []

        def flush():
            nonlocal generated
            if pending:
                vectors = provider.encode([text for _, text in pending])
                if len(vectors) != len(pending):
                    raise EmbeddingError("Incorrect embedding batch length.")
                for (chunk_id, _), vector in zip(pending, vectors):
                    kb.put_embedding(chunk_id, model, normalized(vector, identity.dimensions))
                generated += len(pending)
                pending.clear()

        for index, (path, row) in enumerate(files.items()):
            file = kb.file(revision, path)
            chunks, skipped = plan(path, row["content"], provider.count, budget)
            if skipped:
                excluded.append(dict(file_index=index, lines=skipped))
            expected += len(chunks)
            if expected > 2048:
                raise KnowledgeError("Snapshot chunk limit exceeded.")
            for chunk in chunks:
                cid = kb.put_chunk(file["id"], strategy, chunk.ordinal, chunk.start, chunk.end, chunk.text)
                if kb.embedding(cid, model) is None:
                    pending.append((cid, chunk.text))
                    if len(pending) == batch_size:
                        flush()
        flush()
        counts = kb.embedding_counts(revision, strategy, model)
        if counts != (expected, expected):
            raise KnowledgeError("Generated and persisted coverage differ.")
        if expected and not excluded:
            kb.record_coverage(revision, strategy, model, expected)
        ready = kb.embedding_ready(revision, strategy, model)
    return dict(ready=ready, revision_id=revision, model_id=model, strategy=strategy, chunks=counts[0],
                vectors=counts[1], generated=generated, excluded=excluded, blank_files=blank)


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise KnowledgeError("Duplicate snapshot field.")
    return fields


def read_manifest(path):
    with path.open("rb") as source:
        body = source.read(4*1024**2 + 1)
    if len(body) > 4*1024**2:
        raise KnowledgeError("Manifest too large.")
    return json.loads(body.decode("utf8"), object_pairs_hook=unique_fields)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[1]/".env")
    try:
        data = read_manifest(args.manifest)
        config = DatabaseConfig.from_env()
        if not config:
            raise KnowledgeError("PostgreSQL is not configured.")
        budget = Budget.from_env()
        provider = LocalProvider.configured(budget.maximum)
        result = process(config, data, provider, budget, provider.batch_size)
        print(json.dumps(dict(result, device=provider.identity.config["device"], events=provider.events,
                              load_seconds=provider.load_seconds, encode_seconds=provider.encode_seconds)))
        return 0 if result["ready"] else 2
    except (OSError, ValueError, DatabaseUnavailable) as exc:
        print(str(exc) if isinstance(exc, (KnowledgeError, EmbeddingError, DatabaseUnavailable))
              else "Invalid snapshot or local configuration.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
