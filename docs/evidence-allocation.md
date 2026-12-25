# Experimental evidence allocation

## Audit of existing-v1

The production control is the current [review context](review-context.md) allocator. Inspection at `1deaeb8` established the following sequence.

1. Read both sealed snapshots for one stable repository. Check the patch, gaps, tails, line text, paths and rename provenance against the snapshots. The assembler has both whole-line maps, verified hunk ranges, patch-ordered changed coordinates, criteria and hard limits before selection. An unrepresented change makes mandatory coverage incomplete.
2. Reserve whole hunks in patch order, including one catalog header each. The changed partition is 12,000 bytes. If any hunk fails, optional searches are skipped. Incomplete mandatory coverage prevents generation. The default neighborhood visits distance one then two around each changed line, using at most 4,000 bytes.
3. Search once per criterion and revision with the configured retriever. Default semantic top-K is 5. Query embeddings are cached within assembly. Check identity, pins, strategy, model, rank, score, source range and exact hit text. The control walks by rank, then round-robin across criterion/side queues one line at a time. Base and Head each have a fixed 6,000-byte support allowance. Overlaps reuse a selected coordinate. A failed reservation can be followed by a shorter line that fits, leaving holes. Chunk edges, independent neighborhood limits and support exhaustion can split a decision or function.
4. Each unique coordinate costs UTF-8 bytes plus one LF. The total limit is 28,000 bytes. The catalog allows 4,096 rows including headers and at most 3,500 characters per line. Optional display excerpts split at gaps, side/path boundaries, 48 lines or 3,500 characters. Excerpt splitting alone drops no lines. Whitespace is preserved without a citation ID.
5. The index chunker uses line and regex hints, up to 128 lines per chunk and a default 384-token target, 512 maximum and 64 overlap. Those limits apply to embedding inputs. There is no aggregate local-token admission cap for selected review lines. The per-line tokenizer sum is diagnostic and can be unavailable. The separate request guard charges the entire escaped JSON body plus 8,192 output units against 131,072 by default. Neither token estimates nor available request space authorize exceeding a source limit.

### What the archived evidence establishes

The historical Sandbox run consumed 159 changed bytes, 68 neighborhood bytes and 6,000 bytes per supporting side. The remaining 15,773 bytes were stranded in the changed (11,841) and neighborhood (3,932) partitions. The archive includes ranked ranges, scores or counts and selected text. It lacks complete sealed source for the omitted coordinates. The 40 hit ranges contained 485 unique coordinates and 335 were visible. The 150 missing coordinates cannot be priced or expanded faithfully from that record. The operative retry defect was already visible and V5 missed it. Fragmentation as a cause remains a hypothesis. No replacement historical allocation or model verdict can be inferred.

## Internal opt-in

[PreparationService](../reviewiq/preparation.py) owns the policy. Direct Python callers can also pass `allocation_policy` to `review_context.assemble`. Unsupported values fail before any provider access. Public request models reject this field. The production configuration remains `existing-v1`, semantic top-K 5, V5 and rows-v1. The following Python constructs the three independent experimental choices without running a review.

~~~python
from reviewiq import allocation, behavioral, persistent_prompt
from reviewiq.preparation import PreparationService
from reviewiq.persistent_review import PersistentReviewService

preparation = PreparationService(allocation_policy=allocation.ADAPTIVE)
candidate = PersistentReviewService(preparation, prompt_version=behavioral.VERSION,
                                    evidence_format=persistent_prompt.GROUPED)
~~~

## How adaptive-v1 selects evidence

The [allocator](../reviewiq/allocation.py) starts only after the ordinary mandatory reservations and verification. It sees the same ranked hits for each search. It never requests more results or a different strategy. A failed search remains failed. Original hits retain their order, scores and coordinates. Expansion reads only the corresponding verified in-memory side and path. Source files are never executed.

