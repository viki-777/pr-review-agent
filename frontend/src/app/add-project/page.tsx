import Link from "next/link";

export const metadata = { title: "Add a project — Review log" };

export default function Page() {
  return (
    <main>
      <p className="crumb">
        <Link href="/">&larr; All projects</Link>
      </p>
      <h1>Add a project</h1>
      <p className="lede">The exact steps used to point this agent at a real repository.</p>

      <div className="prose">
      <h2>1. GitHub token</h2>
      <p>
        Create a fine-grained Personal Access Token scoped to the repo, with{" "}
        <strong>Contents: Read</strong> (fetches the diff — required for private repos) and{" "}
        <strong>Pull requests: Read and write</strong> (to post the review). Put it in <code>.env</code>{" "}
        as <code>GITHUB_TOKEN</code>.
      </p>

      <h2>2. Webhook</h2>
      <p>Add a webhook on the repo (Settings &rarr; Webhooks):</p>
      <ul>
        <li>Payload URL: the smee.io channel URL in dev, or the deployed webhook URL in production.</li>
        <li>
          Content type: <code>application/json</code> — form-encoded breaks HMAC signature
          verification.
        </li>
        <li>
          Secret: matches <code>GITHUB_WEBHOOK_SECRET</code> in <code>.env</code>.
        </li>
        <li>
          Events: subscribe to <strong>Pull requests</strong> only — GitHub&rsquo;s default is{" "}
          <em>push</em>, which this agent never reviews.
        </li>
      </ul>

      <h2>3. Index the repo</h2>
      <p>Retrieval needs code to ground on before it can find anything:</p>
      <pre>
        <code>{`ENABLE_REAL_EMBEDDINGS=true python -m backend.data.ingestion <path> \\
  --repo owner/name --extensions .ts .tsx`}</code>
      </pre>
      <p>
        The <code>--repo</code> value must exactly match what GitHub sends (<code>owner/name</code>) —
        a mismatch means retrieval silently finds nothing, with no error anywhere.
      </p>

      <h2>4. Run all four processes</h2>
      <p>Every one of these is a separate process. Missing one fails silently, not loudly:</p>
      <ul>
        <li>
          <code>uvicorn backend.api.webhook:app --port 8000</code> — the webhook receiver.
        </li>
        <li>
          <code>arq backend.job_queue.arq_worker.WorkerSettings</code> — the review worker. Without
          this running, jobs queue and then silently expire. This happened here: 18 jobs lost.
        </li>
        <li>The smee client, tunnelling GitHub&rsquo;s webhook to your local receiver.</li>
        <li>This dashboard.</li>
      </ul>

      <h2>5. What happens next</h2>
      <p>
        A review only <em>posts</em> to the PR when confidence is at or above{" "}
        <code>HITL_CONFIDENCE_THRESHOLD</code> (0.95 today) with no CRITICAL finding. Otherwise it
        lands in the human review queue instead — visible as &ldquo;queued&rdquo; on the project page.
      </p>
      </div>
    </main>
  );
}
