# Full architecture implementation plan

Status: implemented in the current working tree; production rollout still requires applying the
additive migrations to the configured database and indexing each allowed repository.
Prepared: 2026-11-01.
Implemented: 2026-11-02.
Baseline: the current working tree, including pre-existing uncommitted changes, and the architecture audit in this chat.
Reference: `D:/AI PR Review Agent Architecture Masterclass.pdf`, pages 1-32.

## Implementation evidence

- Groq review calls and pinned local 384-dimensional CPU embeddings were exercised with synthetic
  code. The local semantic smoke check passed and the Groq response validated against `Finding`.
- Webhook workers fetch and incrementally index the immutable GitHub base commit directly through
  the archive API; a local repository clone is only an optional index warm-up path.
- The live synthetic review set finished with 100% case recall and improved from 88.9% to 100% case
  precision after tightening the tests specialist prompt. This is a smoke benchmark, not a general
  accuracy claim or calibration dataset.
- The full disposable-service suite passed: 64 tests against PostgreSQL/pgvector and Redis. It covers
  concurrent ingress, durable retries/dead letters, restart/resume, human approval concurrency,
  stale commits, incremental deletion, and atomic budget reservations.
- The authenticated Next.js dashboard passed TypeScript and a production webpack build. The default
  Turbopack build cannot create Windows junctions inside the Codex sandbox; webpack avoids that
  environment limitation.
- `AUTO_POST_ENABLED=false` and `GITHUB_CHECKS_ENABLED=false` remain deliberate. Auto-posting needs an
  independently labeled calibration profile; Check Runs need GitHub App credentials. The existing
  fine-grained GitHub token supports diff reads and PR review writes.

## Objective

Implement the claimed end-to-end architecture: reliable GitHub ingress, recoverable parallel specialist reviews, grounded semantic/episodic/procedural memory, calibrated aggregation, actionable human approval, commit-bound GitHub delivery, complete telemetry, and enforceable spending controls.

Feature completion requires executable evidence. A schema, stub, fake-client test, or successful isolated component does not establish that the production workflow works. The PDF's latency, retrieval quality, cost, and accuracy figures are hypotheses to benchmark, not existing guarantees.

This is a forward implementation plan. Keep `.genesis/PLAN.md` as historical context; do not overwrite its completed milestone history. Preserve the existing local changes and establish their regression baseline before changing affected files.

## Decisions for implementation

1. Keep FastAPI, ARQ/Redis, LangGraph, Tiger/PostgreSQL, and Next.js. Keep workflow-library imports behind `WorkflowEngine`.
2. Move durable workflow checkpoints to PostgreSQL for the claimed human pause/resume lifecycle. Retain a compatibility path for existing Redis runs until they finish or are explicitly retired. Redis remains the queue and fast coordination store.
3. Keep the current auto-post threshold of 0.95 until calibration supports a change. Make thresholds configurable and versioned; do not silently switch to the PDF's 0.60.
4. Introduce explicit specialist results: `ok`, `degraded`, `failed`, `budget_blocked`, or `skipped`, accompanied by findings, evidence, usage, timing, and failure reason. Empty findings must never imply successful execution.
5. A failed required security review, unresolved CRITICAL finding, unverifiable commit, or unknown financial reservation must prevent automatic posting.
6. Expand the product from read-only history to history plus human triage. Update `PRODUCT.md` in the HITL milestone. Keep existing history pages server-rendered and use the FastAPI action API for approval mutations; no new UI framework is needed.
7. Start with the existing operator and explicit repository authorization. Add organization/repository scoping and authenticated human actions before any shared deployment. The plan does not require a public SaaS product.
8. Separate transport delivery identity from review identity. Link every delivery to a stable review run for a repository/PR/head SHA and policy version. An intentional rerun gets an explicit run generation; unrelated webhook deliveries must not accidentally trigger reruns.
9. Never claim universally exactly-once GitHub posting. Persist delivery attempts and reconcile ambiguous timeouts using a stable review marker and returned GitHub IDs. If the outcome cannot be established, hold for reconciliation instead of blindly reposting.
10. Introduce new model/provider dependencies only after checking their current supported APIs and capabilities. Actual model IDs, context limits, pricing, structured-output support, and logprob availability belong in validated configuration.

