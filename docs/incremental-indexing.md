# Incremental repository indexing

Phase 3F indexes one complete, bounded source manifest at a time. A full run needs only the target. An incremental run also names a sealed baseline in the same GitHub repository. The target supplies every path that belongs to the new revision, including unchanged files. A PR patch cannot establish this set.

The [architecture diagram](architecture.md#phase-3f-incremental-repository-indexing) shows the acquisition, source seal and embedding transaction. The command runs independently of dashboard reviews. Existing [explicit snapshot generation](local-embeddings.md), [semantic search](semantic-search.md) and [hybrid retrieval](hybrid-retrieval.md) use the same schema and identities.

## Verification in isolation

Run from the ReviewIQ root in a fresh PowerShell session with Docker Desktop running, the existing CPU environment and the pinned model already present. These tests generate temporary database settings, use separate Compose projects and retain their named test volumes.

~~~powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_incremental.py' -v
$env:PYTHON_DOTENV_DISABLED = '1'
$env:REVIEWIQ_TEST_POSTGRES = '1'
$env:REVIEWIQ_TEST_MODEL_CPU = '1'
$env:REVIEWIQ_TEST_MODEL_CUDA = '0'
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_incremental_integration.py' -v
~~~

The offline suite uses HTTPX mock transport. The integration suite uses real PostgreSQL and pgvector with deterministic synthetic providers for exact count assertions, plus one real Jina CPU scenario. GitHub acquisition through the CLI also uses mocked HTTP. Live GitHub indexing requires separate authorization.

## Run the writer

The commands below write to the configured PostgreSQL database. They expect migrations 001 and 002, the [Phase 3C model files](local-embeddings.md) and the same database settings as the [knowledge base](knowledge-base.md). Set `REVIEWIQ_PG_PASSWORD` locally. Connection defaults are `127.0.0.1:5432`, database and user `reviewiq`. The CLI reads environment variables and the project `.env`, explicitly selects CPU and uses `REVIEWIQ_KB_MODEL_DIR`. It honors `REVIEWIQ_CHUNK_TARGET`, `REVIEWIQ_CHUNK_MAX`, `REVIEWIQ_CHUNK_OVERLAP` and `REVIEWIQ_EMBED_BATCH` with defaults 384, 512, 64 and 8.

### Local manifests

For example, save the following synthetic complete manifests as `.data/base.json` and `.data/target.json` respectively. Source text in manifests and the database is plaintext.

~~~json
{"external_id":72,"owner":"fictional","name":"sample","sha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","files":[{"path":"policy.py","content":"def can_retry(status):\n    return status == 'failed'\n"},{"path":"legacy.py","content":"enabled = False\n"}]}
~~~

~~~json
{"external_id":72,"owner":"fictional","name":"sample","sha":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","files":[{"path":"policy.py","content":"def can_retry(status):\n    return status == 'failed'\n"},{"path":"worker.py","content":"def dispatch(status):\n    return can_retry(status)\n"}]}
~~~

~~~powershell
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m reviewiq.incremental --manifest .data/base.json
.\.venv-embedding-cpu\Scripts\python.exe -B -m reviewiq.incremental --manifest .data/target.json --baseline ('a' * 40)
~~~

Each manifest includes a positive stable repository ID, owner, name, a full 40- or 64-digit hexadecimal commit SHA, and files with path, content and optional language. Local callers attest to completeness and the association between the SHA and supplied text. The original `python -m reviewiq.embed_snapshot` remains available.

### GitHub input

For separately authorized use, set `GITHUB_REPO` to `owner/name` and supply an optional read-only `GITHUB_TOKEN` through local configuration. Use the expected numeric ID and a full 40-digit GitHub commit SHA. The following example assumes the PowerShell variables refer to real authorized inputs. Omit `--baseline` for a first run.

~~~powershell
.\.venv-embedding-cpu\Scripts\python.exe -B -m reviewiq.incremental --github --repo-id $repositoryId --sha $targetSha --baseline $baselineSha
~~~

### Python API

Supply an already configured process environment. A caller can reuse the same CPU provider between revisions.

~~~python
import os
from pathlib import Path
from reviewiq.chunking import Budget
from reviewiq.embed_snapshot import read_manifest
from reviewiq.embeddings import LocalProvider
from reviewiq.incremental import index_snapshot
from reviewiq.postgres import DatabaseConfig

config = DatabaseConfig.from_env()
budget = Budget.from_env()
provider = LocalProvider(os.environ["REVIEWIQ_KB_MODEL_DIR"], device="cpu", maximum=budget.maximum)
before = index_snapshot(config, read_manifest(Path(".data/base.json")), provider, budget=budget)
after = index_snapshot(config, read_manifest(Path(".data/target.json")), provider,
                       budget=budget, baseline_sha=before["sha"])
~~~

The provider adapter is independently callable. After authorization, use `data, metadata = reviewiq.github_snapshot.acquire(client, repository_id, target_sha)` with an HTTPX client, then pass the returned data and `metadata=metadata` to `index_snapshot`. Acquisition finishes before the first database read. The API accepts `batch_size` from 1 through 64.

## GitHub acquisition contract

1. Check the repository's numeric ID and configured full name before and after the download. Read the Git commit by full SHA, check the returned identity and use its root tree ID. The adapter trusts GitHub for the commit-to-tree association.
2. Request the root Git tree recursively once. Require an explicit false truncation flag, the expected tree ID, unique relative paths, valid parent directories and supported mode/type pairs. Reconstruct each directory's canonical Git tree bytes in Git sort order and compare its SHA-1 object ID. Missing entries invalidate the response even when the truncation flag says complete.
3. Apply the `github-source-v1` policy below. Fetch each distinct eligible blob by immutable ID once per acquisition. Check the returned ID, size, strict base64 decoding, decoded length and Git blob ID before interpreting UTF-8. Shared blob IDs across paths still produce distinct files.
4. Persist the root tree ID, scope and intentional exclusions in the revision's existing JSON metadata. The result includes those exclusions by path and reason. A conflicting metadata claim for a stored revision is refused. Explicit manifests carry the caller's scope. Counts refer to included source paths, so a path that leaves scope appears as a deletion from that corpus.

The Git object endpoints each represent a single object. Unexpected pagination links, partial HTTP responses, missing blobs, malformed payloads and mismatched identities abort acquisition. The adapter uses the existing bounded retries and sanitized provider errors. A repeat acquisition still checks GitHub and downloads eligible blobs. Reuse applies to chunk planning and embeddings.

### Scope and limits

- Include regular files with modes 100644 or 100755 and extensions `.cs`, `.ts`, `.tsx`, `.js`, `.py`, `.go`, `.java`, `.sql`, `.vb` and `.rs` (case-insensitive).
- Record symlinks, submodules, dot-prefixed path components, `vendor`, `node_modules`, `obj`, `bin`, `dist`, `build`, other extensions, NUL-containing blobs and non-UTF-8 blobs as exclusions. The binary check is a NUL heuristic. Valid UTF-8 without NUL is treated as text.
- Refuse trees over 4 MiB or 4,096 entries, individual non-tree HTTP payloads over 256 KiB, paths over 512 characters, more than 30 candidate source paths, candidate blobs over 60,000 bytes each or over 512 KiB in total. Count candidate paths and bytes before binary and encoding exclusions. Limits fail the acquisition instead of taking the first N files.
- Local JSON is capped at 4 MiB with up to 32 source files of 128 KiB each. Both input routes enforce 512 KiB of included source, 8,192 lines counted as newlines plus one per file and 2,048 planned chunks. Duplicate paths and fields, invalid paths and invalid local source text fail validation.
- Blank files have no chunks. An individually oversized line is reported by path and one-based line number. Any skipped line or zero total chunks prevents a coverage marker.

## Comparison, reuse and failure recovery

A baseline must be distinct, sealed and resolved under the target's stable repository ID. Unknown, cross-repository and unsealed baselines are errors. The reader uses a repeatable-read transaction to obtain the baseline. Without a baseline, the report counts all paths as added. With a baseline it compares exact path and decoded content, preserving CRLF differences. Equal nonempty content at deleted and added paths creates a possible relocation pair. Multiple pairs are possible. Added and deleted counts include these paths.

| Baseline status | Behavior |
| --- | --- |
| `no_baseline` | Plan every file and encode missing distinct inputs. |
| `no_compatible_coverage` | Compare the sealed sources and fall back to full planning. |
| `boundaries_only` | A covered model has the same tokenizer and chunking strategy. Reuse verified boundaries for unchanged paths and encode inputs for the new model. |
| `compatible` | Reuse verified boundaries on unchanged paths and matching vector values across the baseline. |

Chunk identity includes the target file, strategy and ordinal. Validate stored ordinals, overlapping line coverage and complete source text before using a baseline. Replan modified, added and relocated paths with their own language boundary hints. Canonical embedding inputs use LF-joined whole lines. Exact string equality allows a matching chunk to move to another line range or file. Source digests alone never authorize reuse.

Vector reuse requires the same strategy, tokenizer, model name, revision, dimensions and complete registered configuration, including graph digest, preprocessing, pooling, normalization, runtime and device. Stored values must have the expected dimension and a finite unit norm within 0.00001. An incompatible model may still supply boundaries. A corrupt baseline selected for reuse stops the run.

The first write transaction seals the complete target manifest or verifies an existing seal. The second takes the target revision row lock, checks readiness and serializes overlapping attempts. It writes target chunks, vectors and the coverage marker together. The marker requires matching positive expected, chunk and vector counts and no skipped lines. A failed transaction rolls back its writes and leaves the seal available for retry. A completed source indexing run describes the seal. Embedding readiness is tracked independently. Existing active source runs require explicit resolution through the [knowledge-base lifecycle](knowledge-base.md#transactions-and-eligibility). Lock waits are subject to the existing five-second statement timeout. A timed-out caller can retry with the same inputs.

The writer retains compatible target rows, then reuses exact baseline inputs, then batches distinct misses. Deleted files remain searchable at the historical SHA. There is no cross-repository reuse or mutable pointer to a previous chunk. Migrations 001 and 002 already provide revision metadata, source and chunk identities, model registration, indexing runs and embedding coverage.

### Reading the report

- `mode` is `full`, `incremental` or `already_ready`. `changes` and `file_counts` describe the source comparison.
- `chunks_created` counts inserted target chunk rows. `chunks_planned` counts freshly calculated boundaries. `boundaries_reused` counts borrowed plans with target-owned rows.
- `existing_vectors` counts target rows already present. `reused_from_baseline` counts new target rows populated with compatible baseline values. `reused_within_target` counts additional rows populated from an existing target value or a repeated input. Their two reuse counts sum to `reused`.
- `generated` counts newly encoded distinct inputs. `inference_calls` counts calls to the provider's batch encoder. The total target vector rows equal existing rows plus reused values plus generated inputs. An already-ready repeat reports existing rows and zero new inference.
- CLI exit 0 means ready. Exit 2 indicates incomplete coverage with a JSON reason or an argument parsing error on stderr. Exit 1 reports an acquisition, input, model or storage failure. Reports contain paths and counts. Source code and credentials are excluded.

## Observed synthetic verification

A Windows CPU run with the pinned 768-dimensional Jina model used three short Python files in each revision. The second revision kept `policy.py`, changed `worker.py`, added `audit.py` and removed `legacy.py`. Both searches used “When can a failed payment be retried?” and hybrid search used `policy.py` as the seed.

| Stage | Existing vectors | Baseline copies | Encoded inputs | Batch calls | Model initialization | Planning | Encoding | Storage and validation | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Initial | 0 | 0 | 3 | 1 | 2,022.54 ms | 0.66 ms | 39.15 ms | 101.21 ms | 2,163.57 ms |
| Target | 0 | 1 | 2 | 1 | <0.01 ms | 0.17 ms | 26.84 ms | 156.10 ms | 183.11 ms |
| Repeat target | 3 | 0 | 0 | 0 | <0.01 ms | 0 ms | 0 ms | 195.76 ms | 195.76 ms |

The model was initialized once and reused. Timings cover the Python indexing API with data already in memory. The CLI measures acquisition separately. Storage and validation is residual wall time including database connections, manifest checks, comparison, source and vector verification, locking and writes. The repeat still verifies the baseline and target. These different revisions and startup conditions provide a functional check only.

| Revision | Semantic order | Hybrid order |
| --- | --- | --- |
| Initial | policy, legacy, worker | policy, legacy, worker |
| Target | policy, worker, audit | worker, policy, audit |

The tests checked the SHA, paths, full source text and line coordinates on both revisions. A separate deterministic test moved an unchanged chunk from line 1 to line 2, checked equal stored values with distinct chunk IDs, and verified three baseline copies, one new input and one duplicate within five target rows. Concurrent attempts made one combined inference call. A simulated second-batch failure left zero target chunks or vectors and a searchable baseline, then succeeded on retry.
