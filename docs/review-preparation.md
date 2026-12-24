# Persistent review preparation

## Contract

`POST /api/reviews/prepare` is an opt-in, synchronous local operation. In a configured environment it reads GitHub and Jira and may persist source and vectors in PostgreSQL. Use only permission-cleared repositories and tickets. The isolated test commands below make no live provider calls.

~~~json
{"number": 7, "strategy": "semantic", "top_k": 2}
~~~

Only `number` is required. It must be an integer from 1 to 999999999. The optional `source` accepts only `github`. Strategy defaults to `semantic` and also accepts `hybrid` or `bm25`. K defaults to 5 and accepts integers from 1 through 50. Hybrid uses the existing unseeded equal-weight RRF defaults. BM25 uses the existing lexical-only branch, with the same coverage checks and no query encoding. No strategy changes automatically.

The service rejects extra fields, including credentials, repository overrides, revisions, flags, reference IDs and catalogs. The route inherits the existing host, same-origin, JSON and body-size checks. Keep the app bound to loopback. Returned acceptance criteria and affected paths are sensitive untrusted data. The response omits diff and source text, the raw ticket description, prompts, connection settings, reference IDs, model configuration and provider response bodies.

The [dashboard](dashboard.md) submits only the PR number for indexed preparation. The public response includes title, source and target branches, `changed_paths` and `source_ranges`. Each selected range has a side, revision, path and inclusive start and end lines.

A successful HTTP response returns the PR number, stable repository ID, repository name, target tip, comparison base, head, Jira key, ordered criteria, indexing results, provider lifecycle state, retrieval settings, availability, budget, warnings and stage times in milliseconds. `evidence_count` counts distinct citable lines in the shared catalog. The [evidence policy](evidence-policy.md) defines per-criterion counts and raw scores. No result from this endpoint is a completed review.

## Backend flow

1. The synchronous FastAPI handler runs the service in a worker thread. The service validates the typed request and local configuration. Each request creates a bounded HTTPX client with redirects disabled, using the existing provider retry and deadline policy.
2. Read PR metadata under the configured owner/name. Check the requested number, both numeric repository IDs and names, the full 40-hex GitHub SHAs and the changed-file bound. Forks and deleted head repositories are unsupported.
3. Compare the immutable target tip and head through `compare/{target_tip}...{head}`. Verify the returned base commit, the complete commit list and final head. Use `merge_base_commit.sha` as the comparison base. Reject incomplete or paginated comparisons, mismatches and a merge base equal to head. Only the comparison base and head supply evidence.
4. Resolve exactly one Jira key from title and branch, check the returned issue key and reuse the existing criteria extraction. A summary-only fallback carries an input limitation. Check the PR file count, additions and deletions, parse unified patches and capture rename paths. Recheck the PR pins before accessing source.
5. Initialize or reuse the pinned Jina CPU model. For each side check the repository, immutable source seal, GitHub acquisition metadata, exact model identity, tokenizer-dependent strategy and coverage in a read-only transaction. Validate ready chunk continuity, source ranges and stored vectors. Ready revisions skip the writer and Git object requests.
6. Acquire missing or unsealed GitHub manifests outside database transactions with the [bounded Git object adapter](incremental-indexing.md). Explicit local manifests cannot establish GitHub origin. Use sealed GitHub source directly when coverage needs repair or the embedding configuration differs. The existing indexer seals the base first and uses that base for incremental head indexing. A different embedding configuration must earn its own coverage. A failed or partial embedding pass cannot certify readiness.
7. The [assembler](review-context.md) verifies all changed lines, unchanged gaps and tails against both sealed manifests, reserves mandatory hunks and applies the selected retriever. Query vectors are shared across sides and identical criterion text inside one preparation. The availability policy describes each side and the review as a whole.
8. Re-read PR metadata after assembly. Repository, PR number, target and head SHAs, branch names, title and changed-file count must still match. A conflict discards the prepared result. Valid immutable indexed revisions may remain for future use. No distributed transaction spans the remote services and database.

For direct backend use, reuse a service instance and call its typed entry point with an authorized PR. The following illustrates the interface and would access the configured providers.

~~~python
from reviewiq.preparation import PrepareRequest, PreparationService

service = PreparationService()
result = service.prepare(PrepareRequest(number=7))
trusted_context = result.context
public_response = result.summary
~~~

