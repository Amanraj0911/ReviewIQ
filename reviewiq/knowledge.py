"""Transactional PostgreSQL storage for explicitly supplied revision data."""
from contextlib import contextmanager
import hashlib
import json
import math
import re
from uuid import uuid4

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .evidence import repository_path
from .index import source_lines
from .postgres import DatabaseUnavailable, connection


class KnowledgeError(ValueError):
    """A safe validation, identity or state conflict."""


def git_path(path):
    if (not isinstance(path, str) or not repository_path(path) or "\\" in path or "\0" in path
            or any(part in ("", ".", "..") for part in path.split("/"))):
        raise KnowledgeError("Expected a repository-relative Git path.")
    return path


def content_bytes(content):
    if not isinstance(content, str) or "\x00" in content:
        raise KnowledgeError("Expected UTF-8 source text without NUL.")
    try:
        return content.encode("utf-8")
    except UnicodeEncodeError:
        raise KnowledgeError("Invalid Unicode text.") from None


def json_object(value):
    if value is None:
        value = {}
    try:
        if not isinstance(value, dict):
            raise ValueError()
        if json.loads(json.dumps(value, allow_nan=False)) != value:
            raise ValueError()
    except (TypeError, ValueError, RecursionError):
        raise KnowledgeError("Expected JSON object metadata.") from None
    return Jsonb(value)


def validate_chunk(source, start, end, content):
    lines = source_lines(source)
    if (type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(lines)
            or content != "\n".join(lines[start-1:end])):
        raise KnowledgeError("Chunk does not match the source line range.")


@contextmanager
def transaction(config, *, read_only=False):
    """All operations in this block commit or roll back together."""
    with connection(config) as conn:
        if read_only:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.row_factory = dict_row
        conn.execute("SET LOCAL search_path TO reviewiq_kb, public")
        # Refuse to operate before schema initialization.
        if conn.execute("SELECT 1 FROM reviewiq_kb.schema_migrations WHERE version = 1").fetchone() is None:
            raise KnowledgeError("Knowledge base schema is not initialized.")
        yield KnowledgeStore(conn)
        if conn.info.transaction_status == TransactionStatus.INERROR:
            raise DatabaseUnavailable("Knowledge base transaction failed.")


