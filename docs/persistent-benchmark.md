# Phase 3G persistent retrieval benchmark

## Frozen design

Dataset `persistent-v1` has SHA-256 `68fa1ec31857892b06151565e0a9de324920184a5b77dbdb2e5b0e338ddfe67e` over LF-normalized sources, queries and labels joined with newlines. Labels and the following selection rule were frozen before running retrieval. Development uses parcel and stage. Library and ledger are held out. Each repository contributes nine queries including one with no target. Keep related revisions in the same split.

Use the Phase 3E baseline at five with depth 20, constant 60 and unit weights. Test one change at a time in this fixed order after the baseline. Double the lexical, semantic or dependency weight, reduce depth to 10, or set the constant to 10. Select once by highest arithmetic mean of development macro recall, nDCG and MRR at five on unseeded queries with evidence. Break exact ties by the listed order. Carry the selection unchanged into the held-out comparison alongside the six baseline arms. Never select from held-out scores.

Run all arms with the same explicit line budget of 80 target, 512 maximum and 36 overlap tokens to exercise overlaps in short files. Evaluate top ten prefixes at 1, 3, 5 and 10. Time separate calls at five after warm-up. Supply the same predeclared PR entry path to both seeded arms for every query in a repository. It is added in the synthetic initial commit and modified by the subsequent PR. Its selection is independent of labels and query text.

## Data and labels

[Sources](../benchmark/persistent/sources.json) contain original synthetic excerpts, stable numeric repository IDs, full synthetic Git SHAs, a base manifest and a delta. A null value deletes a file. These are small review scenarios and have no build requirement. [Queries](../benchmark/persistent/queries.json) identify the repository and revision. [Labels](../benchmark/persistent/labels.json) independently specify the expected numeric identity, SHA and tuples of path, inclusive one-based start, end and grade. Search receives only the query, scope and optional seed. No label is a search filter.

| Split | Repository | Example evidence | Files per revision |
| --- | --- | --- | ---: |
| Development | parcel, Python | Van load limits, waiting list, hold veto | 11 |
| Development | stage, TypeScript | Seat reservations, entry checks, retired stub | 17 |
| Held out | library, C# | Lending rules, renewal callers, fees | 12 |
| Held out | ledger, JavaScript | Money units, voids, historical cash rounding | 20 |

The 32 positive queries have 39 direct and 12 supporting targets. Direct evidence (grade 2) implements the requested rule or answers the specific question. Supporting evidence (1) supplies related definitions, caller context or data flow. Other chunks (0) include unrelated similar identifiers, misleading comments and irrelevant matches. Four negative controls ask about missing functionality or removed code. Labels reflect one author's reading. Related queries share a split but can share evidence within it. Neither query independence nor label completeness is assured. Language, repository and topic vary together.

Holding out entire repositories also changes the language distribution. Development has nine Python and nine TypeScript queries. Evaluation has nine C# and nine JavaScript queries. No language occurs in both splits. The evaluation tests transfer across repositories, topics and languages together. Differences between splits cannot isolate a language effect or measure transfer to a new repository in the same language.

## Scoring

A hit must contain the complete labeled range in a single chunk at exactly the labeled path, repository and SHA. Partial fragments cannot combine. A target is identified by its inclusive line range within that scope. The frozen labels happen to have at most one range per path per query. The scorer also handles distinct ranges on a single path and rejects repeated labels for exactly the same range.

