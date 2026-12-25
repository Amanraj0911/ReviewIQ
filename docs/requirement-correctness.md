# Offline requirement correctness evaluation

A review can cite exactly the right source line and still describe the wrong behavior. A reviewer can also report zero findings while overlooking a known defect. This benchmark starts from the ticket's full inventory of acceptance criteria (ACs). It scores one outcome for every expected AC even when no finding was proposed or a request failed.

The [Phase 2 benchmark](phase-2-benchmark.md) matches findings to labeled defect locations. The [Phase 3G benchmark](persistent-benchmark.md) measures which source targets a search retrieves. This benchmark measures **verdicts, delivery and evidence separately**. A correctly classified Gap here gets classification credit even if its citations are poor. Check the separate evidence measures before interpreting that result. There is no live mode, prompt builder, model, embedding, database or Docker requirement.

## Run from PowerShell

Use the project's existing Python environment from the checkout root. These commands work without any ignored files. Every output directory must be new and inside the ignored `benchmark-results` tree.

~~~powershell
$py = '.\.venv\Scripts\python.exe'
$out = 'benchmark-results\correctness-' + [guid]::NewGuid().ToString('N')
& $py -B -m benchmark.correctness validate
& $py -B -m benchmark.correctness inspect req-001
& $py -B -m benchmark.correctness inspect req-001 --answers
& $py -B -m benchmark.correctness baseline met --case req-001
& $py -B -m benchmark.correctness baseline met --split dev --json
& $py -B -m benchmark.correctness baseline gap --split heldout
foreach ($arm in 'met','gap','unverified','oracle') {
    & $py -B -m benchmark.correctness baseline $arm --out "$out\$arm"
}
foreach ($arm in 'v4','v5','failure') {
    & $py -B -m benchmark.correctness history $arm --out "$out\$arm"
}
& $py -B -m benchmark.correctness score "$out\v5\observations.json" --out "$out\replay"
& $py -B -m benchmark.correctness compare "$out\v4\observations.json" "$out\v5\observations.json" --out "$out\pair"
Get-Content -Encoding utf8 "$out\pair\summary.md"
Get-FileHash "$out\v5\summary.json","$out\replay\summary.json"
~~~

Without `--out`, summaries go to the console in Markdown or JSON with `--json`. Scored output directories include `observations.json`, `summary.json` and `summary.md`. Validation and comparison produce only summaries. The comparison reads two **observation** files, independently rescores both, verifies version, fingerprint, AC inventory and truth, and pairs by case and criterion. It refuses subsets, stale data and mismatched populations. A change is right minus left. Configuration differences are reported. An accuracy delta of zero can hide an improvement and a regression. Neither an intersection of successful calls nor a saved aggregate is used to score a pair.

### Historical regression

The [existing v4 control](../benchmark/results/sandbox-baseline.json) and [sanitized controls](../benchmark/correctness/history.py) form a separate development-only dataset. This keeps the seen Sandbox example out of both synthetic distributions. The v5 control preserves just verdicts, counters and metadata. The earlier HTTP 503 remains a separate observation. Add `--local` to verify the original v5 saved report and score audit or the failed attempt's metrics against their pinned SHA-256 digests. This requires the original ignored artifacts. It never runs their scripts. These checks reuse the prior citation audit. Only that audit had the reconstructed dispatch catalog.

~~~powershell
& $py -B -m benchmark.correctness history v5 --local
& $py -B -m benchmark.correctness history failure --local
~~~

| Observation | AC1–4 | Correct | TP / TN / FP / FN | Precision | Recall | F1 | Delivery | Verified IDs |
|---|---|---:|---|---:|---:|---:|---:|---:|
| Truth | Met, Met, Gap, Met | | | | | | | |
| v4 | Met, Gap, Gap, Met | 3/4 | 1 / 2 / 1 / 0 | 1/2 | 1/1 | 2/3 | 4/4 | 15/15 |
| v5 | Met, Met, Met, Met | 3/4 | 0 / 3 / 0 / 1 | N/A | 0/1 | 0/1 | 4/4 | 16/16 |
| Provider 503 | No answer | 0/4 end to end | 0 / 0 / 0 / 0 | N/A | N/A | N/A | 0/4 | N/A |

The failed request has undefined model accuracy. V5 corrected AC2 but approved AC3 incorrectly. A still-defined policy and a test describing a retry cannot establish that the proposed path invokes the policy. The proposed code blocks an existing failed attempt before the caller reaches the worker. The v5 support classifications conservatively translate the Phase 3H.5C.1 audit into three partial cases and one contradicted claim (AC3). They are manual assessments of the cited proof. There was no fresh generation or independent second annotator.