Only the summary crosses HTTP. The persistent generation handler consumes the in-memory context immediately. Never rebuild a trusted catalog from a client response. Each call issues fresh review-local references. Preparation does not call Gemini or write a SQLite report.

## Local requirements and lifecycle

Use the existing CPU virtual environment with the base requirements, pinned embedding packages and verified model files. For a configured local instance, use an already migrated [PostgreSQL knowledge base](knowledge-base.md) with pgvector. The endpoint never runs migrations. The integration fixture creates and migrates its own isolated database.

| Settings | Purpose |
| --- | --- |
| `GITHUB_REPO`, optional `GITHUB_TOKEN` | Configured owner/name and read-only access |
| `JIRA_SITE`, `JIRA_EMAIL`, `JIRA_TOKEN`, optional `JIRA_CRITERIA_FIELD` | Jira Cloud issue lookup |
| `REVIEWIQ_PG_HOST`, `REVIEWIQ_PG_PORT`, `REVIEWIQ_PG_DATABASE`, `REVIEWIQ_PG_USER`, `REVIEWIQ_PG_PASSWORD`, `REVIEWIQ_PG_TIMEOUT` | Existing database configuration |
| `REVIEWIQ_KB_MODEL_DIR`, optional `REVIEWIQ_EMBED_BATCH` | Existing verified CPU model and batch size, default 8 |
| `REVIEWIQ_CHUNK_TARGET`, `REVIEWIQ_CHUNK_MAX`, `REVIEWIQ_CHUNK_OVERLAP` | Same chunking settings used for indexing and search, default 384, 512 and 64 |

Startup creates only the service and lock. The first preparation loads the model under that lock. The process keeps one successful CPU provider for the configured directory, token maximum and batch size. A changed key triggers initialization of a compatible provider. A failed load is retried on a later request. No request data, catalog or query embeddings are retained by the service. Separate worker processes have separate models. Restart after replacing local artifacts. The integration measurements cover one process.

## Outcomes and recovery

| HTTP | Status or code | Action |
| --- | --- | --- |
| 200 | `prepared` | Structural coverage is complete. Relevance and assessment are unresolved. |
| 200 | `degraded` | Inspect warnings and per-side diagnostics. Verified changes survive missing matches, optional limits or supporting failures. |
| 200 | `incomplete` | Changed evidence was omitted by budget or missing from the supplied patch scope. Inspect `availability.affected`. Definitive validation is blocked. |
| 409 | `REVISION_CONFLICT`, `REPOSITORY_MISMATCH`, `SNAPSHOT_CONFLICT`, `INDEX_CONFLICT`, `EVIDENCE_CONFLICT` | Verify identity, stored provenance and diff. Retry a moved PR using fresh inputs. |
| 422 | `INVALID_REQUEST`, `INVALID_INPUTS`, `INPUT_CONFIGURATION` | Correct request fields, provider configuration or malformed inputs. |
| 502 | `PROVIDER_FAILED`, `ACQUISITION_FAILED` | Check access and provider status. Upstream 404 is reported through the bounded provider diagnostic. Incomplete or unverifiable Git objects fail closed. |
| 503 | `DATABASE_CONFIGURATION`, `LOCAL_CONFIGURATION`, `DATABASE_UNAVAILABLE`, `MODEL_UNAVAILABLE` | Check PostgreSQL, local settings and model files. |
| 500 | `PREPARATION_FAILED` | Inspect the local runtime. No raw exceptions are returned. |

If model initialization fails and both sources are already sealed, preparation preserves mandatory evidence and reports `ready: null` because model compatibility could not be checked. Missing source requires a usable model for initial indexing. A sealed source with failed embedding generation can still support mandatory verification. A returned hit with inconsistent provenance stops assembly.

The repository adapter accepts up to 30 eligible files with a 60,000-byte per-file limit and 524,288-byte total limit. It excludes unsupported formats and paths. Source completeness refers only to that scope. A changed file outside the supported scope can prevent verification. The PR file limit is 40. Partial comparisons, large diffs and patchless changes can require a smaller review. Concurrent cold calls can independently acquire the same source before the database serializes the writes. A fresh PR check cannot prevent movement after the response. The Jira issue is read once. There is no durable review-input replay, job queue or generation step.

## Synthetic endpoint observation