## Release invariants

- Preserve every CRITICAL signal through aggregation and human decisions; dismissals require an explicit actor and reason.
- Security failure cannot become a clean or auto-postable review.
- Return successful webhook acceptance only after a durable queue handoff or durable pending-delivery record exists.
- Every accepted actionable delivery ends in a visible state: completed, awaiting human, superseded, deferred, or failed/dead-lettered.
- A review uses an immutable commit/diff snapshot. Posts identify the reviewed commit, and stale runs are cancelled or marked superseded.
- Human approvals apply to the exact review version and commit the operator inspected.
- Every outbound paid request reserves spend before execution and records or reconciles its actual usage afterward.
- Retrieval is scoped to the authorized repository, revision, embedding model/version, and language.
- Findings retain their source-agent provenance, evidence locations, and merge/dismissal history.
- Default tests cannot access live databases, GitHub writes, or paid models, even when `.env` contains credentials.

## Milestones and dependencies

Each milestone is a reviewable delivery unit; split larger milestones into the suggested slices. The commands below name tests to implement, not tests that already exist. Use the repository virtual environment on Windows and the equivalent interpreter in CI.

### A0 - Reproducible baseline and configuration

Dependencies: none.

- Capture the current git diff and classify existing changes without resetting them.
- Introduce validated settings with explicit real/fake modes, model/provider capabilities, thresholds, queue limits, and startup diagnostics. Remove hidden test-time dependence on production `.env` loading.
- Fix example configuration inconsistencies, including the Redis port mismatch. Reject missing secrets and placeholder credentials when a real integration is enabled.
- Pin compatible dependency versions and provide a repeatable development/test environment with isolated Redis and a PostgreSQL image that actually supports the required extensions. Verify extension availability explicitly.
- Mark tests as unit, integration, sandbox-e2e, or paid-evaluation. Make real services opt-in and enforce an outbound-network block in default tests.
- Preserve the eight audit reproductions as meaningful regression tests. Add fixtures for signed webhook events, immutable PR snapshots, provider failures, and GitHub review payloads.

Files: settings/bootstrap, `requirements.txt`, test configuration and fixtures, `.env.example`, frontend scripts, new local test-service configuration.

Acceptance: a clean checkout runs default tests without real credentials; intentionally populated dummy credentials cannot enable network calls; example service ports match.
Proof: `.venv\Scripts\python.exe -m pytest -m unit -q` and `npm --prefix frontend run build` against test configuration.

### A1 - Repair the review safety contract

Dependencies: A0.

- Add `SpecialistResult` and per-agent execution status to graph state. Replace mutable client `last_usage`/degradation side channels with per-call return values.
- Propagate provider failures, refusals, invalid output, retrieval degradation, timeouts, and budget blocks through aggregation and gate decisions.
- Immediately fix deduplication: preserve distinct issues on the same line, maximum severity, agent provenance, and all critical signals. Delay similarity-based merging until A8.
- Publish a supported category taxonomy in the output schema. Normalize known aliases and preserve unsupported categories as visible validation failures; do not silently erase findings.
- Validate positive/ordered line ranges and evidence references. Preserve raw invalid responses securely for diagnosis, excluding secrets from ordinary logs.
- Distinguish a genuinely clean review from all agents failing or running in fake mode. Permit clean-success behavior only after required agents actually succeed.

Files: `backend/models/`, `backend/agents/`, `backend/orchestrator/state.py`, `nodes.py`, `backend/hitl/gate.py`.

Acceptance: the critical-dedup and security-failure reproductions can no longer auto-post; malformed responses remain visible; concurrent runs cannot exchange usage data.
Proof: `.venv\Scripts\python.exe -m pytest backend/tests/test_review_safety.py -q`.

