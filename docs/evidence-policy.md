# Evidence availability and assessment eligibility

The [persistent assembler](review-context.md) verifies changed lines before looking for supporting code. A successful search answers which chunks ranked highest within the pinned scope. Reviewers still need to decide whether those lines demonstrate the behavior described by a criterion.

## Local Python API

Use the existing indexed snapshots, CPU provider and `PullRequest` described in the assembler guide. Pass a fresh dictionary for each review. No model generation is involved.

~~~python
from reviewiq import engine
from reviewiq.review_context import assemble, Retrieval

diagnostics = {}
ctx = assemble(pr, config, provider, retrieval=Retrieval(strategy="semantic", top_k=5),
               diagnostics=diagnostics)
checks, findings, rejected = engine.validate_persistent(
    ctx, scripted_assessments, diagnostics=diagnostics, on_incomplete="unknown"
)
for info, outcome in zip(diagnostics["availability"]["criteria"], diagnostics["outcomes"]):
    print(info["criterion"], info["scope"], info["head"]["status"], outcome["origin"])
~~~

`assemble` exposes the same availability information at `ctx.report["availability"]` and through the optional dictionary. On a snapshot, database or verification failure, inspect that dictionary after catching `KnowledgeError` or `DatabaseUnavailable`. The exception still propagates and there is no trusted context to validate. Request schema and argument errors should be corrected by the caller.

The validator uses the in-memory context, its frozen mandatory coverage flag and its issued catalog. Keep the full report local because it contains plaintext code. The availability projection omits ticket text, source lines, branch matches, raw errors and model responses. Affected paths, coordinates and revision identifiers can still be sensitive. Never use a saved diagnostic or client-supplied catalog as authority for a new review. Existing saved reviews need no conversion. Missing historical diagnostics indicate unrecorded coverage.

## Eligibility decision table

| Condition | May Met or Gap pass? | Behavior |
| --- | --- | --- |
| Missing or unsealed snapshot, conflicting source, invalid patch or repository identity | No | Stop assembly. Record incomplete scope and available coordinates. |
| A mandatory hunk exceeds a limit or a changed path is absent from the diff | No, for all criteria | The default validator raises. With `on_incomplete="unknown"` it rejects definitive attempts and returns Unknown. No partial PR is marked complete. |
| Optional neighborhood or hit lines truncated, no matches, missing embeddings, or unavailable supporting search | Yes, with sufficient verified citations | Show degraded coverage. Retain the changed lines and every other usable citation. No strategy substitution. |
| Successful search, including high, zero or negative scores | Only with a valid assessment and citations | Candidate presence or absence makes no decision. |
| Missing, repeated, foreign, invalid or exclusively historical citations | No | Reject the entry, record the reason and use Unknown if no valid assessment remains. |
| Complete changes and valid citations including at least one proposed line | Yes | Accept a structurally valid Met or Gap. Evaluate finding placement separately. |
| Explicit Unknown with empty evidence and no finding | No definitive verdict requested | Keep the model's reason and record `model_unknown`. |
| Missing or rejected assessment | No | Return the existing manual-check Unknown with origin `missing` or `rejected`. |

Mandatory coverage applies to the whole supplied diff. There is no reliable criterion-to-hunk ownership map. A missed hunk therefore blocks every definitive assessment. A pure deletion can have complete mandatory coverage with only historical evidence. It cannot establish current behavior by itself. Additional verified proposed lines may clarify what remains.

For **Met**, cite proposed code implementing the requirement, such as a head guard requiring a positive quantity. For **Gap**, cite a concrete violation or a demonstrated omission. A deleted retry call plus its unconditional rejection replacement demonstrates the change. A search for retries returning zero hits cannot demonstrate a missing implementation. For **Unknown**, explain what cannot be determined and supply no evidence or finding.

Validation checks the existing schema and reason, reference membership, review identity, repository, side, revision, source role and duplicate citations. An inline finding still needs an eligible cited addition. An unusable anchor can leave a supported Gap in the summary. A model or human must judge relevance, logical support, interactions with other code and whether a claimed omission is demonstrated. Even an unrelated valid head citation can pass these structural checks.

## Reading diagnostics

