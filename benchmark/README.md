# ReviewIQ evaluation suite

Run these PowerShell commands from the repository root with the existing virtual environment.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.run --mode offline --out benchmark-results
.\.venv\Scripts\python.exe -B -m benchmark.run --mode mock --out benchmark-results
~~~

Offline mode measures retrieval on pinned synthetic snapshots. Mock mode scripts an explicit unknown for each criterion and exercises the validator. Each mode writes separate JSON and Markdown files. Cases run in stable ID order. The suite fingerprint covers inputs and labels. Results record selected paths and ranges per arm.

## Ground truth

The inputs file contains ticket text, patches and proposed source files. The separate labels file records each verdict and rationale, an identifier for each known defect, acceptable proposed source locations and relevant retrieval locations. Labels were authored from the requirements and code before generating responses. Only the input object enters retrieval, catalog building and prompt construction. Generic distractor files compete for the five retrieval slots. Line numbers are one-based.

| Case | Language | Change | Expected verdicts |
| --- | --- | --- | --- |
| 01 | C# | Shelf capacity admits an item exactly at the limit | gap, met |
| 02 | C# | Archived badge veto added to the display decision | met, met |
| 03 | C# | Bounded doubling rewritten as addition | met |
| 04 | C# | Zone routing delegated to an unavailable policy | unknown |
| 05 | Python | Parcel urgency changes from an inclusive to an exclusive threshold | gap, met |
| 06 | Python | Label normalization trims whitespace and keeps lowercasing | met, met |
| 07 | Python | Reordered Boolean checks preserve muted-member exclusion | met, met |
| 08 | Python | List snapshot now aliases the input while preserving order | gap, met |
| 09 | JavaScript | Batch slice skips the first item but keeps its length limit | gap, met |
| 10 | JavaScript | Lamp display admits automatic mode and excludes off | met, met |
| 11 | JavaScript | Temporary variable forwards a formatter result unchanged | met |
| 12 | JavaScript | Expiry handling delegated to an unavailable quota service | unknown |

The suite contains 20 criteria, including four known defects. The matching rule assumes at most one known defect per criterion. A human should inspect explanations for semantic relevance when a finding shares the labeled location. Generalization to larger repositories and independent reviewer agreement require additional evaluation.

## Metrics

Counts are micro-aggregated within each strategy. A zero denominator yields JSON null and Markdown n/a.

| Metric | Definition |
| --- | --- |
| Classification accuracy | Correct three-class predictions / labeled criteria in completed responses. An expected unknown earns credit only for an explicit abstention. |
| Defect precision | Matched findings / all findings. A match requires the correct criterion and at least one labeled location in proposed evidence or the inline anchor. Summary findings can match through evidence. |
| Defect recall | Matched known defects / known defects. A wrong-location gap creates both a missed defect and an unmatched finding. |
| F1 | 2 TP / (2 TP + FP + FN). |
| False positive rate | Criteria labeled met with a finding / all criteria labeled met. Uncertain ground truth is excluded from this denominator. |
| False negative rate | Missed known defects / known defects, including abstentions and fallback unknowns. |
| Unknown rate | All final unknowns / criteria. Outcomes identify explicit unknown, rejected and missing separately. |
| Assessment acceptance | Final supported met and gap entries / received entries, consistent with dashboard diagnostics. |
| Evidence validity | Issued catalog IDs / submitted elements of evidence arrays. This measures reference membership. Duplicate IDs can still invalidate an assessment. Empty or malformed arrays supply no ID denominator. |
| Retrieval recall at five | Labeled path and line targets covered by the first five repository windows / labeled targets. Each target counts once per case. The separate diff contributes zero hits. |
| Token usage | Sum available provider counters per arm and record usage report counts. Missing counters remain unavailable. |

Transport and malformed top-level failures are listed by exception type. The command returns a failure status for incomplete runs. Accuracy denominators cover completed responses, so inspect completion counts alongside rates. Replay recalculates classification and finding metrics from sanitized observations and uses reference validity counts captured while the request-local catalog existed.

