CREATE TABLE IF NOT EXISTS repository_snapshots (
    repo TEXT NOT NULL, model_id TEXT NOT NULL, revision TEXT NOT NULL,
    status TEXT NOT NULL, updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(repo,model_id)
);