### A2 - Durable ingress, deduplication, and commit freshness

Dependencies: A0-A1.

- Validate raw-body HMAC, delivery ID, event type, payload shape, request size, and repository authorization. Handle ping and irrelevant events without scheduling review work.
- Filter review actions to opened/synchronize/reopened/ready-for-review and skip drafts. Route merge/push and feedback events separately when their consumers arrive.
- Replace the process-local seen set with shared delivery records and TTLs. Use an atomic accepted-record plus pending-dispatch operation, or an equivalent durable outbox protocol; a standalone `SET NX` before enqueue is insufficient.
- Await durable acceptance before returning 2xx. Make enqueue failures safely retryable. Add deterministic ARQ job identity and recovery of receipts that have not yet been dispatched.
- Track the latest verified PR head and reconcile out-of-order events against GitHub. Check freshness before execution and immediately before publishing. Bind final posts to `commit_id`; acknowledge that a push can still race the final network request.
- Persist diff hashes for redundant-review avoidance. Define when unchanged diffs may be skipped and how explicit reruns/reopened PRs override reuse.
- Remove synchronous best-effort telemetry database connections from ingress's critical path. Preserve ingress telemetry through durable dispatch records.

Files: `backend/api/`, `backend/webhook_receiver/`, queue ingress, migrations.

Acceptance: two ingress replicas accept one logical delivery; restart/redelivery does not lose it; closed/draft events do no review work; out-of-order pushes cannot make an older head authoritative.
Proof: `.venv\Scripts\python.exe -m pytest backend/tests/test_ingress_durability.py backend/tests/test_commit_superseding.py -q` against isolated Redis/GitHub mocks.

### A3 - Recoverable workers and persistent graph lifecycle

Dependencies: A1-A2.

- Introduce review states and versioned transitions: accepted, running, deferred, awaiting_human, publishing, posted, clean, rejected, superseded, failed. Separate execution state from delivery state where needed.
- Add durable PostgreSQL checkpoints behind `WorkflowEngine`. Version serialized state and drain or explicitly migrate existing Redis runs rather than assuming binary compatibility.
- Route worker retries to resume existing runs; rerun only incomplete/failed specialists. Add individual node deadlines and whole-job limits.
- Classify retryable rate limits/timeouts/5xx separately from permanent authentication/schema failures. Apply capped exponential backoff with jitter and Retry-After handling; avoid multiplying SDK and application retry loops.
- Configure concurrency, graceful shutdown, heartbeat, backpressure, and completion wait. Never swallow terminal failures into a normal worker result.
- Add durable dead-letter jobs, error classification, attempt history, alert dispatch, and an operator retry command. Add expiring owned leases and reconciliation for abandoned work.
- Define bounded retention/cleanup for completed queue payloads, checkpoint histories, and dedup records.

Files: `backend/job_queue/`, `backend/orchestrator/`, `backend/core/`, `backend/reliability/`, migrations.

Acceptance: terminate a worker after three specialists finish; restart resumes the fourth without repeating completed model calls. Exhausted retries create a visible dead-letter record. Shutdown cannot acknowledge unfinished work as completed.
Proof: `.venv\Scripts\python.exe -m pytest backend/tests/test_worker_recovery.py backend/tests/test_checkpoint_lifecycle.py -q`.

### A4 - Commit-scoped AST indexing and large-diff preparation

Dependencies: A0-A2; indexing jobs use A3 when available.

Suggested slices: stale-row repair and ignore rules; AST extraction; incremental synchronization; diff budgeting.