## Controlled live comparison

Use the existing Gemini configuration. The offline command displays the planned request count and estimated input usage. Both arms use the same fixture corpus, model configuration, production review-v4 prompt, schema and validator. The legacy arm uses the lexical ranking from before Phase 2D. The dependency-aware arm calls the production retriever. Both operate on identical source snapshots with local dense scoring disabled.

Run a two-request pilot on the shelf boundary case with the following command.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.run --mode live --case case-01 --strategy both --max-requests 2 --out benchmark-results/pilot
~~~

Read the estimate and type `SEND 2` to authorize execution. Run the full paired comparison with the following command.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.run --mode live --strategy both --max-requests 24 --out benchmark-results/full
~~~

Type `SEND 24` to authorize 12 calls per arm. Input estimates assume four UTF-8 bytes per token across prompt and schema. Actual tokenization varies. The generation request sets a 2,048-token output ceiling per call. The runner reserves one attempt for every pending pair and uses any authorized surplus for eligible retries. It loads local provider configuration after confirmation. Use a fresh output directory for each run you want to retain. A live run writes `live.json` and `live.md`. The JSON includes observed model metadata, criterion outcomes and resolved locations for offline scoring. Raw responses and source quotations stay out of both summaries.

Recompute scores for a completed or partial live run locally with the following command.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.rescore benchmark-results/full/live.json --out benchmark-results/replay
~~~

Rescoring requires the matching suite fingerprint and live-mode observations. Treat the observation file as a trusted experiment artifact. Model variance and incomplete responses can affect comparisons. Retain the original file along with the revision used to generate it.

## Recover a failed or interrupted live run

The Phase 2 recovery is complete. Use the offline rescore command at the end of this section to verify the recovered file. The commands below document the original recovery. The [release checkpoint](../docs/phase-2-benchmark.md) records the final metrics and actual attempts.

To inspect the original partial run offline, use its own checkpoint. The summaries show each arm over its own completed cases and a second comparison over shared completed IDs.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.rescore benchmark-results/full/live.json --out benchmark-results/full-paired
~~~

The following live command describes the recovery plan for the two failed dependency-aware cases. A future recovery requires the matching configured model, separate authorization and a fresh output directory.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.run --mode live --resume benchmark-results/full/live.json --max-requests 6 --out benchmark-results/full-recovered
~~~

Review the estimate and type `SEND 6` to authorize **up to six Gemini HTTP attempts total**. With the default three-attempt policy, each of case-09 and case-10 can use up to three attempts. A ceiling of two with `SEND 2` allows one attempt per case. Every additional invocation needs new authorization. Resume automatically selects all failed or pending rows in the source, including in-flight rows from an interrupted process. Possible prior delivery makes an in-flight generation a potential duplicate charge.

The runner records the plan before the first send, atomically checkpoints a reservation before each HTTP attempt and saves each completed or failed case. A crash between reservation and delivery can leave a conservative overcount. The JSON checkpoint is authoritative. Markdown is rendered when a run finishes. Each invocation writes into a fresh destination. To continue after interruption, use the latest checkpoint as the next `--resume` input. Earlier failures and interrupted reservations stay under each row's `history`. Active observations alone contribute to score counts. Token totals include available usage from prior attempts with recorded metadata. Failed generation costs can be unknown.

Resume validates the suite fingerprint, prompt version, strategy selection, model, stored context and request-size estimates. New manifests also bind the output ceiling, embedding mode and a digest of the prompts and response schemas rendered with a fixed comparison scope. Phase 2F artifacts lack that digest. Recovery uses their recorded strategy names, contexts, estimates and model metadata from successful responses, with the Phase 2F output limit of 2,048. An older run with no recoverable model identity requires a new experiment.

After recovery, rescore locally with:

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.rescore benchmark-results/full-recovered/live.json --out benchmark-results/full-recovered-scores
~~~