* Precision@K counts distinct relevant chunks in the first K slots and divides by K, including unfilled slots. A chunk covering multiple targets contributes one. Different overlapping chunks can each be relevant. An exact repeat of a chunk's coordinates consumes a slot without adding credit. Thus the numerator is at most K.
* Recall@K divides the number of distinct targets covered by all targets for that query. A chunk may discover multiple targets. Overlaps can only improve recall by covering a previously unseen target. Hit rate averages the indicator of any discovery.
* MRR@K averages the reciprocal of the first matching rank within K. For nDCG@K, assign each rank the highest grade among newly covered targets, or zero if there are none. Mark all covered targets as seen. DCG sums `(2^grade - 1) / log2(rank + 1)` over these ranks. IDCG uses the same gain and discount on the K highest unique target grades in descending order, retaining ties for distinct targets. Each positive rank consumes at least one distinct target of that grade. This bounds nDCG between zero and one. The ideal assumes each target can be discovered separately and can be unattainable when several always share a chunk.
* Average each metric equally over positive queries. An empty positive ranking scores zero throughout. With no positive queries the macro metrics are null. Negative controls are excluded from these averages. Report how many controls returned anything and the number of irrelevant chunks. Scores from cosine or RRF are ranking signals and provide no criterion probabilities.
* Single-branch arms use Phase 3E with other weights set to zero. The semantic arm must agree with standalone Phase 3D on ordered coordinates and cosine values within 0.000001. Seeded arms receive extra PR information, so inspect their unseeded counterparts separately. All arms share the same stored snapshots and pinned CPU identity. Phase 2 used request-local windows and a different corpus. Its [live verdict results](phase-2-benchmark.md) answer a separate question.

## Measurement protocol

The runner sets up a fresh random Compose project on loopback with temporary database credentials, applies existing migrations and retains the isolated volume on teardown. It never loads project database settings. A single CPU provider verifies the local graph and tokenizer and encodes a warm-up string before snapshot preparation. Each quality call also warms that path. The timed calls rotate arm order and must reproduce the corresponding prefix. Durations use wall time. The database component includes a connection, readiness checks, lookup, source verification, corpus loading and cosine scan where enabled. Python ranking includes branch scoring, sorting and RRF. The total covers the retrieval API call. Token counting, extra parity calls, fixture setup and scoring are outside it. Count UTF-8 bytes and sum Jina tokenizer lengths with special tokens for each returned chunk, including duplicates. These estimates omit prompt wrappers and say nothing about Gemini billing.

The paired indexing trial uses fresh replica IDs, the same SHA and identical target files. Both replicas have a sealed base. Only incremental receives its SHA. Alternate order each repeat. Warm means the existing provider. Cold means a fresh uninitialized provider per target, with imports and OS caches potentially warm. Batch size is eight. Each run checks both stored manifests after the write, including additions and deletions, compares all target chunk texts and coordinates, and checks every vector component and every cosine score for one fixed probe per target within absolute 0.00001. It repeats the target with a warm provider and requires complete existing coverage with zero generated inputs or inference calls. Reuse divides copied baseline and within-target values by target chunks. Storage time is the writer's residual after initialization, planning and inference. It includes validation, DB reads and writes. The target timings exclude base creation, probe and repeat.

All p95 values use nearest rank. Small samples make p95 unstable, especially for three indexing repeats where it is the maximum.

## Observed CPU run

One Windows 11 run used a Core i7-12700H with 20 logical CPUs, Python 3.12.10, Docker Engine 29.10.2, PostgreSQL 16.16 and pgvector 1.0.0. The [pinned Jina CPU provider](local-embeddings.md) used 768 dimensions, ONNX Runtime 1.32.0, NumPy 2.5.5 and tokenizers 1.0.0. First model initialization took 2,538.46 ms (one observation). All 36 semantic-only comparisons passed. Corpus counts for parcel, stage, library and ledger were 12, 17, 13 and 21 chunks respectively at both revisions. Total source per snapshot ranged from 1,272 to 1,823 bytes.

### Development selection

Each row covers the same 16 positive development queries. All six variants had 0.906 recall, 0.287 precision and 0.938 hit rate at five. The following table shows rounded values. Selection used unrounded metrics.

| Unseeded hybrid | MRR@5 | nDCG@5 | Selection mean |
| --- | ---: | ---: | ---: |
| Default | .771 | .787 | .821422 |
| Double lexical | .771 | .789 | .822036 |
| Double semantic | .760 | .778 | .814910 |
| Double dependency | .771 | .781 | .819459 |
| Depth 10 | .771 | .787 | .821422 |
| Constant 10 | .771 | .787 | .821422 |

