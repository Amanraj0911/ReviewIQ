# Revision-aware review context

The production allocator is `existing-v1`. The [experimental allocation guide](evidence-allocation.md) covers the internal `adaptive-v1` option, its limits and the offline comparison.

## Why the diff has a separate budget

During Phase 3H.1, removing a retry-policy call eliminated a useful retrieval signal. None of five AC3 top-five searches returned the edited head store. A policy declaration still ranked highly even though the store no longer called it. The assembler reads the edited lines directly from the two pinned source snapshots. Retrieval can supply the policy, callers and tests without controlling whether the edit is visible.

This is an opt-in, in-memory Python boundary. It makes no GitHub, Jira or Gemini requests, performs no indexing and writes no reports. The existing review endpoint, dashboard, prompt version, SQLite history and production ranking defaults are unchanged.

## API

Supply an existing `PullRequest` with a stable numeric GitHub ID, matching owner/name, distinct full base and head SHAs, unified patches and ordered acceptance criteria. Index those snapshots first using the [Phase 3F writer](incremental-indexing.md). Use the [existing CPU environment](local-embeddings.md) with a configured local model directory and PostgreSQL settings. The verification commands below set up isolated storage automatically.

~~~python
import os
from reviewiq import engine
from reviewiq.embeddings import LocalProvider
from reviewiq.postgres import DatabaseConfig
from reviewiq.review_context import assemble, ContextBudget, Retrieval

# Reuse this provider for successive local jobs.
provider = LocalProvider(os.environ["REVIEWIQ_KB_MODEL_DIR"], device="cpu")
config = DatabaseConfig.from_env()

def prepare(pr):
    result = assemble(
        pr, config, provider,
        retrieval=Retrieval(strategy="semantic", top_k=5),
        budget=ContextBudget(changed=12000, base=6000, head=6000,
                             surrounding=4000, total=28000, radius=2),
    )
    if result.report["complete"]:
        # Local formatting only. No generation or provider dispatch.
        preview = engine.prompt_for(result.pr, result.catalog)
    else:
        preview = None
    return result, preview
~~~

`result.report` is JSON-serializable and contains plaintext source. Keep it local. The trusted in-memory `result.catalog` contains an immutable mapping of citable IDs to existing `Line` values. Use `engine.validate_persistent(result, scripted_assessments)` for offline checks. The legacy validator expects a single request-local source side and uses its original entry point. Do not reconstruct a trusted catalog from user-supplied JSON.

## Source and diff contract

1. Revalidate the request and discard its request-local `sources`. Resolve both sealed revisions under the same GitHub ID and owner/name in one PostgreSQL repeatable-read, read-only transaction. Compare each manifest's file count with its completed indexing run. Retrieval readiness is checked separately.
2. Reuse the strict unified diff parser. Check every removed line against base, every added line against head and every context row against both. Compare unchanged gaps and file tails. Empty ranges use the position after the indicated line. A deletion has only a base coordinate. A new file can be absent from base and a removed file can be absent from head.
3. GitHub's PR merge base can differ from the base branch tip. Supply snapshots corresponding to the actual patch. A conflicting patch fails before a catalog is returned. The assembler cannot derive a merge base from two source maps.
4. For a rename with a content patch, provide trusted metadata as `previous_paths={"new.cs": "old.cs"}`. The original path must disappear and the proposed path must be new. The existing patch input has no representation for a rename with no textual hunk. Omitted changed paths in the indexed scope are reported in `unrepresented_paths`. No rename is guessed.
5. A hunk records both original ranges, the patch file and hunk numbers, changed coordinates and any exclusion reason. The catalog renders its coordinates and the changed rows only. Bounded surrounding lines appear as separate side-labeled excerpts. This is review evidence, not a patch for reapplication.

The trust boundary is the sealed manifest. A path absent from both manifests cannot supply a changed line. Missing referenced source, mismatched text, partial hunks, invalid coordinates, missing or unsealed revisions and repository conflicts fail closed with `KnowledgeError` or `ValueError`. A database failure while reading mandatory snapshots raises `DatabaseUnavailable`. A matching count alone cannot attest that an external manifest included every repository file. Comparison uses the existing canonical LF line representation. Terminal-newline-only and file-mode-only differences require separate metadata.

