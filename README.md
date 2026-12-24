# ReviewIQ

Review a GitHub pull request against a Jira Cloud ticket and the surrounding code. Version 0.1 is a read-only local prototype. It includes an offline C# example, an optional live import, a review history and a dashboard for inspecting the evidence.

## Run it on Windows

1. Extract the complete archive. Use Python 3.11 or newer. Development used Python 3.12.
2. Double-click **start.cmd**. The first run creates a virtual environment and installs packages from PyPI. Keep the console open.
3. Visit **http://127.0.0.1:8787**. Stop with Ctrl+C.

Alternatively, run the following commands from the extracted project directory in PowerShell.

~~~powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn reviewiq.app:app --host 127.0.0.1 --port 8787
~~~

On macOS or Linux use the following.

~~~sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn reviewiq.app:app --host 127.0.0.1 --port 8787
~~~

## First review in two minutes

1. Open the workspace. The sample PR is designed to prevent duplicate payments. The guard at PaymentService.cs line 40 rejects every existing record.
2. Open **RetryPolicy.cs** in the finding. Line 5 allows failed payments to retry. The guard breaks Jira criterion 2. Open the criterion for the explanation.
3. Select **Compare without context**. With no policy excerpt, the sample marks the retry check unverified. Turn context back on.
4. Select **View fix** and **Test the fix**. This loads a second diff, calls the sample checker again and preserves the original code. The corrected guard uses the existing retry policy.
5. Open **History** to compare runs. **Export** downloads the current report as JSON. The initial preview is unsaved.

The sample uses narrow deterministic checks written for this fixture. It demonstrates the review workflow. It cannot quantify AI performance, prove correctness or establish that a payment flow is safe under concurrency. The C# fragments are example data, not a compiled payment service.

The standalone HTML file is a separate offline walkthrough of four saved sample outputs. It requires no installation. The Python application computes results and supports real inputs.

## Indexed GitHub reviews (Phase 3H.4C)

Open **New review → Import from GitHub and Jira Cloud**. Classic remains the default. Select **Use indexed repository context** to verify changes against the comparison base and PR head. The server uses Semantic retrieval with five results per query and side. The [synthetic benchmark](docs/persistent-benchmark.md) supports this provisional choice for retrieval. Final review accuracy needs separate evaluation.

- **Prepare evidence** reads GitHub and Jira and may store code and vectors locally. It shows changed paths, selected ranges and coverage. All requirements remain unverified. There is no Gemini call or saved review.
- **Run AI review** requires fresh consent to send ticket information, acceptance criteria, changes and relevant source to Gemini. Charges may apply. Preparation is included. Missing mandatory changes block generation.
- Follow citations in **Jira requirements** and open **Review details** for scope and limitations. Unverified checks need manual review even with zero gaps. **History** opens stored results. Persistent **Review latest revision** needs fresh consent and retains the original settings.

See the [dashboard walkthrough](docs/dashboard.md) for the CPU environment, offline PR 7 demo, test commands, failure handling and verification checklist. ReviewIQ assists human reviewers. Even a fully cited result cannot guarantee production correctness.

## Optional local PostgreSQL and pgvector (Phase 3A)

Classic reviews, SQLite history and the offline benchmark work with Docker stopped. Indexed reviews require the PostgreSQL knowledge base. Phase 3A provides connectivity, extension initialization and an operator health check.