Double lexical advanced by less than .001 on the selection mean. Its held-out recall@3 fell below the default, with no gain in recall@5. Production settings remain unchanged.

### Held-out retrieval

There were 16 positive queries with 25 source targets and two negative controls. Precision, hit rate, MRR and nDCG below are at five. The last column counts irrelevant chunks across both controls at five. The generated summaries include every metric at all four cutoffs, both splits, per-query results and timing by repository.

| Arm | Recall@1 | @3 | @5 | @10 | Precision | Hit rate | MRR | nDCG | Irrelevant |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| BM25 | .354 | .594 | .719 | .719 | .2375 | .750 | .557 | .586 | 3 |
| Semantic | .573 | .823 | .938 | 1 | .3000 | 1 | .846 | .818 | 10 |
| Dependency | .229 | .375 | .375 | .375 | .1375 | .375 | .344 | .352 | 0 |
| Hybrid | .448 | .906 | .938 | 1 | .3000 | 1 | .771 | .797 | 10 |
| Dependency with seed | .229 | .448 | .469 | .469 | .1750 | .562 | .469 | .426 | 3 |
| Hybrid with seed | .448 | .906 | .938 | 1 | .3000 | 1 | .760 | .776 | 10 |
| Selected double lexical | .448 | .844 | .938 | 1 | .3000 | 1 | .766 | .793 | 10 |

The audit rescored the original rankings offline with `distinct-chunk-precision-v2`. Earlier reports used unique target discoveries as the precision numerator. On `library-8` two distinct chunks covered the same target for every arm by rank three. At five this gives 2/5 precision and 1/1 recall, with graded gain only for the first match. Across 16 positive held-out queries, every arm's precision rose by 1/(16 × K) at K = 3, 5 and 10. Precision at one, all development metrics, all other held-out metrics and the configuration selection stayed unchanged.

* On `library-2` every arm found both callers and the supporting rule by five. Unseeded dependency returned only those three chunks. It had zero recall on the paraphrase `ledger-9`, where semantic and hybrid both found packing and cancellation logic. BM25 returned nothing for that query.
* On `library-7` BM25 returned just the misleading poster comment. Semantic put the fee calculation first, default hybrid second and seeded hybrid third. For `library-8` both overlapping results cover the same method, so the second earns zero gain.
* On `ledger-2` the seed moved the currency comparison ahead of the misleading memo in hybrid, but the actual checkout rejection still missed the first five. On `ledger-7` no arm returned deleted source. Semantic and hybrid nevertheless returned five unrelated results each. BM25 returned three and unseeded dependency returned none.
* Semantic ranked evidence earlier on average. Hybrid covered more targets at three. Going from five to ten filled the remaining gaps for both but diluted precision. Seeded dependency raised recall while adding irrelevant results. Seeded hybrid's development recall gain (.906 to .969) did not repeat on the held-out repositories.

### Held-out cost

Each timing cell is median/p95 in ms across 54 warm calls (18 queries times three). Size pairs are median/p95 over the 18 contexts, including empty ones.

| Arm | Encode | PostgreSQL path | Python incl. RRF | End to end | Jina tokens | UTF-8 bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| BM25 | — | 41.98/58.66 | 1.44/1.86 | 43.54/60.44 | 86.5/237 | 283.5/795 |
| Semantic | 19.28/26.23 | 46.79/65.52 | .14/.21 | 66.14/98.48 | 211/263 | 710/964 |
| Dependency | — | 42.71/85.52 | .84/1.20 | 43.47/86.26 | 0/148 | 0/595 |
| Hybrid | 19.51/28.42 | 46.70/67.82 | 2.11/2.79 | 68.68/99.47 | 211/250 | 727.5/896 |
| Dependency with seed | — | 42.03/68.54 | .78/1.20 | 42.89/69.73 | 67/187 | 215/731 |
| Hybrid with seed | 19.49/22.42 | 46.17/57.63 | 2.06/2.76 | 67.37/81.37 | 211/266 | 727.5/896 |
| Selected double lexical | 19.30/22.93 | 47.08/89.35 | 2.01/2.79 | 67.83/113.48 | 211/250 | 727.5/896 |