The focused test used FastAPI TestClient, mocked HTTPX transport for GitHub and Jira, real Git tree and blob verification against synthetic objects, isolated PostgreSQL with pgvector, and the pinned Jina CPU provider. The target tip was distinct from the merge base. The fixture tightened a quantity check and removed a retry-policy call, leaving the policy file and a nested source unchanged. The third criterion requested a lunar tide chart. No Gemini call was allowed.

| Run | Status | Mock HTTP reads | Document inputs | Query inputs | Model ms | Base index ms | Head index ms | Assembly ms | Total ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Initial semantic | prepared | 22 | 6 | 3 | 2491.521 | 169.283 | 201.648 | 303.701 | 3230.045 |
| Warm semantic | prepared | 6 | 0 | 3 | 0.009 | 0 | 0 | 329.615 | 414.223 |
| Warm hybrid | prepared | 6 | 0 | 3 | 0.006 | 0 | 0 | 338.698 | 421.648 |
| Warm bm25 | degraded | 6 | 0 | 0 | 0.005 | 0 | 0 | 273.199 | 358.433 |

Initial acquisition used two commit, two tree, eight blob and four repository reads. Repeated preparations avoided all 16. The remaining six calls read PR metadata three times, comparison data, PR files and Jira. Both revisions held four chunks. The head reused two boundaries and two base vectors. Repeated requests reused all eight vectors. One provider initialization served all calls. Removing the head coverage marker in the isolated fixture and preparing again restored coverage using four existing head vectors with zero document encodings.

All four changed lines remained available independently of rank. The initial semantic context held 14 citable lines and used 307 bytes including line separators. The unrelated requirement returned two head candidates. BM25 reported no matches for at least one search and kept mandatory coverage. No classification was attempted. Timings measure individual service calls on this machine, including mocked provider I/O and excluding client serialization. They cannot predict live latency or model quality.

### Actual first response

The following JSON is the full sanitized first response from the focused synthetic run, reformatted for readability.

<details>
<summary>Show the response including all six side diagnostics</summary>

