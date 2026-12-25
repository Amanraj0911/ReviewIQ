# Persistent knowledge base

Phase 3B supplies a PostgreSQL schema and a synchronous Python storage API for explicitly supplied data. The dashboard, evidence verifier, SQLite history and benchmark retain their existing inputs. Nothing calls the knowledge base during a review.

## Schema

All tables and the `revision_state` view live in the `reviewiq_kb` schema. The pgvector extension lives in `public` in the Phase 3A database.

```mermaid
erDiagram
    repositories ||--o{ revisions : identifies
    revisions ||--o{ source_files : contains
    revisions ||--o{ indexing_runs : tracks
    source_files ||--o{ chunks : grounds
    chunks ||--o{ chunk_embeddings : has
    embedding_models ||--o{ chunk_embeddings : defines
    revisions ||--o{ embedding_coverage : seals
    embedding_models ||--o{ embedding_coverage : qualifies
    repositories {
        bigint id PK
        text provider
        bigint external_id
    }
    revisions {
        bigint id PK
        bigint repository_id FK
        text sha
    }
    source_files {
        bigint id PK
        bigint revision_id FK
        text path
        text content_hash
    }
    chunks {
        bigint id PK
        bigint file_id FK
        text strategy
        int ordinal
        int start_line
        int end_line
    }
    embedding_models {
        bigint id PK
        text name
        text version
        int dimensions
        jsonb config
    }
    chunk_embeddings {
        bigint chunk_id PK,FK
        bigint model_id PK,FK
        int dimensions FK
        vector embedding
    }
    indexing_runs {
        uuid id PK
        bigint revision_id FK
        text status
    }
    embedding_coverage {
        bigint revision_id PK,FK
        text strategy PK
        bigint model_id PK,FK
        int chunk_count
    }
```

| Relation | Identity and responsibility |
| --- | --- |
| `repositories` | Unique by provider and positive external ID. A GitHub rename or transfer updates owner/name on the same row. Repository timestamps distinguish creation from a rename. |
| `revisions` | Unique by repository and full commit SHA. The API accepts 40 or 64 hexadecimal digits and stores lowercase. Optional JSON metadata is part of the immutable write. Run lifecycle changes update the revision timestamp. |
| `source_files` | Unique by revision and case-sensitive Git path. A single foreign key fixes the repository through the revision. Stores exact text, optional language, byte size and SHA-256. |
| `chunks` | Unique by file, versioned chunking strategy and zero-based ordinal. Stores one-based inclusive line bounds, content, SHA-256, optional symbol and chunk type. |
| `embedding_models` | Unique by name, version or fingerprint, dimension and JSON configuration. Keep configuration compact and include any preprocessing or normalization settings that affect compatibility. JSON object key order is immaterial. |
| `chunk_embeddings` | One vector per chunk and model ID. A composite foreign key matches model ID and dimension to the registered model. A check independently compares the actual vector dimension with the stored dimension. |
| `indexing_runs` | UUID identifies an attempt. Revision identifies its repository. Records timestamps, file/chunk counts at termination and an allowlisted failure code. A partial unique index allows at most one running or completed attempt per revision. A revision index also covers failed attempts. |
| `schema_migrations` | Version is the primary key. Each applied file has a name, SHA-256 checksum and timestamp. |
| `embedding_coverage` | Migration 002. A completed writer records the expected positive chunk count for one revision, strategy and model. Readers verify the actual counts before using the marker. |

Primary and unique keys create B-tree indexes. The schema uses variable-dimension `vector` storage. [Phase 3D semantic search](semantic-search.md) selects one compatible model ID and computes exact cosine distances over the scoped vectors.

## Source identity and provenance

Pass the provider's stable repository ID and the actual commit SHA. A branch name or PR number cannot identify an immutable snapshot. Git paths use forward slashes and preserve case. Absolute paths, parent components, backslashes and empty components are refused.

File hashing uses the UTF-8 bytes of the supplied Unicode text, including BOM characters, CRLF and any final newline. File size uses the same bytes. Database constraints verify the byte count and digest. The store accepts text representable in PostgreSQL, excluding NUL. It cannot recover original bytes lost before decoding. A future importer must define how to handle binary files and undecodable blobs.

