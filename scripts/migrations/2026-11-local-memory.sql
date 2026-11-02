-- Additive: the legacy 256-dimensional index remains intact.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS local_code_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repo TEXT NOT NULL, path TEXT NOT NULL, model_id TEXT NOT NULL,
    chunk_index INT NOT NULL, symbol TEXT, line_start INT, line_end INT,
    content TEXT NOT NULL, embedding VECTOR(384) NOT NULL,
    content_tsv TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(repo, path, model_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS local_chunks_vector ON local_code_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS local_chunks_fts ON local_code_chunks USING gin(content_tsv);
CREATE TABLE IF NOT EXISTS local_file_index (
    repo TEXT NOT NULL, path TEXT NOT NULL, model_id TEXT NOT NULL,
    content_hash TEXT NOT NULL, indexed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(repo, path, model_id)
);
