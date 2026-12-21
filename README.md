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

## Bring your own diff

Choose **New review → Paste a PR, ticket and source files as JSON**. Edit the prefilled example. Each file has a path and unified patch beginning with an @@ header and accurate line counts. Sources map paths to base-revision text. The optional source snapshot is used to search for evidence. For real inputs with Gemini off, the app displays the retrieved evidence and marks the requirements unverified. The sample rules never run on arbitrary code.

## Optional network connections

Use a personal sandbox repo and a test Jira project. From PowerShell, run the following once.

~~~powershell
Copy-Item .env.example .env
notepad .env
~~~

| Setting | How to fill it |
| --- | --- |
| GITHUB_REPO | One allowed repository in owner/repo format |
| GITHUB_TOKEN | Optional on public repositories. For a private repository grant read access to pull requests, contents and metadata only. |
| JIRA_SITE | Tenant hostname such as example.atlassian.net without a scheme or slash |
| JIRA_EMAIL, JIRA_TOKEN | Email and API token for a Jira Cloud account with issue read access using basic authentication |
| JIRA_CRITERIA_FIELD | Optional customfield_12345 containing plain text or an Atlassian document with one criterion per line |
| GEMINI_API_KEY, GEMINI_MODEL | A key and model ID available to your account that support generateContent with JSON responses. Use the model ID without the models/ prefix. |
| EMBEDDING_MODEL_DIR | Optional local Sentence Transformers model directory. Leave empty for local BM25 search. |

Restart the server after editing settings. **Connections** checks for setting presence only. **New review → Import from GitHub and Jira Cloud** accepts a PR number. Put a single uppercase Jira key such as PAY-1234 in the branch or PR title. Use a configured criteria field or end the Jira description with an Acceptance Criteria heading and one item per line. Missing criteria fall back to a single summary check with a visible warning.

The Gemini checkbox is off by default. Turning it on sends the ticket, changed code and retrieved excerpts to Google. API usage may incur charges. Keep tokens in .env, out of Git, screenshots, prompts and pasted examples. The app never posts a review or updates Jira. Keep it bound to loopback. There is no multi-user authentication.

## How it works

| Module | Responsibility |
| --- | --- |
| reviewiq/app.py | FastAPI routes, local origin checks and provider error responses |
| reviewiq/connectors.py | Read GitHub PR metadata, patches, Git trees and blobs. Flatten Jira documents and call Gemini when enabled. |
| reviewiq/domain.py | Parse hunk counts and keep separate old and new line numbers |
| reviewiq/index.py | Split files into 48-line windows with a 12-line overlap. Rank using BM25. Optionally combine local embedding and lexical rankings using reciprocal rank fusion. |
| reviewiq/engine.py | Prepare the review prompt, handle the sample checks, validate findings and mark unsupported criteria unknown |
| reviewiq/store.py | SQLite storage for the most recent 30 reports and up to 500 cached source blobs keyed by repository and blob SHA |
| web/ | Browser dashboard built with plain JavaScript and CSS |

The default path needs no vector service. For optional hybrid retrieval, install sentence-transformers in the virtual environment and provide a trusted, locally downloaded compatible model via EMBEDDING_MODEL_DIR. Embeddings are recalculated per request. The hybrid path has not been tested with a real model.

### Constraints to know

- A live import compares base and head SHAs before and after reading the changed files. It rejects patchless or incomplete diffs, more than 40 changed files and more than 80,000 patch characters.
- Live retrieval reads the pinned PR head and considers up to 30 supported source files of at most 60 KB each ranked by path overlap. It returns up to five matching excerpts. Sample and manual source files represent historical base context. Windows contain complete lines and are capped at 3,500 characters. Longer individual lines are skipped.
- Open **History** to view the stored result. **Review latest revision** fetches the current PR and Jira ticket for that saved GitHub review, checks the configured repository name and its GitHub ID, and saves a new result. Reports created before repository IDs were stored support viewing and export. Historical replay would require a complete immutable input set.
- A supported verdict must point to an added line. Cited text must match a complete retrieved line after trimming whitespace, and that line must match the original snapshot at its recorded location. Excerpts in exported reports include their side and revision when available. Checks without usable evidence become unknown. A supported verdict still needs human judgment. Removal-only changes need human review.
- History, cached code and exported JSON contain plaintext. Close the app and remove the local .data directory to clear stored reviews and cached sources. Exported reports are separate.
- This first slice uses synchronous requests, FastAPI, JavaScript and SQLite. Next milestones include a GitHub App webhook, durable background jobs, an incrementally updated pgvector index and an evaluation set. ASP.NET Core and Next.js are not part of this build.

## Tests

Run these from the project root with your virtual environment active.

~~~sh
python -m unittest discover -s tests -v
python make_demo.py
node tests/demo.test.cjs
~~~

The backend tests use simulated GitHub, Jira and Gemini responses and a temporary database. The Node test checks rendering and interactions with a minimal DOM substitute. It does not check visual layout. A real browser test is provided separately. With the app running and default sample settings, run it in another terminal.

~~~sh
python -m pip install playwright
python -m playwright install chromium
python tests/browser_smoke.py
~~~

For an honest benchmark, label test PRs before running the model, include clean changes and compare the same model with retrieval on and off. Count correct findings, false alarms, missed defects and unverified cases separately. Report sample size alongside any rate.

## References

The feature design was inspired by [CodeRubric](https://github.com/i-am-sushant/CodeRubric), [CodeCrow](https://github.com/rostilos/CodeCrow) and [AI Code Reviewer](https://github.com/AmelBecic/ai-code-reviewer). The implementation and sample data were written independently for this project. Icons are from Lucide under the notices in LICENSE-icons.txt.

Provider documentation for [GitHub PRs](https://docs.github.com/en/rest/pulls/pulls), [Git trees](https://docs.github.com/en/rest/git/trees), [Jira Cloud issues](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issues/) and [Gemini generation](https://ai.google.dev/api/generate-content).
