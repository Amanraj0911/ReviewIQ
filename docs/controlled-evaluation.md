# Controlled review evaluation (Phase 3H.5C.6A)

**The largest unanswered question is whether the reviewer can distinguish a removed retry policy from an equivalent inline replacement.** The archived Sandbox answer approved a real regression despite resolving every citation. This benchmark measures what changes in the input and tests how to score answers. It contains no live execution command. The production control stays A.

## What is fixed

The [correctness suite](requirement-correctness.md) validates immutable inputs, complete lines, labels, evidence ranges and separation by scenario family, repository, source pins and normalized changes. The harness requires SHA-256 `2f5bc8b57a47b9d79a18e6a540755050bc5ab8baf4f2d77220f482492ee32fe4` and these totals.

| Split | Cases | Criteria | Met | Gap | Unverified |
|---|---:|---:|---:|---:|---:|
| Development | 16 | 27 | 12 | 10 | 5 |
| Held-out | 16 | 28 | 14 | 9 | 5 |

Only aggregate counts and the existing integrity validation use held-out data. The adapter discards that split, has no split argument and rejects foreign case IDs before assembly. Baselines, answer scripts, coverage analysis and scoring run separately from request construction. The adapter passes only `Input` and scripted offers to assembly. Replacing verdicts, explanations and evidence labels in memory leaves the requests identical.

Each arm targets `gemini-3.5-flash-lite` with Semantic Top-K 5, an 8,192-token output reserve, 131,072 admission units and a single attempt without retry. The production byte limits are 12,000 changed, 4,000 surrounding and 6,000 per revision for support, 28,000 overall. The manifest binds the source settings, registry, split and challenge fingerprints, identities, decisions and complete request hashes. It omits local token estimates and elapsed times. The model is bound separately from the HTTP JSON body. The registered model name alone cannot guarantee future provider reproducibility.

| ID | Prompt | Evidence | Allocation | Dev request bytes, 16 builds | Local prompt tokens |
|---|---|---|---|---:|---:|
| A | review-v5-persistent | rows-v1 | existing-v1 | 104,988 | 26,398 |
| B | review-v5-persistent | grouped-v1 | existing-v1 | 87,891 | 18,256 |
| C | review-v5-persistent | rows-v1 | adaptive-v1 | 104,993 | 26,409 |
| D | review-v5-persistent | grouped-v1 | adaptive-v1 | 87,232 | 18,113 |
| E | review-v6-behavioral | rows-v1 | existing-v1 | 141,980 | 30,894 |
| F | review-v6-behavioral | grouped-v1 | existing-v1 | 124,883 | 22,752 |
| G | review-v6-behavioral | rows-v1 | adaptive-v1 | 141,985 | 30,905 |
| H | review-v6-behavioral | grouped-v1 | adaptive-v1 | 124,224 | 22,609 |

The verified registry digest is `cf8e2d8f790ac2e6f9957369f31dd97a2836ca4ec0ca53975028ee49769b9c4d`. The 160-build manifest is `6512683abee536b27a7f57c1b95569f622aa913739ff0b2d2bd2704107d9bc70`. Each arm has its own SHA-256 in `registry.json`.

### Boundary with production

The frozen fixtures supply source, changes, limitations and criteria. They lack provider metadata, a real pull request, an indexed corpus, query vectors and ranked search results. The benchmark uses the existing [allocation](evidence-allocation.md) adapter's synthetic PR and deterministic review ID, pinned base as target tip, local snapshots and scripted search. Development offers up to five path-sorted whole files per criterion and side with reciprocal-rank scores. Challenges specify narrow hits. The script's token counter and placeholder model identity are fixture machinery. **No Jina retrieval was measured.** There are no provider reads, database snapshots, index readiness checks, moving-head rechecks, history writes or dashboard calls.

The real context assembler verifies changes and allocates evidence once per policy. Both policies must have identical ordered candidate fingerprints and mandatory evidence. The prepared context feeds the production prompt builder, schema, [grouped decoder](evidence-compression.md) and request-body serializer. The benchmark verifies catalog equality, coordinate uniqueness, exact decoded rows, mandatory coverage and admission arithmetic. For response replay it replaces the generation function with a string-returning mock inside the production parser, then calls the [persistent validator](persistent-review.md) with the corresponding [behavioral contract](behavioral-assessment.md). This is a single-process, sequential harness because the benchmark adapters temporarily patch module functions.

