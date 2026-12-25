# Persistent RAG reviews

The default remains `review-v5-persistent` with `rows-v1` evidence. The [internal v6 behavioral candidate](behavioral-assessment.md) has a separate response contract, consistency checks and offline evaluation. Both versions support the [experimental grouped evidence format](evidence-compression.md) internally. The public request cannot select either setting.

## API and consent

`POST /api/reviews/persistent` runs the [persistent preparation workflow](review-preparation.md) in a synchronous FastAPI handler. Use the existing loopback service and send JSON. This endpoint is separate from `POST /api/reviews` and the generation-free `POST /api/reviews/prepare`.

~~~json
{"number":7,"strategy":"semantic","top_k":2,"use_ai":false}
~~~

Only the positive GitHub PR number is required. The optional source is `github`. The default strategy is `semantic`, with `hybrid` and `bm25` also supported. K defaults to 5 and must be an integer from 1 to 50. `use_ai` defaults to false and requires a JSON boolean. Extra fields are rejected. Catalogs, SHA overrides, quotes, model output, credentials and completion flags cannot be supplied by the caller.

**A configured request reads GitHub and Jira and may index data even with AI disabled.** Set `use_ai` to true only with permission to transmit the PR metadata, ticket and selected source to Gemini and authorization for possible charges. The isolated verification commands below use mocked HTTP exclusively.

