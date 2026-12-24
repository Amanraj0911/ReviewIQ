# Lossless evidence compression for persistent reviews

Phase 3H.5C.4 changes the JSON representation of already selected evidence. The default remains `review-v5-persistent` with `rows-v1`, semantic retrieval and top-K 5. On the archived Sandbox example, `grouped-v1` saved 64,614 serialized request bytes in each prompt version. All 335 selected lines survived in their original order. No additional context was selected.

## Where the format fits

1. The [preparation service](review-preparation.md) pins both revisions and selects the evidence under the existing [allocation policy](evidence-policy.md). [Review context](review-context.md) issues IDs and retains source coordinates, retrieval associations and the evidence catalog.
2. [The prompt builder](../reviewiq/persistent_prompt.py) verifies each citable row against that catalog and verifies the ordered changed coordinates against the hunks. It restricts the validation catalog to visible references. Both formats share this step.
3. `rows-v1` sends the original JSON without a format marker. For `grouped-v1`, the builder appends a short reading instruction before the DATA delimiter, adds `"evidence_format":"grouped-v1"` to DATA, and substitutes ordered blocks for the evidence array. It decodes the actual serialized JSON and checks the result against the pre-encoding snapshot before admission.
4. The [review service](../reviewiq/persistent_review.py) applies the same size guard and sends an admitted request through the existing adapter. The validator resolves IDs through the trusted, visibility-filtered catalog. The decoded blocks never supply authority to cite. Model selection, generation settings, retry policy, response schemas, assessment rules and finding placement are unchanged.

Only internal Python callers can choose the version and format independently. For example, these constructors select grouped evidence with the production assessment contract and with the [behavioral candidate](behavioral-assessment.md).

~~~python
from reviewiq import behavioral, persistent_prompt as prompt
from reviewiq.persistent_review import PersistentReviewService

v5 = PersistentReviewService(preparation, evidence_format=prompt.GROUPED)
v6 = PersistentReviewService(preparation, prompt_version=behavioral.VERSION,
                             evidence_format=prompt.GROUPED)
~~~

No public request fields, custom instructions, UI controls or environment overrides select these experiments. When a prompt is built, diagnostics record `prompt_version`, `evidence_format` and `prompt_budget`, including for a budget refusal. A skip before prompt construction has no format measurement. Older saved reports remain readable without the field. The saved source excerpts, resolved checks and dashboard links keep their existing representation.

## Encoding and decoding

The following synthetic example shows just the evidence array. Both requests have the same enclosing `pull_request` with the repository name and stable ID, Base and Head pins, and any mapping of new paths to old paths in `previous_paths`. Here `pull_request.head` is the 40-character revision shown in the original rows.

**Original rows**

