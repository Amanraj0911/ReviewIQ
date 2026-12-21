# Working on ReviewIQ

## Product objectives

Review GitHub pull requests against linked Jira requirements and surrounding code. A reviewer should be able to follow a finding to the changed line, the requirement, and the exact source evidence. The planned service will support webhooks, incremental repository indexing, retrieval-augmented generation (RAG), cross-file impact analysis, inline GitHub comments, history, and quality analytics.

## Architecture decisions

- The working prototype runs locally with FastAPI, synchronous Python adapters, a plain JavaScript dashboard, and SQLite. Keep the payment walkthrough, manual import, and evidence-only mode working through migrations.
- The target uses ASP.NET Core for the public API, Python for review and indexing jobs, Next.js for the dashboard, PostgreSQL with pgvector for durable data and retrieval, Tree-sitter for code structure, and Gemini for assessments. Use Docker Compose for development and GitHub Actions for CI. Introduce Redis or RabbitMQ when a measured need justifies them.
- Treat a saved report as an immutable result. A latest review resolves the original repository and PR server-side and captures fresh inputs. Historical replay requires a complete immutable input set. See [the architecture](docs/architecture.md).

## Implementation conventions

- Work in focused branches based on develop. Keep provider I/O in adapters, diff parsing in the domain module, ranking in retrieval, and verification in the engine. Use small functions and explicit data fields at these boundaries.
- Preserve readable saved reports and the JSON export when adding fields. Give older reports a conservative fallback when provenance is missing.
- Keep both sides of diff coordinates. Identify excerpts by repository, revision when known, side, path, and line range. Verify complete lines against the original source. Record incomplete coverage and use unknown for unsupported assessments.
- Use synthetic or permission-cleared fixtures. Use reference projects as architectural reading. Write original code and preserve third-party asset notices.

## Testing expectations

Run the Python unittest suite, build the standalone sample and run the Node renderer test. Run the Playwright smoke test for dashboard changes. The README gives commands. Use temporary review storage for automated tests and mocked providers for regression cases.

Exercise original and fixed samples with context on and off. Test both successful and refused operations, including duplicate PR numbers across repositories, moved revisions, invalid hunks, partial excerpts, legacy reports, and model output with unusable citations.

## Security and data handling

Keep the prototype bound to loopback. Keep provider credentials server-side and out of Git, reports, and logs. Use read-only sandbox integrations. Obtain consent before sending ticket text and source code to Gemini. Treat provider text and model output as untrusted data, validate model references, and escape displayed content. Treat local reports, cached blobs, and exports as plaintext source data. Never use employer code, customer data, or private tickets in examples.

## Phased roadmap

1. Stabilise the prototype, including identity, evidence, diff coordinates, coverage, and regression tests.
2. Introduce authenticated webhook ingestion, durable jobs, pinned review inputs, and PostgreSQL migrations.
3. Add incremental repository indexing, Tree-sitter chunks, and revision-aware cross-file retrieval.
4. Evaluate Gemini requirement checks and impact findings on labeled synthetic and permission-cleared cases.
5. Add reviewed GitHub publication and the Next.js dashboard, with stale-head checks and duplicate prevention.
6. Operate a pilot with CI, Compose, monitoring, recovery tests, retention controls, and quality analytics.
