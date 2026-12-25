# ReviewIQ

### AI-Assisted Pull Request Review with Jira Integration and Retrieval-Augmented Generation

ReviewIQ is a local, AI-assisted code review application that evaluates GitHub pull requests against Jira Cloud acceptance criteria using repository-aware code retrieval and source-verified evidence.

It helps developers identify potential requirement violations, understand the impact of code changes across multiple files, and inspect the evidence behind AI-generated findings before merging a pull request.

**Version:** v1.0.0

[Features](#key-features) · [System Architecture](#system-architecture) · [Getting Started](#getting-started) · [Evaluation](#performance-and-evaluation) · [Documentation](#documentation)

---

## Problem Statement

Consider a developer implementing a fix to prevent duplicate payment processing.

The proposed implementation rejects every payment ID that already exists in the database. While this prevents duplicate successful payments, it also prevents customers from retrying previously failed payments.

The business requirements might specify that:

- Successful payments must never be processed twice.
- Pending payments must not be processed again.
- Failed payments must remain eligible for an explicit retry.
- Existing payment attempt history must be preserved.

Understanding whether the implementation satisfies these requirements may involve inspecting the modified code, existing business rules, related services, and test cases across the repository.

ReviewIQ brings this information together into a single review workflow.

---

## Key Features

- **GitHub Integration** — Fetch pull request metadata, changed files, and source revisions.
- **Jira Cloud Integration** — Automatically identify linked Jira tickets and extract acceptance criteria.
- **Retrieval-Augmented Generation (RAG)** — Retrieve relevant repository code to support AI-assisted assessments.
- **Persistent Knowledge Base** — Store repository snapshots, source chunks, and vector embeddings using PostgreSQL and pgvector.
- **Incremental Indexing** — Reuse compatible source chunks and embeddings across repository revisions.
- **Semantic Code Search** — Retrieve relevant implementation details using local Jina code embeddings.
- **Revision-Aware Analysis** — Compare the original and proposed implementations using verified Git revisions.
- **Requirement-Level Assessment** — Evaluate individual acceptance criteria using Gemini.
- **Evidence Validation** — Verify AI-generated citations against the supplied source code.
- **Inline Findings** — Display eligible findings alongside changed code with suggested corrections.
- **Review History** — Reopen saved reviews, compare revisions, and export reports as JSON.
- **Offline Demonstration** — Explore the review workflow without external API credentials.

---

## Technology Stack

| Component | Technology |
|---|---|
| Backend | Python 3.12, FastAPI |
| Frontend | HTML, CSS, JavaScript |
| AI Provider | Google Gemini |
| Retrieval Architecture | Retrieval-Augmented Generation (RAG) |
| Embedding Model | Jina Embeddings v2 Base Code |
| Embedding Runtime | ONNX Runtime |
| Vector Database | PostgreSQL 16, pgvector |
| Local Review Storage | SQLite |
| External Integrations | GitHub REST API, Jira Cloud REST API |
| Infrastructure | Docker, Docker Compose |
| Testing | Python unittest, Node.js, Playwright |

---

## System Architecture

ReviewIQ supports an offline demonstration, Classic reviews, and persistent indexed reviews. The dashboard allows reviewers to inspect available evidence before requesting an AI assessment.

```mermaid
flowchart TD
    A["Local Dashboard"] --> B["Sample PR"]
    A --> C["Paste JSON"]
    A --> D["GitHub PR and Jira Criteria"]

    B --> E["Fixed Sample Rules"]
    C --> F["Classic Review"]
    D -->|Default| F
    D -->|Indexed| G["Base and Head Retrieval"]

    F --> H["Collect Evidence"]
    G --> H

    H -->|AI Off| I["Inspect Evidence"]
    H -->|Consent and Eligible| J["Gemini Assessment"]

    J --> K["Validate Citations and Results"]

    E --> L["Review Findings in Dashboard"]
    I --> L
    K --> L

    L --> M["Reviewer Decides on the PR"]
    L -->|Saved Reports| N["Reopen, Export or Review Latest"]
```

### Complete System Workflow

#### 1. Review Initiation

The reviewer opens the local dashboard and selects **New review**.

ReviewIQ supports three input methods:

| Input | Description |
|---|---|
| Sample review | Explore predefined examples using deterministic checks. |
| JSON input | Supply a pull request diff, ticket details, and source context manually. |
| GitHub and Jira import | Retrieve a real pull request and its linked Jira ticket. |

For a GitHub import, the reviewer enters a pull request number and optionally enables indexed repository context and Gemini assessment.

#### 2. GitHub Pull Request Retrieval

The FastAPI backend communicates with the GitHub REST API to retrieve:

- Pull request title and description.
- Source and target branches.
- Repository identity.
- Changed files.
- Added and removed lines.
- Git commit identifiers.

The backend parses the pull request diff and identifies the modified source locations.

#### 3. Jira Requirement Extraction

ReviewIQ identifies a Jira issue key from the pull request title or branch name.

For example:

```text
Pull request: PAY-1 Simplify duplicate payment validation
Branch: feature/PAY-1-duplicate-validation
Jira issue: PAY-1
```

The Jira Cloud integration retrieves the corresponding ticket and extracts its acceptance criteria.

Each criterion becomes an individual review objective.

#### 4. Repository Revision Verification

For indexed reviews, ReviewIQ resolves and verifies the Git revisions involved in the pull request.

| Revision | Purpose |
|---|---|
| Target branch tip | Current commit of the destination branch |
| Comparison base | Common ancestor used for the pull request comparison |
| PR head | Proposed implementation |

The comparison base and PR head establish the source versions used for evidence collection.

This allows historical implementation details and proposed changes to be distinguished throughout the review.

#### 5. Repository Indexing

When indexed repository context is enabled, ReviewIQ checks whether compatible repository snapshots already exist in the knowledge base.

- Missing repository snapshots are acquired from GitHub.
- Source files are divided into smaller code chunks.
- Compatible existing chunks and embeddings are reused.
- New embedding inputs are processed locally.
- Source revision and file information are preserved.

Incremental indexing reduces repeated embedding computation when repository content remains unchanged.

#### 6. Vector Embedding Generation

ReviewIQ uses the following embedding configuration for indexed reviews.

| Property | Configuration |
|---|---|
| Model | `jinaai/jina-embeddings-v2-base-code` |
| Vector dimensions | 768 |
| Runtime | ONNX Runtime |
| Default indexed device | CPU |
| Vector storage | PostgreSQL with pgvector |
| Similarity measure | Cosine similarity |

The embedding model converts source code and retrieval queries into numerical vector representations.

These representations enable semantic matching between natural-language acceptance criteria and repository implementations.

#### 7. Semantic Code Retrieval

Each acceptance criterion is used to retrieve relevant source code from the indexed repository.

For example, a requirement stating that failed payments must remain retryable may require evidence from several files.

| File | Relevant information |
|---|---|
| `PaymentStore.cs` | Payment state and duplicate validation |
| `PaymentService.cs` | Payment execution and caller behavior |
| `RetryPolicy.cs` | Retry eligibility rules |
| `PaymentServiceTests.cs` | Expected retry behavior |
| `PaymentConcurrencyTests.cs` | Concurrent payment handling |

The default indexed configuration retrieves up to five matching chunks per acceptance criterion for each revision.

ReviewIQ also includes experimental retrieval strategies for comparing BM25, semantic search, dependency-aware retrieval, and hybrid ranking.

#### 8. Evidence Assembly

The backend combines the retrieved repository context with mandatory pull request changes.

The evidence assembly process includes:

- Verified changed lines.
- Original and proposed source excerpts.
- Relevant business logic.
- Related functions and callers.
- Supporting test cases.
- Source file paths and line numbers.
- Revision identities.
- Backend-generated evidence reference IDs.

Repeated evidence is deduplicated, and supporting context is selected within the configured request budget.

ReviewIQ distinguishes three evidence coverage states.

| State | Meaning |
|---|---|
| Complete | Mandatory changes are verified and supporting retrieval has no recorded degradation. |
| Degraded | Mandatory changes are available, but some supporting evidence is limited. |
| Incomplete | Required changed-code evidence cannot be fully established. |

Incomplete mandatory evidence blocks indexed AI generation. Degraded supporting evidence produces a warning and may still permit assessment.

#### 9. AI Assessment

The reviewer can choose between two indexed review actions.

**Prepare evidence**

- Retrieve and verify repository evidence.
- Display coverage information and limitations.
- Leave acceptance criteria unverified.
- Make no Gemini request.
- Create no saved review report.

**Run AI review**

- Prepare fresh repository evidence.
- Check generation eligibility and request limits.
- Send the selected information to Gemini with reviewer consent.
- Request structured assessments for the acceptance criteria.
- Validate the returned assessments.

Repository evidence provides additional context for Gemini to evaluate the proposed implementation.

#### 10. Citation and Assessment Validation

ReviewIQ validates the structured response returned by Gemini.

Validation includes:

- Acceptance criterion identifiers.
- Evidence reference identifiers.
- Source file locations.
- Git revision consistency.
- Proposed implementation evidence.
- Missing or duplicate assessments.
- Inline finding eligibility.
- Pull request freshness for indexed reviews.

Unsupported assessments are rejected or left unverified.

Findings with eligible cited additions are displayed inline. Other accepted findings appear in the review summary.

Citation validation establishes the origin of the evidence. Behavioral correctness still requires independent verification.

#### 11. Review Results

Each acceptance criterion receives a review status.

| Status | Description |
|---|---|
| **Met** | The assessment concludes that the implementation satisfies the requirement. |
| **Gap** | A potential requirement violation has been identified. |
| **Unverified** | There is no accepted conclusion for the requirement. Manual inspection is required. |

The dashboard displays:

- Overall review summary.
- Acceptance criterion assessments.
- Changed files and code differences.
- Inline findings and suggested corrections.
- Supporting repository context.
- Source citations.
- Evidence coverage and review diagnostics.

The reviewer can inspect the underlying code before deciding whether to approve the pull request.

#### 12. Review Persistence and Export

Completed eligible reviews are stored locally in SQLite.

Saved reports preserve their original:

- Pull request identity.
- Jira requirements.
- Repository revisions.
- Retrieved evidence.
- Assessment results.
- Findings and citations.
- Review configuration and diagnostics.

Reviewers can:

- Reopen previous reports without additional provider calls.
- Export reports as JSON.
- Compare historical findings.
- Request a review of the latest pull request revision.

A fresh review retrieves current inputs and preserves the earlier report.

ReviewIQ never automatically merges pull requests, publishes GitHub comments, modifies source files, or updates Jira tickets.

---

## Review Modes

| Capability | Offline Sample | Classic Review | Indexed Review |
|---|---|---|---|
| Predefined demonstration | Yes | — | — |
| JSON input | — | Yes | — |
| GitHub integration | No | Yes | Yes |
| Jira integration | No | Yes | Yes |
| Request-specific retrieval | No | Yes | Yes |
| Persistent repository index | No | No | Yes |
| Incremental embedding reuse | No | No | Yes |
| Indexed base and head retrieval | No | No | Yes |
| Gemini assessment | No | Optional | Optional |
| Deterministic sample checks | Yes | No | No |

Classic review is the initial dashboard workflow.

Indexed review can be enabled using **Use indexed repository context** during a GitHub import.

---

## Getting Started

### Prerequisites

For the offline demonstration:

- Python 3.12
- A modern web browser
- PowerShell for the commands below

Additional requirements for indexed reviews:

- Docker Desktop
- PostgreSQL with pgvector
- Local Jina embedding model
- GitHub and Jira Cloud credentials
- Gemini API credentials for optional AI assessment

### 1. Clone the Repository

```powershell
git clone https://github.com/Amanraj0911/ReviewIQ.git
cd ReviewIQ
```

### 2. Create a Virtual Environment

```powershell
python --version

python -m venv .venv

$py = '.\.venv\Scripts\python.exe'
```

### 3. Install Dependencies

```powershell
& $py -m pip install -r requirements.txt
```

### 4. Start the Offline Demonstration

```powershell
$env:PYTHON_DOTENV_DISABLED = '1'

$env:REVIEWIQ_DATA = Join-Path $env:TEMP ([guid]::NewGuid().ToString())

& $py -m uvicorn reviewiq.app:app --host 127.0.0.1 --port 8787
```

Open the application in your browser.

**http://127.0.0.1:8787**

The offline sample works without GitHub credentials, Jira credentials, Docker, an embedding model, or a Gemini API key.

Stop the server using `Ctrl+C`.

---

## Sample Review Walkthrough

The built-in demonstration uses synthetic C# payment-processing code and deterministic assessment rules.

1. Open the sample pull request **#142**.
2. Inspect the Jira acceptance criteria.
3. Select **AC 2** to examine the retry-related finding.
4. Follow the supporting reference to `RetryPolicy.cs`.
5. Select **Compare without context** to observe how missing evidence affects the assessment.
6. Restore repository context.
7. Select **View fix** and then **Test the fix**.
8. Compare the original and corrected sample results.

The sample demonstrates how repository context can help explain a requirement violation.

**Test the fix** compares predefined sample implementations. Repository test execution is separate from the review workflow.

---

## Configuration

Start a fresh PowerShell terminal before configuring live integrations.

Create a local `.env` file from the provided template if one does not already exist.

```powershell
if (-not (Test-Path .env)) {
    Copy-Item .env.example .env
}
```

### Environment Variables

| Variable | Purpose |
|---|---|
| `GITHUB_REPO` | GitHub repository in owner/repository format |
| `GITHUB_TOKEN` | GitHub access token |
| `JIRA_SITE` | Jira Cloud site |
| `JIRA_EMAIL` | Jira account email |
| `JIRA_TOKEN` | Jira API token |
| `JIRA_CRITERIA_FIELD` | Optional acceptance criteria field |
| `GEMINI_API_KEY` | Gemini API authentication |
| `GEMINI_MODEL` | Gemini model supporting structured output |
| `REVIEWIQ_PG_PASSWORD` | Local PostgreSQL password |
| `REVIEWIQ_KB_MODEL_DIR` | Local embedding model directory |

Follow the detailed [Local Setup Guide](docs/local-setup.md) for database initialization, migrations, embedding model provisioning, and indexed review configuration.

See the [Dashboard Guide](docs/dashboard.md) for the configured review workflow.

---

## API Overview

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/api/reviews` | Create a Classic review |
| POST | `/api/reviews/prepare` | Prepare indexed repository evidence |
| POST | `/api/reviews/persistent` | Run an indexed AI review |
| GET | `/api/reviews` | Retrieve review history |
| GET | `/api/reviews/{id}` | Open a saved review |
| POST | `/api/reviews/{id}/latest` | Review the latest revision |

### Example — Prepare Indexed Evidence

```json
{
  "number": 1
}
```

### Example — Run an Indexed AI Review

```json
{
  "number": 1,
  "use_ai": true
}
```

AI-enabled requests can transmit selected repository and ticket information to Gemini and may incur API charges.

---

## Performance and Evaluation

ReviewIQ includes a retrieval benchmarking framework and a separate requirement correctness evaluation framework.

### Retrieval Benchmark

The synthetic retrieval benchmark contains 36 queries across four repositories and eight immutable revisions.

The following measurements represent 16 held-out queries with labeled relevant evidence.

| Retrieval Strategy | Recall@5 | Precision@5 | MRR@5 | nDCG@5 |
|---|---:|---:|---:|---:|
| BM25 | 71.9% | 23.75% | 0.557 | 0.586 |
| Semantic Search | **93.8%** | **30.00%** | **0.846** | **0.818** |
| Hybrid Retrieval | **93.8%** | **30.00%** | 0.771 | 0.797 |

### Key Observations

- Semantic retrieval achieved 93.8% recall@5 on the held-out positive queries.
- Semantic search ranked the first relevant result higher on average than hybrid retrieval at five results.
- Hybrid retrieval achieved higher recall at three results.
- Semantic and hybrid retrieval returned irrelevant results when the requested implementation was absent.
- Retrieval quality and requirement assessment correctness are evaluated independently.

The V1 indexed workflow uses semantic retrieval with a Top-K value of five per acceptance criterion per revision.

These measurements describe the synthetic benchmark and do not establish general production accuracy.

[Detailed Retrieval Benchmark](docs/persistent-benchmark.md)

### Requirement Correctness Evaluation

A controlled payment-processing sandbox was used to evaluate whether ReviewIQ could identify an intentionally introduced behavioral regression.

The proposed change replaced the existing retry eligibility check.

**Original implementation**

```csharp
if (!RetryPolicy.CanRetry(payment.Status))
{
    return false;
}
```

**Proposed implementation**

```csharp
return false;
```

The proposed implementation prevents failed payments from reaching the retry logic.

One historical Gemini V5 assessment produced the following results.

| Acceptance Criterion | Expected | AI Assessment |
|---|---|---|
| Prevent duplicate successful payments | Met | Met |
| Prevent duplicate pending payments | Met | Met |
| Preserve failed-payment retries | Gap | Met |
| Retain existing payment history | Met | Met |

An independent C# execution investigation confirmed the regression.

| Revision | Passed | Failed |
|---|---:|---:|
| Original implementation | 17 | 0 |
| Proposed implementation | 15 | 2 |

The historical assessment contained valid source references but incorrectly approved the retry requirement.

This investigation demonstrated that successful evidence retrieval and citation validation cannot independently establish behavioral correctness.

ReviewIQ therefore preserves source evidence, exposes assessment limitations, and leaves final approval decisions with the reviewer.

[Detailed Requirement Correctness Evaluation](docs/requirement-correctness.md)

---

## Testing

The project includes automated tests covering:

- GitHub and Jira integration.
- Pull request parsing.
- Repository indexing.
- Embedding generation and reuse.
- Semantic and hybrid retrieval.
- Evidence assembly.
- Citation validation.
- Review persistence.
- Provider failure handling.
- Dashboard rendering and browser interactions.

### Run the Python Test Suite

```powershell
$py = '.\.venv\Scripts\python.exe'

$env:PYTHON_DOTENV_DISABLED = '1'

$env:REVIEWIQ_DATA = Join-Path $env:TEMP ([guid]::NewGuid().ToString())

& $py -B -m unittest discover -s tests -v
```

### Generate and Test the Standalone Demo

The renderer tests require Node.js 22.

```powershell
$demo = Join-Path $env:TEMP ("ReviewIQ-" + [guid]::NewGuid().ToString() + ".html")

& $py -B make_demo.py $demo

node tests/demo.test.cjs $demo
```

Open the generated HTML file to explore four precomputed sample results.

### V1 Release Verification

| Verification | Recorded Result |
|---|---|
| Clean release Python suite | 399 passed, 72 skipped |
| Archive-enabled Python suite | 422 passed, 49 skipped |
| Previously verified integration tests | 43 passed |
| Standalone demo generation | Passed |
| Node.js renderer tests | Passed |
| Chrome browser verification | 6 scenario groups passed |

The archive-enabled suite includes the clean-release tests. Additional integration tests were recorded separately.

Optional integrations require their documented dependencies and configuration.

---

## Security and Privacy

ReviewIQ is designed for local, single-user operation.

- Application services bind to the loopback interface.
- Integration credentials are managed through server-side configuration.
- GitHub and Jira integrations perform read-only operations.
- Gemini assessment is optional.
- The dashboard requests confirmation before AI-enabled reviews.
- Repository source, embeddings, and reports may persist locally in plaintext.
- Gemini requests may transmit ticket information, pull request metadata, code changes, and selected repository context to Google.
- Direct Classic API reruns can inherit the previously saved Gemini configuration.

Keep credentials, local databases, source caches, and exported reports private.

The application does not provide multi-user authentication and should remain restricted to a trusted local environment.

---

## Project Structure

```text
ReviewIQ/
├── reviewiq/                     # Backend application
│   ├── app.py                    # FastAPI routes
│   ├── connectors.py             # External integrations
│   ├── embeddings.py             # Local embedding generation
│   ├── knowledge.py              # Persistent knowledge base
│   ├── incremental.py            # Incremental indexing
│   ├── semantic.py               # Semantic retrieval
│   ├── hybrid.py                 # Hybrid retrieval
│   ├── review_context.py         # Evidence assembly
│   ├── preparation.py            # Indexed review preparation
│   ├── persistent_prompt.py      # Gemini prompt construction
│   ├── persistent_review.py      # Indexed review orchestration
│   ├── engine.py                 # Assessment validation
│   └── store.py                  # Local review persistence
├── web/                          # Dashboard frontend
├── benchmark/                    # Retrieval and correctness evaluation
├── tests/                        # Automated test suites
├── docs/                         # Technical documentation
├── infra/postgres/               # Database initialization and migrations
├── examples/                     # Sample review inputs
├── compose.yaml                  # PostgreSQL and pgvector configuration
├── requirements.txt              # Python dependencies
├── .env.example                  # Environment configuration template
└── make_demo.py                  # Standalone demo generator
```

The structure above highlights the principal application components.

---

## Known Limitations

- AI-generated assessments can contain false positives and false negatives.
- Valid citations do not guarantee correct interpretation of source code.
- Semantic retrieval can return irrelevant code when relevant evidence is absent.
- Large repositories and context limits may reduce supporting evidence coverage.
- AI assessment depends on external provider availability and API limits.
- ReviewIQ does not automatically execute arbitrary repository test suites.
- The application currently supports local, single-user operation.

---

## Future Improvements

- Revision-matched CI test-result integration.
- Independent verification of AI-generated assessments.
- Improved handling of incomplete repository evidence.
- Stronger server-side consent enforcement across all review workflows.
- Automated pull request review triggers through GitHub webhooks.
- Secure multi-user deployment.

These capabilities are outside the current V1 release.

---

## Documentation

| Document | Description |
|---|---|
| [Architecture](docs/architecture.md) | System design and component responsibilities |
| [Local Setup](docs/local-setup.md) | Installation and environment configuration |
| [Dashboard](docs/dashboard.md) | User interface and review workflow |
| [Knowledge Base](docs/knowledge-base.md) | Persistent repository storage |
| [Local Embeddings](docs/local-embeddings.md) | Jina model configuration |
| [Incremental Indexing](docs/incremental-indexing.md) | Snapshot comparison and embedding reuse |
| [Semantic Search](docs/semantic-search.md) | Vector similarity retrieval |
| [Hybrid Retrieval](docs/hybrid-retrieval.md) | Ranking and retrieval experiments |
| [Review Preparation](docs/review-preparation.md) | Evidence preparation workflow |
| [Evidence Policy](docs/evidence-policy.md) | Evidence availability and validation rules |
| [Persistent Review](docs/persistent-review.md) | Indexed AI assessment pipeline |
| [Retrieval Benchmark](docs/persistent-benchmark.md) | Retrieval evaluation and measurements |
| [Requirement Correctness](docs/requirement-correctness.md) | Behavioral assessment evaluation |

---

## Engineering References

The following projects were reviewed as architectural references during development.

- [CodeRubric](https://github.com/i-am-sushant/CodeRubric)
- [CodeCrow](https://github.com/rostilos/CodeCrow)
- AI Code Reviewer

ReviewIQ's implementation and sample data were developed independently.

Third-party icon attribution is available in [LICENSE-icons.txt](LICENSE-icons.txt).

---

## Author

**Aman Raj**

[GitHub](https://github.com/Amanraj0911)