~~~json
{
  "status": "prepared",
  "repository": {
    "provider": "github",
    "external_id": 72,
    "name": "fictional/sample"
  },
  "number": 7,
  "target_tip": "cccccccccccccccccccccccccccccccccccccccc",
  "comparison_base": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "head": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "issue": "PAY-7",
  "criteria": [
    {
      "id": 1,
      "text": "Order quantities must be strictly positive."
    },
    {
      "id": 2,
      "text": "Retry declined orders when the retry policy allows it."
    },
    {
      "id": 3,
      "text": "Generate a monthly lunar tide chart in a PDF."
    }
  ],
  "indexing": {
    "base": {
      "sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "source_complete": true,
      "source_reused": false,
      "files": 4,
      "excluded_files": 2,
      "ready": true,
      "generated": 4,
      "inference_calls": 1,
      "reused_from_baseline": 0,
      "reused_within_target": 0,
      "existing_vectors": 0,
      "chunks_created": 4,
      "mode": "full",
      "chunks": 4,
      "vectors": 4,
      "boundaries_reused": 0,
      "baseline_status": "no_baseline"
    },
    "head": {
      "sha": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      "source_complete": true,
      "source_reused": false,
      "files": 4,
      "excluded_files": 2,
      "ready": true,
      "generated": 2,
      "inference_calls": 1,
      "reused_from_baseline": 2,
      "reused_within_target": 0,
      "existing_vectors": 0,
      "chunks_created": 4,
      "mode": "incremental",
      "chunks": 4,
      "vectors": 4,
      "boundaries_reused": 2,
      "baseline_status": "compatible"
    }
  },
  "model": "initialized",
  "retrieval": {
    "strategy": "semantic",
    "top_k": 2,
    "query_encodings": 3
  },
  "mandatory_complete": true,
  "evidence_count": 14,
  "availability": {
    "mandatory_complete": true,
    "verified_head": 7,
    "verified_base": 7,
    "strategy": "semantic",
    "top_k": 2,
    "seeded": false,
    "mandatory_selected": 4,
    "mandatory_omitted_by_budget": 0,
    "scope": "complete",
    "reason_codes": [
      "CANDIDATES_UNASSESSED",
      "HEAD_AVAILABLE",
      "MANDATORY_COMPLETE",
      "SUPPORT_AVAILABLE"
    ],
    "affected": [],
    "criteria": [
      {
        "criterion": 1,
        "mandatory_complete": true,
        "verified_head": 7,
        "verified_base": 7,
        "strategy": "semantic",
        "top_k": 2,
        "seeded": false,
        "base": {
          "status": "ok",
          "reason_codes": [
            "CANDIDATES_UNASSESSED",
            "SUPPORT_AVAILABLE"
          ],
          "candidate_count": 2,
          "selected_candidates": 2,
          "selected_evidence": 3,
          "omitted_lines": 0,
          "exclusions": {},
          "reused_lines": 3,
          "scores": [
            {
              "rank": 1,
              "score": 0.5849364995956421
            },
            {
              "rank": 2,
              "score": 0.23509867578156773
            }
          ]
        },
        "head": {
          "status": "ok",
          "reason_codes": [
            "CANDIDATES_UNASSESSED",
            "SUPPORT_AVAILABLE"
          ],
          "candidate_count": 2,
          "selected_candidates": 2,
          "selected_evidence": 3,
          "omitted_lines": 0,
          "exclusions": {},
          "reused_lines": 3,
          "scores": [
            {
              "rank": 1,
              "score": 0.5609967708587646
            },
            {
              "rank": 2,
              "score": 0.23509867578156773
            }
          ]
        },
        "reason_codes": [
          "CANDIDATES_UNASSESSED",
          "HEAD_AVAILABLE",
          "MANDATORY_COMPLETE",
          "SUPPORT_AVAILABLE"
        ],
        "scope": "complete"
      },
      {
        "criterion": 2,
        "mandatory_complete": true,
        "verified_head": 7,
        "verified_base": 7,
        "strategy": "semantic",
        "top_k": 2,
        "seeded": false,
        "base": {
          "status": "ok",
          "reason_codes": [
            "CANDIDATES_UNASSESSED",
            "SUPPORT_AVAILABLE"
          ],
          "candidate_count": 2,
          "selected_candidates": 2,
          "selected_evidence": 4,
          "omitted_lines": 0,
          "exclusions": {},
          "reused_lines": 2,
          "scores": [
            {
              "rank": 1,
              "score": 0.5765297069233841
            },
            {
              "rank": 2,
              "score": 0.5542090104284649
            }
          ]
        },
        "head": {
          "status": "ok",
          "reason_codes": [
            "CANDIDATES_UNASSESSED",
            "SUPPORT_AVAILABLE"
          ],
          "candidate_count": 2,
          "selected_candidates": 2,
          "selected_evidence": 4,
          "omitted_lines": 0,
          "exclusions": {},
          "reused_lines": 2,
          "scores": [
            {
              "rank": 1,
              "score": 0.5765297069233841
            },
            {
              "rank": 2,
              "score": 0.5647310874026376
            }
          ]
        },
        "reason_codes": [
          "CANDIDATES_UNASSESSED",
          "HEAD_AVAILABLE",
          "MANDATORY_COMPLETE",
          "SUPPORT_AVAILABLE"
        ],
        "scope": "complete"
      },
      {
        "criterion": 3,
        "mandatory_complete": true,
        "verified_head": 7,
        "verified_base": 7,
        "strategy": "semantic",
        "top_k": 2,
        "seeded": false,
        "base": {
          "status": "ok",
          "reason_codes": [
            "CANDIDATES_UNASSESSED",
            "SUPPORT_AVAILABLE"
          ],
          "candidate_count": 2,
          "selected_candidates": 2,
          "selected_evidence": 3,
          "omitted_lines": 0,
          "exclusions": {},
          "reused_lines": 2,
          "scores": [
            {
              "rank": 1,
              "score": 0.1628887012137531
            },
            {
              "rank": 2,
              "score": 0.0027421413217698642
            }
          ]
        },
        "head": {
          "status": "ok",
          "reason_codes": [
            "CANDIDATES_UNASSESSED",
            "SUPPORT_AVAILABLE"
          ],
          "candidate_count": 2,
          "selected_candidates": 2,
          "selected_evidence": 3,
          "omitted_lines": 0,
          "exclusions": {},
          "reused_lines": 2,
          "scores": [
            {
              "rank": 1,
              "score": 0.1628887012137531
            },
            {
              "rank": 2,
              "score": 0.013861267932577914
            }
          ]
        },
        "reason_codes": [
          "CANDIDATES_UNASSESSED",
          "HEAD_AVAILABLE",
          "MANDATORY_COMPLETE",
          "SUPPORT_AVAILABLE"
        ],
        "scope": "complete"
      }
    ]
  },
  "budget": {
    "limits": {
      "changed": 12000,
      "base": 6000,
      "head": 6000,
      "surrounding": 4000,
      "total": 28000,
      "radius": 2
    },
    "used": {
      "changed": 95,
      "base": 57,
      "head": 57,
      "surrounding": 98,
      "total": 307
    },
    "unit": "utf8_bytes_with_lf",
    "local_line_tokens": 105,
    "excluded": {}
  },
  "warnings": [],
  "timings_ms": {
    "inputs": 4.624,
    "model": 2491.521,
    "base_lookup": 26.765,
    "base_acquire": 4.042,
    "base_index": 169.283,
    "head_lookup": 22.979,
    "head_acquire": 4.751,
    "head_index": 201.648,
    "assembly": 303.701,
    "recheck": 0.49,
    "total": 3230.045
  }
}
~~~