## Allocation and IDs

All source limits count UTF-8 bytes plus one LF per selected line. This makes the limit deterministic even when model initialization fails. Total includes each distinct selected line once. It excludes Jira text, IDs, generated headers, serialization overhead and instructions. The optional `local_line_tokens` sums the provider's token counts on individual selected lines, including per-line special tokens. It can be null. This estimate excludes prompt framing and cannot predict Gemini billing.

| Allocation | Default | Behavior |
| --- | ---: | --- |
| Changed | 12,000 bytes | In PR file and hunk order, accept every changed row in a hunk together or exclude that hunk with a reason |
| Surrounding | 4,000 bytes | Visit nearby lines at increasing distance on the corresponding side, two lines each way by default |
| Base support | 6,000 bytes | Historical context only |
| Head support | 6,000 bytes | Proposed implementation |
| Total | 28,000 bytes | Applies to every allocation |

Byte limits accept 0 through 524,288. Radius accepts 0 through 20. Existing catalog safety limits of 4,096 rows including headers and 3,500 characters per line apply. A mandatory hunk exceeding a limit makes `changes_complete` false and skips optional selection. The report preserves excluded coordinates. Offline validation refuses incomplete mandatory scope. Whitespace-only lines remain visible with a dot and cannot be cited.

For supporting evidence, visit ranks in order and take one whole line per criterion and side per turn within a rank. Overlaps reuse already selected coordinates, preserving changed-line classification. Different coordinates or revisions always remain distinct. Regroup consecutive optional lines without crossing a gap, side, file, 48-line or 3,500-character window limit. This separate two-sided catalog uses its byte and row limits in place of the legacy five-excerpt selector. The live selector is unchanged.

Each evidence row identifies one inclusive line using `line`, with exact `quote`, role, kind, side, revision, repository identity and path. The `ref_id` is the existing backend E label or null for uncitable lines. D and R group proposed and removed lines, respectively. S groups optional windows. Each result also records criterion, side, revision, strategy settings, seed, rank, raw similarity or BM25 score or fused score, available branch details, selected reference IDs and excluded line count. Duplicate counts measure repeated supporting line visits. They do not imply independent corroboration.

A fresh review UUID scopes IDs by default. Pass a fixed `review_id` only for a deterministic replay of identical inputs in tests. Never reuse one across independent jobs. The engine checks membership, reference identity and side. A scripted met or gap assessment with historical evidence alone is rejected. Inline placement requires a verified addition. A valid citation establishes source identity only.

## Retrieval and failures

* `Retrieval()` uses exact cosine search on both revisions. `Retrieval(strategy="bm25")` enables only the lexical branch of the existing hybrid API. `Retrieval(strategy="hybrid", seeded=True)` uses equal weights and RRF constant 60. Candidate depth is at least 20 and increases to K for larger requests. K accepts 1 through 50. Pass the indexing `Budget` as `chunking` for non-default chunk boundaries.
* The optional seed is the first changed file in patch order with nonblank source on that side. If there is none, the side runs unseeded. A seed never forces inclusion. Mandatory evidence has no ranking prerequisite.
* Each query text is encoded once per assembly on successful semantic or hybrid retrieval. The same provider and cached raw batch serve both revisions. BM25 uses the model identity for coverage without encoding queries.
* Each reader has its own read-only transaction against the pinned revision. It requires complete coverage and compatible model configuration. The assembler checks the returned scope, model, strategy, path, rank and full lines against the originally read manifests. It rejects conflicting returned evidence.
* Supporting status records distinguish empty results, incompatible model, incomplete coverage, database failure, encoding failure and other retrieval errors. Provider initialization failure records a top-level retrieval error. No fallback revision or alternative strategy is selected. Verified changes survive these failures.
* `changes_complete` covers represented changed paths and mandatory hunks. `support_complete` requires nonempty successful searches without truncated hit lines. `surrounding_complete` separately describes optional neighborhood coverage. `complete` requires changed and supporting coverage and no existing input limitations. It is a scope indicator, never a criterion verdict. The [evidence policy](evidence-policy.md) adds `availability`, including per-criterion search diagnostics and optional neighborhood truncation, and explains how to request Unknown results for incomplete mandatory scope.

