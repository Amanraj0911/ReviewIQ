# Reviewing a pull request in the dashboard

## Four-minute offline demo

Use the [sample startup commands](../README.md#try-the-sample) or the fixture server below. Leave Gemini off. Both use the real dashboard and API. The PR, Jira requirements and policy are synthetic. The sample runs deterministic checks on C# fragments without compiling or executing them.

| Time | Show | Explain |
| --- | --- | --- |
| 0:00–0:35 | Open sample PR **#142** and **Jira requirements** for PAY-1234. | The new test checks duplicate successful payments. The ticket also promises that failed payments can be retried. |
| 0:35–1:20 | Open **AC 2** and follow the finding into the diff. | At PaymentService.cs line 40, any existing payment triggers a duplicate return. A failed record also satisfies this condition. The gateway never sees its retry. |
| 1:20–2:00 | Follow the historical citation to RetryPolicy.cs line 5. Select **Compare without context**, then restore context. | The policy permits a failed payment. Without the policy the sample marks the check Unverified. Seeing a policy alone cannot prove that a caller uses it. |
| 2:00–2:40 | Choose **View fix → Test the fix**. Compare the guard and the updated result. | The corrected path consults the retry policy. Passing the supplied checks leaves open questions such as concurrent requests. |
| 2:40–3:10 | Open **History**, select a previous run and show **Export**. | The initial preview is unsaved. Subsequent checks save separate snapshots. Opening one reads its old evidence without calling a provider. |
| 3:10–4:00 | Explain indexed review. If using the fixture server, select **New review → Import from GitHub and Jira Cloud**, enter **7**, enable **Use indexed repository context** and choose **Prepare evidence**. | On a configured import the server pins both revisions, checks all changed lines and retrieves up to five supporting chunks per criterion per side using Jina and pgvector. Here external services, indexing and retrieval are simulated. Preparation leaves all checks Unverified and saves no report. |

PR 7 is available only on the fixture server. Never enter that number on a configured server for this demo. For a presentation without Python, the [standalone file](../README.md#tests) replays four precomputed sample states. It has no live import or persistent server history.

## Try it without external services

From the project root in PowerShell, use the existing base virtual environment. This fixture starts a loopback FastAPI server on a free port, provides synthetic PR **7** in `fictional/sample` and seeds one historical Hybrid result. It uses mock GitHub, Jira, Gemini, indexing and retrieval with temporary SQLite history. Open the printed address and press Enter in the terminal when finished. No model, Docker or Playwright installation is needed for this walkthrough.

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
.\.venv\Scripts\python.exe -B tests\dashboard_browser.py --serve
~~~

### Manual UI checklist

Use the **fixture server above** for these checks. Only PR 7 is supplied. Use AI only on the indexed path in this fixture.

| Action | Expected behavior |
| --- | --- |
| Open the sample, inspect RetryPolicy.cs, compare without context, restore context and test the fix | The original has one gap. Removing context leaves a check unverified. The fixed sample with context has no detected gap. |
| Open Connections, then paste the provided sample JSON in New review | Connections reports setting presence only. Manual input without AI needs human review. Neither sample nor JSON offers indexed context. |
| Choose GitHub and Jira Cloud, enter 7 and turn off Classic repository context | The Classic import shows the ticket and diff without AI. The indexed and Gemini options start unchecked. |
| Select indexed context on a new GitHub import | The Classic context control disappears. No algorithm, model or result-count controls appear. |
| Check Gemini, edit the number, restore 7 and select Prepare evidence | Consent clears. There is one preparation POST. The workspace shows two files, four changed lines, selected ranges and three unverified requirements. History does not grow. |
| Start a new indexed PR 7 review, check Gemini, then double-click Run AI review | One generation POST includes preparation. Controls are locked during processing. The scripted review has one met, one gap and one unverified check. |
| Open AC 2 and select each citation | The removed retry check and added `return False` are on different revisions of gate.py line 2. Only the proposed line has an inline finding. |
| Open AC 3 and expand Review details | The result explains uncertainty. Details show Semantic, K of 5, pinned revisions, mandatory and supporting coverage. |
| Open History, select the original Hybrid report and export JSON | Opening reads the saved review by ID. The report shows Hybrid and K of 2. Export preserves the stored data. |
| Cancel Review latest revision, reopen and consent again | Cancellation makes no POST. The confirmed request creates a new report with Hybrid and K of 2. The original remains unchanged. |
| Navigate using Tab, Enter and Escape, then try a narrow viewport | Focus is visible, dialogs can be dismissed before submission, cards wrap and long code scrolls horizontally. |

## Start the configured dashboard

Use a fresh PowerShell session in the repository root with the existing CPU environment, verified [local Jina files](local-embeddings.md), an already migrated and running PostgreSQL/pgvector knowledge base and the [server settings](review-preparation.md#local-requirements-and-lifecycle). Configure GitHub and Jira for read-only access. Gemini is optional and requires server-side `GEMINI_API_KEY` and `GEMINI_MODEL`. Never paste credentials in the dashboard. Connections does not test reachability.

~~~powershell
$env:REVIEWIQ_KB_MODEL_DIR=(Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m uvicorn reviewiq.app:app --host 127.0.0.1 --port 8787
~~~

Open http://127.0.0.1:8787 and stop the process with Ctrl+C. Keep the service on loopback. Starting the dashboard does not run migrations. Only use approved data. Even with Gemini off, a configured indexed request can read GitHub and Jira and store source and vectors locally. SQLite reports, cached source, PostgreSQL data and exported JSON contain sensitive plaintext. The standalone HTML walkthrough only contains samples.

## Choose the scope

Classic remains the default. It uses the original request-local retriever when context is enabled. Samples use local rules unless Gemini is selected. Pasted JSON and Classic GitHub imports with AI off produce evidence-only reports. The indexed option is available only for GitHub PRs. Use a single Jira key in the PR title or branch.

| Dashboard action | Endpoint | Request |
| --- | --- | --- |
| Sample, JSON or Classic GitHub | `POST /api/reviews` | Existing source, optional number or data, context and AI flags |
| Indexed, AI off | `POST /api/reviews/prepare` | `{"number":7}` |
| Indexed, consented | `POST /api/reviews/persistent` | `{"number":7,"use_ai":true}` |
| Open history or one result | `GET /api/reviews` or `GET /api/reviews/{id}` | No provider activity |
| Review latest | `POST /api/reviews/{id}/latest` | `{"use_ai":true}` for Persistent, `{}` for Classic |

The dashboard omits retrieval settings. The [preparation service](review-preparation.md) uses the pinned Jina CPU encoder and exact pgvector cosine search with Semantic and K of 5 per criterion and side. Changed lines have a separate mandatory budget. The server verifies pins, paths, side, source and citations. It never switches to another algorithm to hide a failure. The [limited synthetic benchmark](persistent-benchmark.md) gave Semantic and Hybrid the same held-out Recall@5 and Precision@5. Semantic ranked relevant results earlier on MRR@5 and nDCG@5. BM25, Hybrid and dependency-aware implementations remain available for internal comparisons and compatible callers. These measurements concern retrieval. They cannot establish Gemini accuracy or production correctness.

## Read results and recover safely

- **Evidence prepared** shows the Jira criteria, changed paths, selected source ranges and coverage. Preparation returns no diff bodies, source excerpts or citable IDs. No assessment ran and no report was saved. A later AI submission obtains fresh inputs.
- **Run AI review** authorizes sending Jira information, acceptance criteria, PR metadata, changes and selected code to external Gemini. Charges may apply. A new or changed input needs fresh consent. Generation runs its own preparation once. Missing mandatory changes or an oversized prompt prevent dispatch. Limited supporting evidence can permit assessment if mandatory changes are complete.
- **Met, Gap and Unverified** refer to the supplied checks. Read the cited lines and test the reasoning. A missing answer, rejected citation or explicit uncertainty requires human verification, even with zero gaps. Search matches do not prove a verdict. A supporting line can appear for multiple criteria. Source counts refer to selected excerpt windows. Review details shows diagnostics when available. A summary finding lacks an eligible inline anchor.
- **History** lists up to 30 immutable saved reports. Completed reviews can contain unverified requirements. Incomplete, skipped and entirely unusable persistent results are unsaved. Older reports may lack identity or citation provenance. Opening a report does no recomputation. Latest requires a verified repository identity. The server fetches current revisions and restores the saved settings, including historical alternatives. Every Gemini rerun needs renewed consent.
- **Errors** distinguish blocked generation, discarded responses and failure to save. The dashboard allows one review at a time per tab and never resubmits on failure. Its `X-ReviewIQ-Single-Attempt: 1` header limits the provider connector to one Gemini attempt. Read-only provider operations retain their bounded retry policy. The synchronous service exposes no progress percentages or cancellation guarantee. Closing a tab can leave processing in progress. Check History and provider usage before repeating an interrupted request. A missing history entry cannot establish that no charge occurred. There is no cross-tab deduplication.

ReviewIQ assists human reviewers. Inspect the actual code and run the relevant tests before merging.

## Reproduce verification

Use separate PowerShell sessions for tests and configured use. The offline suite skips opt-in integrations. The standalone build below writes a unique file to the temporary directory.

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='0'
$env:REVIEWIQ_DATA=Join-Path $env:TEMP ([guid]::NewGuid().ToString())
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -q
$demo = Join-Path $env:TEMP ("ReviewIQ-" + [guid]::NewGuid().ToString() + ".html")
.\.venv\Scripts\python.exe -B make_demo.py $demo
node tests\demo.test.cjs $demo
~~~

The browser runner starts and stops the isolated FastAPI fixture, builds a temporary standalone file and captures 11 PNGs in `test-results/phase3h4c`. Use a fresh copy to preserve earlier screenshots. The runner checks actual interactions plus injected errors and synthetic validator reports. It requires Node, the Node Playwright package and installed Chrome. If `node -p "require.resolve('playwright')"` succeeds, skip the optional package installation below.

~~~powershell
# Optional one-time installation with npm access
npm install --prefix .\test-results\browser-tools --no-save --package-lock=false playwright@1.57.0
$env:NODE_PATH = (Resolve-Path .\test-results\browser-tools\node_modules).Path
~~~

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_BROWSER_CHANNEL='chrome'
.\.venv\Scripts\python.exe -B tests\dashboard_browser.py
~~~

The separate legacy smoke script needs the Python Playwright binding (`.\.venv\Scripts\python.exe -m pip install playwright` during optional provisioning). With the [sample server](../README.md#try-the-sample) running on loopback and installed Chrome, run these in another terminal.

~~~powershell
$env:REVIEWIQ_BROWSER_CHANNEL='chrome'
$py = '.\.venv\Scripts\python.exe'
$demo = Join-Path $env:TEMP ("ReviewIQ-" + [guid]::NewGuid().ToString() + ".html")
& $py -B make_demo.py $demo
& $py -B tests/browser_smoke.py http://127.0.0.1:8787
& $py -B tests/browser_smoke.py ([uri]::new($demo).AbsoluteUri)
~~~

The following two opt-in tests use real CPU inference and separate Docker Compose projects with mocked provider HTTP and temporary SQLite storage. The fixture retains each test volume. No development database configuration is used.

~~~powershell
$env:PYTHON_DOTENV_DISABLED='1'
$env:REVIEWIQ_TEST_POSTGRES='1'
$env:REVIEWIQ_TEST_MODEL_CPU='1'
$env:REVIEWIQ_TEST_MODEL_CUDA='0'
$env:REVIEWIQ_KB_MODEL_DIR=(Resolve-Path .\models\jina-v2-code).Path
.\.venv-embedding-cpu\Scripts\python.exe -B -m unittest discover -s tests -p 'test_*integration.py' -k test_preparation_integration -k test_persistent_review_integration -v
~~~
