-- Fresh PostgreSQL/pgvector installs only. Existing Timescale installs keep their hypertables and CAGGs.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS code_chunks (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repo TEXT NOT NULL,
    path TEXT NOT NULL,
    symbol TEXT,                       -- function/class name (nullable)
    chunk_index INT NOT NULL,          -- order within file
    content TEXT NOT NULL,
    embedding VECTOR(256) NOT NULL,    -- text-embedding-3-large, 256 dims
    token_count INT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ponytail: unique per (repo, path, chunk_index) so re-ingestion upserts instead of
-- duplicating rows (doc, 3.5: "code_chunks_unique_idx ... lets the upsert overwrite
-- stale chunks"). Ingestion (M6) writes ON CONFLICT DO UPDATE against this.
CREATE UNIQUE INDEX IF NOT EXISTS code_chunks_unique_idx
    ON code_chunks (repo, path, chunk_index);



ALTER TABLE code_chunks
    ADD COLUMN IF NOT EXISTS content_tsv TSVECTOR
    GENERATED ALWAYS AS (to_tsvector('english', content)) STORED;

CREATE INDEX IF NOT EXISTS code_chunks_fts_idx
    ON code_chunks USING GIN (content_tsv);

-- repo_file_index: freshness tracking so ingestion only re-embeds changed files
-- (SETUP.md; doc 3.5: "repo_file_index.last_indexed_at drives incremental re-embedding").
-- ponytail: doc gives the field it drives (last_indexed_at) and the job (freshness by
-- file), not a full DDL — content_hash is the obvious minimal way to detect "changed".
CREATE TABLE IF NOT EXISTS repo_file_index (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repo TEXT NOT NULL,
    path TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    last_indexed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS repo_file_index_unique_idx
    ON repo_file_index (repo, path);

-- ============================================================
CREATE TABLE IF NOT EXISTS agent_events (
    ts TIMESTAMPTZ NOT NULL,
    review_id UUID NOT NULL,
    agent TEXT NOT NULL,               -- security|quality|tests|docs|aggregator
    span_id UUID NOT NULL DEFAULT gen_random_uuid(),
    parent_span UUID,
    event_type TEXT NOT NULL,          -- span.start|span.end|llm.call|tool.call
                                        -- |decision|escalation
    model TEXT,
    tokens_in INT,
    tokens_out INT,
    cost_usd NUMERIC(10,6),
    latency_ms INT,
    outcome TEXT,                      -- approved|request_changes|critical_block|escalated
    confidence NUMERIC(4,3),
    payload JSONB
);

CREATE TABLE IF NOT EXISTS pr_review_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repo TEXT NOT NULL,
    pr_number INT NOT NULL,
    head_sha TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',   -- pending|in_progress|completed|failed
    overall_confidence NUMERIC(4,3),
    hitl_outcome TEXT,                        -- posted|queued|null (not yet decided)
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- finding_records: one row per Finding (SETUP.md + doc 3.4 contract)
CREATE TABLE IF NOT EXISTS finding_records (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    review_id UUID NOT NULL REFERENCES pr_review_records (id),
    agent_type TEXT NOT NULL,          -- security|quality|tests|docs
    severity TEXT NOT NULL,            -- CRITICAL|HIGH|MEDIUM|LOW|INFO
    category TEXT NOT NULL,
    summary TEXT NOT NULL,
    file_path TEXT NOT NULL,
    line_start INT,
    line_end INT,
    suggestion TEXT,
    confidence NUMERIC(4,3) NOT NULL,
    rationale TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- hitl_reviews: human-approval-queue state (SETUP.md; doc L7 gate)
CREATE TABLE IF NOT EXISTS hitl_reviews (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    review_id UUID NOT NULL REFERENCES pr_review_records (id),
    reason TEXT NOT NULL,              -- low_confidence|critical_finding
    status TEXT NOT NULL DEFAULT 'pending',  -- pending|approved|rejected
    reviewed_by TEXT,
    reviewed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- hitl_feedback: developer disputes/feedback on posted findings (SETUP.md)
CREATE TABLE IF NOT EXISTS hitl_feedback (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    finding_id UUID NOT NULL REFERENCES finding_records (id),
    developer TEXT,
    disputed BOOLEAN NOT NULL DEFAULT true,
    comment TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE OR REPLACE VIEW agent_health_1m AS
SELECT date_trunc('minute',ts) AS bucket,agent,
 count(*) FILTER (WHERE event_type='llm.call') AS llm_calls,sum(cost_usd) AS cost_usd,
 percentile_cont(.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_ms,
 count(*) FILTER (WHERE outcome IN ('failed','rejected','agent_error'))::float / NULLIF(count(*) FILTER (WHERE event_type='span.end'),0) AS rejection_rate
FROM agent_events GROUP BY 1,2;
CREATE OR REPLACE VIEW pr_cost_hourly AS
SELECT date_trunc('hour',ts) AS bucket,review_id,sum(cost_usd) AS total_cost_usd,
 count(DISTINCT agent) AS agents_used,max(confidence) AS max_confidence
FROM agent_events GROUP BY 1,2;