`preflight.json` records request sizes, raw source budget used, literal text bytes, per-side rows and citable counts, stable hashes and admission headroom. Preparation timing includes allocation. Allocation timing covers the selector calls. Prompt construction is timed separately. The local estimate uses only the verified Jina tokenizer file with padding and truncation disabled. It counts prompt text and excludes the provider schema. Actual new Gemini usage, latency and bills remain unavailable.

## What the paired inputs can test

All **128/128** development and **32/32** supplemental builds passed admission with mandatory evidence complete. Development had 185 rows and 183 citable references per arm, with at least 111,428 units spare per request. The smallest supplemental headroom was 50,662. `compare.json` contains all 28 pairs for each case. The following comparisons change one factor at a time.

| Factor | Pairs | Development observation |
|---|---|---|
| Format | AB, CD, EF, GH | All 16 changed the evidence encoding and decoding instructions. All decoded rows, source references and response schemas matched within pairs. |
| Behavioral contract | AE, BF, CG, DH | All 16 changed instructions, version and schema while holding evidence fixed. A future answer comparison includes both the prompt and the validator. |
| Allocation | AC, BD, EG, FH | 10 identical bodies and 6 changes to role or kind and corresponding IDs. No changes to coordinates, text, order or availability metadata. |

The six development cases were `req-001`, `req-002`, `req-005`, `req-006`, `req-007` and `req-010`. These can probe sensitivity to classification and IDs. **Zero frozen development cases test a change in which lines are visible.** No change was solely diagnostic or metadata. Both policies exposed a full labeled evidence alternative for 27/27 criteria. Deduplicating within case and verifying the same visible catalog leaves 88 unique development requests and 32 distinct supplemental requests. Each of 40 duplicate pairs shares one observation. An alias supplies no independent sample.

### Separate development challenges

The synthetic challenges have their own label file and pins (`78277f033b23751e39d33b06debbeb33db4ffd283c60adf3320574a7b04bfd84`). Labels describe source behavior and were authored independently of selection outputs. No independent human panel has adjudicated them. The first two inputs reuse synthetic allocation fixtures. No challenge contributes to frozen benchmark totals or candidate ranking.

| Case | Pressure on context selection | Rows existing / adaptive | Complete labeled sets existing / adaptive |
|---|---|---:|---:|
| supp-01 | Removed payment policy call, three requirements, caller and unrelated neighbor | 14 / 38 | 0 / 3 |
| supp-02 | A long function competes with four processing stages and a boundary check | 246 / 214 | 1 / 2 |
| supp-03 | Equivalent inline exception, nested branches and a separate worker | 14 / 32 | 0 / 2 |
| supp-04 | Removed nested veto, unrelated function and unavailable external queue | 7 / 12 | 1 / 2 |

All four cases changed visible coordinates. The 2/9 and 9/9 figures count criteria having every annotated citable line of at least one alternative. This includes the observable call site for an Unverified requirement. Seeing it cannot establish external queue durability. These are stress tests of line availability. They provide no estimate of model quality or prevalence in real pull requests.

## Proposed experiments, subject to new authorization

| Alternative | Development | Challenges | Slots | Unique attempts at most | Input bytes | Input proxy | Local prompt tokens | Max output | Proxy plus max output |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| Minimum | A,E on 001, 002, 009, 013 | A,B,C,E on 01 | 12 | 12 | 109,637 | 27,414 | 27,587 | 98,304 | 125,718 |
| Balanced | A,B,E,F on all 16 | A–H on all 4 | 96 | 96 | 1,037,060 | 259,300 | 262,406 | 786,432 | 1,045,732 |
| Full factorial | A–H on all 16 | A–H on all 4 | 160 | 120 | 1,223,554 | 305,934 | 304,046 | 983,040 | 1,288,974 |

