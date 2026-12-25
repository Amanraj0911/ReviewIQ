# Persistent semantic search

Phase 3D searches one previously embedded snapshot from a local CLI or Python. A hit identifies a source range worth reading. A reviewer still needs to decide whether the code satisfies the requirement.

## Run a query

Use the existing [CPU environment and pinned model](local-embeddings.md) and a [PostgreSQL knowledge base](knowledge-base.md) with migrations 001 and 002 already applied. The selected snapshot needs complete Phase 3C coverage. Search only reads existing data.

From the ReviewIQ root in PowerShell, the following example targets the synthetic `counter.py` manifest in the [embedding guide](local-embeddings.md#run-on-an-explicit-snapshot). Substitute the stable numeric GitHub repository ID, full commit SHA and path for an available snapshot.

~~~powershell
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m reviewiq.semantic --repo-id 72 --sha ('a' * 40) --query 'Where is the counter incremented?' --top-k 5 --path counter.py
~~~

The CLI loads local settings from the process environment and project `.env`. Set `REVIEWIQ_PG_PASSWORD` locally. The connection defaults to `127.0.0.1:5432`, database and user `reviewiq`. Override with `REVIEWIQ_PG_HOST`, `REVIEWIQ_PG_PORT`, `REVIEWIQ_PG_DATABASE`, `REVIEWIQ_PG_USER` and `REVIEWIQ_PG_TIMEOUT`. The search CLI always selects CPU and requires `REVIEWIQ_KB_MODEL_DIR`. It opens only local model files. The pinned Jina graph produces 768 dimensions using the same tokenizer, attention-mask mean pooling and L2 normalization as the snapshot processor.

Use the writer's `REVIEWIQ_CHUNK_TARGET`, `REVIEWIQ_CHUNK_MAX` and `REVIEWIQ_CHUNK_OVERLAP` (defaults 384, 512 and 64). The CLI rejects queries exceeding the configured maximum including special tokens. Supply 40 or 64 hexadecimal SHA digits. Omit `--path` to search all paths. A supplied path matches exactly, including case and forward slashes. Top-K defaults to five and accepts integers from 1 through 50.

## Python API

Use a configured process environment for Python callers. Reuse a provider across queries to amortize model loading.

~~~python
import os
from reviewiq.chunking import Budget
from reviewiq.embeddings import LocalProvider
from reviewiq.postgres import DatabaseConfig
from reviewiq.semantic import search

config = DatabaseConfig.from_env()
if config is None:
    raise RuntimeError("Configure PostgreSQL first.")
budget = Budget.from_env()
provider = LocalProvider(os.environ["REVIEWIQ_KB_MODEL_DIR"], device="cpu", maximum=budget.maximum)
report = search(config, provider, 72, "a" * 40, "Where is the counter incremented?",
                budget=budget, top_k=5, path="counter.py")
~~~

The returned dictionary and CLI JSON share `repository` (provider, external ID, owner, name), `sha`, `strategy`, `model` (database ID, name, version, dimensions) and `results`. Preserve this metadata with each hit. A hit contains one-based `rank`, `similarity`, `chunk_id`, `path`, inclusive one-based `start_line` and `end_line`, and `text`. The reader checks complete lines against the parent file using the existing LF convention. The immutable commit identifies the source. A PR base or head role requires separate PR context. Output contains plaintext code and shell history may retain query text.

## Consistency and failures

The query is encoded before opening a read-only, repeatable-read PostgreSQL transaction. Within that snapshot the reader resolves repository and commit, looks up the model by name, revision, dimensions and exact JSON configuration, and checks the source seal, strategy, coverage marker and actual chunk/vector counts. A runtime or tokenizer upgrade can require a new embedding run. The reader checks squared norms across the entire selected coverage before applying the path or limit. It rejects zero or non-finite norms. All SQL inputs are bound parameters.

PostgreSQL ranks ascending by `embedding <=> query_vector`, breaking ties by path, start, end, ordinal and chunk ID. Similarity is one minus distance, including zero and negative scores. The exact scan and full coverage check cost grows with the snapshot size. Completeness depends on the original supplied manifest and trusted writer. Source comparison covers returned hits. It cannot establish that the manifest included every Git file.

Exit 0 emits a report, including an empty result list for an unmatched valid path. Argument parsing errors exit 2. Validation, inference, unavailable storage, missing identities, incompatible models, incomplete coverage, invalid scores and source mismatches exit 1 with a diagnostic on stderr. Python callers can catch `KnowledgeError`, `EmbeddingError` and `DatabaseUnavailable`. Failures produce no partial report.

## Isolated verification

With Docker Desktop running, use a fresh PowerShell session at the project root. The fixture creates an isolated project and retains its test volume.

~~~powershell
$env:PYTHON_DOTENV_DISABLED = '1'
$env:REVIEWIQ_TEST_POSTGRES = '1'
$env:REVIEWIQ_TEST_MODEL_CPU = '1'
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_semantic_integration.py' -v
~~~

The CPU smoke test prints the ranking and three wall-clock measurements. CLI `load_seconds` includes model artifact verification and session initialization. `encode_seconds` measures the query batch and normalization. `database_seconds` includes connection, provenance lookups, readiness, vector checks, ranking, fetching and transaction close. Python line verification and JSON output follow this interval. One small synthetic query checks functionality and gives no comparative retrieval-quality estimate.
