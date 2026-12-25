CREATE TABLE repositories (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider text NOT NULL CHECK (provider = 'github'),
    external_id bigint NOT NULL CHECK (external_id > 0),
    owner text NOT NULL CHECK (owner <> ''),
    name text NOT NULL CHECK (name <> ''),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (provider, external_id)
);

CREATE TABLE revisions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES repositories,
    sha text NOT NULL CHECK (sha ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'),
    metadata jsonb NOT NULL CHECK (jsonb_typeof(metadata) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (repository_id, sha)
);

CREATE TABLE source_files (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    revision_id bigint NOT NULL REFERENCES revisions,
    path text COLLATE "C" NOT NULL CHECK (
        path <> '' AND path !~ '(^|/)(\.{1,2})(/|$)|^/|/$|//|^[A-Za-z]:'
        AND strpos(path, chr(92)) = 0
    ),
    language text,
    content text NOT NULL,
    size_bytes integer NOT NULL CHECK (size_bytes = octet_length(convert_to(content, 'UTF8'))),
    content_hash text NOT NULL CHECK (content_hash = encode(sha256(convert_to(content, 'UTF8')), 'hex')),
    UNIQUE (revision_id, path)
);

CREATE TABLE chunks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_id bigint NOT NULL REFERENCES source_files,
    strategy text NOT NULL CHECK (strategy <> ''),
    ordinal integer NOT NULL CHECK (ordinal >= 0),
    start_line integer NOT NULL CHECK (start_line >= 1),
    end_line integer NOT NULL CHECK (end_line >= start_line),
    content text NOT NULL,
    content_hash text NOT NULL CHECK (content_hash = encode(sha256(convert_to(content, 'UTF8')), 'hex')),
    symbol text,
    chunk_type text,
    UNIQUE (file_id, strategy, ordinal)
);

CREATE TABLE embedding_models (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name text NOT NULL CHECK (name <> ''),
    version text NOT NULL CHECK (version <> ''),
    dimensions integer NOT NULL CHECK (dimensions > 0),
    config jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object'),
    UNIQUE (name, version, dimensions, config),
    UNIQUE (id, dimensions)
);

CREATE TABLE chunk_embeddings (
    chunk_id bigint NOT NULL REFERENCES chunks,
    model_id bigint NOT NULL,
    dimensions integer NOT NULL,
    embedding public.vector NOT NULL CHECK (public.vector_dims(embedding) = dimensions),
    PRIMARY KEY (chunk_id, model_id),
    FOREIGN KEY (model_id, dimensions) REFERENCES embedding_models (id, dimensions)
);

CREATE TABLE indexing_runs (
    id uuid PRIMARY KEY,
    revision_id bigint NOT NULL REFERENCES revisions,
    status text NOT NULL CHECK (status IN ('running','complete','failed')),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    file_count integer NOT NULL DEFAULT 0 CHECK (file_count >= 0),
    chunk_count integer NOT NULL DEFAULT 0 CHECK (chunk_count >= 0),
    failure_code text CHECK (failure_code IN ('input_invalid','storage_error','cancelled')),
    CHECK ((status = 'running') = (finished_at IS NULL)),
    CHECK ((status = 'failed') = (failure_code IS NOT NULL))
);
CREATE INDEX runs_by_revision ON indexing_runs (revision_id);
CREATE UNIQUE INDEX one_active_or_complete ON indexing_runs (revision_id)
    WHERE status IN ('running','complete');

CREATE VIEW revision_state AS
SELECT r.*, COALESCE(
    (SELECT status FROM indexing_runs WHERE revision_id = r.id
     ORDER BY CASE status WHEN 'complete' THEN 1 WHEN 'running' THEN 2 ELSE 3 END LIMIT 1),
    'pending') AS status
FROM revisions r;