**Start with the minimum screen if separately authorized.** It pairs a lost policy and equivalent replacement with a contradictory state change and an insufficient-evidence case. The payment challenge probes three single-factor contrasts against A. This can uncover validation or delivery failures cheaply. It cannot rank all arms or justify promotion. Balanced estimates the prompt-by-format interaction on development and probes all interactions on four challenges. Full also tests the six role-sensitive cases under all factor combinations. No plan can measure the benefit of changing visible coordinates on the original 16 cases.

These are alternatives. Freeze the chosen plan and order before collection. Rotate arms deterministically by case. A future extension would require separate authorization and explicit accounting of previously observed identical requests. Do not pool across provider versions or count reused responses as independent. Examine within-case verdict transitions, especially Gap to Met and Gap to Unverified, before aggregate differences. Compare paired changes across levels of the other factors to assess interactions. Report numerators, denominators and family-level sensitivity. Ten known gaps mean one decision moves end-to-end recall by ten percentage points. Requirements share cases and related families. One response per body cannot estimate stochastic variance. Multiple contrasts and purposive challenges preclude a general superiority claim.

### Safeguards and costs

There is no provider transport in the simulator. The CLI rejects Python socket creation, connection and resolution and blocks dotenv file reads. External authorization is always zero. The simulator defaults to zero simulated attempts. Separate authorized, run, total, per-case, byte, output and optional USD limits apply before reservation. CLI simulations use temporary isolated journals and save only the requested aggregate report. They never open the prior experiments' locks.

For recovery tests `Simulation(directory, plan, caps)` creates an exclusive new directory. `resume=True` requires its existing SQLite journal, exact ordered plan, manifest, caps and prices. SQLite serializes reservations with `BEGIN IMMEDIATE` and a unique request key. A clean resume accepts only the next unseen request. The same run ID retains its counters. A new run shares all global and case limits. A committed reservation consumes capacity before the simulated send. A pre-send interruption records no transmission. A post-send interruption records a transmission with an unknown result. Both prevent further steps. Timeouts, provider failures, HTTP errors and invalid envelopes stop permanently without retry, as does manual stop. No auto-repair or replacement draw is allowed. This tests a state machine in isolation. Any future live implementation would still need an authorized transport boundary and durable reconciliation of ambiguous dispatches.

Stop before any cap, failed integrity check, changed configuration or catalog, at the first failed or uncertain dispatch, or when the manifest is exhausted. Preserve the incomplete run for scoring. Do not stop based on a favorable early accuracy result. The input proxy sums `ceil(request_bytes / 4)` per unique body. The optional simulated monetary cap reserves one input token per wire byte plus the full output ceiling. Both are modeling assumptions. Provider accounting may differ and a simulated cap cannot guarantee an actual bill. Rates are caller-supplied decimal USD per million tokens. Estimated USD equals `(input × input_rate + output × output_rate) / 1,000,000`. There is no built-in price. Arm totals describe standalone arms. Use the unique plan for spend, since adding arm totals double-counts aliases.

## Plan-specific scoring and interruption audit

An earlier version matched every bundle to all 120 request hashes and iterated every arm on every case. That rejected the 12 legitimate minimum responses and the 96 balanced responses. The corrected scorer checks the frozen plan and expands aliases only after validating one response per request. Preflight still reconstructs all 160 inputs to verify the original manifest. Only the selected cohort enters each score, including its baseline controls.

| Plan | Development | Supplemental | Unique requests | Carried over from previous stage | Additional | Additional input proxy | Additional max output |
|---|---|---|---:|---:|---:|---:|---:|
| Minimum | AE, 4 cases and 6 criteria | ABCE, 1 case | 12 | 0 | 12 | 27,414 | 98,304 |
| Balanced | ABEF, 16 cases and 27 criteria | A–H, 4 cases | 96 | 12 | 84 | 231,886 | 688,128 |
| Full | A–H, 16 cases and 27 criteria | A–H, 4 cases | 120 | 96 | 24 | 46,634 | 196,608 |