* `scope` is `incomplete` when mandatory coverage cannot be established. Otherwise a failed, empty, truncated or uncitable search, missing head evidence, input limitation or truncated neighborhood gives `degraded`. The remaining cases are `complete`. The overall scope includes every criterion. The existing assembly flags remain available with their previous meanings.
* Overall `mandatory_selected` and `mandatory_omitted_by_budget` count changed rows, including blank rows. `affected` records excluded hunk numbers, limits and (side, path, line) tuples, unrepresented paths or available failure locations. A failed assembly has no issued lines. Detailed byte use and exclusions remain in `report["budget"]`.
* Each one-based `criterion` includes the requested `strategy`, `top_k`, `seeded`, `mandatory_complete`, `scope`, `reason_codes`, `base` and `head`. The counts `verified_base` and `verified_head` describe the shared catalog of distinct citable lines. Any criterion may legitimately use the same verified line. These counts cannot establish criterion-specific relevance.
* Per side, `candidate_count` counts returned top-K hits. `selected_candidates` counts hits with a citable line. `selected_evidence` counts distinct citable references across those hits, including reused changes and surrounding lines. `reused_lines` counts visits to already selected coordinates. `omitted_lines` and `exclusions` count omitted line visits by limit. Overlapping chunks may revisit a line. Adding side or criterion counts can double-count shared evidence.
* `scores` records rank and raw score, plus numeric lexical, semantic and dependency scores when present. Semantic uses cosine similarity, BM25 uses lexical score and hybrid uses reciprocal rank fusion. These have different scales. None measures satisfaction, defect probability or model correctness. A future rejection threshold needs calibration and evaluation on independent labeled data.
* Validation adds `outcomes` keyed by one-based criterion in list order. Each row contains final `status`, `origin` and sorted `rejection_codes`. These codes survive the existing cap on detailed rejection records. A malformed or duplicate entry can produce a rejection even if another entry survives. The engine still counts rejected entries separately from rejected criteria.

### Reason codes

| Stage | Codes and interpretation |
| --- | --- |
| Mandatory | `MANDATORY_COMPLETE`, `MANDATORY_INCOMPLETE`, `UNREPRESENTED_CHANGES`, `INVALID_DIFF`, `INVALID_PROVENANCE`, `SNAPSHOT_UNAVAILABLE`, `DATABASE_UNAVAILABLE` |
| Catalog | `HEAD_AVAILABLE`, `HISTORICAL_ONLY`, `NO_CITABLE_EVIDENCE` describe the issued lines. `HISTORICAL_ONLY` in a rejection describes only the citations submitted. |
| Budget and inputs | `BUDGET_EXHAUSTED`, `SURROUNDING_TRUNCATED`, `INPUT_LIMITATIONS`. Check affected rows and exclusion counters for detail. |
| Search | `ok` gives `CANDIDATES_UNASSESSED` and either `SUPPORT_AVAILABLE` or `NO_CITABLE_SUPPORT`. `empty` gives `NO_MATCHES`. Skipped searches give `SUPPORT_NOT_RUN`. |
| Failed supporting search | `SUPPORT_UNAVAILABLE` with `PROVIDER_UNAVAILABLE`, `ENCODING_FAILED`, `DATABASE_UNAVAILABLE`, `MODEL_INCOMPATIBLE`, `INCOMPLETE_COVERAGE` or `RETRIEVAL_UNAVAILABLE`. The lower-case side status identifies the failure. |
| Conflicting returned evidence | An `invalid_provenance` search stops assembly. Earlier successful candidates carry `SUPPORT_DISCARDED` with their ranks and zero issued references. Later searches remain `not_run`. |
| Validation | `MANDATORY_INCOMPLETE`, `MISSING_EVIDENCE`, `HISTORICAL_ONLY`, `INVALID_EVIDENCE_ID`, `DUPLICATE_EVIDENCE_ID`, `SOURCE_MISMATCH`, `REVISION_MISMATCH`, `INVALID_SOURCE_ROLE`, plus existing schema, duplicate criterion, unexpected evidence and finding codes. |

## Observed synthetic CPU run

A fresh isolated PostgreSQL project held three Python files per revision. The pinned Jina CPU provider embedded the code and queries. The two strategies used K = 2. Hybrid used the changed-file seed. AC1 requires strictly positive quantities, AC2 requires policy-approved retries and AC3 asks for a monthly lunar tide chart PDF. The repository has no chart or PDF implementation.

