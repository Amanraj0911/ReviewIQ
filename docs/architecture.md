# ReviewIQ architecture

## Local prototype

```mermaid
flowchart LR
    UI[JavaScript dashboard] --> API[FastAPI]
    API --> Engine[Python review engine]
    Engine --> Inputs[Sample, manual input or live import]
    Inputs --> GH[GitHub PR and pinned head tree]
    Inputs --> Jira[Jira Cloud]
    Inputs --> Parse[Parse both sides of diff]
    Parse --> Rank[Rank complete source excerpts]
    Rank --> Assess[Sample rules, evidence only or Gemini]
    Assess --> Verify[Validate anchors and quotes]
    Verify --> UI
    Verify --> Store[(SQLite reports)]
    GH --> Cache[(SQLite blob cache)]
```

The browser submits reviews synchronously. GitHub imports check the target and proposed revisions around patch acquisition. Source lookup uses the proposed head SHA and immutable blobs. An inaccessible proposed tree fails the import. Manual inputs and sample sources follow the historical base-source convention. Each new excerpt carries its side and the revision when supplied. A source anchor is a location in a file snapshot. The changed-line anchor is separately located in the PR diff.

Retrieval ranks a bounded selection of files and excerpts using BM25 with optional local embeddings. It can miss relevant files. A reported match means the available evidence supported the supplied check. An accepted quote identifies text and location. Its relevance to the requirement still needs human judgment. The offline HTML embeds the four precomputed sample reports.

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

The planned deployments use Compose for local integration and GitHub Actions for automated checks. Redis and RabbitMQ are deferred until queue or cache measurements justify another service.