1. Build separate queues for edited Base and Head code and for each successful criterion and side. Generate proposals at changed coordinates and where verified hit intervals intersect source bodies. Preserve exact coordinates and admit only bounded units. A proposal contains one side, one path and one inclusive interval.
2. Establish correspondence per verified file pair, including verified renames. Filter the changed coordinates out of each side and align the remaining runs in patch order. Gap, context and tail equality have already been checked. Match only the innermost recognized functions or methods touched on at least one side. Require compatible kinds and names plus a mapped unchanged declaration. A changed signature can qualify through an aligned substantive body line if both declarations changed and the name is unique per file on both sides. A shared hunk, matching name, nearby line or equal line number is insufficient by itself. Handle several methods per hunk and count a method edited in several hunks only once. Keep independent proposals if correspondence is uncertain. A verified pair does not establish equivalent behavior or execution.
3. Protect one citable hit per still-uncovered criterion and revision where possible. The plan considers nonblank, length-eligible lines inside both a proposed block and a verified hit. Already covered searches require no reservation. Divide free bytes by the eligible search count. The first pass reserves within that share per search. A second pass reconsiders skipped choices against all remaining bytes before optional expansion. Both passes prefer lower byte cost per newly covered search, then more shared searches, earlier block preference and stable side/path/line order. Each purchase removes at least one outstanding search. A shared coordinate costs one row and one byte charge. This is a bounded greedy policy and cannot guarantee globally optimal coverage for competing overlaps.
4. Use two edit turns together for a fitting pair. Otherwise queues get individual turns. Each first turn has a fair share of free bytes and catalog space and a share of its optional partition. A complete proposal can discharge reservations only with nonblank coordinates in the corresponding searches. Decline a purchase that would leave insufficient bytes or rows for outstanding reservations. Spend remaining reservations before pooling larger expansions. Within a single fair share, prefer the original block and source order when every other reserved hit can still fit. Test paths are a naming heuristic. Neither allocation nor the classifier can determine which code runs.
5. Pool remaining space. Defer proposals costing more than half the free post-mandatory bytes. Interleave other proposals by priority, queue depth, edit priority, rank, length and queue identity. Recalculate the exact marginal cost after every overlap. Accept a whole unit or refuse it. For an incomplete edit proposal, offer adjacent neighbors one distance at a time up to the configured radius. The nearer coordinate must already be present. This last pass cannot cross a gap or extend beyond that proposal. Record any remaining partial scope.
6. Reuse the unchanged catalog builder. Mandatory rows retain patch order and their existing IDs for a fixed review ID. Optional lines are sorted by side, path and line and regrouped without bridging gaps. Optional IDs can differ between policies when excerpt boundaries or classifications change. Each ID must still resolve in its own request. Whitespace-only rows have no ID. The validator never authorizes references through diagnostic text, candidate membership or structural hints.

### Boundaries and uncertainty

[Source blocks](../reviewiq/source_blocks.py) inspects touched files on demand with a per-assembly cache. Files over 1,500 lines or 65,536 characters including line charges bypass parsing. The shared parsing allowance is 524,288 characters. These are additional work limits. They grant no evidence capacity.

* Python uses the standard library AST for decorated and async functions, conditions, loops, match, context managers and exception scopes. An immediately preceding import can be included if already retrieved and within the radius. The selector never follows imports.
* C# uses a conservative lexical scanner for simple braced methods, nested guards, switch blocks and braced exception chains. It skips line and block comments, quoted strings, escaped characters, character literals and verbatim strings. It tracks matched delimiters. Interpolation, raw literals, preprocessor directives and ambiguous or unbalanced syntax trigger fallback. This scanner cannot validate C# grammar, types, dispatch or control flow.
* Propose up to four fitting bodies or branches per anchor or hit, with at most one nearby Python import. A body must fit 48 lines and 3,500 characters. A larger method may still expose a complete branch. If structure is unavailable, use a bounded edit neighborhood or a prefix of the verified hit up to twice the radius plus one line. Unsupported languages use the same conservative path. A complete window guarantees only that the window is present. A whole function can still omit important callers, declarations or paths outside it.

