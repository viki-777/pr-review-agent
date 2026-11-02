# Platform runbook (Windows PowerShell)

Run every command from `D:\VIKASH\projects\ai-pr-review-agent`.

## 1. Configure once

```powershell
Set-Location D:\VIKASH\projects\ai-pr-review-agent
.\.venv\Scripts\Activate.ps1
notepad .env
```

Confirm `.env` contains working values for `TIGER_DATABASE_URL`, `REDIS_URL`,
`GROQ_API_KEY`, `GROQ_MODEL`, `GITHUB_TOKEN`, `GITHUB_WEBHOOK_SECRET`, and
`ALLOWED_REPOS=owner/repository`. Do not paste secrets into a terminal or chat.

Generate missing dashboard/operator secrets, select Groq, and configure local embeddings:

```powershell
.\.venv\Scripts\python.exe -m backend.configure_local
```

Apply additive database migrations. This command is safe to rerun:

```powershell
.\.venv\Scripts\python.exe -m backend.data.migrate
```

## 2. Verify dependencies and providers

Check PostgreSQL and Redis:

```powershell
.\.venv\Scripts\python.exe -m backend.doctor
```

Expected output includes `database: reachable` and `redis: reachable`.

Check local embeddings and make one synthetic Groq request. This does not write to GitHub:

```powershell
.\.venv\Scripts\python.exe -m backend.smoke --groq
```

Expected output has `dimensions: 384`, `error: null`, and at least one synthetic security finding.

## 3. Start the complete platform with Docker

The first build downloads the pinned embedding model and can take several minutes.

```powershell
docker compose up -d --build
docker compose ps
```

The `api`, `worker`, `dashboard`, and `redis` services should be running. Inspect startup logs:

```powershell
docker compose logs --tail 100 api
docker compose logs --tail 100 worker
docker compose logs --tail 100 dashboard
docker compose logs --tail 100 redis
```

## 4. Test the backend

Liveness checks that the API process is running:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

Expected: `status` is `alive`.

Readiness also checks PostgreSQL and Redis:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/ready
```

Expected: `status` is `ready`. HTTP 503 means a dependency is unavailable; inspect API and Redis
logs and rerun `backend.doctor`.

Verify the authenticated operator API without printing its token:

```powershell
.\.venv\Scripts\python.exe -c "import os,httpx; from dotenv import load_dotenv; load_dotenv(); r=httpx.get('http://127.0.0.1:8000/operator/reviews',headers={'Authorization':'Bearer '+os.environ['HITL_API_TOKEN']},timeout=10); print(r.status_code, r.text[:1000])"
```

Expected: HTTP `200` and a JSON list. An empty list is normal before a PR is reviewed.

## 5. Test the frontend

Confirm the authentication proxy is active:

```powershell
curl.exe -I http://127.0.0.1:3000
```

Expected: HTTP `401 Unauthorized`. Open the dashboard and sign in with
`DASHBOARD_USERNAME` and `DASHBOARD_PASSWORD` from `.env`:

```powershell
Start-Process http://127.0.0.1:3000
```

After authentication, the home page should load. The review detail page will expose approve,
reject, and feedback actions after a PR has been processed.

## 6. Configure and test the GitHub webhook

Expose port 8000 with a tunnel such as ngrok:

```powershell
ngrok http 8000
```

In the target GitHub repository, open **Settings > Webhooks > Add webhook** and set:

- Payload URL: `https://<tunnel-host>/webhook`
- Content type: `application/json`
- Secret: the exact `GITHUB_WEBHOOK_SECRET` value from `.env`
- Events: Pull requests

Watch the processing path:

```powershell
docker compose logs -f api worker
```

Open a non-draft PR or push another commit to it. GitHub's webhook delivery should receive HTTP
`202`. The worker then fetches the PR diff, downloads and locally indexes the immutable base commit,
runs four specialists through Groq, and queues the result for human review because auto-posting is
disabled by default.

List reviews waiting for a decision:

```powershell
.\.venv\Scripts\python.exe -c "import os,httpx; from dotenv import load_dotenv; load_dotenv(); r=httpx.get('http://127.0.0.1:8000/operator/reviews',headers={'Authorization':'Bearer '+os.environ['HITL_API_TOKEN']},timeout=10); print(r.status_code); print(r.text)"
```

Open `http://127.0.0.1:3000`, select the review, and test approve or reject. Approval posts a
commit-bound GitHub review; rejection records the audited decision without posting.

## 7. Run the automated test suite safely

These commands recreate disposable test-only services. They do not use the production database:

```powershell
docker compose -p ai-pr-review-tests -f compose.test.yml down -v
docker compose -p ai-pr-review-tests -f compose.test.yml up -d --wait

$env:TEST_DATABASE_URL='postgresql://test:test@127.0.0.1:15432/review_test'
$env:TEST_REDIS_URL='redis://127.0.0.1:16379/15'
$env:TIGER_DATABASE_URL=$env:TEST_DATABASE_URL
$env:REDIS_URL=$env:TEST_REDIS_URL

.\.venv\Scripts\python.exe -m backend.data.migrate --bootstrap
.\.venv\Scripts\python.exe -m pytest -q --integration
npm --prefix frontend run build -- --webpack

Remove-Item Env:\TEST_DATABASE_URL,Env:\TEST_REDIS_URL,Env:\TIGER_DATABASE_URL,Env:\REDIS_URL
```

## 8. Development mode without rebuilding application images

Keep four PowerShell terminals open.

Terminal 1, Redis:

```powershell
docker compose up -d redis
```

Terminal 2, backend API:

```powershell
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m uvicorn backend.api.webhook:app --host 127.0.0.1 --port 8000 --reload
```

Terminal 3, worker:

```powershell
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m arq backend.job_queue.arq_worker.WorkerSettings
```

Terminal 4, frontend:

```powershell
.\.venv\Scripts\python.exe -m backend.configure_local
npm --prefix frontend run dev
```

## 9. Stop or restart

```powershell
docker compose stop
docker compose start
docker compose restart api worker dashboard
docker compose down
```

`docker compose down` preserves the Redis named volume. Adding `-v` deletes queued Redis data and
should only be used for disposable test services.