## Verification

Run from the repository root. The focused integration test uses only synthetic data in a fresh Docker Compose project with temporary credentials. It retains that project's volume. Use a fresh PowerShell session for the offline tests or set the flags as shown.

~~~powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_review_context.py' -v
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='0'
$env:REVIEWIQ_DATA=Join-Path $env:TEMP ([guid]::NewGuid().ToString())
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -B -c "from tempfile import TemporaryDirectory; from pathlib import Path; from subprocess import run; from make_demo import build; t = TemporaryDirectory(); p = Path(t.name) / 'ReviewIQ-Demo.html'; build(p); run(['node', 'tests/demo.test.cjs', str(p)], check=True); t.cleanup()"
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='1'
$env:REVIEWIQ_TEST_MODEL_CPU='1'
$env:REVIEWIQ_TEST_MODEL_CUDA='0'
$env:REVIEWIQ_KB_MODEL_DIR=(Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_review_context_integration.py' -v
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='1'
$env:REVIEWIQ_TEST_MODEL_CPU='1'
$env:REVIEWIQ_TEST_MODEL_CUDA='0'
$env:REVIEWIQ_KB_MODEL_DIR=(Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*integration.py' -v
~~~

The regression fixture changes `Ledger.cs` from a retry eligibility guard to an unconditional rejection. A separate `Rules.cs` holds the policy. The tests exercise real Jina on CPU, deterministic test vectors in PostgreSQL, and offline doubles. Scripted assessments exercise citation handling without evaluating the requirement.

### Observed synthetic regression

The isolated CPU run indexed two chunks per revision for synthetic repository 92. It reused the policy vector and generated one new head vector. The query was “Failed payments must remain eligible for an explicit retry.”

| Supporting search | Base order | Head order |
| --- | --- | --- |
| Semantic | Rules.cs, Ledger.cs | Rules.cs, Ledger.cs |
| Seeded hybrid | Rules.cs, Ledger.cs | Rules.cs, Ledger.cs |
| BM25 | Rules.cs, Ledger.cs | Rules.cs |

For the fixed test scope `synthetic-regression`, the BM25 assembly included these two lines among five mandatory lines. The two references remain distinct at the same path and line number.

| Reference | Revision | Line | Kind | Text without indentation |
| --- | --- | ---: | --- | --- |
| `EDpI5Li4Wq6k` | Base, 40 a characters | 3 | del | `if (!RetryRules.CanRetry(last)) {` |
| `EqPNP-gw4wAo` | Head, 40 b characters | 3 | add | `return false;` |

The BM25 context used 419 bytes including LF charges, with 121 changed, 104 surrounding and 97 supporting per side. The line-by-line Jina estimate was 142 tokens. A one-byte total budget excluded the whole hunk and reported incomplete mandatory scope. These observations demonstrate preservation when a strategy omits the edit. This small fixture does not reproduce the exact live rankings or evaluate model judgments.

### Benchmark compatibility

The following offline commands assume the original ignored Phase 3G observations and audited summaries are available. Choose a fresh replay destination when repeating. The Phase 2 commands work independently of those artifacts.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.run --mode offline --out benchmark-results/phase3h2-compat
.\.venv\Scripts\python.exe -B -c "from pathlib import Path; import json; d=json.loads(Path('benchmark-results/phase3h2-compat/offline.json').read_text()); print(d['suite_sha256'], {k:a['metrics'] for k,a in d['arms'].items()}); assert d['suite_sha256']=='d1b68531854aaab022d9fd2bb530adbe6a1ac0856c1bf683ed51ef8ea600ffaf'"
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
.\.venv\Scripts\python.exe -B -m benchmark.persistent --rescore benchmark-results/phase3g/observations.json --out benchmark-results/phase3h2-replay
.\.venv\Scripts\python.exe -B -c "from pathlib import Path;root=Path('benchmark-results');assert all((root/'phase3g-audit'/p).read_bytes()==(root/'phase3h2-replay'/p).read_bytes() for p in ('summary.json','summary.md'));print('Replay identical')"
~~~