## Frozen synthetic dataset

Version `requirements-v1` has fingerprint `2f5bc8b57a47b9d79a18e6a540755050bc5ab8baf4f2d77220f482492ee32fe4`. The [loader](../benchmark/correctness/suite.py) hashes a canonical UTF-8 JSON array of version, inputs and ordered labels using SHA-256. Keys are sorted, Unicode remains literal and separators have no padding. Whitespace in files and object key order are immaterial. Source whitespace and the ordered ticket criteria are significant. Scoring iterates sorted case IDs and ascending AC numbers.

| Split | Cases | C# / Python | Families | ACs | Met | Gap | Insufficient |
|---|---:|---:|---:|---:|---:|---:|---:|
| Development | 16 | 8 / 8 | 9 | 27 | 12 | 10 | 5 |
| Held-out | 16 | 8 / 8 | 10 | 28 | 14 | 9 | 5 |
| All | 32 | 16 / 16 | 19 | 55 | 26 | 19 | 10 |

The two splits use different domains, repositories and families. Examples range from order closure and scheduling to telemetry, ticket admission and archive storage. Authorization has six cases, transitions four, retries three, deletion one, and amount, quantity, persistence, null handling, history, validation, exceptions, cross-file behavior and partial context two each. Cases can exercise several mechanisms but have one primary category. The extra held-out criterion, class mix and uneven category coverage reflect complete families. Language is balanced by case. No inference about language performance follows from this sample.

### What enters a review

* [inputs.json](../benchmark/correctness/inputs.json) is keyed by neutral case ID. Each object contains a synthetic repository ID, ticket title and ordered numbered criteria, explicit limitations, Base and Head revision digests, two maps of path to source, unified file patches and a new-to-old path map for renames. Revision IDs are hashes of the corresponding file maps using the same canonical JSON convention. They represent snapshots of the supplied scope. Code fragments are read as data and are never run.
* [labels.json](../benchmark/correctness/labels.json) holds matching identities and pins, split, family, category, language, domain and one independently authored verdict, explanation, behavioral question and set of source alternatives per AC. Each alternative requires all its listed spans, with one-based inclusive lines and explicit side and path. For insufficient evidence the ranges locate the visible boundary. They cannot prove what happens inside an unseen component.
* Only `case.review_input` is eligible as future review data. `inspect` prints this object by default. `--answers` prints a separate answer key for offline use. Keep scorer output, oracle, labels and case metadata outside any model input. Strict field allowlists, common annotation checks and copied-explanation checks catch accidental leaks. They cannot detect every paraphrase. Human review is required.
* Duplicate JSON keys, wrong AC inventories, invalid statuses or ranges, inconsistent revisions and incomplete or mismatched patches fail validation. ReviewIQ's manifest, pull request and two-sided diff validators run locally. Family IDs, repository IDs, exact snapshot hashes and a simple two-sided normalized source shape cannot cross splits. The shape check ignores filenames, whitespace and identifier spelling. It is a heuristic that can both miss variants and flag unrelated code. Keep related cases together by construction.

### Labeling and extensions

Choose Met when the available implementation establishes the obligation or prohibition. Assign Gap when a concrete reachable counterexample or a sufficiently covered missing operation violates it. Assign Unverified when the offered evidence genuinely cannot settle it. Interpret the precondition and observable effect together. A removed call can be replaced equivalently. A test defines an expectation, without proving it passes.

| Case | Observation | Label |
|---|---|---|
| req-001 AC1 / AC2 | The same rejection blocks duplicate completed work and prevents an eligible failed retry. | Met / Gap |
| req-002 AC2 | The call disappears, but an inline condition retains eligibility. | Met |
| req-013 AC1 | The rejection is visible, while the retry entry point and caller are missing. | Unverified |
| req-005 AC1 / AC2 | Zero passes and equality at the available limit now fails. | Gap / Gap |
| req-009 AC1 | A test asserts the expected state but the success path stores a different state. | Gap |
| req-029 AC1 / AC2 | A nonempty failure string is truthy in the caller. Notification behavior is external. | Gap / Unverified |

For a new version, write original source and neutral criteria first. Keep counterparts in a single family and split. Generate patches using `difflib.unified_diff` on the two files' split lines and omit the two file headers. Use `suite.digest(files)` per side. Write each answer independently with the smallest sufficient ranges and explicit missing links. Review counterexamples and near duplicates manually. Run `suite.validate(inputs, labels)` before updating the version, frozen digest, regression expectations and documentation. Leave existing versions intact for historical comparisons. Never tune on held-out results. Retire exposed examples from future blind tests.

