# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

One person: the developer who built and operates this system. Nobody else opens it — not
collaborators, not recruiters, not stakeholders. Confirmed directly: "only you — pure working tool."

The operating situation is a laptop with four processes already running (web ingress, ARQ worker,
smee tunnel, this dashboard), a terminal beside it, and total familiarity with the system's
vocabulary. Nothing here needs introducing.

## Product Purpose

The dashboard is the readable face of an AI pull-request review agent. When a PR opens on a watched
repository, four specialist reviewers — security, quality, tests, docs — fan out over the diff in
parallel, each grounded by hybrid retrieval over that repository's own indexed code. An aggregator
merges their findings into one review with an overall confidence, and a gate decides: post to the PR,
or hold in a human-review queue.

The dashboard is both the review history and the local operator surface. It shows the exact commit,
findings, blockers, execution state, and cost, and lets the authenticated operator approve or reject
a paused review and record feedback on individual findings.

Everything the agent does already writes to an append-only event spine, so the dashboard is a pure
read surface over data that exists regardless of whether anyone is looking.

## Positioning

The distinguishing mechanism is grounded, auditable fan-out. Four independent specialists rather than
one generalist pass; each finding carries its own confidence, rationale and suggested fix; every step
of every review leaves a span in `agent_events` with model, token counts and real cost. A review is
reconstructable after the fact, down to which agent said what and what it cost to say it.

## Constraints

- **Authenticated mutations.** Pages remain server-rendered from PostgreSQL. Approval and feedback
  actions call a narrow Next.js server route, which holds the operator API token and forwards to
  FastAPI. Browser code never receives service credentials.
- **Dependencies are fixed at `next`, `pg`, `react`, `react-dom`.** No UI kit, no chart library, no
  client-side state management, no API routes the pages then call. This is a deliberate standing
  constraint, not an accident of scaffolding.
- **A repository is only meaningful once indexed.** Retrieval grounding depends on rows in
  `code_chunks`; a repo with reviews but no index produced ungrounded output. The index lists only
  indexed repositories — confirmed scope decision.
- **Single operator.** Basic authentication protects the dashboard and a separate bearer token
  protects mutation endpoints. Repository scope is restricted by `ALLOWED_REPOS`.

## Terminology

Fixed vocabulary, used exactly as the system uses it — the operator knows these terms and the UI must
not soften them:

- **review** — one pass of the agent over one PR. A PR can have several; reopening re-triggers.
- **finding** — one issue from one specialist: severity, category, file/line, confidence, rationale,
  suggestion.
- **agent / specialist** — one of `security`, `quality`, `tests`, `docs`.
- **overall confidence** — an uncalibrated model/evidence score until a matching labeled calibration
  profile supplies an empirical probability.
- **HITL outcome** — `queued`, `posting`, `uncertain`, `posted`, or `rejected`.
- **queue reason** — why it was held: `low_confidence`, `critical_finding`, `no_findings`,
  `diff_fetch_failed`, `confidence_unavailable`.
- **indexed chunks** — the count of versioned `local_code_chunks` rows grounding that repository.

## Accessibility

Standard web baseline: real semantic markup, keyboard-reachable navigation with a visible focus
state, legible contrast in both light and dark. Both themes are honored via `prefers-color-scheme` —
there is no toggle and none is wanted.

## Operational boundaries

- Automatic posting stays disabled until independently labeled data produces a model- and
  policy-specific calibration profile with enough samples per confidence bin.
- The current fine-grained GitHub token can fetch diffs and post PR reviews. Check Runs stay disabled
  until a GitHub App with Checks: write is configured.
- Free Groq limits are variable. Rate-limit responses become durable delayed retries, while exhausted
  attempts become visible dead-letter jobs that an operator can retry.