</details>

## Verification commands

Use PowerShell from the repository root with the existing environments and Docker Desktop. No actual GitHub, Jira or Gemini connection is required. The Compose fixture retains its test volumes. Run the offline tests first. The two benchmark checks need fresh output paths on repeat runs and the ignored Phase 3G observations and audited summaries.

### Offline service, endpoint, regression and renderer

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='0'
$env:REVIEWIQ_DATA=Join-Path $env:TEMP ([guid]::NewGuid().ToString())
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_preparation.py' -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -B -c "from tempfile import TemporaryDirectory; from pathlib import Path; from subprocess import run; from make_demo import build; t = TemporaryDirectory(); p = Path(t.name) / 'ReviewIQ-Demo.html'; build(p); run(['node', 'tests/demo.test.cjs', str(p)], check=True); t.cleanup()"
~~~

### Isolated database and CPU

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='1'
$env:REVIEWIQ_TEST_MODEL_CPU='1'
$env:REVIEWIQ_TEST_MODEL_CUDA='0'
$env:REVIEWIQ_KB_MODEL_DIR=(Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_preparation_integration.py' -v
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*integration.py' -v
~~~

### Compatibility and migration checks

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.run --mode offline --out benchmark-results/phase3h4a-compat
.\.venv\Scripts\python.exe -B -c "from pathlib import Path; import json; d=json.loads(Path('benchmark-results/phase3h4a-compat/offline.json').read_text()); print(d['suite_sha256'], {k:a['metrics'] for k,a in d['arms'].items()}); assert d['suite_sha256']=='d1b68531854aaab022d9fd2bb530adbe6a1ac0856c1bf683ed51ef8ea600ffaf'"
@'
import hashlib, json, os
from benchmark.run import ARMS, load_suite, prepare
os.environ["EMBEDDING_MODEL_DIR"] = ""
digest = hashlib.sha256()
for arm in ARMS:
    for key, (pr, _) in load_suite().items():
        _, _, _, prompt, schema, _ = prepare(pr, arm, "compatibility")
        digest.update(json.dumps([arm, key, prompt, schema], sort_keys=True).encode())
print(digest.hexdigest())
assert digest.hexdigest() == "2179af71bf8271ad9f375a292ba822d63c4c945eccfff2067b94706fdd55ddc5"
'@ | .\.venv\Scripts\python.exe -B -
.\.venv\Scripts\python.exe -B -m benchmark.persistent --rescore benchmark-results/phase3g/observations.json --out benchmark-results/phase3h4a-replay
.\.venv\Scripts\python.exe -B -c "from pathlib import Path;root=Path('benchmark-results');assert all((root/'phase3g-audit'/p).read_bytes()==(root/'phase3h4a-replay'/p).read_bytes() for p in ('summary.json','summary.md'));print('Replay identical')"
.\.venv\Scripts\python.exe -B -c "from reviewiq.migrate import MIGRATIONS, migration_files; print([(name, digest) for _, name, digest, _ in migration_files(MIGRATIONS)])"
git diff --exit-code HEAD -- infra/postgres/migrations
git diff --check
git status -sb -uall
~~~