The request hashes establish two strict subsets. The final 40 aliases consume no extra attempts. H is absent from balanced **development**. Ten F responses fit H exactly. The remaining six cases are `req-001`, `req-002`, `req-005`, `req-006`, `req-007` and `req-010`. They need six distinct H observations within a separately approved extension. The complete factorial extension also needs 18 other requests. A supplemental H result cannot supply development coverage.

### Reading a partial result

| State | Effect |
|---|---|
| Outside plan | No case, failure, attempt or denominator contribution |
| Absent planned key | Pending, never a stored response. An internal skipped marker keeps the planned criteria in the existing scorer. |
| `missing` | A reported transmission with no usable response. Kept separate from unexecuted work. |
| `interrupt_before` / `interrupt_after` | Reserved before sending / already sent with ambiguous delivery. Both prevent reuse. |
| `timeout` / `http_error` / `provider_failure` | Failed delivery. Timeout also appears in the ambiguity count. |
| Malformed body | Invalid response, counted as a generation failure. |
| Missing or rejected assessment | Incomplete delivery, even with a parseable body. |
| Explicit unknown | Completed model uncertainty. Only an expected Unverified earns abstention credit. |
| Valid received assessment | Scored against independent ground truth even if there are no findings. |

`progress` and the per-case `request_state` distinguish these states. Failure and ambiguity counts can overlap. Never sum them to reconstruct attempts. A complete run needs usable assessments on every planned request. Arm-level end-to-end measures include unresolved planned cases. Direct comparisons use the common set of returned, parseable envelopes and show the paired population and differing request count. Each alias is flagged. An empty intersection produces no comparison. Partial metrics are descriptive. The shortlist is blocked for partial runs, screens, legacy bundles and scripted responses.

### Explicit import contract

Use `evaluation.mock(builds, manifest, plan=name)` and `evaluation.rescore(inventory, builds, manifest, data, plan=name)` for named plans. The original three-field bundle remains readable when the plan argument is omitted and all 120 records are present. It cannot serve as an import parent. The CLI uses bound bundles and defaults to full scoring.

`evaluation.import_completed(inventory, builds, manifest, target, previous, expected_sha256)` checks a previously trusted canonical `observations_sha256`, copies the parent into a new bundle and leaves its new response map empty. The target's `pending_requests` lists the difference. Import requires a complete, successfully validated earlier plan, including checks for rejected proposals and unbound judgments. No partial, failed or ambiguous source plan is automatically retried. Repeated keys, parent overrides, source type changes and stale identities fail closed. Registry, manifest, protocol, ordered plan, serialized bodies, model settings, source pins, prompts, schemas and evidence identities must agree. Version the protocol and approve new pins before any change. These hashes detect drift relative to trusted records. They cannot authenticate an untrusted author or prove the provider has remained unchanged.

The `audit` command exercises this import path with scripted data only. The returned `costs` separates reused, incremental and cumulative unique bodies. Forecasts use input proxies and maximum output. Reservations use wire bytes and maximum output. Reported tokens and bills remain null if incomplete. New authorizations and remaining external capacity are always zero. Historical transmissions are derived only from explicitly recorded outcomes. A scripted outcome never records a real attempt.

For simulated extensions pass `prior=completed_simulation` and an explicit incremental attempt limit to `Simulation`. The parent journal opens read-only. Its run counts, per-case counts, total transmissions and monetary reservations carry forward. The cumulative ceilings, per-run rule, sizes and rates must match. Set those ceilings for the whole simulation sequence initially. One exclusive sibling claim reserves a single successor path and pin. Resume requires that same parent chain and child limits. If interrupted during creation, a stranded claim fails closed. The simulation assumes trusted local storage. There is no live authorization mechanism or recovery transport.

## Scoring and decision rule

`observations.json` is keyed by full request SHA-256 with one response per unique body and the stable manifest digest. Each entry names its case and outcome. Use `received` plus raw JSON text, or explicit `timeout`, `provider_failure`, `http_error`, `skipped` or `missing` without text. Omit keys for work that has not run. Each supplied response repeats the request hash and case identity. Unknown IDs, drift and duplicate JSON keys fail closed. Optional telemetry includes HTTP status, input and output tokens, latency and decimal billed USD. A total is unavailable if any corresponding observation lacks that field. Keep local artifacts private. The summary refuses to overwrite differing observations.

