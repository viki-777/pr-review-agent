import Link from "next/link";
import { getWatchedRepos, getReviewMarks } from "@/lib/db";
import StripChart, { type ChartLane } from "./StripChart";

function splitRepo(repo: string): [string, string] {
  const i = repo.indexOf("/");
  return i === -1 ? [repo, ""] : [repo.slice(0, i), repo.slice(i + 1)];
}

export default async function Page() {
  const repos = await getWatchedRepos();
  const marks = await getReviewMarks(repos.map((r) => r.repo));
  const now = Date.now();

  const lanes: ChartLane[] = repos.map((r) => {
    const [owner, name] = splitRepo(r.repo);
    return {
      key: r.repo,
      label: r.repo,
      sublabel: `${r.chunk_count} chunk${r.chunk_count === 1 ? "" : "s"} indexed`,
      emptyText: "Indexed, not yet reviewed",
      marks: marks
        .filter((m) => m.repo === r.repo)
        .map((m) => ({
          key: m.review_id,
          time: new Date(m.created_at).getTime(),
          confidence: m.overall_confidence === null ? null : Number(m.overall_confidence),
          severity: (m.highest_severity as ChartLane["marks"][number]["severity"]) ?? null,
          filled: m.hitl_outcome === "posted",
          href: `/r/${encodeURIComponent(owner)}/${encodeURIComponent(name)}/${m.pr_number}`,
          label: `PR #${m.pr_number}, reviewed ${new Date(m.created_at).toLocaleString("en-US")}`,
        })),
    };
  });

  return (
    <main>
      <h1>Review log</h1>
      <p className="lede">
        Every indexed repository, recorded as reviews land. <Link href="/add-project">Add a project &rarr;</Link>
      </p>

      {repos.length === 0 ? (
        <div className="empty">No recordings yet — see &ldquo;Add a project&rdquo; above to index a repo.</div>
      ) : (
        <>
          <StripChart lanes={lanes} now={now} />

          <h2>Repositories</h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Repo</th>
                  <th>PRs</th>
                  <th>Reviews</th>
                  <th>Queued</th>
                  <th>Indexed chunks</th>
                  <th>Last reviewed</th>
                </tr>
              </thead>
              <tbody>
                {repos.map((r) => {
                  const [owner, name] = splitRepo(r.repo);
                  return (
                    <tr key={r.repo}>
                      <td>
                        <Link href={`/r/${encodeURIComponent(owner)}/${encodeURIComponent(name)}`} className="mono">
                          {r.repo}
                        </Link>
                        {r.review_count === 0 && <div className="rationale">indexed, not yet reviewed</div>}
                      </td>
                      <td className="mono">{r.pr_count}</td>
                      <td className="mono">{r.review_count}</td>
                      <td className="mono">{r.queued_count}</td>
                      <td className="mono">{r.chunk_count}</td>
                      <td className="mono">{r.last_reviewed_at ? new Date(r.last_reviewed_at).toLocaleString("en-US") : "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </main>
  );
}

export const dynamic = "force-dynamic";
