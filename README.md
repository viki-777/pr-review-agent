# AI Pull-Request Review Agent

An automated code reviewer that reads a pull request the way a senior engineer does: not as one
pass over a diff, but as four independent specialists, each grounded in the repository's actual
code, whose findings are merged and then gated on confidence before anything is posted.

When a PR opens, the system fetches the diff and fans out to four reviewers in parallel —
**security**, **quality**, **tests**, and **docs**. Each one retrieves relevant code from the
repository it is reviewing, so it argues from what the codebase actually does rather than from the
diff alone. An aggregator merges their findings, deduplicates overlaps, and computes an overall
confidence. A gate then decides: post the review to the PR, or hold it in a human-approval queue.

Every step writes to an append-only event log, so any review can be reconstructed afterwards —
which agent said what, how long it took, which model produced it, and what it cost.

---

## Why it is built this way

**Four specialists, not one prompt.** A single reviewer asked to cover security, quality, test
coverage and documentation does all four shallowly. Four narrow reviewers each go deep, and their
disagreements are informative.

**Grounded, not guessing.** Each specialist retrieves from the repository's own indexed code before
forming an opinion. A reviewer that has read the surrounding code is a colleague; one that hasn't
is a confident stranger.

**Auditable by construction.** Every finding carries a severity, a confidence, a rationale and a
suggested fix. Every step of every review leaves a span in a time-series table with real token
counts and real cost. Nothing is a black box after the fact.

**Selectively autonomous.** The system posts only when it is confident and nothing critical is at
stake. Anything below the threshold, and anything marked CRITICAL, goes to a human queue instead.
A wrong comment on a pull request is expensive; a wrong row in a queue costs a glance.

---

## Architecture

```
GitHub PR opened
      │
      ▼
FastAPI ingress ──── HMAC-SHA256 verified on the raw body
      │              durable PostgreSQL receipt + stable review identity
      ▼
PostgreSQL inbox/outbox ──── Redis/ARQ dispatcher retries until queued
      │
      ▼
Worker ─── fetches the diff from the GitHub API
      │
      ▼
LangGraph StateGraph ─── parallel fan-out
      │
      ├── security ──┐
      ├── quality  ──┤   each retrieves grounding context:
      ├── tests    ──┤   vector search (DiskANN) + full-text search,
      └── docs     ──┘   merged by reciprocal rank fusion
                    │
                    ▼
              Aggregator ─── dedupes findings, computes overall confidence
                    │
                    ▼
         Human checkpoint ─── authenticated approve/reject action
                    │
                    ▼
       commit-bound GitHub review with inline comments and reconciliation marker
```

Everything above emits spans to an append-only `agent_events` hypertable. Continuous aggregates roll
those spans into per-agent health and per-review cost, which the budget guard reads before allowing
the next model call.

### Stack

| Layer | Choice |
|---|---|
| Ingress | FastAPI, HMAC-SHA256 signature verification |
| Queue | Redis + ARQ |
| Orchestration | LangGraph fan-out with PostgreSQL checkpoints and a durable human interrupt |
| Storage | PostgreSQL/TimescaleDB with `pgvector`; Redis is queue transport only |
| Retrieval | Pinned local MiniLM CPU embeddings (384 dimensions) + Postgres full-text search |
| Models | Groq OpenAI-compatible chat API; no hosted embedding API |
| Dashboard | Authenticated Next.js history, approval, rejection, and finding feedback |

---

## Setup

### Start a fresh Git history

If this working tree was created from another account's history, rebuild the local history with
the PowerShell script below. It preserves the current `origin` URL, stages all non-ignored project
files, and creates one clean initial commit. The script prompts for `RESET` and does not push by
default.

```powershell
.\scripts\fresh-git-history.ps1
```

To skip the confirmation prompt, and optionally replace the remote history after reviewing the
commit:

```powershell
.\scripts\fresh-git-history.ps1 -Force
.\scripts\fresh-git-history.ps1 -Force -Push
```

Pass `-AuthorName` and `-AuthorEmail` if this machine is configured with a different Git identity:

```powershell
.\scripts\fresh-git-history.ps1 -AuthorName "Your Name" -AuthorEmail "you@example.com"
```

`-Push` uses a force push because the remote history is being replaced. Confirm the new commit and
remote URL before using it.

### Prerequisites

- Python 3.12+
- Node.js 20.9+
- Docker Desktop for the disposable integration-test services, or existing PostgreSQL + Redis
- A GitHub repository you can add a webhook to

### 1. Install

```bash
git clone <this-repo> && cd ai-pr-review-agent

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

npm --prefix frontend install
```

### 2. Provision the services

**Database — Tiger Cloud (free tier).** Sign up at [console.cloud.timescale.com](https://console.cloud.timescale.com),
create a service, and copy its connection string. Free-tier services pause when idle; a paused
service refuses connections, so restart it before a run.

**Redis.** Either [Upstash](https://upstash.com) (free tier — create a database, copy the
`redis://` URL) or run one locally with `docker run -p 6379:6379 redis`. Turn **eviction off**:
queued work must not be silently discarded under memory pressure. Durable review jobs and
LangGraph checkpoints are stored in PostgreSQL.

**Groq.** Create a key in the Groq console. The review model uses Groq's OpenAI-compatible chat
endpoint. Embeddings run locally on CPU with the pinned MiniLM model, so no embedding API key is
required. Free-tier rate limits are handled as durable retries and vary by account.

**GitHub token.** Settings → Developer settings → Personal access tokens → Fine-grained tokens.
Scope it to the repository you want reviewed, with **Contents: Read** (to fetch diffs — required for
private repos) and **Pull requests: Read and write** (to post reviews).

### 3. Configure

```bash
cp .env.example .env
```

Fill in `.env`. No spaces around `=`, or the shell will not parse it:

| Variable | What it is |
|---|---|
| `GITHUB_WEBHOOK_SECRET` | Generate with `openssl rand -hex 32`; paste the same value into the webhook form |
| `GITHUB_TOKEN` | The fine-grained PAT from above |
| `TIGER_DATABASE_URL` | Connection string from the Tiger Cloud console |
| `REDIS_URL` | From Upstash, or `redis://localhost:6379/0` |
| `GROQ_API_KEY` | From the Groq console |
| `GROQ_MODEL` | An enabled Groq chat model for your account |
| `EMBEDDING_PROVIDER` | `local`; the pinned model is downloaded once and then loaded offline |
| `DAILY_BUDGET_USD` | Hard spend cap per day; the guard blocks calls once it is exceeded |
| `HITL_API_TOKEN` | Random 32+ character server-to-server token for operator mutations |
| `DASHBOARD_PASSWORD` | Random 16+ character password for dashboard Basic authentication |
| `ALLOWED_REPOS` | Comma-separated `owner/repo` allowlist |
| `AUTO_POST_ENABLED` | Keep `false` until an independently labeled calibration profile is installed |

Run the configuration helper after filling the existing service credentials. It preserves those
credentials, selects Groq and local embeddings, and generates missing operator secrets without
printing them:

```bash
.venv/bin/python -m backend.configure_local
.venv/bin/python -m backend.memory.local_embedder --download
```

### 4. Create the schema

For a fresh ordinary PostgreSQL/pgvector database, use `--bootstrap`. For an existing installation,
omit it; the November migrations are additive and preserve the legacy 256-dimensional index.

```bash
.venv/bin/python -m backend.data.migrate --bootstrap  # fresh database only
.venv/bin/python -m backend.data.migrate              # existing database
```

### 5. Repository indexing

For every webhook job, the worker downloads the PR base commit from GitHub, filters it to bounded
source files, and incrementally indexes it with local embeddings before specialist retrieval. A
local clone is not required. The GitHub token needs Contents: Read access to private repositories.

The command below is an optional bootstrap for large repositories when you want to warm the index
before opening the first PR:

```bash
set -a; . ./.env; set +a
.venv/bin/python -m backend.data.ingestion /path/to/your/repo \
  --repo owner/name --extensions .ts .tsx .py
```

Both indexing paths record the Git revision, parse Python and TypeScript symbols, skip unchanged
files, remove stale chunks, and refuse to mix embedding model versions. The `--repo` value must
exactly match GitHub's `owner/name`.

### 6. Add the webhook

On the repository: Settings → Webhooks → Add webhook.

- **Payload URL** — your public endpoint. For local development, create a channel at
  [smee.io](https://smee.io) and use that URL.
- **Content type** — `application/json`. Form encoding breaks signature verification.
- **Secret** — the same value as `GITHUB_WEBHOOK_SECRET`.
- **Events** — *Let me select individual events* → **Pull requests**. The default is `push`, which
  never triggers a review.

### 7. Run it

Three application processes must be running (plus a tunnel for local webhooks):

```bash
set -a; . ./.env; set +a

# 1. webhook ingress
.venv/bin/uvicorn backend.api.webhook:app --port 8000

# 2. worker — accepted jobs remain in PostgreSQL and are redispatched after restarts
.venv/bin/arq backend.job_queue.arq_worker.WorkerSettings

# 3. tunnel (local development only)
npx smee-client --url https://smee.io/YOUR-CHANNEL --target http://localhost:8000/webhook

# 4. dashboard
npm --prefix frontend run dev
```

Open a pull request on the repository. The dashboard is at http://localhost:3000.

---

## The dashboard

Three history levels plus authenticated review actions:

- **`/`** — every indexed repository as a lane on a strip chart running through time. Each review is
  a mark whose height is its confidence and whose weight is its highest severity.
- **`/r/[owner]/[repo]`** — every pull request reviewed on that repository.
- **`/r/[owner]/[repo]/[pr]`** — review details, approve/reject controls, and finding feedback.

---

## Testing

```bash
docker compose -f compose.test.yml -p ai-pr-review-tests up -d --wait
TIGER_DATABASE_URL=postgresql://test:test@127.0.0.1:15432/review_test \
  .venv/bin/python -m backend.data.migrate --bootstrap
TEST_DATABASE_URL=postgresql://test:test@127.0.0.1:15432/review_test \
  TEST_REDIS_URL=redis://127.0.0.1:16379/15 \
  .venv/bin/pytest -q --integration
npm --prefix frontend run build
```

The test suite never makes paid API calls — the real-client flags are stripped for every test
regardless of what `.env` contains, so a funded key cannot leak into a test run.

---

## Project layout

```
backend/
  api/            FastAPI app
  webhook_receiver/  signature verification, parsing, dedup, routing
  job_queue/      ARQ worker, GitHub diff fetching
  orchestrator/   LangGraph graph, specialist nodes, PostgreSQL checkpoints
  agents/         the four specialists, aggregator, LLM clients
  memory/         embedding, vector + FTS retrieval, rank fusion
  hitl/           the confidence gate
  reliability/    retry, circuit breaker, timeout, idempotency
  economics/      spend tracking and the budget guard
  observability/  the append-only event spine
  evaluation/     golden dataset, LLM-as-judge, regression gate
frontend/         Next.js dashboard
scripts/migrations/  idempotent SQL
```

---

## Operational notes

- **The worker is a separate process.** If it is down, accepted work remains visible in
  `review_jobs` and is dispatched when the worker returns.
- **The budget guard fails closed.** If it cannot read the day's spend, it blocks rather than
  assuming zero — a cap that stops working when the database does is not a cap.
- **A failed diff fetch never posts.** If the diff cannot be retrieved, the specialists have nothing
  to read, and the resulting empty review is routed to the queue rather than posted as an approval.
- **Posting is commit-bound.** The worker checks the head SHA before and after fetching the diff;
  ambiguous GitHub writes are reconciled by a stable marker and never blindly reposted.
- **Check Runs are disabled with a PAT.** Set up a GitHub App with Checks: write before enabling
  `GITHUB_CHECKS_ENABLED`; PR reviews work with the existing fine-grained token.