The [requirements-v1 scorer](requirement-correctness.md) counts every criterion, including zero-finding reviews. The binary positive is Gap. True positives are detected defects, true negatives are correct approvals, false positives are erroneous gaps on Met and false negatives are approvals of known gaps. Decisive answers on an Unverified label are unsupported and counted separately.

- Accuracy is exact three-way matches divided by the whole criterion inventory. Appropriate abstentions match Unverified. Other explicit Unverified answers are unnecessary abstentions. A missing, rejected or failed assessment never earns abstention credit.
- Precision is TP/(TP+FP), resolved recall is TP/(TP+FN), and `resolved_f1` is 2TP/(2TP+FP+FN). Controlled `end_to_end_defect_f1` is 2TP/(2TP+FP+FN+unresolved known defects). The original scorer retains `f1` and `end_to_end_f1`. The latter also penalizes unsupported Gap responses on insufficient labels. A zero denominator produces JSON null and Markdown n/a. End-to-end recall is TP divided by all known gaps. Unresolved gaps equal known gaps minus TP and FN. Undefined ratios remain null.
- Provider delivery measures returned bodies per case, including invalid bodies. Usable responses require a valid envelope. Criterion delivery also requires an accepted answer or explicit unknown. A malformed envelope is a generation failure. A malformed proposal can instead cause a validation rejection or leave an assessment missing. Breakdowns stay separate. The common scorer's `attempted` field counts supplied observation records in scripted runs. External attempts are reported independently.
- Submitted reference validity covers evidence and counterevidence occurrences, including rejected proposals. The common scorer separately verifies accepted citations against repository, side, revision, path, line and exact text hash. Relevance measures annotated locations among valid references. Completeness requires a whole alternative for an audited decisive answer on a known label.
- Independent humans should adjudicate decisive answers blind to arm and expected label, reviewing the condition, before/after effects, cited lines and contradictory evidence. Resolve disagreements before ranking. Attach `supported`, `partial`, `contradicted` or `insufficient` to the exact assessment digest in the response's `judgments`. The digest binds dataset, case, verdict, provenance, reason, behavioral fields and citations. Report both coverage of judgments and fully supported fraction. With no judgment, support remains unknown even when citation validity is perfect.

`mock` uses five existing development scripts and explicit unknowns elsewhere. All eight arms produced 3 TP, 3 TN, 0 FP, 0 FN, 5 appropriate and 16 unnecessary abstentions. Thus 11/27 correct, 3/3 resolved recall and only 3/10 end-to-end recall. Seven known defects remained unresolved. Resolved F1 was 6/6 (100%) and end-to-end defect F1 was 6/13 (46.15%). Always Unverified had undefined resolved F1 and zero end-to-end defect F1. All 27 submitted references resolved, 20 were label-relevant and 6/6 audited sets were complete. None was independently judged. The supplement deliberately exercises abstention on all nine criteria. The Always Met control incorrectly approves 10 defects, Always Gap raises 12 false alarms, Always Unverified detects zero gaps and the label-only Oracle matches 27/27. These are harness checks. `mock.json` and `rescore.json` include per-criterion paired changes with shared-observation flags.

### Preregistered development shortlist

The following thresholds are design choices fixed before any new results. The function can return no candidate and cannot change production. Scripted answers are ineligible.

1. Require identical full development coverage for A and the candidate, 16 usable responses, 27 delivered assessments and independent adjudication for every decisive claim. Require at least one decisive claim. No partial screen can qualify.
2. Require strictly fewer incorrect approvals and at least as many detected gaps as A, with at least one detection. Allow no increase in false alarms, unnecessary abstentions or unresolved known defects. If A has no incorrect approvals, retain A under this rule.
3. Require zero rejected proposals, zero unsupported decisive claims on insufficient cases, zero contradicted judgments, nonempty and completely valid submitted and accepted citations, at least 80% fully supported judgments and 80% complete evidence sets. Support, completeness and citation relevance must each match or exceed A.
4. Prefer fewer incorrect approvals, more detections, fewer false positives, fewer unnecessary abstentions, fewer unresolved defects, then higher support, completeness and relevance in that order. Break remaining ties on lower reported total tokens, lower aggregate latency, fewer changes from A and finally alphabetical ID. Omit each telemetry tie-break if incomplete among eligible candidates.
5. Before any separately authorized held-out evaluation, freeze at most one candidate and A. Record repository commit, dataset and registry hashes, arm IDs, schema and prompt source versions, model, candidate adapter, budgets, stopping rules, scoring and adjudication protocol and signed-off development results. Lock this specification before preparing held-out inputs. Report that later comparison once, without revising the candidate on its results.

