import { Pool } from "pg";

// pg honors sslmode from the connection URL; local non-TLS databases remain supported.
const pool = new Pool({
  connectionString: process.env.TIGER_DATABASE_URL,
  connectionTimeoutMillis: 8000,
  max: 10,
});

export type ReviewRecord = {
  id: string;
  repo: string;
  pr_number: number;
  head_sha: string;
  status: string;
  overall_confidence: string | null;
  hitl_outcome: string | null;
  created_at: string;
};

export type FindingRecord = {
  id: string;
  agent_type: string;
  severity: string;
  category: string;
  summary: string;
  file_path: string;
  line_start: number | null;
  line_end: number | null;
  suggestion: string | null;
  confidence: string;
  rationale: string | null;
};

export type ReviewCost = {
  total_cost_usd: string;
  agents_used: number;
  max_confidence: string | null;
};

/** One row per repo on `/`: watched = has rows in code_chunks OR pr_review_records. */
export type WatchedRepo = {
  repo: string;
  pr_count: number;
  review_count: number;
  queued_count: number;
  chunk_count: number;
  last_reviewed_at: string | null;
};

/** One row per PR on `/r/[owner]/[repo]`: the latest review for that PR number. */
export type RepoPR = {
  review_id: string;
  pr_number: number;
  head_sha: string;
  overall_confidence: string | null;
  hitl_outcome: string | null;
  created_at: string;
  finding_count: number;
  highest_severity: string | null;
};

/** One row per review on `/r/[owner]/[repo]/[pr]` — a PR can have several. */
export type PRReview = ReviewRecord & { queue_reason: string | null };

/** One tick on the index chart: one review, anywhere in the repo's history. */
export type ReviewMark = {
  repo: string;
  review_id: string;
  pr_number: number;
  created_at: string;
  overall_confidence: string | null;
  hitl_outcome: string | null;
  highest_severity: string | null;
};

const SEVERITY_ORDER = "CASE severity WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'MEDIUM' THEN 2 WHEN 'LOW' THEN 3 ELSE 4 END";
const HIGHEST_SEVERITY = `(SELECT fr.severity FROM finding_records fr WHERE fr.review_id = prr.id ORDER BY ${SEVERITY_ORDER} LIMIT 1)`;

/**
 * Every repo the agent watches. A repo is only meaningful once indexed —
 * retrieval grounding depends on rows in code_chunks — so this is scoped to
 * code_chunks alone, not a UNION with pr_review_records: a reviewed-but-
 * unindexed repo produced ungrounded output and isn't shown here.
 */
export async function getWatchedRepos(): Promise<WatchedRepo[]> {
  const { rows } = await pool.query<WatchedRepo>(
    `WITH chunks AS (
       SELECT repo, count(*) AS chunk_count FROM local_code_chunks GROUP BY repo
     ),
     reviews AS (
       SELECT repo,
              count(DISTINCT pr_number) AS pr_count,
              count(*) AS review_count,
              count(*) FILTER (WHERE hitl_outcome = 'queued') AS queued_count,
              max(created_at) AS last_reviewed_at
       FROM pr_review_records
       GROUP BY repo
     )
     SELECT c.repo,
            COALESCE(rv.pr_count, 0)::int AS pr_count,
            COALESCE(rv.review_count, 0)::int AS review_count,
            COALESCE(rv.queued_count, 0)::int AS queued_count,
            c.chunk_count::int AS chunk_count,
            rv.last_reviewed_at
     FROM chunks c
     LEFT JOIN reviews rv ON rv.repo = c.repo
     ORDER BY rv.last_reviewed_at DESC NULLS LAST, c.repo`
  );
  return rows;
}

/** Every PR reviewed on a repo, newest first — one row per PR (its latest review). */
export async function getRepoPRs(repo: string): Promise<RepoPR[]> {
  const { rows } = await pool.query<RepoPR>(
    `SELECT * FROM (
       SELECT DISTINCT ON (prr.pr_number)
              prr.id AS review_id, prr.pr_number, prr.head_sha,
              prr.overall_confidence, prr.hitl_outcome, prr.created_at,
              (SELECT count(*)::int FROM finding_records fr WHERE fr.review_id = prr.id) AS finding_count,
              ${HIGHEST_SEVERITY} AS highest_severity
       FROM pr_review_records prr
       WHERE prr.repo = $1
       ORDER BY prr.pr_number, prr.created_at DESC
     ) latest
     ORDER BY created_at DESC`,
    [repo]
  );
  return rows;
}

/** Every review of every indexed repo, oldest first — the index chart's raw ticks. */
export async function getReviewMarks(repos: string[]): Promise<ReviewMark[]> {
  if (repos.length === 0) return [];
  const { rows } = await pool.query<ReviewMark>(
    `SELECT prr.repo, prr.id AS review_id, prr.pr_number, prr.created_at,
            prr.overall_confidence, prr.hitl_outcome,
            ${HIGHEST_SEVERITY} AS highest_severity
     FROM pr_review_records prr
     WHERE prr.repo = ANY($1)
     ORDER BY prr.created_at`,
    [repos]
  );
  return rows;
}

/** Every review of one PR, newest first — reopening a PR re-triggers a review. */
export async function getPRReviews(repo: string, prNumber: number): Promise<PRReview[]> {
  const { rows } = await pool.query<PRReview>(
    `SELECT prr.id, prr.repo, prr.pr_number, prr.head_sha, prr.status,
            prr.overall_confidence, prr.hitl_outcome, prr.created_at,
            (SELECT hr.reason FROM hitl_reviews hr
             WHERE hr.review_id = prr.id ORDER BY hr.created_at DESC LIMIT 1) AS queue_reason
     FROM pr_review_records prr
     WHERE prr.repo = $1 AND prr.pr_number = $2
     ORDER BY prr.created_at DESC`,
    [repo, prNumber]
  );
  return rows;
}

export async function getFindings(reviewId: string): Promise<FindingRecord[]> {
  const { rows } = await pool.query<FindingRecord>(
    `SELECT id, agent_type, severity, category, summary, file_path, line_start, line_end,
            suggestion, confidence, rationale
     FROM finding_records
     WHERE review_id = $1
     ORDER BY ${SEVERITY_ORDER}, file_path`,
    [reviewId]
  );
  return rows;
}

/** pr_cost_hourly is bucketed by hour, so a review spanning >1 bucket needs summing. */
export async function getReviewCost(reviewId: string): Promise<ReviewCost | null> {
  const { rows } = await pool.query<ReviewCost>(
    `SELECT COALESCE(SUM(total_cost_usd), 0)::text AS total_cost_usd,
            MAX(agents_used)::int AS agents_used,
            MAX(max_confidence)::text AS max_confidence
     FROM pr_cost_hourly
     WHERE review_id = $1`,
    [reviewId]
  );
  const row = rows[0];
  if (!row || row.agents_used === null) return null;
  return row;
}

/**
 * A real review costs ~$0.002-0.005 (see PLAN.md M11/M12 post-mortems). 2-decimal
 * `Intl.NumberFormat` currency rounds every one of those to "$0.00", which reads as
 * "free" when it isn't. 4 decimal places is the smallest fixed precision that keeps
 * NUMERIC(10,6)'s real values (e.g. $0.0022) legible without switching units.
 */
export function formatCost(usd: string | null | undefined): string {
  if (usd === null || usd === undefined) return "—";
  return `$${Number(usd).toFixed(4)}`;
}