Default hybrid took 68.92/83.30 ms over library and 67.85/103.22 ms over ledger (27 calls each). These small, different query mixes cannot establish a scaling curve. The reader verifies the whole corpus. The reported timings do not measure production throughput, concurrency, remote database overhead or LLM latency.

### Target indexing

Parcel modified one of 11 files. Ledger modified six, added one and removed one, changing eight of 21 paths in the union. Each cell with a pair gives median/p95 ms across three trials. Reuse counts are all from the base. New counts are distinct embedding inputs. Initialization below 0.005 ms rounds to zero.

| Condition | Reused / chunks | New | Calls | Init | Planning | Encoding | Storage and validation | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Parcel warm full | 0/12 | 12 | 2 | 0/0 | .85/1.07 | 456.92/471.79 | 248.92/254.17 | 706.69/726.81 |
| Parcel warm incremental | 11/12 | 1 | 1 | 0/0 | .17/.21 | 42.04/42.63 | 281.73/308.36 | 324.51/349.42 |
| Parcel cold full | 0/12 | 12 | 2 | 2376.38/3009.09 | 1.21/1.26 | 626.77/630.45 | 219.03/255.65 | 3214.29/3896.45 |
| Parcel cold incremental | 11/12 | 1 | 1 | 2399.39/2589.06 | .71/.74 | 186.51/329.86 | 304.80/317.80 | 2933.53/3081.11 |
| Ledger warm full | 0/21 | 21 | 3 | 0/0 | .53/.74 | 650.60/812.92 | 359.27/514.99 | 1010.40/1328.65 |
| Ledger warm incremental | 14/21 | 7 | 1 | 0/0 | .24/.27 | 275.28/310.45 | 390.49/419.81 | 678.10/696.27 |
| Ledger cold full | 0/21 | 21 | 3 | 2334.46/2343.53 | 1.43/1.43 | 797.51/876.05 | 296.76/324.49 | 3430.17/3476.31 |
| Ledger cold incremental | 14/21 | 7 | 1 | 2392.25/2392.70 | .93/.98 | 402.93/440.29 | 323.68/324.87 | 3091.49/3121.43 |

All 12 pairs agreed on source, boundaries and probe results. Largest observed vector component and cosine differences were both zero. All 24 completed targets repeated with zero inference calls. Reuse was 91.7% and 66.7%. Warm encoding savings outweighed extra storage and validation work here. Cold model initialization dominated even with reuse.

## Reproduce and verify

For the audit, use the existing observations from the repository root in PowerShell. The following offline command produced the corrected summaries. Use a fresh output name on each subsequent run. The original reports remain available for comparison.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.persistent --rescore benchmark-results/phase3g/observations.json --out benchmark-results/phase3g-audit
~~~