Use the existing [local preparation settings](review-preparation.md#local-requirements-and-lifecycle), migrated PostgreSQL, pinned CPU files and `REVIEWIQ_DATA` directory for SQLite. Eligible generation requires server-side `GEMINI_MODEL` and `GEMINI_API_KEY`. Keep credentials out of requests, reports and logs. Treat returned text, local reports and JSON exports as sensitive plaintext.

## Backend and generation eligibility

`PersistentReviewService.review` creates a preparation request and obtains a trusted in-memory context, summary and PR pin. It never fetches a prepared catalog from a client. The application reuses the existing CPU provider and per-preparation query cache.

| Condition | Gemini | Outcome and storage |
| --- | --- | --- |
| AI disabled | Skipped | Unknown checks with `AI_DISABLED`. No report saved. |
| Mandatory coverage incomplete | Skipped | `incomplete` with affected scope. No report saved. |
| Prepared or degraded with complete changes and consent | Eligible | Include limitations, then check the entire request budget. |
| Request exceeds budget | Skipped | `unverified` with `PROMPT_BUDGET_EXCEEDED` and measured size. No report saved. |
| Provider error, unusable envelope or malformed JSON | Failed | Sanitized error. No report saved. |
| PR moved or the final pin check failed | Discarded | Conflict or provider error. No report saved. |
| No accepted assessment or valid explicit Unknown | Received | Unverified checks with rejection or missing diagnostics. No report saved. |
| At least one validated assessment, including explicit Unknown | Received | Completed report saved once. Missing and rejected criteria remain Unknown. |

A completed report indicates completion of the validation workflow. Check individual outcomes and preparation limitations before drawing conclusions.

## Prompt and budget

`review-v5-persistent` uses the existing Gemini JSON array schema from `engine.assessment_schema`. The original `review-v4` prompt is unchanged. Instructions precede a single JSON data object containing the PR identity, target tip, comparison base, head, Jira issue, ordered integer criterion IDs, availability, limitations and complete selected lines. Content-changing renames include a proposed-to-original path map. PR text, Jira text, comments and source are untrusted data.

The model must evaluate proposed execution, inspect removed behavior and cite distinct backend-issued IDs. A policy declaration cannot establish that a caller invokes it. Tests, ranking and empty searches cannot prove a requirement. The prompt requests actionable explanations and advisory suggestions and asks for Unknown with empty evidence when support is insufficient.

Each citable line is checked against the original issued catalog. The builder verifies the changed coordinate sequence against the mandatory hunks, including whitespace rows. It constructs the validation map solely from structural `ref_id` fields included in the prompt. An otherwise valid reference absent from the transmitted rows cannot support a verdict or an inline anchor. Text that happens to resemble an ID conveys no authority.

The default `REVIEWIQ_PERSISTENT_BUDGET` is 131072 local units. The default `REVIEWIQ_PERSISTENT_OUTPUT_TOKENS` is 8192 and is sent as `maxOutputTokens`. The conservative estimate charges one unit per UTF-8 byte of the serialized JSON request body, including the instruction text, escaped data, schema and framing, plus the output allowance. It is a configurable local guard, independent of Jina token estimates. It cannot establish actual provider usage, billing or the configured model's capacity. Only allowlisted provider usage metadata appears in `diagnostics.token_usage`. No lines, identifiers or criteria are trimmed to fit. Review the reported sizes or split the review if it exceeds the bound.

### Captured synthetic prompt excerpt

These two rows are from the outgoing semantic request in the focused test. They retain the original indentation and separate revision-scoped IDs. Independent preparations issue new IDs.

~~~json
[
  {
    "role": "changed",
    "kind": "del",
    "path": "gate.py",
    "line": 2,
    "side": "base",
    "revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "quote": "    return can_retry(status)",
    "ref_id": "ENTD0kwAAOsE"
  },
  {
    "role": "changed",
    "kind": "add",
    "path": "gate.py",
    "line": 2,
    "side": "head",
    "revision": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "quote": "    return False",
    "ref_id": "ElhZVkAIqo94"
  }
]
~~~

## Validation, failure and history

The connector sends the measured request through the existing resilience layer. The [dashboard](dashboard.md) sets `X-ReviewIQ-Single-Attempt: 1` to restrict Gemini to a single attempt for each consent. That layer alone owns bounded attempts, the deadline, jitter, backoff, Retry-After and quota handling. For callers without this restriction, a safe connection failure or retryable provider status can produce another HTTP attempt. An ambiguous POST read failure ends the operation with `delivery_unknown`. Check usage before any manual resubmission. There is no automatic correction prompt, regeneration after invalid output or second generation following a stale result.

Persistent generation requires one complete STOP candidate with one text part. Response bytes are capped at 1 MiB. The parser rejects malformed JSON, repeated object fields, non-finite numbers and invalid top-level shapes. The server checks the original repository and PR pin again after receiving a parseable array. The comparison base and catalog remain fixed throughout. A later PR change after this check remains possible. Jira is read once.

`engine.validate_persistent` applies the [evidence policy](evidence-policy.md). Met and Gap require valid references with at least one head line. A deletion alone is historical. Duplicate citations, invalid IDs, mismatched roles and foreign references are rejected. Duplicate criterion answers invalidate the accepted answer. A valid Gap can be placed inline only on a cited, verified added line. Invalid and unsupported anchors fall back to summary placement. Suggestions are advisory. The service never posts comments or modifies source. Citation checks establish provenance and cannot establish logical correctness.

The report keeps `files`, `context`, `checks`, `findings`, `warnings`, `indexed` and the existing diagnostic fields for display and export. Additional fields identify the workflow, target tip, comparison base, strategy, K, preparation status, generation status, prompt size and timing. Per-criterion origins are `accepted`, `model_unknown`, `missing`, `rejected` or `skipped`. Provider failure is reported separately from assessment origins.

Example response excerpt from the synthetic scenario, with the rest of the report omitted for brevity:

~~~json
{
  "workflow": "persistent",
  "status": "completed",
  "engine": "Gemini",
  "source": "github",
  "repo": "fictional/sample",
  "repository_id": 72,
  "number": 7,
  "key": "PAY-7",
  "retrieval": "semantic",
  "top_k": 2,
  "mandatory_complete": true,
  "generation": {"status":"received","reason":null},
  "diagnostics": {
    "prompt_version": "review-v5-persistent",
    "accepted": 2,
    "model_unknown": [3],
    "rejected": 0,
    "missing": []
  }
}
~~~

The usual preparation errors still apply. Invalid input or missing Gemini configuration returns HTTP 422. Invalid budget configuration returns 503. Provider failures and invalid generation return 502. A changed PR returns 409 with `STALE_REVIEW` and the original head. An unsuccessful final check returns 502 with `RECHECK_FAILED`. A SQLite failure after generation returns 500 with `HISTORY_FAILED`. No error handler submits a second generation.

SQLite retains the existing 30-report limit. Identical repeated saves of the same ID have no effect. An attempt to change a stored report under the same ID fails. Repeating the entire HTTP request starts a fresh review and may incur another charge. Opening `GET /api/reviews/{id}` and exporting that saved report require no model or repository access. Historical reports remain readable. The full request and every repository file are not retained for deterministic replay.

A fresh persistent run uses `POST /api/reviews/{id}/latest` with exactly `{"use_ai":true}`. The server checks the configured owner/name, validates the saved numeric repository identity during PR acquisition, and uses the original number, strategy and K. It fetches current inputs and issues a new review ID. An empty body or missing consent returns 409 for persistent reports. The dashboard asks for consent again and sends only the confirmation. Classic latest requests still send an empty object. Base citations in renamed files resolve through the saved previous path. Head citations use the proposed path.

## Synthetic verification

The focused integration test uses the actual FastAPI endpoint, the isolated PostgreSQL fixture, pgvector, the pinned Jina CPU model, incremental indexing, real context assembly, the Gemini request builder, validation and temporary SQLite storage. HTTPX mock transport supplies GitHub, Jira and Gemini. It parses the actual outgoing request and constructs scripted answers from the IDs in that request. No external model call is made.

| Strategy | Prompt bytes | Body bytes | IDs | Document inputs | Query inputs | Prepare ms | Validate ms | Save ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| semantic | 5506 | 7065 | 14 | 6 | 3 | 3379.995 | 0.409 | 36.346 |
| hybrid | 5506 | 7065 | 14 | 0 | 3 | 427.613 | 0.265 | 13.045 |

One CPU initialization served both requests. The first preparation indexed the two revisions and the second reused their eight vectors. Each review supplied four mandatory rows and used one mocked generation POST. Both requests carried an 8192-token output allowance. Both reports reloaded identically through the history endpoint. Persistence was timed around the SQLite save in the test, avoiding changes to a report after it was stored.

The scripted outcomes were AC1 Met for strictly positive quantities, AC2 Gap for removing the retry call and AC3 Unknown for an unrelated tide-chart requirement. The retry finding was inline on the proposed `gate.py` line 2. The synthetic model supplied the classification. The results do not measure real Gemini reasoning, generation latency, accuracy, token consumption or billing. Provider behavior with a live PR and Jira issue remains unverified.

### Verification commands

Run these from the repository root in PowerShell. Use the existing virtual environments, model files and Docker Desktop. The fixture uses temporary database credentials, retained isolated Docker volumes and temporary SQLite history. Choose fresh benchmark output paths for repeats. Phase 3G replay requires the ignored original observations and audited summaries.

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='0'
$env:REVIEWIQ_DATA=Join-Path $env:TEMP ([guid]::NewGuid().ToString())
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_persistent_review.py' -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -B -c "from tempfile import TemporaryDirectory; from pathlib import Path; from subprocess import run; from make_demo import build; t = TemporaryDirectory(); p = Path(t.name) / 'ReviewIQ-Demo.html'; build(p); run(['node', 'tests/demo.test.cjs', str(p)], check=True); t.cleanup()"
~~~

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='1'
$env:REVIEWIQ_TEST_MODEL_CPU='1'
$env:REVIEWIQ_TEST_MODEL_CUDA='0'
$env:REVIEWIQ_KB_MODEL_DIR=(Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_persistent_review_integration.py' -v
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*integration.py' -v
~~~

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.run --mode offline --out benchmark-results/phase3h4b-compat
.\.venv\Scripts\python.exe -B -c "from pathlib import Path; import json; d=json.loads(Path('benchmark-results/phase3h4b-compat/offline.json').read_text()); print(d['suite_sha256'], {k:a['metrics'] for k,a in d['arms'].items()}); assert d['suite_sha256']=='d1b68531854aaab022d9fd2bb530adbe6a1ac0856c1bf683ed51ef8ea600ffaf'"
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
.\.venv\Scripts\python.exe -B -m benchmark.persistent --rescore benchmark-results/phase3g/observations.json --out benchmark-results/phase3h4b-replay
.\.venv\Scripts\python.exe -B -c "from pathlib import Path;root=Path('benchmark-results');assert all((root/'phase3g-audit'/p).read_bytes()==(root/'phase3h4b-replay'/p).read_bytes() for p in ('summary.json','summary.md'));print('Replay identical')"
.\.venv\Scripts\python.exe -B -c "from reviewiq.migrate import MIGRATIONS, migration_files; print([(name, digest) for _, name, digest, _ in migration_files(MIGRATIONS)])"
git diff --exit-code HEAD -- infra/postgres/migrations benchmark web
git diff --check
git status -sb -uall
~~~

<details>
<summary>Additional Node rendering check with a synthetic persistent report</summary>

~~~powershell
@'
import sys, json, tempfile, subprocess
from pathlib import Path
from make_demo import build
sys.path.insert(0, "tests")
from test_persistent_review import PersistentTests
case = PersistentTests("test_versioned_prompt_and_validated_report")
try:
    case.setUp()
    report = case.post()
    case.doCleanups()
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "ReviewIQ-Demo.html"
        build(p)
        harness = Path("tests/demo.test.cjs").read_text(encoding="utf8").split("(async()=>{")[0]
        harness += '''
context.persistent = JSON.parse(fs.readFileSync(0, "utf8"));
vm.runInContext("draw(persistent)", context);
assert.match(els["#main"].innerHTML,/Review diagnostics/);
assert.match(els["#main"].innerHTML,/Retry policy bypassed/);
assert.doesNotMatch(els["#main"].innerHTML,/undefined/);
(async()=>{
    await click("check:2");
    assert.match(els["#dialog"].innerHTML,/Historical/);
    assert.match(els["#dialog"].innerHTML,/Proposed/);
    await click("source:S1");
    assert.doesNotMatch(els["#dialog"].innerHTML,/undefined/);
    console.log("Persistent report, diagnostics, evidence and source window rendered.");
})().catch(e=>{console.error(e.message.slice(0,180));process.exitCode=1});
'''
        subprocess.run(["node","-e",harness,"fixture",str(p)],input=json.dumps(report).encode(),check=True)
finally:
    case.doCleanups()
'@ | .\.venv\Scripts\python.exe -B -
~~~

</details>