### Eligibility edge cases

The strict reduction in false negatives still applies. When A already has zero incorrect approvals, even recovering every unresolved defect cannot pass that gate. With nonzero false negatives, recovering unresolved defects alone is also insufficient if false negatives stay equal. A drop in false negatives caused by additional unnecessary abstentions or unresolved defects fails the safeguards. Equal correctness at lower token use is worth reporting as an efficiency observation but cannot qualify on its own. Missing independent behavioral judgments or any incomplete development population bar selection. Balanced can compare only A, B, E and F on development. Minimum is always descriptive. No candidate is an acceptable outcome.

## Historical regression, separate from synthetic cases

The local replay checks artifact and proposal pins, reconstructs the sent catalog and revalidates the checks. The archived HTTP 503 supplied no assessments. The archived HTTP 200 for A returned Met for AC1–AC4, no findings, 16/16 valid citations and only 3/4 correct. AC3 required eligible failed payments to retry. The unconditional rejection replaced the policy call, preventing a retry. The stored judgment contradicts the approval. The other three were partially supported. Defect recall was 0/1. The historical record reports 31,178 input tokens, 428 output tokens and 29,894.895 ms endpoint latency.

Only A has an observed answer. The original request SHA-256 is `1a46ae667cf48aec5445da84f1d5fff89a60d33822944902361c1f6820754354`. B, E and F reproduce earlier offline request fingerprints on that same catalog. The archive lacks text for 150 of 485 candidate coordinates. C, D, G and H cannot be faithfully reconstructed. No replacement text is synthesized.

## Offline PowerShell verification

Run from the repository root using the existing environments. No setup, credentials, services or downloads are required. The optional history command needs the original local archive. The local-token option needs the existing CPU environment and pinned tokenizer. Otherwise omit both options and use the normal environment for `summary`.

```powershell
$env:REVIEWIQ_TEST_POSTGRES = '0'
$env:REVIEWIQ_TEST_MODEL_CPU = '0'
$env:REVIEWIQ_TEST_MODEL_CUDA = '0'
$env:REVIEWIQ_DATA = Join-Path (Get-Location) 'test-results\phase3h5c6a-audit\test-data'
$env:EMBEDDING_MODEL_DIR = ''
$env:PYTHON_DOTENV_DISABLED = '1'
$py = '.\.venv\Scripts\python.exe'
$cpu = '.\.venv-embedding-cpu\Scripts\python.exe'
$root = 'test-results/phase3h5c6a-audit'
foreach ($plan in 'minimum','balanced','full') {
    & $cpu -B -m benchmark.controlled summary --plan $plan --local-tokens --history --out | Out-Null
    if ($LASTEXITCODE) { throw "Summary failed for $plan" }
    & $py -B -m benchmark.controlled rescore --plan $plan --out | Out-Null
    if ($LASTEXITCODE) { throw "Rescore failed for $plan" }
    $dir = Join-Path $root $plan
    $hash = (Get-FileHash "$dir/mock.json").Hash
    if ($hash -ne (Get-FileHash "$dir/rescore.json").Hash) { throw "Different rescore for $plan" }
    Write-Output "$plan $hash"
}
& $py -B -m benchmark.controlled audit --out
if ($LASTEXITCODE) {throw 'Import audit failed'}
& $py -B -m benchmark.controlled simulate --plan minimum --out
if ($LASTEXITCODE) {throw 'Zero authorization simulation failed'}
Get-Content -Raw "$root/audit.md"
```