class KnowledgeStore:
    def __init__(self, conn):
        self.conn = conn

    def _execute(self, sql, params):
        try:
            return self.conn.execute(sql, params)
        except (psycopg.Error, UnicodeError):
            raise DatabaseUnavailable("Knowledge base operation failed.") from None

    def _one(self, sql, params):
        return self._execute(sql, params).fetchone()

    def _id(self, sql, params):
        row = self._one(sql, params)
        if row is None:
            raise KnowledgeError("Conflicting immutable record or missing parent.")
        return row["id"]

    def put_repository(self, external_id, owner, name, provider="github"):
        if type(external_id) is not int or not 0 < external_id < 2**63:
            raise KnowledgeError("Invalid external repository ID.")
        return self._id("""INSERT INTO repositories(provider, external_id, owner, name)
            VALUES (%s,%s,%s,%s) ON CONFLICT (provider,external_id) DO UPDATE
            SET owner=excluded.owner, name=excluded.name,
                updated_at=CASE WHEN (repositories.owner,repositories.name) <>
                    (excluded.owner,excluded.name) THEN clock_timestamp() ELSE repositories.updated_at END
            RETURNING id""", (provider, external_id, owner, name))

    def repository(self, external_id, provider="github"):
        return self._one("SELECT * FROM repositories WHERE provider=%s AND external_id=%s",
                         (provider, external_id))

    def put_revision(self, repository_id, sha, metadata=None):
        if not isinstance(sha, str) or not re.fullmatch(r"(?:[0-9A-Fa-f]{40}|[0-9A-Fa-f]{64})", sha):
            raise KnowledgeError("Expected a full commit SHA.")
        return self._id("""INSERT INTO revisions(repository_id, sha, metadata) VALUES (%s,%s,%s)
            ON CONFLICT (repository_id,sha) DO UPDATE SET sha=excluded.sha
            WHERE revisions.metadata=excluded.metadata RETURNING id""",
                        (repository_id, sha.lower(), json_object(metadata)))

    def revision(self, repository_id, sha):
        return self._one("SELECT * FROM revision_state WHERE repository_id=%s AND sha=%s",
                         (repository_id, sha.lower()))

    def eligible(self, revision_id):
        return bool(self._one("SELECT id FROM revision_state WHERE id=%s AND status='complete'",
                              (revision_id,)))

    def start_run(self, revision_id, run_id=None):
        run_id = uuid4() if run_id is None else run_id
        self._id("SELECT id FROM revisions WHERE id=%s FOR UPDATE", (revision_id,))
        inserted = self._one("""INSERT INTO indexing_runs(id, revision_id, status)
            VALUES (%s,%s,'running') ON CONFLICT DO NOTHING RETURNING id""", (run_id, revision_id))
        if inserted:
            self._touch(revision_id)
            return inserted["id"]
        return self._id("SELECT id FROM indexing_runs WHERE id=%s AND revision_id=%s", (run_id, revision_id))

    def run(self, run_id):
        return self._one("SELECT * FROM indexing_runs WHERE id=%s", (run_id,))

    def _locked_run(self, run_id):
        # Every file writer and terminal transition serializes on the same revision.
        self._id("""SELECT r.id FROM revisions r JOIN indexing_runs i ON i.revision_id=r.id
            WHERE i.id=%s FOR UPDATE OF r""", (run_id,))
        return self.run(run_id)

    def _touch(self, revision_id):
        self._execute("UPDATE revisions SET updated_at=clock_timestamp() WHERE id=%s", (revision_id,))

    def put_file(self, run_id, path, content, language=None):
        path = git_path(path)
        data = content_bytes(content)
        run = self._locked_run(run_id)
        if run["status"] != "running":
            raise KnowledgeError("File writes require an active run.")
        return self._id("""INSERT INTO source_files(revision_id,path,content,language,size_bytes,content_hash)
            VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (revision_id,path) DO UPDATE SET path=excluded.path
            WHERE source_files.content=excluded.content AND source_files.language IS NOT DISTINCT FROM excluded.language
            RETURNING id""", (run["revision_id"], path, content, language, len(data), hashlib.sha256(data).hexdigest()))

    def file(self, revision_id, path):
        return self._one("SELECT * FROM source_files WHERE revision_id=%s AND path=%s", (revision_id, git_path(path)))

    def put_chunk(self, file_id, strategy, ordinal, start, end, content, *, symbol=None, chunk_type=None):
        if type(ordinal) is not int or ordinal < 0 or not isinstance(strategy, str) or not strategy.strip():
            raise KnowledgeError("Expected a versioned strategy and a nonnegative integer ordinal.")
        parent = self._one("SELECT content FROM source_files WHERE id=%s", (file_id,))
        if parent is None:
            raise KnowledgeError("Unknown source file.")
        validate_chunk(parent["content"], start, end, content)
        digest = hashlib.sha256(content_bytes(content)).hexdigest()
        return self._id("""INSERT INTO chunks(file_id,strategy,ordinal,start_line,end_line,content,content_hash,symbol,chunk_type)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (file_id,strategy,ordinal) DO UPDATE SET ordinal=excluded.ordinal
            WHERE (chunks.start_line,chunks.end_line,chunks.content,chunks.symbol,chunks.chunk_type)
                IS NOT DISTINCT FROM (excluded.start_line,excluded.end_line,excluded.content,excluded.symbol,excluded.chunk_type)
            RETURNING id""", (file_id, strategy, ordinal, start, end, content, digest, symbol, chunk_type))

    def chunk(self, file_id, strategy, ordinal):
        return self._one("SELECT * FROM chunks WHERE file_id=%s AND strategy=%s AND ordinal=%s",
                         (file_id, strategy, ordinal))

    def register_model(self, name, version, dimensions, config=None):
        if (type(dimensions) is not int or dimensions < 1 or
                not all(isinstance(v, str) and v.strip() for v in (name, version))):
            raise KnowledgeError("Expected model name, version and positive integer dimensions.")
        return self._id("""INSERT INTO embedding_models(name,version,dimensions,config) VALUES (%s,%s,%s,%s)
            ON CONFLICT (name,version,dimensions,config) DO UPDATE SET name=excluded.name RETURNING id""",
                        (name, version, dimensions, json_object(config)))

    def model(self, name, version, dimensions, config):
        return self._one("""SELECT id, name, version, dimensions FROM embedding_models
            WHERE name=%s AND version=%s AND dimensions=%s AND config=%s""",
                         (name, version, dimensions, json_object(config)))

    def put_embedding(self, chunk_id, model_id, values):
        if (not isinstance(values, (list, tuple)) or not values or
                not all(type(x) in (float, int) and abs(x) <= 3.4028234663852886e38 and math.isfinite(x)
                        for x in values)):
            raise KnowledgeError("Expected a finite numeric vector.")
        self._id("""INSERT INTO chunk_embeddings(chunk_id,model_id,dimensions,embedding)
            SELECT %s,id,dimensions,%s::vector FROM embedding_models WHERE id=%s AND dimensions=%s
            ON CONFLICT (chunk_id,model_id) DO UPDATE SET dimensions=excluded.dimensions
            WHERE chunk_embeddings.embedding=excluded.embedding RETURNING chunk_id AS id""",
                 (chunk_id, json.dumps(values), model_id, len(values)))

    def embedding(self, chunk_id, model_id):
        row = self._one("SELECT embedding::text AS value FROM chunk_embeddings WHERE chunk_id=%s AND model_id=%s",
                        (chunk_id, model_id))
        return json.loads(row["value"]) if row else None

    def file_paths(self, revision_id):
        return {r["path"] for r in self._execute("SELECT path FROM source_files WHERE revision_id=%s",
                                                 (revision_id,))}

    def source_map(self, revision_id):
        return {row["path"]: row["content"] for row in self._execute(
            "SELECT path, content FROM source_files WHERE revision_id=%s", (revision_id,))}

    def sealed_sources(self, revision_id):
        """Read in the caller's snapshot, independently of embedding readiness."""
        run = self._one("""SELECT file_count FROM indexing_runs
            WHERE revision_id=%s AND status='complete'""", (revision_id,))
        sources = self.source_map(revision_id)
        if not run or run["file_count"] != len(sources):
            raise KnowledgeError("Missing or incomplete sealed source manifest.")
        return sources

    def covered_model(self, revision_id, strategy):
        return self._one("""SELECT model_id FROM embedding_coverage
            WHERE revision_id=%s AND strategy=%s ORDER BY model_id LIMIT 1""",
                         (revision_id, strategy))

    def index_entries(self, revision_id, strategy, model_id):
        """Include chunks awaiting an embedding, scoped to exactly one revision and strategy."""
        return self._execute("""
            SELECT f.path, c.id, c.ordinal, c.start_line, c.end_line, c.content,
                   e.embedding::text AS vector
            FROM source_files f JOIN chunks c ON c.file_id=f.id
            LEFT JOIN chunk_embeddings e ON e.chunk_id=c.id AND e.model_id=%s
            WHERE f.revision_id=%s AND c.strategy=%s
            ORDER BY f.path, c.ordinal""", (model_id, revision_id, strategy))

    def lock_revision(self, revision_id):
        self._id("SELECT id FROM revisions WHERE id=%s FOR UPDATE", (revision_id,))

    def embedding_counts(self, revision_id, strategy, model_id):
        row = self._one("""SELECT count(c.id) AS chunks, count(e.chunk_id) AS vectors
            FROM source_files f JOIN chunks c ON c.file_id=f.id
            LEFT JOIN chunk_embeddings e ON e.chunk_id=c.id AND e.model_id=%s
            WHERE f.revision_id=%s AND c.strategy=%s""", (model_id, revision_id, strategy))
        return row["chunks"], row["vectors"]

    def embedding_ready(self, revision_id, strategy, model_id):
        row = self._one("""SELECT chunk_count FROM embedding_coverage
            WHERE revision_id=%s AND strategy=%s AND model_id=%s""", (revision_id, strategy, model_id))
        return bool(row and self.eligible(revision_id) and self.embedding_counts(
            revision_id, strategy, model_id) == (row["chunk_count"], row["chunk_count"]))

    def require_searchable(self, revision_id, strategy, model_id):
        if not self.embedding_ready(revision_id, strategy, model_id):
            raise KnowledgeError("Incomplete embedding coverage for this revision, strategy and model.")
        # Check every vector before filtering. <#> returns the negative inner product.
        valid = self._one("""
            SELECT bool_and(norm_squared > 0 AND norm_squared < 'Infinity'::float8) AS ok
            FROM (
                SELECT -(e.embedding <#> e.embedding) AS norm_squared
                FROM source_files f JOIN chunks c ON c.file_id=f.id
                JOIN chunk_embeddings e ON e.chunk_id=c.id
                WHERE f.revision_id=%s AND c.strategy=%s AND e.model_id=%s
            ) AS norms""", (revision_id, strategy, model_id))
        if not valid["ok"]:
            raise KnowledgeError("Invalid or zero stored embedding.")

    def search_corpus(self, revision_id, strategy, model_id):
        """Read each parent once and verify every chunk used for ranking or seed context."""
        sources = self.source_map(revision_id)
        chunks = self._execute("""
            SELECT c.id AS chunk_id, f.path, c.start_line, c.end_line, c.content AS text
            FROM source_files f JOIN chunks c ON c.file_id=f.id
            JOIN chunk_embeddings e ON e.chunk_id=c.id
            WHERE f.revision_id=%s AND c.strategy=%s AND e.model_id=%s
            ORDER BY f.path, c.start_line, c.end_line, c.ordinal, c.id""",
            (revision_id, strategy, model_id)).fetchall()
        for chunk in chunks:
            source = sources[git_path(chunk["path"])]
            validate_chunk(source, chunk["start_line"], chunk["end_line"], chunk["text"])
        return chunks

    def cosine_matches(self, revision_id, strategy, model_id, vector, limit, path):
        self.require_searchable(revision_id, strategy, model_id)
        return self._execute("""
            SELECT c.id AS chunk_id, f.path, c.start_line, c.end_line, c.content AS text,
                   f.content AS source, e.embedding <=> %s::vector AS distance
            FROM source_files f JOIN chunks c ON c.file_id=f.id
            JOIN chunk_embeddings e ON e.chunk_id=c.id
            WHERE f.revision_id=%s AND c.strategy=%s AND e.model_id=%s
              AND f.path=COALESCE(%s::text, f.path)
            ORDER BY distance, f.path, c.start_line, c.end_line, c.ordinal, c.id
            LIMIT %s""", (json.dumps(vector, allow_nan=False), revision_id, strategy, model_id,
                          path, limit)).fetchall()

    def record_coverage(self, revision_id, strategy, model_id, count):
        self.lock_revision(revision_id)
        if not count or not self.eligible(revision_id) or self.embedding_counts(
                revision_id, strategy, model_id) != (count, count):
            raise KnowledgeError("Incomplete embedding coverage.")
        self._execute("""INSERT INTO embedding_coverage(revision_id,strategy,model_id,chunk_count)
            VALUES (%s,%s,%s,%s) ON CONFLICT (revision_id,strategy,model_id)
            DO UPDATE SET chunk_count=excluded.chunk_count, completed_at=clock_timestamp()""",
                      (revision_id, strategy, model_id, count))

    def complete_run(self, run_id, expected_paths):
        if not isinstance(expected_paths, (set, list, tuple)):
            raise KnowledgeError("Supply the expected file manifest.")
        manifest = {git_path(p) for p in expected_paths}
        run = self._locked_run(run_id)
        paths = self._execute("SELECT path FROM source_files WHERE revision_id=%s", (run["revision_id"],))
        if run["status"] == "failed" or manifest != {row["path"] for row in paths}:
            raise KnowledgeError("Failed run or incomplete file manifest.")
        if run["status"] != "complete":
            self._finish(run, "complete", None)

    def fail_run(self, run_id, code):
        if code not in ("input_invalid", "storage_error", "cancelled"):
            raise KnowledgeError("Unknown failure code.")
        run = self._locked_run(run_id)
        if run["status"] == "failed" and run["failure_code"] == code:
            return
        if run["status"] != "running":
            raise KnowledgeError("Run is already terminal.")
        self._finish(run, "failed", code)

    def _finish(self, run, status, code):
        self._execute("""UPDATE indexing_runs SET status=%s, failure_code=%s, finished_at=clock_timestamp(),
            file_count=(SELECT count(*) FROM source_files WHERE revision_id=%s),
            chunk_count=(SELECT count(*) FROM chunks c JOIN source_files f ON f.id=c.file_id WHERE f.revision_id=%s)
            WHERE id=%s""", (status, code, run["revision_id"], run["revision_id"], run["id"]))
        self._touch(run["revision_id"])
