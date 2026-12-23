# Phase 2 benchmark checkpoint

Gemini completed both retrieval arms on the same 12 synthetic C#, Python and JavaScript scenarios. Each arm scored 20 criteria against independently stored labels, including four known defects, 14 met requirements and two requirements with insufficient information. The figures below come from saved live observations rescored offline.

| Paired result | Legacy BM25 | Dependency-aware-v1 |
| --- | ---: | ---: |
| Completed scenarios | 12/12 | 12/12 |
| Correct requirement verdicts | 17/20 (85%) | 15/20 (75%) |
| Matched / unmatched / missed findings | 4 / 1 / 0 | 4 / 4 / 0 |
| Defect precision | 4/5 (80%) | 4/8 (50%) |
| Defect recall | 4/4 (100%) | 4/4 (100%) |
| F1 | 88.9% | 66.7% |
| False positives on criteria labeled met | 0/14 (0%) | 3/14 (21.4%) |
| Missed known defects | 0/4 | 0/4 |
| Final unknown verdicts | 3/20 (15%) | 2/20 (10%) |
| Explicit unknown / rejected criterion / missing | 2 / 1 / 0 | 2 / 0 / 0 |
| Supported assessments / received | 17/20 | 18/20 |
| Issued IDs / submitted evidence references | 36/36 | 28/28 |
| Labeled source locations retrieved at five | 14/14 | 14/14 |
| Reported input / output / total tokens | 6,618 / 2,681 / 9,299 | 6,735 / 2,385 / 9,120 |

A finding is a true positive when it matches the known defect's criterion and a labeled proposed source location. Every other finding lowers precision. Each arm raised one finding on a criterion labeled unknown. Those findings count against precision. The criterion-level false positive rate uses only the 14 requirements labeled met. The dependency-aware arm also raised three findings on those requirements.

## Recovery and offline verification

The original full run had 22 successful case/strategy pairs. The recovered checkpoint preserves those 22 rows in full. Exactly two dependency-aware pairs gained an observation. Each retains its original `HTTPStatusError` row in history. The original HTTP status and original attempt telemetry were unavailable.

| Recovered pair | First recovery attempt | Second recovery attempt |
| --- | --- | --- |
| case-09, dependency-aware-v1 | HTTP 503 | HTTP 200 after automatic retry |
| case-10, dependency-aware-v1 | HTTP 200 | — |

Recovery used three of six authorized attempts. The policy allowed three attempts per operation, eight seconds maximum backoff and a 45-second operation timeout. The final scorer consumed 24 distinct active observations, one for each pair. Historical failures and the separate pilot contribute no additional verdicts. Reported token totals cover 12 usage reports per arm. Usage for failed attempts is unavailable.

| Reproduction parameter | Verified value |
| --- | --- |
| Model and prompt | `gemini-3.5-flash-lite`, `review-v4` |
| Local embeddings / generation output ceiling | Off / 2,048 tokens per attempt |
| Suite SHA-256 (inputs and labels) | `d1b68531854aaab022d9fd2bb530adbe6a1ac0856c1bf683ed51ef8ea600ffaf` |
| Stable prompt and schema manifest SHA-256 | `2179af71bf8271ad9f375a292ba822d63c4c945eccfff2067b94706fdd55ddc5` |

Offline verification reproduced the saved rescored JSON, including the paired metrics. The current fixtures, retrieved ranges and input estimates agreed with both checkpoints. The recovered manifest also matched a fresh digest of the prompts and schemas rendered with a fixed catalog scope. The original Phase 2F file predates that digest.

Keep observation files local. With the recovered checkpoint available, repeat the score check from the repository root.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.rescore benchmark-results/full-recovered/live.json --out benchmark-results/verify
~~~

These results measure one observation per arm on each short scenario. Both retrievers covered every labeled location. That leaves little room to measure retrieval differences. A valid evidence ID identifies a supplied source line. Human review is still needed to decide whether that line supports the model's conclusion.