Use Docker Desktop with the Linux engine running (WSL 2 on Windows), Docker Compose with `up --wait` support, and the existing Python virtual environment. From the project root, update that environment with `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.

Open your local `.env` in an editor. If it already exists, append only the `REVIEWIQ_PG_*` block from `.env.example`. For a new installation, copy the example once. Generate a unique password in a password manager and enter it locally. Single-quote values that contain a dollar sign so Compose treats them literally. Using a long random URL-safe password avoids differences in dotenv quoting.

| Variable | Default | Use |
| --- | --- | --- |
| `REVIEWIQ_PG_HOST` | `127.0.0.1` | Python client host. Compose publishes only on IPv4 loopback. |
| `REVIEWIQ_PG_PORT` | `5432` | Published port and Python client port. The container listens on 5432. |
| `REVIEWIQ_PG_DATABASE` | `reviewiq` | Dedicated database created on first boot. |
| `REVIEWIQ_PG_USER` | `reviewiq` | Local bootstrap role. For database and role names use up to 63 letters, digits or underscores, starting with a letter or underscore. |
| `REVIEWIQ_PG_PASSWORD` | Empty | An empty value disables the Python probe. Compose requires a password to start. |
| `REVIEWIQ_PG_TIMEOUT` | `5` | Connection timeout in seconds, from 2 to 30. |

Run the following in PowerShell. The quiet configuration check avoids rendering the resolved password.

~~~powershell
docker compose config --quiet
docker compose up -d --wait postgres
.\.venv\Scripts\python.exe -m reviewiq.postgres
docker compose stop postgres
~~~

The CLI returns `healthy` with exit code 0 after login, `SELECT 1`, a check for the installed extension and a vector distance calculation. Other results return exit code 1.

| Probe result | What to check |
| --- | --- |
| `not_configured` | The password setting is empty. This is expected for a SQLite-only setup. |
| `invalid_configuration` | Check the host, port, timeout and identifier formats above. |
| `database_unavailable` | Check Docker Desktop, the port, the database and the credentials for this volume. |
| `pgvector_unavailable` | PostgreSQL answered. Check the extension and vector operator in the selected database. |

The upstream PostgreSQL 16 image is pinned by tag and digest. The entrypoint executes the mounted SQL when it creates a cluster. For an **existing compatible ReviewIQ volume**, start the service with the credentials and database name already provisioned, then apply the same file explicitly. It is safe to repeat this command. Run the Python probe again afterward.

~~~powershell
docker compose exec -T postgres sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f /docker-entrypoint-initdb.d/10-vector.sql'
~~~

The default project uses the named volume `reviewiq_postgres_data`. A stop, restart or ordinary `docker compose down` preserves its contents. Keep the same Compose project name to reuse that volume. Changing initialization settings in `.env` does not rotate an existing role's password or rename an existing database. If port 5432 is occupied, set `REVIEWIQ_PG_PORT=55432`, run `docker compose up -d --wait postgres` and repeat the probe.

Keep environment files, dumps and Docker inspection output private. Store any local exports under the ignored `backups/` directory. Local Docker administrators can inspect container settings and volume data. The bootstrap role has administrative privileges for local initialization.

### Isolated database integration test

Default unittest discovery runs the mocked probe tests and skips Docker integration. To exercise real PostgreSQL, run the following from the project root. This test generates its own credentials and chooses a published loopback port. It requires no changes to your `.env`.

~~~powershell
$env:REVIEWIQ_TEST_POSTGRES = '1'
try {
    .\.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_postgres_integration.py -v
} finally {
    Remove-Item Env:REVIEWIQ_TEST_POSTGRES
}
~~~

The test creates a uniquely named Compose project, verifies a committed marker across restart and container recreation, and enables pgvector twice in a second isolated database. It stops and removes the test container and prints the retained test volume name. Each invocation retains one volume.

## Persistent knowledge base (Phase 3B)

The optional PostgreSQL store records repositories by stable GitHub ID, files by commit and path, manual chunks by source line range, and supplied vectors by model configuration. Phase 3B adds the storage API and migrations. Reviews continue to use their existing retrieval and SQLite history.

To provision your development database, first confirm its configured host, port and database name locally. From the project root, start the Phase 3A service if needed, check for `healthy`, then explicitly apply the schema.

~~~powershell
docker compose up -d --wait postgres
.\.venv\Scripts\python.exe -m reviewiq.postgres
.\.venv\Scripts\python.exe -m reviewiq.migrate
~~~

The first migration creates the `reviewiq_kb` schema. Run the last command again to verify that zero migrations are pending. A failed migration rolls back. The [knowledge base reference](docs/knowledge-base.md) covers identity, checksums, transaction boundaries, completion criteria, indexes and future model compatibility.

To run both database integration suites in newly created, isolated Docker projects:

~~~powershell
$env:REVIEWIQ_TEST_POSTGRES = '1'
try {
    .\.venv\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*integration.py' -v
} finally {
    Remove-Item Env:REVIEWIQ_TEST_POSTGRES
}
~~~

The suites generate their own database credentials and retain their named test volumes. Ordinary unittest discovery skips these tests unless explicitly enabled.

## Local embeddings (Phase 3C)

An explicit snapshot command can now generate provenance-checked chunks and normalized local vectors. The CPU path uses the pinned Jina code model through ONNX Runtime in a separate virtual environment. Source sealing and embedding readiness have independent checks. A repeat of a ready snapshot skips generation. Ordinary reviews retain their existing BM25 and dependency-aware paths. See the [setup, snapshot format and verification commands](docs/local-embeddings.md).

## Persistent semantic search (Phase 3D)

Search an already embedded revision locally with the [Python API and CLI](docs/semantic-search.md). The CPU query encoder uses the same pinned Jina artifacts as the snapshot writer. PostgreSQL ranks verified source chunks by exact cosine distance. Classic reviews continue to use request-local retrieval.

## Persistent hybrid retrieval (Phase 3E)

Use the [local hybrid API and CLI](docs/hybrid-retrieval.md) to combine BM25, exact Jina cosine search and lexical dependency hints for one embedded revision. Weighted reciprocal rank fusion produces a ranked list with the source lines, branch scores, ranks and contributions for each hit. This independent command uses the Phase 3C CPU environment. Classic retrieval can still use locally configured request-local embeddings.

## Incremental repository indexing (Phase 3F)

The [indexing CLI and Python API](docs/incremental-indexing.md) accept a complete local manifest or a pinned GitHub commit. Supply a sealed baseline SHA to reuse compatible boundaries and embedding values. Each revision has its own source files, chunks and search coverage. The GitHub loader indexes a bounded, explicitly reported source scope. Its verification uses mocked GitHub responses. The isolated integration tests exercise PostgreSQL, pgvector and the local Jina CPU model.

## Persistent retrieval benchmark (Phase 3G)

The [36-query synthetic benchmark](docs/persistent-benchmark.md) measures retrieval and indexing separately from the [Phase 2 Gemini verdict benchmark](docs/phase-2-benchmark.md). Across 16 held-out queries with evidence, semantic search and default hybrid both reached 93.75% macro recall at five. Semantic had higher MRR at five (.846 vs .771), while hybrid had higher recall at three (.906 vs .823). Both returned five irrelevant chunks for each of two held-out queries without evidence. These small local experiments leave live reviews and production defaults unchanged.

## Revision-aware review context (Phase 3H.2)

The [opt-in Python assembler](docs/review-context.md) verifies PR changes against two sealed snapshots before retrieving supporting evidence for each criterion. Removing a call can also remove the words that brought its file into search results. Changed lines therefore have their own budget and remain visible even when search misses the file. Indexed dashboard reviews use this assembler. The assembler itself makes no Gemini requests.

The [evidence policy](docs/evidence-policy.md) explains when a missing citation or incomplete diff blocks a verdict, how to inspect per-criterion search diagnostics and how to reproduce the isolated CPU checks.

## Persistent review preparation (Phase 3H.4A)

`POST /api/reviews/prepare` accepts a GitHub PR number and optional retrieval settings. It resolves the comparison base, indexes missing GitHub snapshots and reports verified evidence coverage. The [preparation guide](docs/review-preparation.md) includes the local requirements, observed CPU timings, API example and isolated verification commands. A configured request reads GitHub and Jira and can write to the selected PostgreSQL knowledge base. The tests mock both providers and use disposable test projects with retained volumes.

This endpoint performs no Gemini generation and creates no review history entry. The indexed dashboard uses this route when Gemini is off.

## Persistent RAG review (Phase 3H.4B)

`POST /api/reviews/persistent` uses the same preparation settings. AI is off by default. Explicit `use_ai: true` authorizes sending the ticket, PR metadata and selected source to the configured Gemini model for an eligible review. A configured request can incur charges. Completed results use local SQLite history. The existing dashboard review and preparation routes keep their defaults.

See the [persistent review guide](docs/persistent-review.md) for the request, consent requirements, prompt limits and synthetic tests. Verification uses mocked GitHub, Jira and Gemini HTTP with real local indexing and storage.

## Bring your own diff

Choose **New review → Paste a PR, ticket and source files as JSON**. Edit the prefilled example. Each file has a path and unified patch beginning with an @@ header and accurate line counts. Sources map paths to base-revision text. The optional source snapshot is used to search for evidence. For real inputs with Gemini off, the app displays the retrieved evidence and marks the requirements unverified. The sample rules never run on arbitrary code.

## Optional network connections

Use a personal sandbox repo and a test Jira project. From PowerShell, run the following once.

~~~powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
~~~

| Setting | How to fill it |
| --- | --- |
| GITHUB_REPO | One allowed repository in owner/repo format |
| GITHUB_TOKEN | Optional on public repositories. For a private repository grant read access to pull requests, contents and metadata only. |
| JIRA_SITE | Tenant hostname such as example.atlassian.net without a scheme or slash |
| JIRA_EMAIL, JIRA_TOKEN | Email and API token for a Jira Cloud account with issue read access using basic authentication |
| JIRA_CRITERIA_FIELD | Optional customfield_12345 containing plain text or an Atlassian document with one criterion per line |
| GEMINI_API_KEY, GEMINI_MODEL | A key and model ID available to your account that support structured JSON output on generateContent. Use the model ID without the models/ prefix. |
| EMBEDDING_MODEL_DIR | Optional local Sentence Transformers model directory. Leave empty for local BM25 search. |
| REVIEWIQ_DIAGNOSTICS | Optional. Set to `1` to include validation diagnostics in new Gemini reports. Omit it or use `0` to disable capture. |

Restart the server after editing settings. **Connections** checks for setting presence only. **New review → Import from GitHub and Jira Cloud** accepts a PR number. Put a single uppercase Jira key such as PAY-1234 in the branch or PR title. Use a configured criteria field or end the Jira description with an Acceptance Criteria heading and one item per line. Missing criteria fall back to a single summary check with a visible warning.

The Gemini checkbox is off by default. Turning it on sends the ticket, changed code and retrieved excerpts to Google. API usage may incur charges. Keep tokens in .env, out of Git, screenshots, prompts and pasted examples. The app never posts a review or updates Jira. Keep it bound to loopback. There is no multi-user authentication.

## Dependency-aware retrieval

With Classic repository context enabled, ReviewIQ selects up to five excerpts. It uses the existing BM25 index, the Jira description, summary and individual criteria, changed paths, both sides of modified statements, surrounding lines and function names from hunk headers. On GitHub imports, proposed source around edited lines gets first priority. Removed calls can lead to a helper definition even when the proposed code no longer mentions it. Calls to the edited method can lead to its consumers.

ReviewIQ avoids overlapping ranges and limits each likely test file to one excerpt. Missing changed files and incomplete coverage produce warnings. A symbol match is a heuristic. Names can coincide across unrelated modules, and the available files may omit a dependency. A cited quotation still has to pass the separate evidence checks.

For the [offline comparison at the same pinned head](docs/architecture.md#phase-2d-offline-evaluation), implementation file recall at five excerpts improved from 0/3 to 3/3. The subsequent live review retrieved all three files. Gemini quoted visible text at different coordinates on all four assessments, motivating backend-resolved references.

## Gemini response contract

New reviews use `review-v4` with JSON Schema in `generationConfig.responseJsonSchema` and `responseMimeType` set to `application/json`. The model returns one object per criterion in order. Each requires a one-based integer `criterion`, a `status`, a nonblank `reason` of 1–700 characters and an `evidence` array. Omit unused optional fields. JSON null is invalid.

| Verdict | Evidence and findings |
| --- | --- |
| `met` | Cite positive support in proposed code. Omit the finding. |
| `gap` | Cite a conflict in proposed code. Provide an actionable finding when possible. |
| `unknown` | Explain what is missing, send an empty array and omit the finding. |

Before calling Gemini, ReviewIQ assigns a case-sensitive E identifier to every eligible line. The prompt places each ID beside the code. A diff marker indicates an addition (`+`), unchanged context (`=`) or deletion (`-`). Excerpts identify the head or base side. Hunk headers, blank lines and lines longer than 3,500 characters cannot be cited.

For met or gap, return one to five distinct IDs as strings. Copy only the ID without a diff marker. At least one reference must resolve to proposed code. Deleted rows and historical excerpts can supplement that evidence. An unknown ID, a historical-only set or a missing source leaves the requirement unverified. A gap can independently request inline placement with an added-line ID. The backend resolves the coordinates and complete quotations from the review inputs.

A synthetic single-criterion response illustrates the format. Each real request has its own IDs.

~~~json
[
  {
    "criterion": 1,
    "status": "gap",
    "reason": "The early exit bypasses the eligibility check for every entry.",
    "evidence": ["E8RjX61p5oWs", "EB0MkZCtgE3k", "E7D8x6NYnATs"],
    "finding": {
      "title": "Restore the eligibility check",
      "anchor": "EB0MkZCtgE3k"
    }
  }
]
~~~

Open a Jira requirement to see its reason, resolved evidence IDs, complete source quotations, side, revision when known and links to the corresponding diff or repository lines. A supported gap appears inline only when its finding names a valid added line. Otherwise it appears as a summary above the files. **Verified references establish what the supplied code says. A reviewer still needs to check the reasoning.** A test in an excerpt may never have run. Older assessments may have only a saved location. See the [contract and sanitized baseline](docs/architecture.md#structured-gemini-assessments).

The Gemini catalog allows at most 4,096 input rows across diffs and excerpts, including headers and blank lines. Larger reviews stop before generation. Split an oversized change into smaller reviews. The five-excerpt retrieval limit is unchanged. The [offline prompt comparison](docs/architecture.md#phase-2e-offline-comparison) reports UTF-8 sizes only.

Gemini's structured output guides the response shape. ReviewIQ independently checks types, lengths, duplicate IDs, changed lines and evidence. A missing reason still rejects that entry. If Gemini refuses the structured request, ReviewIQ reports the failure and stops without retrying in plain JSON mode. Check the configured model's structured output support and request size. Existing history retains its original results and recorded prompt version.

Google documents the [generateContent REST fields](https://aistudio.google.com/api-reference/generate-content), [supported JSON Schema features and limits](https://aistudio.google.com/docs/structured-output), and [Gemini 3.5 Flash-Lite capabilities](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite).

## Investigate a Gemini review

1. Stop the server. In the project directory, enable diagnostics for one PowerShell session and start the existing environment.

   ~~~powershell
   $env:REVIEWIQ_DIAGNOSTICS = "1"
   .\.venv\Scripts\python.exe -m uvicorn reviewiq.app:app --host 127.0.0.1 --port 8787
   ~~~

2. Refresh the dashboard and open **Connections**. Check that local Gemini diagnostics are enabled and verify the configured repository. To use BM25, leave `EMBEDDING_MODEL_DIR` unset or empty.
3. Open **New review**, select **Import from GitHub and Jira Cloud**, enter the PR number, leave indexed context off and enable Classic repository context. With permission to send the data and incur charges, select Gemini and choose **Run AI review**. An existing GitHub report with a verified repository ID and both options enabled also supports **Review latest revision**. This fetches current inputs and calls Gemini again.
4. Expand **Review diagnostics**. Check for `review-v4` and the unique evidence line count and compare the model, head SHA, criteria, retrieval mode and excerpts with the earlier report. Compare accepted, rejected, missing and model-reported unknown counts. Under **Repository retrieval**, check for `dependency-aware-v1`. Open S1–S5 where available to compare each excerpt with its selection reasons. Inspect each requirement and follow every quotation. Check whether the proposed control flow supports the explanation. Review summary placement codes separately from evidence rejections.
5. Stop the server with Ctrl+C, set `$env:REVIEWIQ_DIAGNOSTICS = "0"`, and restart. For a persistent change, edit the setting in your local `.env` and restart in a shell without an overriding process setting.

**Reading the counts.** Received counts entries in the model's array. Accepted counts final supported met and gap assessments. A valid explicit unknown is shown separately. Rejected counts failed entries, grouped by their first failure. A duplicate can also invalidate an earlier result. Missing lists criteria with no valid matching ID in the response. An invalid ID can therefore produce both an unassigned rejection and a missing criterion. Indices start at zero and criterion IDs at one.

The report keeps details for the first 30 rejected entries and aggregate counts for all of them. Safe details include field names, JSON types and fixed error codes. Diagnostic data excludes provider headers, credentials, raw responses, prompts, source text, quotations and exception messages. The surrounding report and full JSON export still contain ticket and code data. Share only the `diagnostics` object for troubleshooting. Disabling capture leaves earlier reports readable. Older reports cannot acquire diagnostics retroactively.

Retrieval diagnostics list source IDs, fixed selection reasons, candidate criterion IDs and the total source character count. They omit query text, symbol names, paths and code. A criterion ID there indicates a strong lexical match. New evidence failures include `INVALID_EVIDENCE_ID`, `DUPLICATE_EVIDENCE_ID`, `SOURCE_UNAVAILABLE`, `REVISION_MISMATCH` and `HISTORICAL_ONLY`. Finding placement failures appear separately. For older `QUOTE_MISMATCH` reports, the panel may show `WHITESPACE_ONLY`, `DIFFERENT_LINE`, `PARTIAL_QUOTE` or `OTHER`. These categories explain rejection without saving the rejected quotation. They never correct a citation or change the verdict.

Only completed Gemini reviews have a diagnostics panel when capture is enabled. A provider failure or malformed top-level response still returns an error before a report can be saved. See [validation stages](docs/architecture.md#local-review-diagnostics) for code meanings.

## How it works

| Module | Responsibility |
| --- | --- |
| reviewiq/app.py | FastAPI routes, local origin checks and provider error responses |
| reviewiq/connectors.py | Read GitHub PR metadata, patches, Git trees and blobs. Flatten Jira documents and call Gemini when enabled. |
| reviewiq/domain.py | Parse hunk counts and keep separate old and new line numbers |
| reviewiq/index.py | Build complete source windows and changed-line candidates. Combine BM25, optional local embeddings, dependency hints, criterion matches and diversity. |
| reviewiq/evidence.py | Assign review-specific line IDs, validate excerpt provenance and prepare labeled source lines |
| reviewiq/engine.py | Prepare the review prompt, handle the sample checks, validate findings and mark unsupported criteria unknown |
| reviewiq/store.py | SQLite storage for the most recent 30 reports and up to 500 cached source blobs keyed by repository and blob SHA |
| web/ | Browser dashboard built with plain JavaScript and CSS |

The Classic path needs no vector service. For optional hybrid retrieval, install sentence-transformers in the virtual environment and provide a trusted, locally downloaded compatible model via EMBEDDING_MODEL_DIR. Embeddings are recalculated per request. The hybrid path has not been tested with a real model.

### Constraints to know

- A live import compares base and head SHAs before and after reading the changed files. It rejects patchless or incomplete diffs, more than 40 changed files and more than 80,000 patch characters.
- Classic GitHub retrieval reads the pinned PR head and considers up to 30 supported source files of at most 60 KB each. Eligible changed paths come first, with ties ordered by path overlap and then path. It returns up to five non-overlapping excerpts. Sample and manual source files represent historical base context. Windows contain complete lines and are capped at 3,500 characters. Longer individual lines are skipped.
- Open **History** to view the stored result. **Review latest revision** fetches the current PR and Jira ticket for that saved GitHub review, checks the configured repository name and its GitHub ID, and saves a new result. Reports created before repository IDs were stored support viewing and export. Historical replay would require a complete immutable input set.
- A proposed diff reference can point to an unchanged context row. A removal alone cannot establish the new behavior. If the proposed code is absent, inspect the change manually.
- History, cached code and exported JSON contain plaintext. Close the app and remove the local .data directory to clear stored reviews and cached sources. Exported reports are separate.
- The local prototype uses synchronous requests, FastAPI, JavaScript and SQLite. Phase 2 added opt-in diagnostics, structured Gemini assessments, verified line references, inline and summary findings, dependency-aware retrieval, a labeled benchmark and bounded provider retries. Phase 3 adds PostgreSQL indexing, retrieval commands and opt-in indexed reviews. The hosted stack is described in the [architecture](docs/architecture.md#planned-hosted-architecture).

## Tests

Run these from the project root with your virtual environment active.

~~~sh
python -m unittest discover -s tests -v
python make_demo.py
node tests/demo.test.cjs
~~~

The [indexed dashboard checks](docs/dashboard.md#reproduce-verification) run Node Playwright against an isolated server with synthetic PRs and temporary history.

The backend suite includes offline benchmark, scoring and recovery tests. It uses simulated providers and temporary storage. The Node test checks rendering and interactions in a minimal DOM. To test both dashboard entry points in a browser, build the demo above and install the optional test tools in the active virtual environment.

~~~sh
python -m pip install playwright
python -m playwright install chromium
~~~

For the browser tests, start a sample server in one PowerShell terminal with an unused loopback port and a fresh history directory.

~~~powershell
$env:PYTHON_DOTENV_DISABLED = '1'
$env:REVIEWIQ_DATA = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
python -m uvicorn reviewiq.app:app --host 127.0.0.1 --port 8787
~~~

From another terminal in the project root with the virtual environment active, run both suites. Stop the sample server with Ctrl+C when finished.

~~~powershell
python tests/browser_smoke.py http://127.0.0.1:8787
$sampleUri = [uri]::new((Resolve-Path ReviewIQ-Demo.html).Path).AbsoluteUri
python tests/browser_smoke.py $sampleUri
git diff --check develop
~~~

## References

The feature design was inspired by [CodeRubric](https://github.com/i-am-sushant/CodeRubric), [CodeCrow](https://github.com/rostilos/CodeCrow) and [AI Code Reviewer](https://github.com/AmelBecic/ai-code-reviewer). The implementation and sample data were written independently for this project. Icons are from Lucide under the notices in LICENSE-icons.txt.

Provider documentation for [GitHub PRs](https://docs.github.com/en/rest/pulls/pulls), [Git trees](https://docs.github.com/en/rest/git/trees), [Jira Cloud issues](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issues/) and [Gemini generation](https://ai.google.dev/api/generate-content).

## Accuracy benchmark

The [offline requirement correctness benchmark](docs/requirement-correctness.md) evaluates all acceptance criteria, including missed defects, explicit abstentions, rejected answers and provider failures. Run `.\.venv\Scripts\python.exe -B -m benchmark.correctness validate` to check the 32 synthetic scenarios. Run `.\.venv\Scripts\python.exe -B -m benchmark.correctness history v5` to replay the sanitized four-criterion regression. Neither command makes a provider request.

From the repository root, run the paired offline retrieval benchmark using the existing environment.

~~~powershell
.\.venv\Scripts\python.exe -B -m benchmark.run --mode offline --out benchmark-results
~~~

The 12 labeled C#, Python and JavaScript scenarios use the same proposed snapshots for both arms. Offline mode measures retrieval. Mock mode exercises validation with scripted abstentions. The recovered live comparison measured Gemini on all 12 scenarios under each strategy, with 20 labeled criteria per arm. In Classic reports, “BM25” and “Hybrid” describe the scoring mode within dependency-aware retrieval. The legacy BM25 strategy is available in the benchmark.

| Live metric | Legacy BM25 | Dependency-aware-v1 |
| --- | ---: | ---: |
| Requirement accuracy | 85% | 75% |
| Defect precision / recall | 80% / 100% | 50% / 100% |
| F1 | 88.9% | 66.7% |
| Retrieval recall at five | 14/14 | 14/14 |

All 64 submitted evidence references identified catalog entries. Both arms still produced false findings. The [release benchmark](docs/phase-2-benchmark.md) gives denominators, recovery attempts, fingerprints and the offline rescoring command. The [benchmark guide](benchmark/README.md) describes the fixtures and how to run a separate evaluation.

### Provider retry settings

| Setting | Default | Accepted range |
| --- | ---: | --- |
| `REVIEWIQ_MAX_ATTEMPTS` | 3 | 1–6 attempts per operation, including the initial request |
| `REVIEWIQ_MAX_DELAY` | 8 | 0–60 seconds per backoff |
| `REVIEWIQ_TIMEOUT` | 45 | More than 0 and at most 300 seconds per operation |

The dashboard reports the provider, upstream status when available and an action for authentication, permission, quota, rate-limit, request, timeout or server errors. Temporary failures use exponential backoff with jitter within both delay and time budgets. A Gemini timeout after possible delivery warrants checking usage before another generation. Dashboard requests cap Gemini at one attempt. Direct API clients can opt into the same limit with the `X-ReviewIQ-Single-Attempt: 1` header.

The benchmark writes recoverable JSON checkpoints and pairs the arms on shared completed cases. The Phase 2 recovery is complete. Keep local observations and generated reports under the ignored `benchmark-results/` directory. Rescoring requires no provider access. A future live recovery requires a fresh authorized request budget. See the [checkpoint and recovery commands](benchmark/README.md#recover-a-failed-or-interrupted-live-run).
