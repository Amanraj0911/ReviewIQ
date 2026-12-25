# Running ReviewIQ locally

Start with the [offline sample](../README.md#try-the-sample). All paths here are relative to the repository root. Use a separate PowerShell session for live configuration so that the sample's `PYTHON_DOTENV_DISABLED` and temporary history settings do not carry over. On Windows, `start.cmd` is an alternative launcher that installs packages on first use. Use the manual commands to control installation.

On macOS or Linux, run these commands with Python 3.12.

~~~sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
PYTHON_DOTENV_DISABLED=1 REVIEWIQ_DATA="$(mktemp -d)" .venv/bin/python -m uvicorn reviewiq.app:app --host 127.0.0.1 --port 8787
~~~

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

Provider documentation for [GitHub PRs](https://docs.github.com/en/rest/pulls/pulls), [Git trees](https://docs.github.com/en/rest/git/trees), [Jira Cloud issues](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issues/) and [Gemini generation](https://ai.google.dev/api/generate-content).

### Provider retry settings

| Setting | Default | Accepted range |
| --- | ---: | --- |
| `REVIEWIQ_MAX_ATTEMPTS` | 3 | 1–6 attempts per operation, including the initial request |
| `REVIEWIQ_MAX_DELAY` | 8 | 0–60 seconds per backoff |
| `REVIEWIQ_TIMEOUT` | 45 | More than 0 and at most 300 seconds per operation |

The dashboard reports the provider, upstream status when available and an action for authentication, permission, quota, rate-limit, request, timeout or server errors. Temporary failures use exponential backoff with jitter within both delay and time budgets. A Gemini timeout after possible delivery warrants checking usage before another generation. Dashboard requests cap Gemini at one attempt. Direct API clients can opt into the same limit with the `X-ReviewIQ-Single-Attempt: 1` header.

## PostgreSQL and pgvector

Use a dedicated local database only for indexed reviews. The sample, Classic path and ordinary tests can run with Docker stopped. The following **operator setup** provisions local state. Integration tests use separate projects and do not need this database.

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

Run the following in PowerShell. The quiet configuration check avoids rendering the resolved password. The explicit pull downloads the pinned image. Skip it for an already cached image.

~~~powershell
docker compose config --quiet
docker compose pull postgres
docker compose up --pull never -d --wait postgres
.\.venv\Scripts\python.exe -m reviewiq.postgres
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

After a healthy probe, confirm the intended host, port, database and user before applying the schema. This command writes to that database.

~~~powershell
.\.venv\Scripts\python.exe -m reviewiq.migrate
~~~

The first migration creates the `reviewiq_kb` schema. Run the last command again to verify that zero migrations are pending. A failed migration rolls back. The [knowledge base reference](knowledge-base.md) covers identity, checksums, transaction boundaries, completion criteria, indexes and future model compatibility. Stop with `docker compose stop postgres` when finished.

## Indexed CPU environment

Use Python 3.12. Provision dependencies and the two [pinned artifacts](local-embeddings.md#windows-cpu-setup) explicitly on a connected machine, or supply an existing verified installation. The model command downloads missing artifacts. Do not run it during offline checks.

~~~powershell
python -m venv .venv-embedding-cpu
$cpu = '.\.venv-embedding-cpu\Scripts\python.exe'
& $cpu -m pip install --only-binary=:all: -r requirements.txt -r requirements-embedding-cpu.txt
& $cpu -m reviewiq.model_files models/jina-v2-code
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path .\models\jina-v2-code).Path
$env:REVIEWIQ_EMBED_DEVICE = 'cpu'
& $cpu -m uvicorn reviewiq.app:app --host 127.0.0.1 --port 8787
~~~

The indexed service uses CPU explicitly. `REVIEWIQ_EMBED_DEVICE` also controls snapshot CLI device selection. Keep the model folder separate from `EMBEDDING_MODEL_DIR`. A fresh indexed import needs the CPU runtime even with Gemini disabled. A sealed source can still support mandatory verification during an outage. Review the warnings if supporting retrieval is degraded. See [preparation](review-preparation.md), [context assembly](review-context.md) and [generation](persistent-review.md).

The [example environment](../.env.example) lists batch and chunk settings, retry limits and optional diagnostics. The persistent prompt guard charges one local unit per serialized request byte plus `REVIEWIQ_PERSISTENT_OUTPUT_TOKENS` (8,192 by default) against `REVIEWIQ_PERSISTENT_BUDGET` (131,072). This conservative ceiling is separate from actual provider token usage. `REVIEWIQ_DATA` selects the SQLite directory, defaulting to `.data`. Treat it and all exports as private.

## Verification

Use a fresh shell, an installed base environment and Node 22. These commands require neither model files nor archived results.

~~~powershell
$env:PYTHON_DOTENV_DISABLED = '1'
$env:REVIEWIQ_DATA = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
$env:EMBEDDING_MODEL_DIR = ''
$env:REVIEWIQ_TEST_ARCHIVES = '0'
$env:REVIEWIQ_TEST_ALL_SPLITS = '0'
$env:REVIEWIQ_TEST_POSTGRES = '0'
$env:REVIEWIQ_TEST_MODEL_CPU = '0'
$env:REVIEWIQ_TEST_MODEL_CUDA = '0'
$py = '.\.venv\Scripts\python.exe'
& $py -B -m unittest discover -s tests -v
$demo = Join-Path $env:TEMP ("ReviewIQ-" + [guid]::NewGuid().ToString() + ".html")
& $py -B make_demo.py $demo
node tests/demo.test.cjs $demo
~~~

See [browser checks](dashboard.md#reproduce-verification) for the two optional Playwright bindings. The Node renderer above has no npm dependencies.

- `REVIEWIQ_TEST_ARCHIVES=1` requires the original private Sandbox report, screening journals, observations and claim files. [Archive checks](minimum-screening.md#offline-verification) replay recorded data locally. Tests of mock delivery, failures, budgets, locking and sanitized history still run in a clean checkout.
- `REVIEWIQ_TEST_ALL_SPLITS=1` enables scoring that includes held-out cases. Keep it unset for normal regression and isolated CPU verification. Fixture integrity checks still verify fingerprints and split separation. This flag controls tests only. Benchmark CLIs have separate split options.
- The optional integration run below requires Docker Compose with the image from [compose.yaml](../compose.yaml) already cached, the CPU environment and local Jina files. The fixture uses an empty Compose env file, a generated password, an ephemeral loopback port and a unique project per fixture. It cannot pull an image. It removes test containers on normal exit and retains the named volumes. It ignores development database settings.

~~~powershell
$env:REVIEWIQ_TEST_POSTGRES = '1'
$env:REVIEWIQ_TEST_MODEL_CPU = '1'
$env:REVIEWIQ_KB_MODEL_DIR = (Resolve-Path .\models\jina-v2-code).Path
$env:REVIEWIQ_EMBED_DEVICE = 'cpu'
try {
    .\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*integration.py' -v
} finally {
    $env:REVIEWIQ_TEST_POSTGRES = '0'
    $env:REVIEWIQ_TEST_MODEL_CPU = '0'
}
~~~

## Classic retrieval and diagnostics

The following limits and V4 response format apply to Classic. For optional Classic embeddings, install `sentence-transformers` separately and set `EMBEDDING_MODEL_DIR` to a trusted local model. This optional path has no real-model verification in the V1 checks.

- A live import compares base and head SHAs before and after reading the changed files. It rejects patchless or incomplete diffs, more than 40 changed files and more than 80,000 patch characters.
- Classic GitHub retrieval reads the pinned PR head and considers up to 30 supported source files of at most 60 KB each. Eligible changed paths come first, with ties ordered by path overlap and then path. It returns up to five non-overlapping excerpts. Sample and manual source files represent historical base context. Windows contain complete lines and are capped at 3,500 characters. Longer individual lines are skipped.
- Open **History** to view the stored result. **Review latest revision** fetches the current PR and Jira ticket for that saved GitHub review, checks the configured repository name and its GitHub ID, and saves a new result. Reports created before repository IDs were stored support viewing and export. Historical replay would require a complete immutable input set.
- A proposed diff reference can point to an unchanged context row. A removal alone cannot establish the new behavior. If the proposed code is absent, inspect the change manually.

### Dependency-aware retrieval

With Classic repository context enabled, ReviewIQ selects up to five excerpts. It uses the existing BM25 index, the Jira description, summary and individual criteria, changed paths, both sides of modified statements, surrounding lines and function names from hunk headers. On GitHub imports, proposed source around edited lines gets first priority. Removed calls can lead to a helper definition even when the proposed code no longer mentions it. Calls to the edited method can lead to its consumers.

ReviewIQ avoids overlapping ranges and limits each likely test file to one excerpt. Missing changed files and incomplete coverage produce warnings. A symbol match is a heuristic. Names can coincide across unrelated modules, and the available files may omit a dependency. A cited quotation still has to pass the separate evidence checks.

For the [offline comparison at the same pinned head](architecture.md#phase-2d-offline-evaluation), implementation file recall at five excerpts improved from 0/3 to 3/3. The subsequent live review retrieved all three files. Gemini quoted visible text at different coordinates on all four assessments, motivating backend-resolved references.

### Gemini response contract

Classic AI reviews use `review-v4` with JSON Schema in `generationConfig.responseJsonSchema` and `responseMimeType` set to `application/json`. The model returns one object per criterion in order. Each requires a one-based integer `criterion`, a `status`, a nonblank `reason` of 1–700 characters and an `evidence` array. Omit unused optional fields. JSON null is invalid.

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

Open a Jira requirement to see its reason, resolved evidence IDs, complete source quotations, side, revision when known and links to the corresponding diff or repository lines. A supported gap appears inline only when its finding names a valid added line. Otherwise it appears as a summary above the files. **Verified references establish what the supplied code says. A reviewer still needs to check the reasoning.** A test in an excerpt may never have run. Older assessments may have only a saved location. See the [contract and sanitized baseline](architecture.md#structured-gemini-assessments).

The Gemini catalog allows at most 4,096 input rows across diffs and excerpts, including headers and blank lines. Larger reviews stop before generation. Split an oversized change into smaller reviews. The five-excerpt retrieval limit is unchanged. The [offline prompt comparison](architecture.md#phase-2e-offline-comparison) reports UTF-8 sizes only.

Gemini's structured output guides the response shape. ReviewIQ independently checks types, lengths, duplicate IDs, changed lines and evidence. A missing reason still rejects that entry. If Gemini refuses the structured request, ReviewIQ reports the failure and stops without retrying in plain JSON mode. Check the configured model's structured output support and request size. Existing history retains its original results and recorded prompt version.

Google documents the [generateContent REST fields](https://aistudio.google.com/api-reference/generate-content), [supported JSON Schema features and limits](https://aistudio.google.com/docs/structured-output), and [Gemini 3.5 Flash-Lite capabilities](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite).

### Investigate a Gemini review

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

The report keeps details for the first 30 rejected entries and aggregate counts for all of them. Safe details include field names, JSON types and fixed error codes. Diagnostic data excludes provider headers, credentials, raw responses, prompts, source text, quotations and exception messages. The surrounding report and full JSON export still contain ticket and code data. Inspect diagnostics for sensitive details before sharing. Disabling capture leaves earlier reports readable. Older reports cannot acquire diagnostics retroactively.

Retrieval diagnostics list source IDs, fixed selection reasons, candidate criterion IDs and the total source character count. They omit query text, symbol names, paths and code. A criterion ID there indicates a strong lexical match. New evidence failures include `INVALID_EVIDENCE_ID`, `DUPLICATE_EVIDENCE_ID`, `SOURCE_UNAVAILABLE`, `REVISION_MISMATCH` and `HISTORICAL_ONLY`. Finding placement failures appear separately. For older `QUOTE_MISMATCH` reports, the panel may show `WHITESPACE_ONLY`, `DIFFERENT_LINE`, `PARTIAL_QUOTE` or `OTHER`. These categories explain rejection without saving the rejected quotation. They never correct a citation or change the verdict.

Only completed Classic Gemini reviews have a diagnostics panel when capture is enabled. A provider failure or malformed top-level response still returns an error before a report can be saved. See [validation stages](architecture.md#local-review-diagnostics) for code meanings.