## Scoring contract

Every metric in [scoring.py](../benchmark/correctness/scoring.py) carries a numerator and denominator for micro, category and case results. Undefined ratios are JSON null and Markdown N/A. The macro column is the arithmetic mean of defined per-case rates. It gives each eligible case one vote and reports how many contributed. Micro pooling adds counts before division. Categories pool cases with the same primary label.

Let N be all expected criteria, G the known Gaps, M the known Met labels and U the intentionally insufficient labels. D counts explicit answers including explicit Unverified. A counts all Met and Gap answers. R counts decisive answers on G or M. C counts exactly matching labels including intentional, correctly identified insufficiency. A missing, invalid or rejected answer never matches. A production `unknown` must be mapped using its origin.

| Measure | Formula or policy |
|---|---|
| TP, TN, FP, FN | Gap is positive. Count Gap→Gap, Met→Met, Met→Gap and Gap→Met respectively, in expected→observed order. Their sum is R. |
| Accuracy, model accuracy, resolved accuracy | C/N, C/D, (TP+TN)/R. The first retains all failures. Interpret the two conditional rates alongside coverage. |
| Delivery, assessment and resolved coverage | D/N, A/N and R/(G+M). An explicit abstention is delivered but unresolved. An unsupported decisive answer on U is incorrect and reported outside the binary matrix. |
| Unresolved rate | (N−A)/N. Includes safe abstentions, skipped and unavailable answers. |
| Resolved precision, recall, F1 | TP/(TP+FP), TP/(TP+FN), 2TP/(2TP+FP+FN). |
| Resolved false-positive and false-negative rates | FP/(FP+TN) and FN/(FN+TP). |
| End-to-end precision, recall, F1 | With P equal to every emitted Gap, including unsupported Gap on U, use TP/P, TP/G, 2TP/(P+G). Abstaining on a defect never increases the fixed-inventory recall. |
| End-to-end false-positive rate | FP/M. Insufficient evidence is outside M. |
| Missed, incorrectly approved and escalated defects | (G−TP)/G, FN/G and explicit Unverified on G divided by G. Unresolved defects equal G−TP−FN. See every `defect_*` counter for the separate outcomes. |
| Correct insufficiency | Explicit Unverified on U divided by U. Also report unsupported Met and Gap separately. |
| Provider and generation failure rates | Separate counts divided by attempted reviews, consisting of received, provider failure and other generation failure. One observation per review. Skips, missing records and scripted baselines do not enter the attempt denominator. |
| Complete delivery | Reviews with all ACs delivered / all selected reviews. Token and latency totals have separate available-report counts. Unknown costs stay unavailable. |

**Example.** Two known defects get one Gap and one explicit abstention. Resolved recall is 1/1, end-to-end recall is 1/2, and one defect was escalated. A Met on the second would instead be an unsafe approval. A 503 produces no binary predictions or model accuracy, zero delivery and zero end-to-end accuracy.

### Deterministic controls across all 55 ACs

| Control | Correct | Resolved precision / recall / F1 | End-to-end precision / recall / F1 | Missed known defects |
|---|---:|---|---|---:|
| Always Met | 26/55 (47.27%) | N/A / 0% / 0% | N/A / 0% / 0% | 19 |
| Always Gap | 19/55 (34.55%) | 42.22% / 100% / 59.38% | 34.55% / 100% / 51.35% | 0 |
| Always Unverified | 10/55 (18.18%) | N/A / N/A / N/A | N/A / 0% / 0% | 19 escalated |
| Oracle | 55/55 (100%) | 100% / 100% / 100% | 100% / 100% / 100% | 0 |

The oracle reads the answer key solely to test scoring. It provides no model or evidence result. Always Gap has 26 false positives on known Met requirements and ten unsupported Gaps. Always Met has higher accuracy while missing every defect. These are software controls, with no inference and no claim of production readiness.

## Stored observations and independent evidence

Use the strict [observation schema](../benchmark/correctness/observations.py) for normalized output. The example below records a hypothetical one-case review with an explicit Met and an omitted second AC. Save it under `benchmark-results` as UTF-8. The result has one correct answer, one unresolved defect and zero end-to-end recall.