For a chunk, the writer uses the existing `source_lines()` convention. CRLF becomes LF, exactly one final LF is removed before splitting, blank lines keep their position and a lone CR is preserved. The empty text has one empty line under this convention. Lines 2 through 4 must equal the exact three parent lines joined with LF. The chunk digest covers those canonical chunk bytes. This validation happens at the storage API. The database separately enforces the parent reference, range ordering, identity and digest.

Repeated writes with identical immutable data return the existing identity. Different file content or language at the same revision/path, different chunk data at the same ordinal, different revision metadata, or a different vector for the same chunk/model raises a conflict. Vector equality uses pgvector's stored single-precision representation. Register a new strategy version or model configuration when the inputs change.

## Transactions and eligibility

Use `with reviewiq.knowledge.transaction(config) as kb:` for one unit of work. A clean exit commits. An escaping exception rolls back the whole block and closes the connection. A database error still forces rollback if a caller catches it inside the block. Query values are bound parameters. Database failures crossing this API have fixed messages.

1. `put_repository` and `put_revision` resolve stable IDs. A new revision appears as `pending` in `revision_state`.
2. `start_run(revision_id, run_id)` starts a running attempt. Supply the same UUID to retry the start request. A different UUID cannot start a competing attempt. Keep this UUID for recovery.
3. `put_file(run_id, ...)` derives the revision from the running attempt. Add manually supplied chunks with `put_chunk`. File writes and run transitions lock the revision row, so a late writer cannot extend a sealed manifest.
4. `complete_run(run_id, expected_paths)` compares the caller's full expected path set with the persisted paths. An explicit empty manifest represents an empty snapshot. A mismatch leaves the run running. Only a committed successful completion makes `eligible(revision_id)` true. Repeating the same completion is safe.
5. Use `fail_run` with `input_invalid`, `storage_error` or `cancelled` to end a failed attempt. Record a failure in a new transaction if the write transaction rolled back. A fresh UUID can retry a failed revision and reuse its identical partial files. A completed revision stays sealed. Crashed attempts remain running until explicitly failed.

Completion counters record the rows stored at that time. Chunks and embeddings may be added later. Snapshot eligibility promises agreement with the caller's file manifest. It does not certify that the manifest came from a complete Git tree or that every file has chunks or embeddings. The [Phase 3F indexer](incremental-indexing.md) verifies GitHub tree and blob identities for provider snapshots. Local manifests rely on the caller for completeness. Persistent readers require both source and model coverage.

## Migrations and operations

From the project root, with the intended Phase 3A database configured, run:

~~~powershell
.\.venv\Scripts\python.exe -m reviewiq.postgres
.\.venv\Scripts\python.exe -m reviewiq.migrate
~~~

Check that the probe says `healthy` and confirm the intended database and port before executing the migration command. A fresh schema applies migrations 001 and 002. A Phase 3B schema applies only 002. A repeat reports zero. No application startup hook runs migrations. The account needs permission to create the schema and its objects.

The runner takes a transaction-scoped advisory lock before reading the ledger, verifies that recorded versions are an exact prefix of the available files, and applies all pending SQL and ledger inserts in one transaction. Checksums normalize line endings for Windows checkouts. Files use consecutive names such as `001_knowledge_base.sql`. Add a new file for later changes. A checksum mismatch, SQL failure or timeout rolls back the batch. Restore the matching migration history or resolve the database issue before retrying. The Phase 3A five-second statement timeout also bounds lock waits. Larger future backfills will need a separate migration plan.

The API is the supported writer. Administrative SQL can bypass its immutability, chunk validation and lifecycle rules. The local bootstrap role has broad privileges. Before deploying an indexer, provision separate migration and writer roles, define retention and backup policies for plaintext source and consider database-enforced write permissions. Phase 3C adds explicit [snapshot chunking and embedding coverage](local-embeddings.md); the current review engine still retrieves from request-local snapshots.