| Strategy | AC | Side | Candidates in rank order with raw score | Reused line visits |
| --- | --- | --- | --- | ---: |
| semantic | 1 | base | limits.py 0.584936, policy.py 0.087279 | 4 |
| semantic | 1 | head | limits.py 0.560997, policy.py 0.087279 | 4 |
| semantic | 2 | base | policy.py 0.576530, gate.py 0.554209 | 2 |
| semantic | 2 | head | policy.py 0.576530, gate.py 0.564731 | 2 |
| semantic | 3 | base | limits.py 0.002742, policy.py -0.090019 | 4 |
| semantic | 3 | head | limits.py 0.013861, policy.py -0.090019 | 4 |
| hybrid | 1 | base | limits.py 0.016393, policy.py 0.016129 | 2 |
| hybrid | 1 | head | limits.py 0.016393, policy.py 0.016129 | 2 |
| hybrid | 2 | base | gate.py 0.048652, policy.py 0.032787 | 4 |
| hybrid | 2 | head | gate.py 0.048652, policy.py 0.032787 | 4 |
| hybrid | 3 | base | limits.py 0.016393, policy.py 0.016129 | 4 |
| hybrid | 3 | head | limits.py 0.016393, policy.py 0.016129 | 4 |

All searches reported `ok`, two selected candidates, four distinct citable lines and zero omitted lines. Both assemblies had `complete` structural scope with `MANDATORY_COMPLETE`, `HEAD_AVAILABLE`, `CANDIDATES_UNASSESSED` and `SUPPORT_AVAILABLE`. Each catalog had six base and six head references. The four mandatory rows covered both sides of line 2 in limits.py and gate.py. Both strategies used 303 bytes including LF charges, with 95 changed, 98 surrounding and 55 supporting per side. The local line-by-line estimate was 99 tokens.

With no supplied assessments, all three checks remained Unknown. For both strategies the scripted responses yielded Met for AC1, an inline Gap at gate.py line 2 for AC2 and explicit Unknown for AC3. The proposed retry function returned false unconditionally after removal of the policy call. In the separate offline regression the retriever returned only the policy file, and all five mandatory changed rows remained available. No Gemini request or reasoning evaluation was performed.

## Verification commands

Run from the repository root in PowerShell. Use the existing virtual environments and model files. The integration fixture creates random isolated Compose projects and retains their volumes. Phase 3G replay needs the original ignored observations and audited summaries. Choose fresh output directories for repeat runs and update the comparison paths to match.

### Offline checks and standalone renderer

~~~powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_evidence_policy.py' -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_review_context.py' -v
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='0'
$env:REVIEWIQ_DATA=Join-Path $env:TEMP ([guid]::NewGuid().ToString())
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -B -c "from tempfile import TemporaryDirectory; from pathlib import Path; from subprocess import run; from make_demo import build; t = TemporaryDirectory(); p = Path(t.name) / 'ReviewIQ-Demo.html'; build(p); run(['node', 'tests/demo.test.cjs', str(p)], check=True); t.cleanup()"
~~~

### Isolated CPU and PostgreSQL

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='1'
$env:REVIEWIQ_TEST_MODEL_CPU='1'
$env:REVIEWIQ_TEST_MODEL_CUDA='0'
$env:REVIEWIQ_KB_MODEL_DIR=(Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_evidence_policy_integration.py' -v
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*integration.py' -v
# Recheck the two context modules after a policy change.
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*integration.py' -k test_review_context_integration -k test_evidence_policy_integration -v
~~~

### Offline compatibility and replay

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.run --mode offline --out benchmark-results/phase3h3-compat
.\.venv\Scripts\python.exe -B -c "from pathlib import Path; import json; d=json.loads(Path('benchmark-results/phase3h3-compat/offline.json').read_text()); print(d['suite_sha256'], {k:a['metrics'] for k,a in d['arms'].items()}); assert d['suite_sha256']=='d1b68531854aaab022d9fd2bb530adbe6a1ac0856c1bf683ed51ef8ea600ffaf'"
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
.\.venv\Scripts\python.exe -B -m benchmark.persistent --rescore benchmark-results/phase3g/observations.json --out benchmark-results/phase3h3-replay
.\.venv\Scripts\python.exe -B -c "from pathlib import Path;root=Path('benchmark-results');assert all((root/'phase3g-audit'/p).read_bytes()==(root/'phase3h3-replay'/p).read_bytes() for p in ('summary.json','summary.md'));print('Replay identical')"
~~~