The original `test-results/phase3h5c6a/` reports remain read-only. The audit writes `audit.md` and `audit.json` in the follow-up directory. Each plan has a separate subdirectory. To inspect an incomplete bound bundle, put a copy under the selected plan’s `partial/observations.json` and run `& $py -B -m benchmark.controlled rescore --plan minimum --partial --out` with the matching plan. This saves the partial report separately. For the two scripted interruption examples, run the following after generating the plan reports.

```powershell
@'
from pathlib import Path
from benchmark.correctness.suite import read
from benchmark.recovery import checkpoint
for name in ("minimum", "balanced"):
    folder = Path("test-results/phase3h5c6a-audit") / name
    data = read(folder / "observations.json")
    plan = read(folder / "plans.json")[name]
    pending, interrupted = plan["requests"][:2]
    data["responses"].pop(pending["request_sha256"])
    data["responses"][interrupted["request_sha256"]].update(outcome="interrupt_after", text=None)
    out = folder / "partial" / "observations.json"
    out.parent.mkdir(exist_ok=True)
    if out.exists():
        if read(out) != data:
            raise ValueError("Preserve different partial observations.")
    else:
        checkpoint(out, data)
'@ | .\.venv\Scripts\python.exe -B -
if ($LASTEXITCODE) { throw 'Checkpoint fixture failed' }
foreach ($plan in 'minimum','balanced') {
    .\.venv\Scripts\python.exe -B -m benchmark.controlled rescore --plan $plan --partial --out | Select-String 'planned unique|completed|pending|ambiguous|capacity'
    if ($LASTEXITCODE) { throw "Partial rescore failed for $plan" }
}
```

Use `--out` for Markdown and JSON under the ignored `test-results/phase3h5c6a-audit/` directory. `summary` also saves component JSON reports. The Phase 2 atomic checkpoint writer protects each individual file. Run `simulate --help` for the independent caps. Supply both `--input-rate` and `--output-rate` for optional estimates. `--max-usd` additionally requires both rates. No simulation argument can enable a provider.

The following runs the individual suites and complete discovery with loopback allowed for the local FastAPI test client. It then builds the four sample variants and checks the standalone renderer.

```powershell
$env:REVIEWIQ_TEST_POSTGRES = '0'
$env:REVIEWIQ_TEST_MODEL_CPU = '0'
$env:REVIEWIQ_TEST_MODEL_CUDA = '0'
$env:REVIEWIQ_DATA = Join-Path (Get-Location) 'test-results\phase3h5c6a-audit\test-data'
$env:EMBEDDING_MODEL_DIR = ''
$env:PYTHON_DOTENV_DISABLED = '1'
@'
import sys, unittest, faulthandler
def offline(event, args):
    if event in ('socket.sendto', 'socket.sendmsg'):
        raise AssertionError('Datagram blocked')
    if event == 'open' and str(args[0]).replace(chr(92), '/').split('/')[-1] == '.env':
        raise AssertionError('dotenv access blocked')
    if event in ('socket.connect', 'socket.getaddrinfo'):
        host = args[1][0] if event == 'socket.connect' else args[0]
        if host not in ('127.0.0.1', '::1', 'localhost'):
            raise AssertionError('External connection blocked')
sys.addaudithook(offline)
faulthandler.dump_traceback_later(120, exit=True)
names = ('controlled','allocation','preparation','compression','behavioral','persistent_review','evidence_policy','review_context','correctness','persistent_benchmark')
for name in names:
    print('Suite',name,flush=True)
    tests = unittest.TestLoader().discover('tests', pattern='test_'+name+'.py')
    result = unittest.TextTestRunner().run(tests)
    if not result.wasSuccessful():
        raise SystemExit(1)
print('Complete offline discovery',flush=True)
unittest.main(module=None,argv=['unittest','discover','-s','tests'])
'@ | .\.venv\Scripts\python.exe -B -
if ($LASTEXITCODE) { throw 'Regression failure' }
.\.venv\Scripts\python.exe -B make_demo.py test-results/phase3h5c6a-audit/demo.html
node tests/demo.test.cjs test-results/phase3h5c6a-audit/demo.html
git status --short --branch --untracked-files=all
git diff --check HEAD
```
