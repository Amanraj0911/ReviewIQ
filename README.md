# ReviewIQ

ReviewIQ helps a reviewer check a pull request against a Jira Cloud ticket. A change can pass its new test and still break an existing rule. In the sample, a duplicate-payment guard also rejects legitimate retries. Follow the finding from the requirement to the changed line and the retry policy in another file.

This is a local, single-user review assistant. It reads GitHub and Jira, shows **Met**, **Gap** or **Unverified** for each requirement, and keeps the evidence with the report. The reviewer decides whether to approve the change. ReviewIQ never posts a review or updates a ticket.

## Try the sample

Use Python 3.12 and a modern browser. From the repository root in PowerShell, check that `python` resolves to that interpreter. Only the installation step needs package access.

~~~powershell
python --version
python -m venv .venv
$py = '.\.venv\Scripts\python.exe'
& $py -m pip install -r requirements.txt
$env:PYTHON_DOTENV_DISABLED = '1'
$env:REVIEWIQ_DATA = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
& $py -m uvicorn reviewiq.app:app --host 127.0.0.1 --port 8787
~~~

Open [the local dashboard](http://127.0.0.1:8787). In PR **#142**, open **AC 2**, inspect `RetryPolicy.cs`, then try **Compare without context**. Restore context and choose **View fix → Test the fix**. Use **History** to compare saved results. The initial preview is unsaved. Stop with Ctrl+C.

The [four-minute walkthrough](docs/dashboard.md#four-minute-offline-demo) uses deterministic checks on synthetic C# snippets. It needs no credentials, model, Docker or paid API. You can also paste a diff, ticket and base sources as JSON. With AI off, arbitrary inputs show evidence and leave verdicts unverified.

## How a review works

~~~mermaid
flowchart TD
    UI[JavaScript dashboard] --> API[FastAPI and Python]
    API --> Classic[Sample, JSON or Classic import]
    API --> Indexed[Indexed GitHub import]
    Cloud[GitHub PR and Jira criteria] --> Classic
    Cloud --> Indexed
    Classic --> Local[Sample rules or local retrieval]
    Indexed --> Pins[Verify comparison base and head]
    Pins --> KB[(PostgreSQL 16 and pgvector)]
    Jina[Jina ONNX on CPU] --> KB
    KB --> Evidence[Changed lines and matching source]
    Evidence --> UI
    Evidence -->|Consent| AI[Gemini]
    Local -->|Consent| AI
    Local --> Check[Validate evidence and findings]
    AI --> Check
    Check --> History[(SQLite reports)]
    History --> UI
~~~

1. **Import.** Classic is the initial mode. Choose **Use indexed repository context** for a GitHub PR to resolve its stable repository ID, comparison base, head and Jira criteria.
2. **Prepare evidence.** Index missing revisions, reuse compatible chunks and verify changed lines separately from search. **Prepare evidence** shows coverage without calling Gemini or saving a review.
3. **Assess with consent.** **Run AI review** prepares fresh evidence. The server resolves issued citation IDs to exact source, checks the proposed side and rejects unsupported references. Findings appear inline on eligible additions or in a summary. Incomplete mandatory evidence blocks generation. Limited supporting context is reported and may still permit generation. Stale results are discarded.
4. **Inspect and save.** Reopen immutable reports without provider calls, export JSON or confirm **Review latest revision** to fetch fresh inputs. SQLite keeps the latest 30 reports and up to 500 cached blobs.

**V1 indexed default (Configuration A)** uses pinned Jina v2 code embeddings (768 dimensions), exact cosine search, Semantic Top-K 5 per criterion per revision, `review-v5-persistent`, `rows-v1` and `existing-v1` allocation. Classic uses request-local retrieval and a separate V4 assessment contract. Missing dependencies never select another indexed strategy.

**Experimental** options include BM25 and hybrid comparisons on the indexed path, V6 behavioral assessment, grouped evidence and adaptive allocation. The dashboard offers no tuning controls. Hosted jobs, webhooks and GitHub publication remain [future work](docs/architecture.md#planned-hosted-architecture).

## Configure optional integrations

In a fresh terminal, copy [the template](.env.example) to `.env` only if absent. Use a permission-cleared repository and a test ticket. Restart after configuration. **Connections** checks setting presence only.

| Integration | Settings and prerequisites |
| --- | --- |
| GitHub | `GITHUB_REPO=owner/repository` and optional `GITHUB_TOKEN=<read-only-token>`. Put one uppercase Jira key such as PAY-1234 in the branch or PR title. |
| Jira Cloud | `JIRA_SITE=example.atlassian.net`, `JIRA_EMAIL=<account>`, `JIRA_TOKEN=<read-token>`. Use an Acceptance Criteria section or `JIRA_CRITERIA_FIELD`. |
| Gemini | Set `GEMINI_API_KEY=<key>` and `GEMINI_MODEL=<structured-output-model-id>` only for consented AI reviews. |
| Indexed context | Set `REVIEWIQ_PG_PASSWORD=<unique-local-password>`. Start the pinned Compose service, probe and migrate a dedicated database, then provision the separate CPU environment and set `REVIEWIQ_KB_MODEL_DIR=<absolute-model-directory>`. |

Follow the [local setup commands](docs/local-setup.md) and [configured dashboard guide](docs/dashboard.md#start-the-configured-dashboard). **Keep the server on loopback.** There is no multi-user authentication. Indexed preparation reads GitHub and Jira and can persist plaintext code and vectors. Enabling AI sends ticket details, PR metadata, changes and selected code to Google and may incur charges. Keep credentials, databases, reports and exports private.

## What the measurements show

These are historical measurements. Retrieval scores measure whether useful source was found. Citation checks establish provenance. Neither establishes that a verdict follows from the code.

| [Synthetic retrieval](docs/persistent-benchmark.md) at K = 5 | Recall | Precision | MRR | nDCG |
| --- | ---: | ---: | ---: | ---: |
| BM25 | .719 | .2375 | .557 | .586 |
| Semantic | .938 | .3000 | .846 | .818 |
| Hybrid | .938 | .3000 | .771 | .797 |

The 36-query study separated repositories and languages. The table averages 16 held-out queries with labeled evidence. Recall counts distinct targets and precision counts relevant chunks. Semantic and hybrid each filled all ten slots on two negative controls with irrelevant matches. Semantic ranked matches earlier on average at five. Hybrid had higher recall at three.

- **Behavioral error.** In the [historical payment review](docs/requirement-correctness.md), V5 got 3/4 criteria right and 16/16 references were valid. It incorrectly marked AC3 Met. The retry policy existed, but the proposed guard stopped failed payments from reaching it. This was a false negative.
- **Why retain A?** In the [synthetic development screen](docs/minimum-screening.md), 12 requests returned and only eight passed every assessment check. The screen used scripted candidates. Existing and adaptive allocation selected the same source coordinates on all 16 development cases. Two supplemental targets exceeded the five-citation cap. This partial comparison could not justify promotion or establish general accuracy.

## Tests

From the repository root with the base environment installed, use Node.js 22 for the renderer. These checks use temporary history and mocked providers.

~~~powershell
$py = '.\.venv\Scripts\python.exe'
$env:PYTHON_DOTENV_DISABLED = '1'
$env:REVIEWIQ_DATA = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
& $py -B -m unittest discover -s tests -v
$demo = Join-Path $env:TEMP ("ReviewIQ-" + [guid]::NewGuid().ToString() + ".html")
& $py -B make_demo.py $demo
node tests/demo.test.cjs $demo
~~~

Open the generated HTML for four precomputed sample results. See [test prerequisites and opt-ins](docs/local-setup.md#verification), [browser checks](docs/dashboard.md#reproduce-verification) and [benchmark protocols](benchmark/README.md). A clean copy needs no private experiment records.

## Engineering references

[Architecture](docs/architecture.md) · [Incremental indexing](docs/incremental-indexing.md) · [Semantic search](docs/semantic-search.md) · [Evidence policy](docs/evidence-policy.md) · [Persistent review](docs/persistent-review.md) · [Classic benchmark](docs/phase-2-benchmark.md)

Design references include [CodeRubric](https://github.com/i-am-sushant/CodeRubric), [CodeCrow](https://github.com/rostilos/CodeCrow) and [AI Code Reviewer](https://github.com/AmelBecic/ai-code-reviewer). ReviewIQ's implementation and sample data were written independently. See the [Lucide icon notices](LICENSE-icons.txt).