- Repair current ingestion immediately: atomically replace a file's chunk set and remove obsolete chunks for shortened, empty, renamed, and deleted files.
- Respect repository ignore rules and exclude dependency directories, VCS data, generated artifacts, binaries, secrets, and oversized files. Normalize paths to repository-relative POSIX paths and avoid symlink escape.
- Add Tree-sitter parsers for Python and TypeScript/TSX first, then define a tested capability matrix for other languages. Unsupported languages get an explicit conservative text fallback.
- Store complete function/class/method chunks with module imports, enclosing context, line ranges, symbol names, outgoing calls, language, content hash, revision/branch, and embedding model/version/dimensions.
- Build conservative symbol/caller/callee links, including unresolved or dynamic-call status; do not claim complete static taint analysis for dynamic languages.
- Use `repo_file_index` or its replacement for content-hash skipping. Implement initial backfill and incremental push/merge sync, including deletion and rename handling. Atomically switch active index generations after successful indexing.
- Separate incompatible embedding spaces. Backfill a new generation before changing model or dimensions; never mix fake and real vectors.
- Parse immutable unified diffs into valid left/right line ranges. Filter lockfiles/generated content, rank remaining files by risk, enforce file/token limits, and report every omitted area.
- Support cold-start retrieval of relevant files at the exact commit and schedule background indexing. Record incomplete coverage.

Files: `backend/data/`, `backend/memory/`, diff fetching/parsing, index jobs, migrations.

Acceptance: shrinking/deleting/renaming code leaves no stale active chunks; unchanged files incur no embedding call; functions remain intact within declared size limits; enormous PRs stay within input budgets and disclose skipped coverage.
Proof: `.venv\Scripts\python.exe -m pytest backend/tests/test_index_lifecycle.py backend/tests/test_ast_indexing.py backend/tests/test_diff_budget.py -q`.

### A5 - Semantic, episodic, and procedural retrieval

Dependencies: A4; feedback capture is completed in A10.

- Add repository-scoped rule records with file globs, target specialist, priority, severity policy, examples, version, and active status. Provide validated import/update tooling and audit rule changes.
- Extend finding/history records with resolution, feedback note, actor, timestamps, review-comment IDs, symbol identity, and optional finding embeddings.
- Fetch semantic code, exact symbols/call neighbors, applicable rules, and relevant historical disputes in a single parameterized CTE where practical. Use a shared connection pool with bounded concurrency and transaction-pooling compatibility.
- Retain keyword/vector hybrid ranking, add deterministic symbol precedence and specialist-specific filters, and preserve retrieval scores and evidence provenance.
- Apply repository/revision filters before constructing prompts. Budget tokens separately for diff, code context, rules, and feedback; deduplicate chunks and enforce the final model limit.
- Distinguish absent context from retrieval failure. Neither condition silently becomes proof of grounding.
- Validate DiskANN indexes, representative filtered query plans, recall, and latency against exact-search baselines; tune using actual corpus measurements.

Files: `backend/memory/`, shared database module, rules/feedback models, migrations.

Acceptance: a security agent retrieves auth helpers, a testing agent retrieves fixtures, and both receive applicable rules/disputes without cross-repository leakage. The token budget is enforced for every prompt.
Proof: `.venv\Scripts\python.exe -m pytest backend/tests/test_multi_memory_retrieval.py -q`; retrieval benchmark command added with a checked-in fixture corpus.

### A6 - Real specialist behavior and robust model execution

Dependencies: A1, A4-A5.

- Implement separate versioned specialist prompts and retrieval planners: security source/sink and authorization checks; quality correctness/concurrency/performance; testing branch/fixture/assertion checks; docs signature/exception/API/config drift.
- Add deterministic AST facts and evidence tools that support these checks. Require concise evidence traces and verified locations; do not treat a persona name as a complete analysis capability.
- Set per-specialist model tier, temperature where supported, output-token limit, deadline, and schema. Use constrained structured output when the provider supports it, with bounded repair and explicit failure otherwise.
- Add configured provider fallback for supported transient failures, preserving schemas and usage provenance. Treat refusal/invalid input/auth errors distinctly; charge and report retries and fallback attempts.
- Treat diffs, retrieved code, docstrings, rules from untrusted sources, and feedback text as data. Delimit them and state instruction hierarchy explicitly; enforce repository-scoped tool access and output validation. Delimiters alone are not a security boundary.
- Add adversarial prompt-injection fixtures, secret-redaction tests, invalid-line tests, and multi-provider capability tests. Do not execute proposed patches or repository code in privileged processes.

