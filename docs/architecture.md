# ReviewIQ architecture

## Local prototype

```mermaid
flowchart LR
    UI[JavaScript dashboard] --> API[FastAPI]
    API --> Engine[Classic Python review engine]
    API --> Prep[Indexed preparation]
    Prep --> KB[(PostgreSQL and pgvector)]
    Prep --> Coverage[Evidence coverage]
    Coverage --> UI
    Prep --> Persistent[Consented persistent assessment]
    Persistent --> Verify
    Engine --> Inputs[Sample, manual input or live import]
    Inputs --> GH[GitHub PR and pinned head tree]
    Inputs --> Jira[Jira Cloud]
    Inputs --> Parse[Parse both sides of diff]
    Parse --> Rank[Rank complete source excerpts]
    Rank --> Catalog[Gemini line catalog]
    Catalog --> Assess[Review-v4 assessment]
    Rank --> Local[Sample rules or evidence only]
    Local --> Verify
    Assess --> Verify[Verify evidence and place findings]
    Verify --> UI
    Verify --> Store[(SQLite reports)]
    GH --> Cache[(SQLite blob cache)]
```

The browser submits reviews synchronously. GitHub imports check the target and proposed revisions around patch acquisition. Source lookup uses the proposed head SHA and immutable blobs. An inaccessible proposed tree fails the import. Manual inputs and sample sources follow the historical base-source convention. Each new excerpt carries its side and the revision when supplied. A source anchor is a location in a file snapshot. The changed-line anchor is separately located in the PR diff.

Classic retrieval ranks a bounded selection of files and excerpts using BM25 with optional local embeddings. It can miss relevant files. An accepted quote identifies text and location. Its relevance to the requirement still needs human judgment. The offline HTML embeds the four precomputed sample reports.

## Phase 3A local database foundation

```mermaid
flowchart LR
    Browser[Dashboard] --> API[FastAPI review routes]
    API --> SQLite[(SQLite history and blob cache)]
    Operator[Health CLI] -->|Psycopg on loopback| PG[(PostgreSQL 16 with pgvector)]
    SQL[10-vector.sql] -->|First boot or explicit initialization| PG
    PG --> Volume[Docker named volume]
```

The dashboard review API opens SQLite connections on demand. A separate Python module owns PostgreSQL configuration, scoped synchronous connections and the operator probe. FastAPI startup and ordinary review requests open no PostgreSQL connections. The opt-in preparation service uses the knowledge-base reader and writer, which commit successful transactions, roll back on exceptions and close connections.

Compose runs one version- and digest-pinned upstream pgvector image. Only the selected database settings reach the container. A TCP `pg_isready` check signals server readiness. The Python probe separately authenticates, executes a scalar query, checks the installed extension in the current database and computes Euclidean distance between two bound vector literals. The expected result is 5. The probe performs no writes. Connection and statement timeouts bound normal failure paths. Only fixed status codes or a sanitized database exception cross the module boundary.

Fresh clusters run the initialization SQL automatically. Existing clusters need the same idempotent SQL applied to the intended database with an authorized role. Storage persists in a project-scoped volume. This local bootstrap role can install extensions. A hosted service will need separate provisioning and application privileges.