### Resource accounting and admission

The changed limit, total byte limit, line length and catalog row checks remain hard. Only after mandatory reservations finish can the adaptive policy use the remaining total. The optional Base, Head and neighborhood values set initial shares, including a zero initial share. They are soft targets for this opt-in policy. They remain independent caps in the control. A shared coordinate adds zero bytes and zero rows. Base and Head coordinates are always different, even for identical text.

Request size is measured independently using the same [prompt builder](../reviewiq/persistent_prompt.py) for every version and format. The service keeps the established whole-request refusal on overflow. At this point the immutable catalog, excerpt IDs, hit attribution and availability have already been issued. Dropping optional text here would invalidate those relationships. No post-serialization clipping, new search or second dispatch occurs. Embedding limits, output reserve, citation limits, [compression](evidence-compression.md) and [verdict rules](behavioral-assessment.md) are unchanged.

### Diagnostics

Experimental assembly stores source-free counts under `context.report["allocation"]`. The persistent service copies these into `diagnostics.allocation` and continues reporting final request size and reserve under `diagnostics.prompt_budget` when a prompt is built. Existing reports require no conversion. The control keeps the original report shape.

| Field | Meaning |
|---|---|
| `mandatory_bytes`, `available_optional_bytes` | Retained mandatory cost and total less that cost. A mandatory failure skips optional allocation. |
| `used_bytes`, `revision_bytes` | Costs by reservation role and by revision, respectively. Revision totals include changes. |
| `borrowed_bytes`, `redistributed_bytes` | Positive excess over each optional target and the sum of those excesses. They describe usage above targets without assigning a unique donor. |
| `remaining_bytes`, `remaining_catalog_rows` | Unspent hard limits after selected lines and hunk headers. |
| `considered`, `blocks`, `boundaries` | Distinct side/path/span/kind proposals, final full, partial or omitted counts, and breakdown by structural hint. Nested proposals can overlap. |
| `selected_by`, `failed_reservations` | Successful purchases by stage and counts of failed hard checks. A later overlap can fill a previously refused proposal. |
| `pairing`, `limits` | Hunk types, supported and fully present body pairs, declaration/body alignment, absent or uncertain counterparts, syntax and work bounds. Uncertainty counts unmatched touched bodies or a file with no recognized changed callable. |
| `unique_lines`, `reused_occurrences`, `coverage` | Unique selected rows, hit occurrences reusing edit context or earlier hits, and per-criterion/side unique offered, selected and citable counts. At most 15 criteria times two revisions. |

Only original hit lines count toward hit coverage. The [availability policy](evidence-policy.md) distinguishes scope-limited omissions (`SUPPORT_WINDOW_LIMIT`) from failed capacity checks (`BUDGET_EXHAUSTED`). Either can degrade support. An incomplete proposed edit neighborhood can additionally produce `SURROUNDING_TRUNCATED`. A request can retain every hit but lack evidence of actual execution. Availability never proves a requirement.

## Offline comparison

[The harness](../benchmark/allocation.py) runs all 16 frozen development inputs, repeats them with a deliberately small 256-byte total, and adds two synthetic comparisons. The latter use separately specified source intervals as completeness targets. It uses the existing deterministic whole-file search stub for development and explicit narrow or competing hits for synthetic cases. No held-out comparisons, live searches, inference or generation occur. Candidate digests cover the ordered query, revision and result hashes. Each pair must have identical calls, limits and mandatory rows including IDs. Expected spans are evaluated after assembly.

For each of 34 input/budget combinations, each policy runs three times with a fixed review ID. The harness checks equality of the full context and search sequence and repeat-build equality for every version and format. All 272 distinct configuration builds passed the admission and source checks. The previous seven-sample compression report, including the original V5 and offline V6 historical fingerprints, reproduced exactly with the default policy.