Files: specialist agents/prompts, model client adapters, retrieval planning, reliability integration.

Acceptance: each specialist finds its fixture-specific defect with supporting evidence and ignores irrelevant style noise. Provider fallback is observable, bounded, and preserves the security-failure gate.
Proof: `.venv\Scripts\python.exe -m pytest backend/tests/test_specialist_behavior.py backend/tests/test_provider_fallback.py backend/tests/test_prompt_injection.py -q`.

### A7 - Complete telemetry and enforceable spending controls

Dependencies: A1-A3; instrument indexing/retrieval/model paths as A4-A6 land.

Suggested slices: pooled tracing; durable usage ledger; reservations; rolling limits and operational alerts.

- Measure latency with a monotonic clock for every span, retrieval, embedding, provider attempt, queue wait, gate decision, human decision, and GitHub delivery. Record trace relationships, model/prompt versions, status, and degradation.
- Emit successful and failed HITL decisions and actual feedback events. Correct rejection metrics and distinguish agent rejection, human dispute, technical failure, and budget blocking.
- Add a durable cost/reservation ledger keyed by operation/attempt. Atomically reserve estimated maximum spend before paid calls and reconcile actual usage afterward, including embedding ingestion, fallback, repair, and paid evaluation.
- Combine a hard provider output cap with conservative input/output estimates. Unknown usage keeps a reservation pending until reconciliation; missing prices or unavailable authoritative budget storage fail closed.
- Enforce shared daily and rolling five-minute/hour limits across processes using ledger transactions, including outstanding reservations. Continuous aggregates support reporting and policy signals; a stale cached aggregate alone cannot enforce a hard cap.
- Implement green/yellow/red policy: normal execution; cheaper non-security models and reduced retrieval; defer new paid work with a retry time. Keep security coverage mandatory and record the selected policy snapshot.
- Deduplicate alerts for queue backlog, dead letters, sustained dependency outages, unresolved financial reservations, and budget trips. Configure private Slack/PagerDuty-style integrations as optional adapters.
- Add configurable compression and retention policies, protected audit retention, database roles, operational dashboards, and ledger/event reconciliation.

Files: `backend/observability/`, `backend/economics/`, provider/index/evaluation call sites, migrations, operational tooling.

Acceptance: concurrent workers cannot reserve past the cap; a database outage blocks new paid operations immediately; malformed paid responses still count; no retry/fallback cost disappears; p95 and feedback metrics reflect real emitted data.
Proof: `.venv\Scripts\python.exe -m pytest backend/tests/test_budget_reservations.py backend/tests/test_trace_completeness.py -q`.

### A8 - Evidence-based aggregation and calibrated confidence

Dependencies: A1, A4-A6; final calibration depends on A12.

- Cluster compatible findings by file, overlapping intervals, issue identity, and semantic similarity. Preserve distinct defects, maximum severity, evidence, all contributing agents, and compatible suggested fixes.
- Add conservative corroboration bonuses; do not treat shared model/context agreement as independent proof.
- Compute and persist component scores: supported model certainty, cited retrieval strength, historical precision with minimum sample size/smoothing, and syntax/location validation.
- Implement the PDF's 0.35/0.30/0.20/0.15 formula as an experimental version, with explicit missing-signal handling. Providers without logprobs must not receive fabricated values. Compare against simpler baselines on held-out data.
- Validate suggested patches against the target revision and language parser. Parsing proves syntax, not semantic correctness.
- Add a conservative review-level score, per-finding thresholds, and versioned low-confidence filtering. Never discard critical signals merely because their confidence is low.
- Return confidence 1.0 for a clean review only under an explicit, validated policy with required agents successful and adequate coverage; otherwise surface incomplete review status.