See the [local setup, health checks and isolated integration test](../README.md#optional-local-postgresql-and-pgvector-phase-3a). The infrastructure follows the [upstream pgvector image](https://github.com/pgvector/pgvector#docker), [PostgreSQL image initialization](https://hub.docker.com/_/postgres) and [Psycopg connection lifecycle](https://www.psycopg.org/psycopg3/docs/basic/usage.html).

## Phase 3B persistent knowledge base

An explicit migration command provisions revision-scoped PostgreSQL storage. The knowledge-base API writes immutable files and verified manual chunks in caller-controlled transactions. Stable GitHub IDs survive repository renames. Indexing runs seal an explicit file manifest before a snapshot becomes eligible. Variable-dimension vectors are bound to a specific model configuration. The current review engine continues to retrieve context from its request-local snapshots. See the [entity diagram, constraints, lifecycle and migration procedure](knowledge-base.md).

## Phase 3C local embedding generation

```mermaid
flowchart LR
    Manifest[Explicit snapshot] --> Seal[Verify and seal immutable sources]
    Seal --> Lines[Token-budgeted whole-line chunks]
    Lines --> Local[Pinned Jina ONNX provider]
    Local --> DB[(PostgreSQL chunks and vectors)]
    DB --> Coverage[Revision, strategy and model coverage]
```

Migration 002 records completed embedding coverage. A failed embedding transaction leaves the source seal available for retry. The readiness query checks the marker and actual counts. No live review consumes these vectors in Phase 3C. See the [local embedding design](local-embeddings.md).

## Phases 3D and 3E persistent retrieval

The [semantic command](semantic-search.md) and [hybrid command](hybrid-retrieval.md) share query validation, model lookup, coverage checks and exact cosine search. These local readers run independently of review requests.

```mermaid
flowchart LR
    Q[Query] --> J[Local Jina CPU encoder]
    subgraph PG[Read-only repeatable-read transaction]
        S[Repository and commit] --> C[Strategy, model and coverage checks]
        C --> V[Exact cosine search]
        C --> F[Chunks verified against parent files]
    end
    J --> V
    F --> B[BM25]
    F --> D[Name and call heuristics]
    Q --> B
    Q --> D
    P[Optional seed path] --> D
    B --> R[Weighted reciprocal rank fusion]
    D --> R
    V --> R
    R --> H[Verified hits with branch contributions]
```

The query encoder runs once when semantic ranking is enabled. All database reads share one transaction. Python ranks the materialized corpus after closing the connection. Each branch refers to the same persisted chunk IDs. A failed branch aborts the request. A branch with zero matches contributes no votes.

## Phase 3F incremental repository indexing

```mermaid
flowchart TD
    Git[Repository ID and commit SHA] --> Tree[Verify recursive tree and blob IDs]
    Tree --> Manifest[Complete scoped source manifest]
    Local[Explicit JSON] --> Manifest
    Manifest --> Compare[Compare paths and exact content]
    Baseline[Optional sealed baseline] --> Compare
    Compare --> Seal[Seal or verify target files]
    Seal --> Lock[Lock target revision and check readiness]
    Lock -->|Ready| Done[Return existing counts]
    Lock -->|Work needed| Plan[Reuse verified boundaries or plan new chunks]
    Plan --> Match[Match exact compatible embedding inputs]
    Match -->|Miss| CPU[Encode distinct misses on CPU]
    Match -->|Hit| Write[Write target-owned vectors]
    CPU --> Write
    Write --> Gate[Check counts and exclusions]
    Gate -->|Complete| Ready[Commit search coverage with data]
    Gate -->|Excluded lines or no chunks| Partial[Report incomplete coverage]
```

[Incremental indexing](incremental-indexing.md) runs on demand for indexed reviews and remains available from the CLI. Remote acquisition finishes before the first database transaction. A read-only baseline snapshot supplies verified reusable work. The source seal and embedding transaction have independent recovery boundaries. The existing revision metadata stores GitHub tree identity, scope and intentional exclusions. The target owns its rows even when their values match a previous revision.

## Phase 3H.2 revision-aware context

The [opt-in assembler](review-context.md) reads two sealed manifests in one read-only snapshot and verifies the supplied patch against both. It reserves changed hunks before selecting nearby lines or criterion-specific supporting hits. Each persistent search checks its own coverage in a read-only transaction. The assembler checks returned scope and text against the original manifests before issuing review-local line IDs.

```mermaid
flowchart LR
    P[PullRequest with pinned base and head] --> V[Verify both sides of every hunk]
    S[Sealed source maps] --> V
    V --> M[Reserve changed lines]
    M --> N[Bound surrounding context]
    P --> Q[Criteria with shared query vectors]
    Q --> B[Base search]
    Q --> H[Head search]
    B --> C[Check scope and full lines]
    H --> C
    S --> C
    N --> A[Allocate unique lines by side]
    C --> A
    A --> E[Catalog and coverage report]
```

The engine can validate scripted references from this in-memory catalog. The dashboard, generation path, saved reports and request-local retriever retain their existing contracts.

## Phase 3H.4A persistent review preparation

The [preparation service](review-preparation.md) runs in FastAPI's synchronous worker pool. It validates a same-repository PR, obtains the merge base for the pinned target and head, reads Jira criteria and checks the patch. The target tip remains separate from the comparison base used by the assembler.

```mermaid
flowchart TD
    API[POST /api/reviews/prepare] --> Service[PreparationService]
    Service --> Pins[GitHub PR, comparison and Jira inputs]
    Pins --> Check[Read sealed source and compatible coverage]
    Check -->|Missing source| Git[Verify Git objects outside transactions]
    Git --> Index[Incremental writer]
    Check -->|Missing coverage| Index
    Check -->|Ready| Assemble[Assemble base and head evidence]
    Index --> Assemble
    Assemble --> Confirm[Recheck PR identity and pins]
    Confirm --> Result[Backend context and public summary]
    Result -->|Summary only| HTTP[FastAPI response]
```

The process shares a lazily initialized CPU model. Each preparation owns its provider client, query cache, catalog and diagnostics. Immutable indexing work can survive a stale PR rejection. Only a stable preparation returns a context. The [evidence policy](evidence-policy.md) separates coverage from assessment eligibility. This path has no generation or SQLite history step.

## Phase 3H.4B persistent RAG review

The [persistent review service](persistent-review.md) invokes preparation internally. The server retains the immutable PR pin and review-scoped catalog. Direct API clients can select a PR, retrieval strategy, K and generation consent. It cannot supply the prepared result. The existing dashboard endpoint continues to use its original retrieval and review-v4 prompt.

```mermaid
flowchart TD
    API[POST /api/reviews/persistent] --> Prepare[PreparationService]
    Prepare --> Gate{Consent and complete mandatory evidence}
    Gate -->|No| Skip[Unsaved Unknown checks]
    Gate -->|Yes| Prompt[review-v5-persistent and visible IDs]
    Prompt -->|Over budget| Skip
    Prompt -->|Fits| Adapter[Gemini connector with bounded retries]
    Adapter --> Check[Parse structured response and recheck PR]
    Check -->|Stale or invalid| Failure[Discard without repeating generation]
    Check -->|Stable| Validate[Validate citations and finding placement]
    Validate -->|No usable assessment| Unverified[Unsaved unverified result]
    Validate -->|Validated result| History[SQLite report and JSON export]
```

The prompt and validation catalog come from one evidence selection. Source text is never parsed for IDs. The saved report retains both sides of the diff, selected excerpts, validated citations and diagnostics. Its latest-review route requires renewed generation consent and checks the saved repository ID before indexing. The [verification results](persistent-review.md#synthetic-verification) exercise the provider protocol with mocked responses.

## Phase 3H.4C persistent review dashboard

**Classic** remains the initial workflow for GitHub and the only path for samples and JSON. **Use indexed repository context** opts a GitHub PR into the persistent path. The [dashboard](dashboard.md) sends the PR number to preparation or the number and explicit consent to generation. The server owns retrieval defaults, repository identity, pins, source selection, eligibility and validation. Preparation returns selected ranges and counts without source bodies or citable IDs. Generation constructs its own fresh catalog.

A dashboard generation sets `X-ReviewIQ-Single-Attempt: 1`. FastAPI scopes this restriction to the current request using a context variable. The connector caps only Gemini attempts. Other callers retain their configured limits. The browser serializes submissions within one tab and ignores superseded read responses. There is no cross-tab lock or idempotency key.

The history list projects display metadata and counts from stored JSON. It needs no schema migration or provider calls. A persistent latest request sends only fresh consent in its JSON body. The server restores the prior settings and verifies the repository against current inputs. The old report stays immutable under normal retention.

## Dependency-aware retrieval

The retrieval strategy is versioned independently of the Gemini prompt. `dependency-aware-v1` selects the same excerpts for the previous `review-v3` and current `review-v4` prompt formats. Catalog construction happens after ranking. Both the lexical and optional local embedding paths use the same final selection rules.

```mermaid
flowchart TD
    Head[Pinned source files] --> Windows[Complete windows]
    Diff[Parsed diff rows] --> Focus[Changed lines and deletion boundaries]
    Focus --> Windows
    Diff --> Hints[Removed names and changed methods]
    Ticket[Jira summary, description and criteria] --> Query[Combined and per-criterion queries]
    Diff --> Query
    Query --> Scores[BM25 scores]
    Windows --> Scores
    Windows --> Symbols[Likely declarations and callers]
    Hints --> Symbols
    Scores --> Pick[Reserve changed files and select diverse excerpts]
    Symbols --> Pick
    Pick --> Context[Up to five sources for review]
    Pick -->|Opt-in metadata only| Diagnostics[Selection reasons]
```

### From files to candidates

1. The GitHub adapter considers eligible files at the pinned head, prioritizing exact changed paths before path overlap. Existing extension, directory, size and 30-file limits remain. A removed file can be absent at head.
2. The index uses the parsed row text. Hunk coordinates identify locations and the optional header suffix contributes code names. Diff prefixes and range numbers stay out of source queries. Jira text, changed paths, additions, removals and unchanged context contribute lexical terms. Removed calls are tracked separately so disappearing dependencies remain discoverable.
3. Regular candidates use at most 48 lines with a 12-line overlap. The engine also builds proposed windows around changed lines. For a deletion it uses the next proposed coordinate, or the preceding line at end of file. It scans back up to 47 lines for a likely enclosing signature and expands around the change. Each excerpt contains at most 3,500 characters of complete lines. Historical snapshots never receive proposed-line priority.
4. The ranker uses case-sensitive identifier and call matches and common declaration patterns. These are heuristic relationships. It does not resolve types, imports, aliases, overloads, dynamic dispatch or execution paths. Comments, strings and unrelated same-name symbols can cause false matches.

### Ranking and selection

BM25 statistics are shared across the combined query and individual criterion queries. Optional local embeddings use the existing reciprocal rank fusion for the combined query. For a criterion, windows reaching at least 80% of its best positive BM25 score are candidates for a coverage bonus. The union is deduplicated by path and absolute line range within the current snapshot.

| Signal | Selection rule |
| --- | --- |
| Changed source | Reserve a slot for each available changed path while space remains. Prefer implementation files, then more covered change coordinates. A focused window receives 2 points and a window covering a change receives 4. |
| Combined lexical or hybrid score | Normalize to the best score and multiply by 3. |
| Removed identifier | Use the strongest match. A likely removed call definition earns 9, declaration 5 or reference 1. |
| Caller and other identifiers | A likely call to a changed method earns 7. A modified identifier declaration earns 2 and matching identifiers add up to 1. |
| Tests | Multiply the initial score by 0.8 for likely tests. Allow at most one excerpt from each test file. |
| Criterion coverage | Add 3 per previously uncovered candidate criterion, up to 6 per selection. |
| Diversity | Subtract 4 for returning to a file. Skip overlapping ranges and duplicate text unless distinct changed locations need identical text. Break ties by path and line range. |

The weights are initial engineering choices. The selector recomputes coverage after each pick and stops at five excerpts or candidate exhaustion. Each source ID follows final selection order. Warnings identify unavailable changed files and incomplete coverage when limits prevent selection. The maximum excerpt text is 17,500 characters before JSON, diff, ticket and prompt overhead.

### Phase 2D offline evaluation

The latest saved `review-v3` sandbox PR #1 report at head `743ac19e` recorded Unknown, Unknown, Gap, Unknown. Three `QUOTE_MISMATCH` rejections affected AC1, AC2 and AC4. AC3 had a high-severity inline finding at line 33. The original rejected quotations are unavailable. No subcategory can be assigned retroactively.

The evaluation read the saved report and blob cache in immutable read-only mode. The local Git tree at the full saved head supplied path-to-blob mappings. All 12 cached bodies matched their Git object IDs. Reconstructing and parsing the patch reproduced the saved rows. The legacy BM25 implementation reproduced the saved five excerpts exactly before changes. Both measurements used identical inputs with embeddings off. No provider calls or model reruns were involved.

| Rank | Legacy BM25 | Dependency-aware BM25 |
| --- | --- | --- |
| S1 | PaymentServiceTests.cs 1–48 | PaymentStore.cs 4–51 |
| S2 | PaymentConcurrencyTests.cs 1–48 | PaymentService.cs 1–17 |
| S3 | PaymentServiceTests.cs 37–84 | RetryPolicy.cs 1–6 |
| S4 | Program.cs 1–12 | PaymentServiceTests.cs 1–48 |
| S5 | PaymentServiceTests.cs 73–92 | Payment.cs 1–3 |

| Metric at K = 5 | Legacy | Phase 2D |
| --- | --- | --- |
| Relevant implementation files from the three named targets | 0/3 | 3/3 |
| Changed file with line 33 in retrieved context | 0/1 | 1/1 |
| Removed dependency definition | 0/1 | 1/1 |
| Calling implementation | 0/1 | 1/1 |
| Distinct files | 3 | 5 |
| Same-file overlapping pairs / repeated lines | 2 / 24 | 0 / 0 |
| Criteria with strong lexical candidates | 4/4 | 4/4 |
| Criteria with selected implementation spans below | 0/4 | 4/4 |
| Total excerpt lines including repeats | 176 | 122 |
| Excerpt text characters including internal newlines | 7,372 | 4,412 |
| Serialized source array bytes, UTF-8 with default JSON spacing | 8,529 | 5,401 |

For a like-for-like lexical comparison, both selections were scored against the same candidate pool. For the implementation measure, AC1 and AC2 each use the store decision (16–38) and caller handling (8–10). AC3 additionally uses the removed dependency definition (3–5). AC4 uses the store history read (8–12), append (36–38) and completion update (42–48). These are inspection targets for this evaluation only. Coverage counts the retrieved excerpts alone, excluding the separately supplied diff. It does not measure semantic correctness, successful quotation, or the next Gemini verdict. One example is insufficient to estimate general recall.

## Structured Gemini assessments

Prompt `review-v4` asks Gemini to trace conditions, returns, state changes and dependencies, seek counterexamples and distinguish test code from executed tests. Ticket text, diffs and excerpts are untrusted data. The prompt omits the PR title. It assigns integer IDs in ticket order and asks for one assessment per ID.

The adapter sends `generationConfig.responseMimeType` set to `application/json` and `generationConfig.responseJsonSchema` to REST `generateContent`. The engine projects `ProposedAssessment.model_json_schema()` onto a small schema with nested objects. It expands references and describes string lengths for the model. Pydantic enforces types, lengths and allowed fields locally. A single item schema avoids repeating nested evidence and finding definitions across status branches. The engine enforces status-specific rules.

| Model | Contract |
| --- | --- |
| Assessment | Required integer `criterion` from 1 to the ticket count, `status` of met, gap or unknown, nonblank `reason` of 1–700 characters, and `evidence` array. The outer array bounds equal the criterion count. |
| Evidence | Array of 1–5 distinct, case-sensitive E ID strings for met or gap. Explicit unknown requires an empty list and keeps the reason. Live responses cannot supply quotation objects or coordinates. |
| Finding | Optional `finding` object for gaps only. Nonblank `title` up to 120 characters, optional `severity` (High, Medium or Low, default Medium) and optional `suggestion` up to 500 characters. |
| Anchor | Optional `finding.anchor` containing one E ID for an added diff row. Omit unused fields. Null is invalid. |

```mermaid
flowchart TD
    A[Validate assessment fields and criterion ID] --> B{Verdict}
    B -->|Unknown| U[Unverified requirement]
    B -->|Met or gap| C{All IDs resolve and include proposed code?}
    C -->|No| U
    C -->|Yes| D[Save assessment and verified references]
    D -->|Gap only| E{Valid finding and added line?}
    E -->|Yes| F[Inline finding]
    E -->|No| G[Summary finding without coordinates]
```

### Evidence catalog

1. Allocate a fresh report UUID before model generation. Use only this request's parsed diff and already selected windows. The catalog enforces at most 4,096 combined input rows including headers, repeated rows and blanks. It rechecks the five-window, 48-line and 3,500-character excerpt limits. Exceeding a limit stops generation without silently dropping context.
2. Reparse the canonical patches and verify each retrieved excerpt in full against the snapshot, including side, revision, absolute coordinates and whitespace. A source conflict or ambiguous identifier fails before provider I/O. A missing historical merge-base SHA stays unknown.
3. For each eligible line, derive a deterministic E label from the report UUID, repository identity, path, side, revision, source ID, row kind, coordinate and quotation. The label uses an eight-byte BLAKE2s digest encoded in 11 URL-safe Base64 characters after E. These labels are lookup keys. Only exact membership in the request-local, read-only mapping permits resolution. A collision during construction stops the review. The labels grant no access to the repository.
4. Diff rows are visited first. Matching head coordinates and content share one ID across a diff and an excerpt. An addition keeps its inline eligibility. Overlapping repository windows reuse the first matching source. Identical lines at different coordinates have different IDs. Deleted rows remain separate from base excerpts because their revisions may differ. Hunk headers, whitespace-only lines and rows over 3,500 characters have no ID.
5. The prompt transmits compact JSON with each group’s path and labeled line strings. Diff strings prepend +, = or - before the ID for added, unchanged and deleted rows. Excerpt groups declare their side. A dot marks ineligible text. The model copies only the ID. Data inside a source line cannot register another label.
6. Resolve each returned ID against this catalog. Recheck identity, side, revision and complete line against the canonical diff or original repository snapshot. Reject an entire verdict if any evidence reference fails. No approximate matching, nearest-line substitution or retry with legacy input is allowed. A separate anchor lookup determines placement. Only a verified addition can receive an inline finding.

The saved source IDs remain available for dashboard navigation. Each resolved citation stores the E label as `ref_id` separately from the following group IDs.

| Source ID | Coordinates and verification |
| --- | --- |
| `D1`, `D2`, … | File number in diff order. Match the exact parsed row text at `new` for additions or unchanged context. Side is head. |
| `R1`, `R2`, … | Same file order. Match a deleted row at `old`. Historical side only. The old diff revision stays unknown because the merge base can differ from the target tip. |
| `S1`, `S2`, … | Retrieved excerpt in rank order. Check the absolute line against the excerpt and the original snapshot. Require the expected side and corresponding revision. Live retrieval uses head. Manual and sample snapshots use base. |

Each saved citation includes repository identity, path, line, complete quotation, source type, kind, side and known revision. Only cited lines are copied from the catalog into `checks[].evidence[]`. The catalog itself and raw model response are never persisted. Inline findings store `anchor_id`, path and line. A supported gap with a missing or invalid anchor remains a summary. Repeating an ID within one assessment is invalid. Different criteria may share an ID.

The local sample rules and legacy validation path still require exact original quotations for their object-based references. Opening or exporting a saved v1, v2 or v3 report preserves its original data. Reviewing the latest revision creates a new scope with fresh identifiers.

**Verification boundary.** Matching text at a known coordinate establishes provenance. A real quotation can be irrelevant or contradict the verdict. The verifier does not execute code, run tests or prove semantic correctness. The removed-condition regression exercises both a supported gap and this limitation with synthetic model output.

The provider can reject unsupported or overly complex schemas. For HTTP 400, 422 or 501, the API returns a sanitized 502 identifying the upstream status. These errors are terminal. Transient failures follow the bounded retry policy. A failed call creates no review. Previously saved reports remain readable without migration.

See Google's [REST reference](https://aistudio.google.com/api-reference/generate-content), [structured output constraints](https://aistudio.google.com/docs/structured-output) and [model capabilities](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite).

### Phase 2E offline comparison

The saved sandbox review at head `743ac19e` used `review-v3` and `dependency-aware-v1`. All four items failed with `QUOTE_MISMATCH` and `DIFFERENT_LINE`. The quoted text was visible at a different coordinate in each cited source. The saved live usage was 2,595 input tokens and 841 output tokens.

For this comparison, the saved ticket and diff were paired with all 12 cached bodies checked against the local Git tree at the saved head. The retriever reproduced all five saved excerpts exactly. The original prompt was measured before modifying the engine. The new prompt used the same inputs and the saved review ID as a fixed offline scope. Five shared line occurrences reused IDs, producing 110 unique entries across 115 labeled occurrences.

| UTF-8 bytes | review-v3 | review-v4 |
| --- | ---: | ---: |
| Instructions excluding the five-byte data delimiter | 1,980 | 1,345 |
| JSON input data | 7,438 | 7,964 |
| Complete prompt | 9,423 | 9,314 |
| Response schema, compact JSON, separate from prompt | 1,130 | 820 |

The labels increase the source payload. Shorter instructions bring the complete prompt down by 109 bytes on this example. These byte counts exclude HTTP framing. Tokenization, model accuracy and provider cost for v4 remain unmeasured.

### Sanitized review-v2 baseline

The latest saved SQLite review at the start of Phase 2C was the permission-cleared sandbox PR #1, PAY-1, head `743ac19e`, recorded 2026-12-22 19:40 UTC. Gemini `gemini-3.5-flash-lite` finished with STOP, 3,388 input tokens and 266 output tokens. The report recorded four received, four accepted, zero rejected, zero missing and no findings. The reasons below are paraphrases.

| Criterion | Saved / expected | Model rationale | Proposed anchor | Verified source quotation |
| --- | --- | --- | --- | --- |
| AC1 | Met / met | Implementation and tests prevent a second successful charge. | PaymentStore.cs:33 | None |
| AC2 | Met / met | Store logic and tests prevent repeated pending processing. | PaymentStore.cs:33 | None |
| AC3 | Met / gap | The workflow still permits explicit retries after failure. | PaymentStore.cs:33 | None |
| AC4 | Met / met | The store preserves prior attempt history. | PaymentStore.cs:33 | None |

For AC3 the only reference was the added line at `src/PaymentSandbox/PaymentStore.cs:33`. All four saved checks had empty evidence IDs and quotes and no source line. The replacement unconditionally returns a negative result where a conditional retry guard had been. The earlier validator accepted the added coordinate alone. This explains acceptance. The saved report cannot establish why Gemini reached that conclusion.

BM25 was enabled with 12 eligible files and five proposed-head excerpts. In order they were PaymentServiceTests.cs (1–48), PaymentConcurrencyTests.cs (1–48), PaymentServiceTests.cs (37–84), Program.cs (1–12) and PaymentServiceTests.cs (73–92). No excerpt covered PaymentStore.cs, RetryPolicy.cs or PaymentService.cs. The diff still supplied the changed rows. Retrieval is unchanged in Phase 2C. Compare future reviews only after checking the head, criteria and selected context.

## Local review diagnostics

`REVIEWIQ_DIAGNOSTICS=1` enables a per-request diagnostics object for Gemini assessments. The server controls capture. The flag leaves the retrieval query, prompt text, Gemini request format and assessment contract unchanged. The prompt version identifies the local instruction template and travels with the report.

```mermaid
flowchart LR
    A[Gemini adapter] -->|Candidate text in memory| B[Parse assessment array]
    B --> C[Validate each item]
    C --> D[Checks and findings]
    A -->|Allowlisted metadata when enabled| E[Local diagnostics]
    C -->|Counts and bounded reasons when enabled| E
    E --> F[Report JSON]
    D --> F
    F --> G[(SQLite history)]
    F --> H[Dashboard and JSON export]
```

The adapter retains the configured model identifier when it passes a bounded character check, a recognized finish reason, and known nonnegative integer token counts when available. Unknown or malformed metadata is omitted or marked unavailable. The validator records a zero-based assessment index, a valid one-based criterion ID when available, stage, error code, and expected and received JSON types. Only known assessment field names or fixed labels `assessment` and `reference` appear. Rejected objects, Pydantic messages and input values stay out of diagnostics.

| Stage | Primary errors and meaning |
| --- | --- |
| Schema | `INVALID_SCHEMA`, `INVALID_TYPE`, `INVALID_ENUM`, `MISSING_FIELD`, `FIELD_TOO_SHORT`, `FIELD_TOO_LONG`, `BLANK_REASON`, `INVALID_LINE`, `TOO_MANY_REFERENCES` or `INVALID_CRITERION_ID` describe the shape or value failure. Other invalid schema fields on that entry appear under `additional_errors`. |
| Criterion | `INVALID_CRITERION_ID` covers an integer beyond the supplied checks. `DUPLICATE_CRITERION` invalidates an earlier result for that ID. |
| Finding | `UNEXPECTED_FINDING` means a non-gap included a finding. |
| Evidence | `DUPLICATE_EVIDENCE_ID` identifies a repeated label within one criterion. `SOURCE_MISMATCH` identifies a repository or source identity conflict. `MISSING_EVIDENCE`, `HISTORICAL_ONLY` or `UNEXPECTED_EVIDENCE` identify invalid evidence sets. `INVALID_EVIDENCE_ID`, `INVALID_EVIDENCE_PATH`, `INVALID_EVIDENCE_LINE`, `MISSING_QUOTE` and `QUOTE_MISMATCH` concern individual references. `SOURCE_UNAVAILABLE`, `ORIGINAL_SOURCE_MISMATCH` and `REVISION_MISMATCH` concern the original snapshot or conflicting provenance. |

A separate `summary_findings` list records the criterion and placement reason. Missing or malformed drafts use `NO_FINDING`, `MISSING_GAP_TITLE` or `INVALID_FINDING`. Location problems use `NO_ANCHOR`, `INVALID_ANCHOR`, `INVALID_PATH` or `LINE_NOT_ADDED`. These preserve the gap and do not inflate rejection counts.

For v4, `catalog_size` records only the unique line count. Nonexistent, malformed string and foreign IDs share `INVALID_EVIDENCE_ID`. Non-string inputs fail strict schema validation. A preflight failure such as `AMBIGUOUS_EVIDENCE` returns a safe error before generation, so it creates no saved report.

When context is enabled, `diagnostics.retrieval` contains the strategy, excerpt character count and at most five selections. Each maps an S ID to fixed reason codes and candidate criterion IDs. The dashboard links these IDs to the saved excerpts. Diagnostics never include the query, matched names, source text or paths. Older reports omit this section.

A legacy `QUOTE_MISMATCH` may carry a `mismatch` detail. Only after exact verification fails, compare whitespace-stripped text (`WHITESPACE_ONLY`), look for an exact match elsewhere within the same visible source ID (`DIFFERENT_LINE`), then check for a fragment of the cited line (`PARTIAL_QUOTE`). Otherwise use `OTHER`. These checks never move, repair or accept a quotation. Invalid coordinates and revision failures retain their existing codes.

Each rejected entry contributes one primary error to the breakdown. Validation stops at the first failed stage for that entry. Details are capped at 30 entries, with an omitted count. Each entry keeps up to five schema issues. Per-criterion lists are bounded by the 15-criterion input limit.

The existing rejected count still counts failed entries. Accepted counts final met or gap verdicts. Valid explicit unknown responses appear in `model_unknown`. A duplicate can remove a previous accepted or explicit unknown answer, recorded in `superseded`. These four counts together account for the received array. `missing` identifies criteria absent from all valid IDs, including when an invalid ID prevents assignment. `rejected_criteria` lists IDs with rejected entries and no surviving answer. These last two lists explain the fallback unknown verdicts.

The optional object uses the existing report storage, retention and export path. Opening a historical report requires no migration or new network call. The normal report includes source and ticket data outside diagnostics. A request that fails before producing a report has no stored diagnostics.

## Saved reports and fresh reviews

```mermaid
sequenceDiagram
    actor User
    participant UI as Dashboard
    participant API as FastAPI
    participant DB as SQLite
    participant GH as GitHub
    User->>UI: Open historical review
    UI->>API: GET saved review ID
    API->>DB: Read stored result
    API-->>UI: Stored report
    User->>UI: Review latest revision
    UI->>API: POST saved review ID /latest
    API->>DB: Resolve repository, PR and options
    alt Missing identity or different configured repository
        API-->>UI: Conflict
    else Configuration matches
        API->>GH: Read current PR metadata
        alt Stable repository ID differs
            API-->>UI: Conflict
        else Identity verified
            API->>API: Import current ticket and diff, review pinned head
            API->>DB: Insert new report
            API-->>UI: New result and review ID
        end
    end
```

The current database retains up to 30 reports and 500 cached blobs. It lacks a complete immutable source manifest and versioned model inputs, so history supports viewing and export. Only verified GitHub reports support reviewing the latest revision. Old reports remain readable.

## Planned hosted architecture

```mermaid
flowchart LR
    GitHub[GitHub App] -->|Webhook| API[ASP.NET Core API]
    Dashboard[Next.js dashboard] --> API
    API -->|Deliveries, jobs, history| DB[(PostgreSQL and pgvector)]
    DB -->|Claim jobs| Worker[Python worker]
    Worker -->|Fetch pinned inputs| GitHub
    Worker --> Tickets[Jira Cloud]
    Worker --> Parser[Tree-sitter parser]
    Parser -->|Chunks and dependency edges| DB
    Worker -->|Bounded evidence| Gemini[Gemini]
    Worker -->|Verified results| DB
    API -->|Approved comments at current head| GitHub
```

The API owns access checks, webhook receipts, history, and publication. The worker fetches inputs, updates affected index entries, retrieves context, and checks proposed assessments. PostgreSQL keeps durable jobs and review metadata together. pgvector adds similarity search alongside lexical and structural retrieval. Tree-sitter provides syntax for supported languages. Ambiguous dependency relationships need language-specific resolution or an explicit uncertainty marker.

Phase 3A uses Compose for the local database. The hosted roadmap extends it to the application services and adds GitHub Actions for automated checks. Redis and RabbitMQ are deferred until queue or cache measurements justify another service.

### Proposed Phase 3 objectives

Build on the local review engine by ingesting authenticated webhook deliveries, deduplicating deliveries and recording a durable job with pinned inputs. Index affected files by revision and evaluate cross-file retrieval on larger, independently labeled changes. Keep manual, sample and historical review entry points usable during migration. The local setup and commands for the backend, offline benchmark and both dashboard entry points are in the [README](../README.md#tests).

## Phase 2F accuracy evaluation

The benchmark calls the same prompt builder, evidence catalog, structured schema and validator as the dashboard. It supplies synthetic proposed snapshots directly to avoid GitHub and Jira I/O. The evaluation-only legacy ranker uses the pre-2D BM25 query and scoring. The production ranker supplies the second arm. Gold labels enter the scorer only after prompt preparation. Each live pair uses a fresh catalog scope. A completed run can be rescored offline from saved verdicts, finding coordinates and aggregate reference counts.

```mermaid
flowchart LR
    Inputs[Synthetic PR and ticket] --> Rank[Selected retrieval arm]
    Rank --> Catalog[Evidence catalog and review-v4 prompt]
    Catalog --> Model[Authorized Gemini call or scripted fixture]
    Model --> Validate[Production validator]
    Validate --> Score[Evaluation scorer]
    Labels[Frozen labels and locations] --> Score
    Rank --> Score
    Score --> Reports[JSON and Markdown per mode]
```

### Sanitized live baseline

ReviewIQ-Sandbox PR 1, PAY-1 at head `743ac19e`, used Gemini `gemini-3.5-flash-lite`, `review-v4` and `dependency-aware-v1`. All four assessments passed validation against a 110-line catalog. AC1 and AC4 were correctly assessed as met. AC3 correctly reported the retry regression. AC2 incorrectly flagged the required block on pending reprocessing. Both findings pointed to the same changed line. Correct provenance coexisted with an incorrect interpretation of a negative requirement.

| Observation | Result |
| --- | ---: |
| Expected / actual verdict sequence | met, met, gap, met / met, gap, gap, met |
| Classification accuracy | 3/4 (75%) |
| Defect precision / recall / F1 | 1/2 (50%) / 1/1 (100%) / 2/3 (66.7%) |
| False positive / false negative rate | 1/3 (33.3%) / 0/1 (0%) |
| Unknown / rejected / missing | 0 / 0 / 0 |
| Supported assessments / received | 4/4 |
| Verified evidence occurrences | 15/15 |
| Relevant implementation files retrieved at five | 3/3 |
| Input / output / total tokens | 2,789 / 602 / 3,391 |

The [baseline record](../benchmark/results/sandbox-baseline.json) summarizes this single sandbox review. The separate synthetic suite measures retrieval at labeled path and line coordinates. Both arms covered 14/14 targets. See the [benchmark specification](../benchmark/README.md).

## Phase 2G provider requests and recovery

GitHub tree, blob and PR reads, Jira issue reads and Gemini generation use the HTTP policy in `reviewiq/resilience.py`. The operation summary records provider, upstream status if known, category, retry eligibility, attempts, elapsed milliseconds, retry exhaustion and stop reason. An INFO log entry contains the safe summary. Gemini diagnostics can retain it with a saved review. Dashboard provider failures return HTTP 502 with the upstream details in `provider_error`. The benchmark JSON stores attempt reservations and structured failures. Its Markdown summarizes case outcomes and paired metrics.

| Condition | Behavior |
| --- | --- |
| 429, or GitHub 403 with rate-limit headers | Back off. Recognized structured daily, billing or zero-quota signals stop automatic retry. |
| HTTP 500, 502, 503, 504 | Retry within the policy and authorization limits. |
| Authentication, permission, malformed requests, unsupported operations | Stop with an actionable category. |
| Connection establishment and pool timeouts | Reads and generation can retry. |
| Other transient network or read/write timeouts | Reads can retry. Generation stops with `delivery_unknown` because processing may have begun. |

Backoff starts at 0.5 seconds and doubles, with up to one extra base interval of random jitter. Retry-After accepts seconds and HTTP dates. A GitHub reset timestamp can also set the earliest retry. A requested delay beyond the local delay or time limit ends the operation. HTTPX receives the remaining timeout at each attempt. A monotonic deadline bounds retry scheduling and is checked during response consumption. Synchronous socket operations can return control after the deadline. Each GitHub subrequest has its own budget.

Generation can incur duplicate costs after an upstream server error. One maximum attempt disables automatic retries. The benchmark also reserves an authorized slot before each transport attempt and protects one slot for every later pair.

The original full run contains only the exception class for dependency-aware case-09 and case-10. The pilot records the same class for case-01. Their upstream statuses are unknown. Separate dashboard 503s cannot identify these failures. The original runner wrote results after the final case.

The original full checkpoint had ten shared completions. Recovery retained its 22 successful rows and filled the two missing observations. Case-09 required one automatic retry after HTTP 503. Case-10 completed on its first recovery attempt. The recovered checkpoint has 12 shared completions and 24 distinct active observations. Only active observations contribute verdicts and findings.

Offline rescoring reproduced the final live metrics. Accuracy, precision, recall and F1 were 85%, 80%, 100% and 88.9% for legacy BM25 and 75%, 50%, 100% and 66.7% for dependency-aware-v1. All 64 submitted references were issued IDs. The small corpus and one scored observation per case and strategy limit comparisons. Source verification establishes provenance. It cannot establish whether a condition satisfies a business requirement. See the [verified checkpoint](phase-2-benchmark.md) and the [recovery format](../benchmark/README.md#recover-a-failed-or-interrupted-live-run).
