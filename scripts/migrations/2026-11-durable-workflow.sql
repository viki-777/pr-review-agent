CREATE TABLE IF NOT EXISTS review_jobs (
    id UUID PRIMARY KEY, repo TEXT NOT NULL, pr_number INT NOT NULL, head_sha TEXT NOT NULL,
    policy_version TEXT NOT NULL DEFAULT 'groq-local-v1',
    status TEXT NOT NULL DEFAULT 'pending', attempts INT NOT NULL DEFAULT 0,
    available_at TIMESTAMPTZ NOT NULL DEFAULT now(), lease_until TIMESTAMPTZ,
    last_error TEXT, result JSONB, created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(repo, pr_number, head_sha, policy_version)
);
CREATE TABLE IF NOT EXISTS webhook_receipts (
    delivery_id TEXT PRIMARY KEY, review_id UUID NOT NULL REFERENCES review_jobs(id),
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS review_jobs_pending ON review_jobs(status,available_at);
ALTER TABLE pr_review_records ADD COLUMN IF NOT EXISTS blockers JSONB NOT NULL DEFAULT '[]';
ALTER TABLE pr_review_records ADD COLUMN IF NOT EXISTS review_diff TEXT;
ALTER TABLE pr_review_records ADD COLUMN IF NOT EXISTS github_review_id BIGINT;
ALTER TABLE pr_review_records ADD COLUMN IF NOT EXISTS post_attempted_at TIMESTAMPTZ;
ALTER TABLE finding_records ADD COLUMN IF NOT EXISTS evidence JSONB NOT NULL DEFAULT '[]';
ALTER TABLE finding_records ADD COLUMN IF NOT EXISTS confidence_components JSONB NOT NULL DEFAULT '{}';
ALTER TABLE finding_records ADD COLUMN IF NOT EXISTS source_agents JSONB NOT NULL DEFAULT '[]';
CREATE TABLE IF NOT EXISTS review_decisions (
    review_id UUID PRIMARY KEY REFERENCES pr_review_records(id),
    action TEXT NOT NULL, actor TEXT NOT NULL, comment TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS repository_rules (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(), repo TEXT NOT NULL,
    agent TEXT, instruction TEXT NOT NULL, active BOOLEAN NOT NULL DEFAULT false,
    created_by TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS budget_reservations (
    id UUID PRIMARY KEY, review_id UUID NOT NULL, agent TEXT NOT NULL,
    reserved_usd NUMERIC(14,8) NOT NULL, actual_usd NUMERIC(14,8),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(), settled_at TIMESTAMPTZ
);
