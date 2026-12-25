# Persistent hybrid retrieval

Phase 3E exposes a Python API and a local CLI for an already embedded revision. The [architecture diagram](architecture.md#phases-3d-and-3e-persistent-retrieval) shows the read boundary. Classic dashboard reviews use their request-local retriever. Indexed dashboard reviews default to Semantic. Saved Hybrid reviews retain their settings. The persistent commands are independent of GitHub, Jira and Gemini.

## Run locally

Use the existing [Phase 3C CPU environment and model](local-embeddings.md), PostgreSQL with migrations 001 and 002 and a completed embedding run. The CLI uses the [Phase 3D connection settings](semantic-search.md#run-a-query) from the environment or project `.env`. Set `REVIEWIQ_PG_PASSWORD` locally. The database defaults to `reviewiq` at `127.0.0.1:5432` with user `reviewiq`. Match the writer's `REVIEWIQ_CHUNK_TARGET`, `REVIEWIQ_CHUNK_MAX` and `REVIEWIQ_CHUNK_OVERLAP` (384, 512 and 64 by default).

From the ReviewIQ root in PowerShell, substitute an existing repository ID, commit and seed file for the synthetic values below. The [isolated test](#verification) creates the example data in its own temporary test project.

~~~powershell
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m reviewiq.hybrid --repo-id 5 --sha ('d' * 40) --query 'When can a failed payment be retried?' --seed-path policy.py --top-k 5 --depth 20 --rrf-constant 60 --lexical-weight 1 --semantic-weight 1 --dependency-weight 1
~~~

Python callers supply the connection configuration and provider. Reuse the provider to avoid paying the startup cost for each query. The example assumes environment variables are already loaded.

~~~python
import os
from reviewiq.chunking import Budget
from reviewiq.embeddings import LocalProvider
from reviewiq.hybrid import Ranking, search
from reviewiq.postgres import DatabaseConfig

budget = Budget.from_env()
provider = LocalProvider(os.environ["REVIEWIQ_KB_MODEL_DIR"], device="cpu", maximum=budget.maximum)
report = search(DatabaseConfig.from_env(), provider, 5, "d" * 40,
                "When can a failed payment be retried?",
                budget=budget, seed_path="policy.py",
                ranking=Ranking(top_k=5, depth=20, constant=60,
                                lexical=1, semantic=1, dependency=1))
for hit in report["results"]:
    print(hit["path"], hit["start_line"], hit["end_line"], hit["branches"])
~~~

| Argument | Default and bounds | Effect |
| --- | --- | --- |
| `--top-k` | 5, integer 1–50 | Maximum final hits, matching the existing five-excerpt convention. |
| `--depth` | 20, integer 1–200 | Limit per enabled branch before fusion. Four times the default output size allows candidates below rank five to gather votes. Small depths may yield fewer than K distinct hits. |
| `--rrf-constant` | 60, integer 1–1000 | Dampens the advantage of first place. Smaller values give more influence to early ranks. |
| `--lexical-weight`, `--semantic-weight`, `--dependency-weight` | 1 each, zero or 0.000001–1000 | Equal initial influence. Zero disables a branch. Enable at least one. |
| `--path` | Optional | Exact case-sensitive Git path filter before each branch's depth limit. BM25 statistics use eligible chunks. Dependency context can come from elsewhere in the revision. An absent valid path returns empty results. |
| `--seed-path` | Optional | Exact file whose declarations and calls supply dependency context. Requires the dependency branch and at least one embedded chunk at that path. A seed supplies no automatic score. |

These settings are initial engineering choices. The API uses `path`, `seed_path` and the field names on `Ranking` shown above.

## One corpus and three rankings

The CLI uses the pinned CPU Jina ONNX model and Phase 3C preprocessing. When semantic ranking is enabled, the reader encodes the nonblank query once before opening the database transaction. Tokenization includes special tokens and rejects oversized inputs. Disabling semantic ranking skips query encoding. All modes still resolve the provider identity and require complete compatible embeddings.

One read-only, repeatable-read transaction resolves the stable GitHub ID, full 40- or 64-digit commit SHA, strategy including tokenizer and budgets, and registered model by name, revision, dimensions and exact configuration. It checks the source seal, coverage marker, actual counts and squared vector norms across the full selection. It reads the cosine ranking and the corpus in that snapshot. Every chunk is checked against complete parent lines using canonical LF text before ranking, including potential seed context. The returned repository, SHA, strategy and model apply to every result.

- **Lexical.** Use the shared BM25 formula with k1 = 1.2 and b = 0.75 over path and content. Preserve the existing split terms and add lowercase whole identifiers recognized by the code regex when splitting would lose them, including `can_retry`, `RetryPolicy` and `id`. Query tokens are distinct with the existing stop words removed. Only positive scores qualify. This path runs independently of the dashboard's `EMBEDDING_MODEL_DIR`.
- **Semantic.** Reuse Phase 3D exact pgvector cosine distance and its deterministic ordering. Raw score is one minus distance. Even zero and negative similarities can receive a vote if within depth. This branch has no relevance threshold.
- **Dependency.** Scan the verified revision with the existing case-sensitive declaration, call and identifier recognizers. Exact query identifiers that also occur as declarations are anchors. Outside the optional seed file, anchors also include names declared by the seed. Call detection excludes names declared on that line. The table gives points once per matching category per chunk. Only chunks with a match enter the ranking. Each reason lists its matched names.

| Reason | Points | Observed text |
| --- | ---: | --- |
| `seed_call_definition` | 9 | A different file declares a name called in the seed. |
| `likely_caller` | 7 | The chunk calls an anchor without declaring it in the same chunk. |
| `query_declaration` | 2 | The chunk declares an exact query identifier. |
| `identifier_reference` | 1 | An anchor appears as an identifier outside the chunk's declared and called names. |

The seed rule works in both directions. For example, seeding a policy can find a caller, while seeding the caller can find the policy declaration. With plain prose and no seed, the dependency ranking can be empty. These heuristics cannot resolve overloads, imports, dynamic dispatch or scope. Comments, strings and unrelated same-name symbols can yield false matches. They provide navigation hints, with no claim that a call executes.

## Reranking and diagnostics

For each persisted chunk ID, weighted reciprocal rank fusion computes

~~~text
score(d) = sum(weight[i] / (constant + rank[i](d)))
~~~

Each enabled branch ranks from one. Keep the first occurrence of an ID per branch, compact ranks after deduplication and take up to the configured depth. Absent candidates contribute zero. Sum across branches and return the highest scores. Ties use path, inclusive start line, end line and chunk ID. Phase 3D cosine ties additionally use ordinal before ID. Different chunks keep separate identities even when their text overlaps. RRF is the entire reranking step. Its scores express rank agreement and carry no probability of a correct verdict.

The report contains `parameters`, eligible chunk count `candidates`, ordered `rankings` for each enabled branch and final `results`. Each hit includes the source text, coordinates, ID, rank, `fused_score` and `branches` containing the raw score, rank and contribution. Keep the shared provenance with each hit. Shell history can retain the query and JSON contains plaintext source.

### Observed CPU example

The isolated test used GitHub fixture ID 5, owner/name `fictional/billing`, SHA `dddddddddddddddddddddddddddddddddddddddd`, default `lines-v1` budgets and the pinned 768-dimensional Jina model at revision `516f4baf13dec4ddddda8631e019b5737c8bc250`. For “When can a failed payment be retried?” with seed `policy.py`, each cell below shows branch rank and raw score. A dash means no vote.

| Final | Source | BM25 | Cosine | Dependency | Fused |
| ---: | --- | --- | --- | --- | ---: |
| 1 | worker.py | 3 / 1.021951 | 2 / 0.622584 | 1 / 7 | 0.04839549 |
| 2 | policy.py | 2 / 1.758960 | 1 / 0.737809 | — | 0.03252247 |
| 3 | audit.py | 1 / 2.193960 | 3 / 0.619348 | — | 0.03226646 |
| 4 | dates.py | — | 4 / 0.001658 | — | 0.01562500 |

The keyword label identifies the audit message, the semantic label identifies the retry rule, and the dependency label identifies the caller. The first hit was chunk 12 in this run, `worker.py` lines 1–3. Database IDs depend on fixture creation order.

~~~python
def dispatch(status):
    if can_retry_payment(status):
        enqueue()
~~~

The caller received three votes, `1/63 + 1/62 + 1/61`. The eligibility rule itself appeared second. This illustrates why a reviewer should inspect the matched source before interpreting relevance.

One Windows CPU run took 1.8814 s to verify and load the model, 19.19 ms to encode the query, 38.46 ms for the database transaction including connection, scope, cosine, corpus loading and line checks, and 0.36 ms for Python ranking and fusion. This four-file smoke test verifies functionality. Broader labeled comparisons remain Phase 3G work.

## Failures and scaling

Invalid parameters, missing identities, unready coverage, unusable vectors, source mismatches, provider failures and database errors abort the operation. Python callers can catch `KnowledgeError`, `EmbeddingError` and `DatabaseUnavailable`. CLI exit codes are 0 for a complete report including valid empty rankings, 1 for a search or configuration failure and 2 for argument parsing errors. A failed enabled branch aborts the request.

The exact scan and full source checks scale with the revision. Depth limits the rankings passed to fusion. The reader still materializes and verifies the selected strategy's entire corpus, even for a narrow path filter. The Phase 3C writer caps snapshots at 2,048 chunks. The source seal relies on the supplied manifest. An omitted file in that manifest remains outside the search.

## Verification

In a fresh PowerShell session from the project root, run the offline cases and the isolated integration fixture with Docker Desktop running. The fixture generates database credentials and retains its own named test volume.

~~~powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_hybrid.py' -v
$env:PYTHON_DOTENV_DISABLED = '1'
$env:REVIEWIQ_TEST_POSTGRES = '1'
$env:REVIEWIQ_TEST_MODEL_CPU = '1'
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_hybrid_integration.py' -v
~~~

The deterministic tests use synthetic vectors against real PostgreSQL. The CPU test embeds the synthetic files with Jina, invokes the CLI entry point, prints branch rankings and timings, and checks the three labels and fused order.
