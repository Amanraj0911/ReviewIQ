CREATE TABLE embedding_coverage (
    revision_id bigint NOT NULL REFERENCES revisions,
    strategy text NOT NULL,
    model_id bigint NOT NULL REFERENCES embedding_models,
    chunk_count integer NOT NULL CHECK (chunk_count > 0),
    completed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (revision_id, strategy, model_id)
);