To collect fresh observations separately, use Docker Desktop, the existing [CPU environment](local-embeddings.md) and the pinned files already present. No provider keys or development database are needed. Use fresh output names throughout. The byte comparison assumes both summaries were generated using the same scorer version.

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_KB_MODEL_DIR=(Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m benchmark.persistent --tune --indexing --repeats 3 --out benchmark-results/phase3g
.\.venv\Scripts\python.exe -B -m benchmark.persistent --rescore benchmark-results/phase3g/observations.json --out benchmark-results/phase3g-replay
.\.venv\Scripts\python.exe -B -c "from pathlib import Path;root=Path('benchmark-results');assert all((root/'phase3g'/p).read_bytes()==(root/'phase3g-replay'/p).read_bytes() for p in ('summary.json','summary.md'));print('Replay identical')"
~~~

`observations.json` stores ordered coordinates, scores, timing samples, model and configuration metadata and indexing trials. `summary.json` and `summary.md` contain rescored results. All are under ignored `benchmark-results/`. Rescore only trusted observations. The scorer checks the dataset fingerprint and experiment settings. It does not authenticate observations. Replaying needs neither Docker nor the model.

To run just one fixed arm on development, use the following example.

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_KB_MODEL_DIR=(Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m benchmark.persistent --strategy hybrid-seeded --config constant10 --split dev --top-k 3 --repeats 2 --out benchmark-results/dev-example
~~~

Choose `bm25`, `semantic`, `dependency`, `hybrid`, `dependency-seeded`, `hybrid-seeded` or `all`. Fixed hybrid presets are `default`, `lexical2`, `semantic2`, `dependency2`, `depth10`, `constant10`. Split options are `dev`, `heldout` and `all`. Both timed K and repeats accept 1–10. Quality always uses top-ten prefixes and additionally includes the timed cutoff. Tuning requires all arms, both splits and default K. Indexing is an independent opt-in comparison using the two defined workloads.

### Regression commands

Run the offline checks before enabling integration flags. Tests use temporary storage. Each integration fixture keeps its own Docker volume.

The commands below assume the pinned image is already local. Standard CPU integration excludes the four tests in `test_persistent_benchmark_integration.py`. Their shared setup runs a held-out benchmark and requires a separate `REVIEWIQ_TEST_ALL_SPLITS=1` opt-in in addition to both integration flags. Keep it off for release regression. The flag does not control the standalone benchmark CLI.

~~~powershell
$env:REVIEWIQ_TEST_ALL_SPLITS='0'
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_persistent_benchmark.py' -v
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='0'
$env:REVIEWIQ_DATA=Join-Path $env:TEMP ([guid]::NewGuid().ToString())
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
.\.venv\Scripts\python.exe -B -c "from tempfile import TemporaryDirectory; from pathlib import Path; from subprocess import run; from make_demo import build; t = TemporaryDirectory(); p = Path(t.name) / 'ReviewIQ-Demo.html'; build(p); run(['node', 'tests/demo.test.cjs', str(p)], check=True); t.cleanup()"
.\.venv\Scripts\python.exe -B -m benchmark.run --mode offline --out benchmark-results/phase3g-compat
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
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='1'
$env:REVIEWIQ_TEST_MODEL_CPU='1'
$env:REVIEWIQ_TEST_MODEL_CUDA='0'
$env:REVIEWIQ_KB_MODEL_DIR=(Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*integration.py' -v
~~~

The correctness audit passed 141 offline tests, including 13 focused benchmark tests, with 40 integration cases disabled. The Node renderer passed. Two offline replays produced byte-identical corrected summaries. The audit reused saved observations without running inference or PostgreSQL.

The original Phase 3G run passed 137 offline tests and 39 opt-in integration tests with one intentional CUDA skip. PostgreSQL and pgvector were real, with both deterministic synthetic vector cases and real Jina CPU cases. GitHub acquisition was mocked. The dashboard did not change. The Phase 2 suite fingerprint remains `d1b68531854aaab022d9fd2bb530adbe6a1ac0856c1bf683ed51ef8ea600ffaf`.

## Next experiments and live evaluation boundary

Prioritize abstention on missing evidence, separately scored direct evidence, and downweighting comment-only matches in a future evaluation. Test overlap suppression under a fixed context budget. Profile database connection and materialization costs before optimizing fusion. Add independently labeled repositories and new holdouts before revisiting weights. These are proposals only.

A later live comparison needs explicit authorization to transmit the review inputs and a separate request budget. Freeze permission-cleared PRs, base and head SHAs, ticket criteria, diffs, model version, generation settings, prompt, schema and validator. Independently label each criterion met, gap or unknown with acceptable source locations and defect IDs before any calls. Use identical input pairs, deterministic ordering and equal context budgets including separators. Record truncation. For example, propose 12 reviews with two arms, one generation each and at most four retries shared across both arms, for a ceiling of 28 attempts. Reserve attempts before dispatch and stop at the authorized limit. No attempts are authorized here.

Report paired completion and failures, classification accuracy, defect precision, recall and F1, unknown rate, reference validity and actual provider usage separately from retrieval. Require the correct criterion and location for a defect match. Keep failed and refused cases visible. This phase made no live provider calls and measured no verdict accuracy or Gemini usage.
