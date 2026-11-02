ALTER TABLE finding_records ADD COLUMN IF NOT EXISTS suggested_replacement TEXT;
ALTER TABLE finding_records ADD COLUMN IF NOT EXISTS model_id TEXT;
CREATE TABLE IF NOT EXISTS github_check_updates (
    review_id UUID PRIMARY KEY REFERENCES pr_review_records(id), conclusion TEXT NOT NULL,
    summary TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', last_error TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