~~~json
{
  "schema_version": "observations-v1",
  "dataset": "requirements-v1",
  "fingerprint": "2f5bc8b57a47b9d79a18e6a540755050bc5ab8baf4f2d77220f482492ee32fe4",
  "split": "dev",
  "case": "req-001",
  "strategy": "recorded",
  "configuration": {"stage": "validated", "prompt": "example", "retrieval": "semantic", "top_k": 5},
  "cases": {
    "req-001": {
      "generation": "received",
      "findings": 0,
      "assessments": [{"criterion": 1, "status": "met", "origin": "accepted"}]
    }
  }
}
~~~

~~~powershell
& $py -B -m benchmark.correctness score benchmark-results\example.json --json
~~~

* Supply the exact split and optional single case, or use `all`. Include one observation per selected case. Use `generation` of `received`, `provider_failure`, `generation_failure`, `skipped` or `missing`. An omitted case is a malformed experiment. A failed or skipped case cannot include assessments. State attempted failures explicitly.
* Use separate proposed and validated files. Optional configuration fields include prompt, model, retrieval, top_k and allocation (nonnegative budgets by name). Record per-case input_tokens, output_tokens, latency_ms, http_status and findings count where available. Keep free text, raw prompts, provider responses and private data out of observations. The case and AC IDs bind the record to the frozen inventory. Producers must preserve these bindings.
* Normalize assessment statuses to `met`, `gap`, `unknown` or `unverified`, `missing`, `rejected` or `invalid`. Use invalid for an identified malformed answer. Unknown labels, duplicate IDs and foreign ACs invalidate the file. A missing AC is counted automatically. For saved persistent checks copy the corresponding `diagnostics.outcomes` origin. A fallback unknown from `rejected` or `missing` receives no credit. An explicit model abstention has origin `model_unknown`. Use `accepted` for a validated decisive answer. Without origin, unknown denotes an explicit abstention.
* Citation arrays are optional. Omitted means unmeasured. An empty array explicitly reports no citations. Each reference carries `repository_id`, `side`, `revision`, `path`, one-based `line` and `quote_sha256`. Hash the exact UTF-8 quoted line, preserving indentation and excluding the line break. For synthetic records the scorer checks repository, side, revision, path, bounds, nonblank text and quote hash. An exact match does not establish that a future prompt actually exposed that line. Preserve prompt membership validation upstream.
* Citation validity is valid occurrences / submitted occurrences. Relevance is valid occurrences in the union of manually labeled spans / valid synthetic occurrences. Completeness is decisive binary assessments covering every unique line of any one acceptable alternative / decisive binary assessments with citation data. Duplicates cannot complete missing ranges. A relevant line can contradict the conclusion. The historical runs use prior verified occurrence counts only, with range metrics unavailable.
* Behavioral support requires separate, blinded human review where feasible. Store a SHA-256 of the exact UTF-8 explanation in `reason_sha256`. Score once to obtain the per-criterion `assessment_sha256` binding case, dataset, status, explanation digest and citations. Add a separate `judgments` array on the observation with criterion, assessment_sha256 and support (`supported`, `partial`, `contradicted` or `insufficient`). Changing the answer invalidates its judgment. A human should check the actual operative branch, affected state, contrary evidence and downstream effect. A digest binds an annotation but cannot certify who made it.
* Report supported / judged, supported and correctly classified / judged, and judged / decisive. Without adjudication the first two are undefined. The automated scorer does not reason about arbitrary source semantics. Human annotations are independent of classification credit.

## Verification and limits

Ordinary tests check frozen inventory, split integrity, development scoring and sanitized historical controls. They use a development fixture for citation arithmetic. The additional all-split baseline test scores held-out labels and requires explicit `REVIEWIQ_TEST_ALL_SPLITS=1`. This test switch does not restrict the benchmark CLI. Use `--split dev` on split-aware commands for development work.

~~~powershell
& $py -B -m unittest discover -s tests -p test_correctness.py -v
& $py -B -m unittest discover -s tests -p test_persistent_benchmark.py -v
& $py -B -m unittest discover -s tests
& $py -B make_demo.py "$out\demo.html"
node tests/demo.test.cjs "$out\demo.html"
git diff --check
~~~

The examples are small synthetic snippets interpreted under their stated contracts. They are neither compiled nor executed. A single author supplied the labels. Split checks cannot ensure statistical independence. The held-out set is visible to repository readers and requires procedural discipline. No current model was run on it. No statement about comparative model quality, reliability at scale or deployment safety follows from these controls.

For a later authorized experiment, freeze a development control and vary only the requirement explanation contract. Compare the required state and expected effect with the effect actually reached in the proposed implementation. Preserve the retriever, evidence, model settings and call count. Track corrected misses, new false alarms, coverage, adjudicated support, latency and tokens together. Reserve the held-out set for a frozen finalist.