| Development run | Policy | ACs covered | Base / Head lines | Raw bytes | Median allocation ms |
|---|---|---:|---:|---:|---:|
| Default | existing-v1 | 27/27 | 87 / 98 | 4,784 | 0.0450 |
| Default | adaptive-v1 | 27/27 | 87 / 98 | 4,784 | 0.5007 |
| Pressure | existing-v1 | 19/27 | 68 / 72 | 3,497 | 0.0450 |
| Pressure | adaptive-v1 | 19/27 | 63 / 63 | 3,307 | 0.5024 |

An AC counts once if every coordinate of at least one labeled alternative appears on the correct side and path. Labels can identify evidence for uncertainty. This score measures availability alone. The first pressure run covered 17/27 with adaptive selection. A complete Base method could leave unused bytes while the adjacent Head statements were omitted. The bounded edit-neighbor pass restored coverage to the same 19 as the control, using 190 fewer bytes in aggregate. These are development observations after iteration.

| Synthetic case | Policy | Full / partial / absent | Interior holes | Base / Head lines | Raw used / unused | Redistributed | Allocation ms |
|---|---|---|---:|---:|---:|---:|---:|
| Payment | existing-v1 | 0 / 6 / 0 | 0 | 7 / 7 | 329 / 27,671 | 0 | 0.0741 |
| Payment | adaptive-v1 | 6 / 0 / 0 | 0 | 19 / 19 | 795 / 27,205 | 0 | 1.2590 |
| Competing | existing-v1 | 4 / 4 / 2 | 4 | 123 / 123 | 12,061 / 15,939 | 0 | 0.7792 |
| Competing | adaptive-v1 | 8 / 2 / 0 | 0 | 107 / 107 | 13,977 / 14,023 | 1,916 | 7.3077 |

A full target contains every annotated line including closing delimiters. A partial target has some lines and an absent one has none. Interior holes count missing lines between selected lines of a target. Duplicate occurrences avoided count selected hit occurrences minus distinct selected hit coordinates across all searches. Raw utilization is spent bytes divided by the configured total. Median timings use the optional selection stages only, excluding retrieval, catalog issuance, tokenization and request construction. Development timings are medians of the case medians. Local Jina counts in JSON apply to the prompt without special tokens. They cannot predict Gemini usage.

In the synthetic payment case both policies retained all ten unique hit coordinates. The control showed Ledger lines 4–8, Service line 5 and Policy line 2 on each side. Adaptive selection kept Ledger 1–10, Service 1–6 and Policy 1–3, including the pending guard, removed call, replacement return and caller exit. The unrelated neighboring method stayed out. V5 grouped request bytes rose from 6,115 to 7,133. The continued presence of Policy alone does not prove invocation.

The competing fixture offers a 92-line function first, followed by four short bodies per revision. Adaptive Base and Head each used 6,958 support bytes, 958 above each initial share. The oversized function remained partial on both sides. Unique selected hit lines fell from 242/296 to 210/296 and duplicate occurrences avoided fell from 242 to 210. V5 rows fell from 69,878 to 64,896 request bytes while grouped V5 grew from 23,451 to 24,641. Scope and completeness can move in different directions.

### Correctness follow-up

The original allocator could skip a 60-byte hit under a 50-byte share even after another search spent only 20 of 100 free bytes. Both input orders now retain both lines and leave 20 bytes free. Adding or deleting a whole function next to another no longer pairs the two. A syntactically uncertain boundary, a changed name or missing aligned evidence keeps the bodies independent. A changed signature with an unchanged statement is still a structural hint. An unchanged statement alone cannot prove identity.

The follow-up compared every criterion against the preserved measurements. Both policies covered all 27 at the normal limit. At 256 bytes both covered the same 19, with no policy-exclusive cases. Both missed AC1 and AC2 of req-001, req-002 and req-029, AC2 of req-006 and AC1 of req-010. The generated report lists every case and criterion. The original latency tables above describe the first implementation. The separate audit records updated timings.