~~~json
[
  {"role":"changed","kind":"add","path":"gate.py","line":8,"side":"head","revision":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","quote":"\treturn False","ref_id":"E00000000001"},
  {"role":"changed","kind":"add","path":"gate.py","line":9,"side":"head","revision":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","quote":"  "}
]
~~~

**Grouped block**

~~~json
[
  {"side":"head","path":"gate.py","role":"changed","kind":"add","start":8,
   "lines":[["E00000000001","\treturn False"],[null,"  "]]}
]
~~~

[The codec](../reviewiq/grouped_evidence.py) walks the existing order once. A block continues only for the next consecutive line on the same side and path with the same role and kind. It never sorts, deduplicates text, fills gaps or bridges files. Every line position is explicit through the starting line and zero-based array offset. A block covers the inclusive range from `start` through `start + len(lines) - 1`. Repeated text, indentation, tabs, comments, trailing spaces, Unicode and empty lines survive JSON escaping.

| Role | Kind | Interpretation |
|---|---|---|
| `changed` | `del` on Base or `add` on Head | Mandatory edits, first in original hunk order |
| `surrounding` | `same` | Nearby unchanged context |
| `support` | `excerpt` | Additional selected source |

The decoder recovers `revision` from `pull_request[side]` and preserves the path on that side, including the old path on Base for a rename. The line at offset one above is still mandatory. Its two spaces remain intact and its null ID reconstructs the absence of a `ref_id` field. The null is an input convention only. The same output schemas still apply.

Each pair carries the original issued ID or null and the exact source string. The decoder checks shape, positive integer coordinates, valid paths, pins, roles, kind, mandatory order, line bounds, unique coordinates and unique well-formed IDs. Nonblank lines require IDs. Whitespace-only lines cannot carry them. The empty array represents zero rows. The context assembler has already resolved overlapping hits to one coordinate. Multiple criteria can still cite the same visible line. The per-criterion availability, ticket, retrieval hit-to-ID associations in the local report, diff and excerpt navigation IDs and rename map are preserved at their existing boundaries.

### Trust and failure handling

* Structural validity cannot establish that a line was issued. The prompt builder compares the ordered reconstructed rows and PR metadata with a snapshot of their compact JSON before encoding. This checks exact field presence and types, including omitted IDs. A block with valid syntax but altered text, path, ID, range or order fails the comparison. No model-provided path or quote is used for resolution.
* A malformed block, an ambiguous coordinate or a failed round trip raises `EVIDENCE_CONFLICT` before dispatch. There is no fallback to rows, repair or partial send. Missing mandatory edits keep the existing `MANDATORY_INCOMPLETE` handling. Arbitrary source text, including plausible IDs or instructions, remains untrusted string data.
* The same validator checks revision identity, visible references, duplicate citations, Head support, inline anchors and findings. V6 retains its change provenance, counterevidence, consistency and explicit uncertainty rules.
* The service charges the entire serialized UTF-8 generation body, including JSON escaping, instructions, schema, framing and settings, plus the reserved output tokens. A request exactly at the configured limit is eligible. One unit over produces `PROMPT_BUDGET_EXCEEDED` without dispatch, truncation, history insertion or evidence reallocation. Local admission units are independent of the provider's tokenizer.

## Offline results

[The comparison harness](../benchmark/compression.py) reuses one prepared context across all four configurations for each input. It checks normalized DATA, ordered rows, visible IDs, resolved catalog entries, schemas within version, serialized request sizes and full validation outputs. The [behavioral harness](../benchmark/behavioral.py) supplies the pinned historical reconstruction and the development scripts. No held-out cases were evaluated.

### Historical Sandbox input

All four arms reconstructed **335 rows** with **291 citable IDs**, **44 uncitable rows**, **5 mandatory edits** (4 deletions and 1 addition), **169 Base** and **166 Head** lines across **6 paths**. Literal source totaled **11,892 UTF-8 bytes**. Grouping used **24 blocks**. The original supporting evidence limitation remained in the input.

| Version | Format | Evidence B | Instructions B | Prompt B | Schema B | Request B | Prompt saved | Request saved | Round trip |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| V5 | rows-v1 | 78,074 | 1,508 | 81,572 | 820 | 92,817 | 0% | 0% | Exact |
| V5 | grouped-v1 | 21,113 | 1,957 | 25,091 | 820 | 28,203 | 69.24% | 69.61% | Exact |
| V6 | rows-v1 | 78,074 | 2,821 | 82,885 | 1,803 | 95,129 | 0% | 0% | Exact |
| V6 | grouped-v1 | 21,113 | 3,270 | 26,404 | 1,803 | 30,515 | 68.14% | 67.92% | Exact |

| Version | Format | Output reserve | Admission units | Remaining of 131,072 | Local Jina prompt tokens |
|---|---|---:|---:|---:|---:|
| V5 | rows-v1 | 8,192 | 101,009 | 30,063 | 27,301 |
| V5 | grouped-v1 | 8,192 | 36,395 | 94,677 | 7,735 |
| V6 | rows-v1 | 8,192 | 103,321 | 27,751 | 27,582 |
| V6 | grouped-v1 | 8,192 | 38,707 | 92,365 | 8,016 |

Evidence bytes count the compact JSON array. Literal bytes count the original quotes without framing. Instructions include the DATA delimiter. The request includes the prompt as an escaped JSON string. Percentage savings use the same version's row baseline. The audit simulation estimated 24,736 V5 prompt bytes (69.68% saved). This implementation adds 449 bytes of reading instructions and 31 bytes for the format marker, and saves 125 bytes by reusing the PR revision pins. That accounts for the 355-byte difference. The grouping itself reduces evidence bytes by 72.96%.

Only the original V5 run measured Gemini usage (31,178 input tokens). Local counts use the installed, pinned Jina tokenizer without truncation, padding, special tokens or inference. They describe the prompt alone. No new provider token counts, cost, latency or accuracy measurements exist.

| Version | Format | SHA-256 of the complete request body | Verification |
|---|---|---|---|
| V5 | rows-v1 | `1a46ae667cf48aec5445da84f1d5fff89a60d33822944902361c1f6820754354` | Matches archived dispatch |
| V5 | grouped-v1 | `3c52dc78ef45d84bf662ba1cbd43378b37496a1465a04f031bead502f0a6f448` | New offline result |
| V6 | rows-v1 | `dbf456bd6ebd118eae53e0cc46b51828b95bd0d6094325f1016d1137041f365a` | Matches prior offline measurement |
| V6 | grouped-v1 | `b33018b28e5e0da820025e65019263b8b084750b75122bd5b1d82ec81d28d6ea` | New offline result |

### Replay and limits

All 28 builds across seven inputs round-tripped. All **27 paired response replays** had identical checks, resolved citations and provenance, finding placement, rejection counts and codes, and validator diagnostics within each prompt version. The two formats intentionally differ in serialization diagnostics, sizes and request hashes. The reports include outcome origins and validation digests.

* The archived V5 proposals yielded four Met assessments, 16 accepted citation occurrences and no findings or rejections in both formats. The failed-payment retry defect in AC3 remained missed.
* Four scripted V6 probes supplied only AC3. A wrong verdict with conflicting facts was rejected as `BEHAVIOR_VERDICT_MISMATCH`. A supported Gap yielded an inline finding. Explicit uncertainty stayed Unknown. Internally consistent invented facts still passed as Met. The other criteria were missing in these probes.
* The remaining 22 pairs were scripted development and synthetic cases. The five development inputs saved 3.02% to 30.79% in request bytes. The synthetic add/delete/rename case saved 12.66% on V5 and 9.17% on V6. The validator rejected the ID embedded in source in both formats.

Short or fragmented inputs can grow because of the extra instructions and block headers. The decoder also adds local verification work. Replay verifies how the backend treats a fixed answer. It cannot predict how a model interprets line offsets, follows the new instructions or chooses citations. Keep the defaults unchanged. A useful next experiment, subject to separate authorization, would compare rows and blocks with the prompt version, prepared evidence, model and budgets fixed, then score raw and validated answers, citation relevance, actual usage and latency.

## Reproduction in PowerShell

Use the checkout root and existing virtual environments. This command runs the five development inputs and synthetic edge case without historical files or a tokenizer. It writes JSON to the console.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.compression
~~~

The following full verification also requires the preserved Sandbox artifacts and installed CPU tokenizer. Omit `--local-tokens` and use the regular environment if the tokenizer is unavailable. The test runner permits loopback for the local test framework, disables opt-in integrations and rejects external Python socket connections. The comparison reads local files only. The `--out` flag regenerates the two ignored measurement files in `test-results/phase3h5c4/`. No earlier reports or locks are reset.

~~~powershell
$env:REVIEWIQ_TEST_POSTGRES = '0'
$env:REVIEWIQ_TEST_MODEL_CPU = '0'
$env:REVIEWIQ_TEST_MODEL_CUDA = '0'
$env:REVIEWIQ_DATA = Join-Path (Get-Location) 'test-results\phase3h5c4\test-data'
$env:EMBEDDING_MODEL_DIR = ''
$env:PYTHON_DOTENV_DISABLED = '1'
@'
import sys, unittest, faulthandler
def offline(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        host = args[1][0] if event == 'socket.connect' else args[0]
        if host not in ('127.0.0.1', '::1', 'localhost'):
            raise AssertionError('External connection blocked')
sys.addaudithook(offline)
faulthandler.dump_traceback_later(120, exit=True)
names = ('compression','behavioral','persistent_review','evidence_policy','review_context','correctness','persistent_benchmark')
for name in names:
    print('Suite',name,flush=True)
    tests = unittest.TestLoader().discover('tests', pattern='test_'+name+'.py')
    result = unittest.TextTestRunner().run(tests)
    if not result.wasSuccessful():
        raise SystemExit(1)
print('Complete offline discovery',flush=True)
unittest.main(module=None,argv=['unittest','discover','-s','tests'])
'@ | .\.venv\Scripts\python.exe -B -
if ($LASTEXITCODE -ne 0) { throw 'Regression failure' }
$dir = 'test-results\phase3h5c4'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
.\.venv\Scripts\python.exe -B make_demo.py "$dir\demo.html"
node tests/demo.test.cjs "$dir\demo.html"
if ($LASTEXITCODE -ne 0) { throw 'Renderer failure' }
.\.venv\Scripts\python.exe -B -m benchmark.behavioral --history
if ($LASTEXITCODE -ne 0) { throw 'Historical control failure' }
.\.venv-embedding-cpu\Scripts\python.exe -B -m benchmark.compression --history --local-tokens --out
if ($LASTEXITCODE -ne 0) { throw 'Comparison failure' }
Get-Content -Raw -Encoding utf8 "$dir\measurements.md"
$report = Get-Content -Raw -Encoding utf8 "$dir\measurements.json" | ConvertFrom-Json
$report.samples.historical.configurations | Format-List
$report.samples.historical.replays | ConvertTo-Json -Depth 10
git diff --check HEAD
git diff --stat HEAD
git status --short --branch --untracked-files=all
git check-ignore "$dir\measurements.json" "$dir\measurements.md"
~~~