Files: aggregation/scoring modules, finding/evidence models, evaluation configuration.

Acceptance: the original critical-loss regression stays fixed; overlapping distinct bugs survive; unsupported certainty signals and incomplete coverage lower confidence or force human review; calibration evidence accompanies threshold changes.
Proof: `.venv\Scripts\python.exe -m pytest backend/tests/test_evidence_aggregation.py backend/tests/test_confidence_policy.py -q` plus A12 held-out evaluation.

### A9 - GitHub inline delivery, Check Runs, and reconciliation

Dependencies: A2-A3, A4 diff mapping, A7-A8.

- Add GitHub App authentication for production Check Run and installation access, retaining PAT support for the existing local review-comment mode. Validate current endpoint permissions and token-refresh behavior during implementation.
- Publish one commit-bound review containing valid inline comments, rationale, and committable suggestion blocks. Convert out-of-diff or non-applicable suggestions into explanatory summaries instead of invalid API payloads.
- Create/update Check Runs for queued/running/success/action-required/neutral failure states, using supported API values. Clean successful reviews produce a concise check summary rather than unnecessary inline comments.
- Keep critical vulnerability details out of public check summaries and routine alerts until human authorization. Preserve the selected reviewed SHA in every delivery.
- Persist delivery intents, owned leases, attempts, idempotency markers, and GitHub review/check IDs. Reconcile ambiguous timeouts before retrying; stale claims cannot remain stuck forever or cause unconditional duplicate posts.
- Make review/findings/HITL state updates transactional where they are within PostgreSQL. Use an outbox/reconciliation protocol for cross-system GitHub effects.
- Check latest head and prior posted findings before publishing to avoid outdated or repeated comments. Record the residual race if a new push arrives after verification.

Files: `backend/integrations/`, delivery worker/outbox, `backend/hitl/`, migrations.

Acceptance: multiline comments/suggestions apply to the intended commit; invalid lines fall back gracefully; an accepted POST with a lost response is reconciled instead of blindly duplicated; clean and failed runs have truthful Check Run states.
Proof: `.venv\Scripts\python.exe -m pytest backend/tests/test_github_delivery.py backend/tests/test_delivery_reconciliation.py -q`; opt-in smoke test against a dedicated sandbox repository.

### A10 - Actionable human approval and feedback learning

Dependencies: A3, A5, A8-A9.

Suggested slices: graph interrupt/API; review UI; feedback ingestion; private notifications.

- Put human waiting inside the persistent graph lifecycle. Extend `WorkflowEngine` with explicit inspect/update/resume operations, version checks, and supported human-decision payloads.
- Add authenticated FastAPI endpoints to list/read pending reviews, edit/select findings, approve/publish, reject with reason, and resume. Enforce actor authorization, CSRF protection where cookie authentication is used, and optimistic concurrency.
- Add a triage page showing diff evidence, severity, confidence components, coverage gaps, cost, and pending decisions. Preserve the existing history browser and fixed frontend dependency approach; update `PRODUCT.md` to describe the expanded scope.
- Apply approvals to the exact review version and SHA. Double clicks/replayed callbacks are idempotent; approvals for superseded code require a fresh review rather than silently transferring.
- Persist finding-level outcomes and feedback. Capture supported review-comment replies/reactions and follow-up fixes through verified events or reconciliation polling. Treat edited lines and reactions as evidence, not unquestionable ground truth.
- Feed verified false positives and acceptance history into A5/A8 with repository/path/symbol scoping, timestamps, expiry, and correction controls. Revalidate suppressions when code changes materially.
- Add private notifications with a link to triage; optional interactive Slack actions use the same authenticated/versioned decision service and verified callbacks.

Files: `backend/hitl/`, action API/auth, feedback consumers, graph nodes, frontend triage pages, migrations, `PRODUCT.md`.