### Complexity and decision

Parsing is limited to touched files. With A anchors and hits, S structural spans per file, P bounded proposals and H hit-line occurrences, proposal matching scans up to A × S spans and sorts matches. Scheduling includes O(P log P) ordering and bounded line scans per proposal. The two seed passes together reserve at most 30 coordinates (15 criteria times two sides). Each choice scans the remaining candidate coordinates and their bounded search memberships. Attribution is O(H) plus scans of capped proposals. Memory includes cached spans, queues and hit coordinates in addition to existing snapshots. Overlapping broad hits and very many small methods can increase work. Timings are local microbenchmarks.

The synthetic improvement warrants a separately authorized, controlled comparison with a fixed prompt, format, model and candidate pool. Include real parser fallbacks, missed callers, useful tests, refusal rates, citation relevance and actual usage. Keep the production default unchanged. These measurements establish no improvement in Gemini accuracy, precision, recall, latency or cost.

## PowerShell reproduction

From the checkout root, use the installed ordinary environment for a dataset-only comparison with no tokenizer or historical inputs.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.allocation
~~~

The full verification assumes the existing CPU tokenizer and unchanged local historical artifacts. The Python test runner rejects nonlocal socket connections and uses isolated storage. The allocation audit reads the preserved `test-results/phase3h5c5/measurements.json` and writes only under `test-results/phase3h5c5-audit/`. For the original standalone comparison without a saved baseline, omit the audit flag and inspect standard output. The compression command prints its control output without writing to prior directories.

~~~powershell
$env:REVIEWIQ_TEST_POSTGRES = '0'
$env:REVIEWIQ_TEST_MODEL_CPU = '0'
$env:REVIEWIQ_TEST_MODEL_CUDA = '0'
$env:REVIEWIQ_DATA = Join-Path (Get-Location) 'test-results\phase3h5c5-audit\test-data'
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
names = ('allocation','preparation','compression','behavioral','persistent_review','evidence_policy','review_context','correctness','persistent_benchmark')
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
$dir = 'test-results\phase3h5c5-audit'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
.\.venv\Scripts\python.exe -B make_demo.py "$dir\demo.html"
node tests/demo.test.cjs "$dir\demo.html"
if ($LASTEXITCODE -ne 0) { throw 'Renderer failure' }
.\.venv-embedding-cpu\Scripts\python.exe -B -m benchmark.allocation --history --local-tokens --audit
if ($LASTEXITCODE -ne 0) { throw 'Allocation comparison failed' }
$report = Get-Content -Raw -Encoding utf8 "$dir\measurements.json" | ConvertFrom-Json
$report.coverage_audit.followup.counts | ConvertTo-Json -Depth 5
$report.coverage_audit.followup.rows | Format-Table
$report.synthetic.competing.policies.'adaptive-v1'.allocation | ConvertTo-Json -Depth 8
$report.historical | ConvertTo-Json -Depth 6
.\.venv-embedding-cpu\Scripts\python.exe -B -m benchmark.compression --history --local-tokens
git diff --check HEAD
git diff --stat HEAD
git status --short --branch --untracked-files=all
git check-ignore "$dir\measurements.json" "$dir\measurements.md"
~~~

### Optional isolated database test

This was skipped during offline verification. It requires Docker with the existing PostgreSQL image already available and the project's isolated test fixture. The fixture starts its own temporary Compose project, migrates only that test database and uses fake vectors. Use a separate shell with the ordinary environment.

~~~powershell
$env:PYTHON_DOTENV_DISABLED = '1'
$env:REVIEWIQ_TEST_MODEL_CPU = '0'
$env:REVIEWIQ_TEST_MODEL_CUDA = '0'
$env:REVIEWIQ_TEST_POSTGRES = '1'
try {
    .\.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_review_context_integration.py -k adaptive -v
} finally {
    $env:REVIEWIQ_TEST_POSTGRES = '0'
}
~~~
