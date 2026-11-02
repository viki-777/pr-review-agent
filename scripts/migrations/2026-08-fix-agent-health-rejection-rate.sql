-- M8: fix agent_health_1m.rejection_rate always reporting 0.
--
-- Bug (inherited from the design doc, flagged in PLAN.md M2 carried debt):
-- agent_health_1m.rejection_rate filters on `outcome = 'rejected'`, but
-- agent_events.outcome is documented (2026-06-tiger-init.sql) as
-- approved|request_changes|critical_block|escalated -- 'rejected' is not in
-- that domain and no code path ever writes it, so the numerator is always 0
-- and the aggregate silently reports 0% forever.
--
-- Why this file doesn't touch agent_health_1m directly: it is a
-- TimescaleDB continuous aggregate, and changing its defining query is not
-- an ALTER -- it requires DROP + CREATE, which would discard the 6 buckets
-- it already holds. That's exactly what M8's brief says not to do on this
-- shared live service. So this migration adds a NEW, separately-named view
-- with the corrected filter instead of touching the existing one.
--
-- Fix chosen (of the two PLAN.md named): change the aggregate to count
-- `request_changes`/`critical_block` rather than inventing a 'rejected'
-- value that would need threading through every emitter. Nothing in this
-- tree writes those outcomes into agent_events today either (HITL persists
-- its decision on pr_review_records.hitl_outcome, a different table) --
-- so this view reports 0 until a future milestone starts emitting them,
-- same as before, but now for an honest reason (no data yet) instead of a
-- structurally-impossible filter. That gap is a wiring decision for
-- whichever milestone owns emitting HITL outcomes onto the event spine,
-- not an M8 fix.
--
-- A plain view, not another continuous aggregate: at this project's scale
-- (agent_events: tens of rows) a live GROUP BY costs nothing, and it avoids
-- standing up a second background refresh policy for a one-column fix.
-- Idempotent (CREATE OR REPLACE) and holds no data of its own to lose.

CREATE OR REPLACE VIEW agent_health_1m_fixed AS
SELECT
    time_bucket('1 minute', ts) AS bucket,
    agent,
    count(*) FILTER (WHERE event_type = 'llm.call') AS llm_calls,
    sum(cost_usd) AS cost_usd,
    approx_percentile(0.95, percentile_agg(latency_ms)) AS p95_ms,
    count(*) FILTER (WHERE outcome IN ('request_changes', 'critical_block'))::float
        / NULLIF(count(*) FILTER (WHERE outcome IS NOT NULL), 0) AS rejection_rate
FROM agent_events
GROUP BY bucket, agent;