Acceptance: restart all processes while a review awaits a human, then approve it once; no completed specialists rerun. Rejecting a finding changes relevant future retrieval without hiding unrelated defects. Unauthorized or stale decisions cannot publish.
Proof: `.venv\Scripts\python.exe -m pytest backend/tests/test_human_review_lifecycle.py backend/tests/test_feedback_learning.py -q` plus browser tests for approve/edit/reject and concurrent decisions.

### A11 - Production operations and deployment

Dependencies: A2-A3, A7, A9-A10.

- Provide repeatable container builds, service health/readiness checks, configuration validation, migration execution, graceful shutdown, and restart/recovery runbooks. Choose the actual hosting target during this milestone rather than assuming an existing deployment.
- Configure durable Redis persistence, no-eviction policy, TLS, checkpoint backups, PostgreSQL pooling/limits, and scoped service identities. Local examples must not disable queue durability while claiming recovery guarantees.
- Add retention and storage limits, backup/restore verification, index rebuild procedures, poison-job replay controls, and private alert routing.
- Bound concurrency by database connections, provider limits, and budget capacity. Load-test ingress and workers independently with realistic payloads and delayed/failing dependencies.
- Measure p50/p95/p99 ingress, queue delay, review completion, retrieval latency/recall, memory, and cost under a declared workload. Treat <150 ms ingress and the PDF's review timings as initial targets to validate and revise honestly.
- Document supported languages/providers, degradation behavior, operational limits, and every deliberate difference from the PDF.

Acceptance: deploy a staging environment from scratch, perform worker/Redis/database restart exercises, restore a backup, and demonstrate bounded resource usage and visible failure handling.
Proof: repeatable deployment smoke script, load-test report, recovery checklist, and operator runbook committed with the milestone.

### A12 - Real quality evaluation and CI release gates

Dependencies: fixture design starts at A0; full evaluation requires A4-A10.

- Build a versioned, labeled dataset of clean PRs and real defects across all four domains, multiple languages, changed-line locations, large diffs, adversarial comments, incomplete context, and known false positives.
- Separate prompt-tuning data from held-out evaluation and include category/severity/line-level labels. Include production feedback only with provenance and review for label quality.
- Evaluate actual candidate specialist/model output, not scripted expected findings. Use deterministic label matching plus blinded human assessment; an optional LLM judge is supplementary and budgeted.
- Track precision, recall, critical false negatives, false positives per PR, evidence/location accuracy, clean-PR handling, calibration/reliability, human acceptance, latency, and cost. Publish sample sizes and uncertainty.
- Add inexpensive offline CI gates for contracts, unit/integration tests, migrations, prompt-injection fixtures, frontend build, and recovery cases. Run paid quality evaluations only through explicit budgeted jobs.
- Gate model/prompt/threshold changes against the held-out baseline. Start with shadow or human-only review; enable auto-posting only after required quality and safety gates pass.
- Maintain a claim-to-test matrix and update README/architecture documentation to match the final behavior.

Acceptance: deliberately degraded real prompts fail the quality gate; more verbose output cannot pass simply by increasing recall; all critical safety regressions and all delivery failure scenarios block release.
Proof: hermetic CI workflow, versioned evaluation report, and a sandbox end-to-end run with trace/cost/delivery evidence.

## Dependency order and release cuts

Recommended implementation sequence:

`A0 -> A1 -> A2 -> A3 -> A4 -> A5 -> A6 -> A7 -> A8 -> A9 -> A10 -> A11 -> A12`

Work within this sequence can be split into small PRs. Start A7 instrumentation/reservation plumbing alongside the provider work before enabling any new paid path. Start A12 dataset design in A0; run evaluation after every specialist change. These are dependency notes, not authorization to start separate agents or chats.

| Release | Milestones | Observable result |
|---|---|---|
| R1: safe and recoverable core | A0-A3 | No critical-loss/security-failure auto-post; durable ingress; visible retries and restart recovery |
| R2: grounded specialist review | A4-A6, A7 paid-call controls | Fresh AST index, multi-memory context, real domain-specific behavior, bounded paid calls |
| R3: complete decision and delivery workflow | A7-A10 | Calibrated gates, inline GitHub reviews/checks, approve/edit/reject/resume, feedback learning |
| R4: verified production release | A11-A12 | Deployment/recovery proof, measured operational limits, held-out quality gates, truthful architecture documentation |

No deadline is implied. Estimate effort after A0 establishes dependency compatibility and test-service availability; AST support, labeled evaluation data, and deployment access are the largest schedule uncertainties.

## Data migrations and compatibility

- Use additive migrations for review states/results, delivery receipts/outboxes, owned leases, dead letters, checkpoint tables, versioned chunks/index generations, rule/feedback records, cost reservations, and audit events.
- Backfill and validate new fields before enforcing NOT NULL/unique constraints. Preserve existing review history and IDs through explicit mappings.
- Do not reinterpret old confidence values as calibrated scores; store scoring version and signal availability.
- Do not mix old/fake/new embedding spaces. Build a separate index generation, validate recall, switch reads atomically, and retain a rollback window.
- Drain existing jobs before changing queue payload versions; support versioned readers during rollout.
- Check current Tiger extension and pooler capabilities before checkpoint/index migrations. Do not apply copied PDF DDL without adapting it to this repository's actual schema.
- Roll back application features by flags and retained compatible reads; destructive cleanup is a separate, scoped operation after retention and recovery checks.

## Architecture claim coverage

| Claim / PDF pages | Milestones |
|---|---|
| HMAC, event filtering, stateless ingress, fast acknowledgement (5-6) | A0, A2, A11 |
| Delivery deduplication, SHA superseding, diff hashing (7) | A2, A9 |
| ARQ concurrency, backoff, shutdown, DLQ, recovery (8-9) | A3, A11 |
| Parallel LangGraph, durable state, conditional gate, interrupt/resume (10-11) | A1, A3, A8, A10 |
| Specialized security/quality/tests/docs behavior and model tiers (12-16) | A4-A6 |
| Unified store, AST chunks, DiskANN, incremental synchronization (17-19) | A4-A5, A11 |
| Episodic feedback and procedural rules (20-21) | A5, A10 |
| Unified contextual retrieval and token budgeting (22) | A4-A6 |
| Interval/semantic aggregation and calibrated confidence (23-24) | A1, A8, A12 |
| Critical/uncertain HITL, clean success, inline suggestions, Check Runs (25-26) | A8-A10 |
| Complete event spine, compression/retention, latency and cost (27) | A7, A11 |
| Rolling graduated budgets, model downgrade, deferral, alerts (28) | A3, A6-A7 |
| Large PRs, partial failure, stale commits, injection, cold start, provider outage, pooling (29) | A1-A7, A9 |
| Scale, cost, latency, recall and interview claims supported by evidence (30-32) | A11-A12 |

## Final completion checklist

- [ ] All eight reproduced audit defects have regression coverage and are fixed.
- [ ] Every architecture feature above is implemented, measured where applicable, or explicitly documented as a deliberate supported alternative.
- [ ] Real end-to-end tests cover auto-post, clean success, critical/uncertain human queue, approve/edit/reject, stale SHA, provider failure, budget block, crash/resume, and delivery reconciliation.
- [ ] Integration tests use disposable services and a dedicated GitHub sandbox; paid tests have explicit spend limits.
- [ ] Every review can be traced from accepted delivery through specialist results, evidence, cost, human decisions, and external delivery status.
- [ ] Existing history remains readable after migrations; backup/restore and rollback are verified.
- [ ] No production-quality or performance claim relies only on fake-client tests or on numbers copied from the PDF.

## Immediate next implementation slice

Start A0 and A1: establish hermetic tests, persist the eight regressions, introduce explicit specialist execution results, preserve CRITICAL findings, and align category validation with the model schema. Finish this slice before enabling additional automatic posting behavior.
