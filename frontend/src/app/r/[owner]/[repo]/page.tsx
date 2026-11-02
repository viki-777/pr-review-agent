import Link from "next/link";
import { getRepoPRs } from "@/lib/db";
import StripChart, { type ChartLane } from "../../../StripChart";

export default async function Page({ params }: { params: Promise<{ owner: string; repo: string }> }) {
  const { owner, repo: repoParam } = await params;
  const repo = `${owner}/${repoParam}`;
  const prs = await getRepoPRs(repo);
  const now = Date.now();

  const lanes: ChartLane[] = [
    {
      key: repo,
      label: repo,
      sublabel: `${prs.length} PR${prs.length === 1 ? "" : "s"} reviewed`,
      emptyText: "No reviews yet",
      marks: prs.map((pr) => ({
        key: pr.review_id,
        time: new Date(pr.created_at).getTime(),
        confidence: pr.overall_confidence === null ? null : Number(pr.overall_confidence),
        severity: (pr.highest_severity as ChartLane["marks"][number]["severity"]) ?? null,
        filled: pr.hitl_outcome === "posted",
        href: `/r/${encodeURIComponent(owner)}/${encodeURIComponent(repoParam)}/${pr.pr_number}`,
        label: `PR #${pr.pr_number}, reviewed ${new Date(pr.created_at).toLocaleString("en-US")}`,
      })),
    },
  ];

  return (
    <main>
      <p className="crumb">
        <Link href="/">&larr; All projects</Link>
      </p>
      <h1 className="mono">{repo}</h1>
      <p className="lede">Every PR reviewed on this repo, newest first.</p>

      {prs.length === 0 ? (
        <div className="empty">No reviews yet — open a PR on this repo.</div>
      ) : (
        <>
          <StripChart lanes={lanes} now={now} />

          <h2>Pull requests</h2>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>PR</th>
                  <th>Confidence</th>
                  <th>HITL outcome</th>
                  <th>Findings</th>
                  <th>Reviewed</th>
                  <th>Head SHA</th>
                </tr>
              </thead>
              <tbody>
                {prs.map((pr) => (
                  <tr key={pr.review_id}>
                    <td>
                      <Link href={`/r/${encodeURIComponent(owner)}/${encodeURIComponent(repoParam)}/${pr.pr_number}`}>
                        #{pr.pr_number}
                      </Link>
                    </td>
                    <td className="mono">{pr.overall_confidence ?? "—"}</td>
                    <td className="mono">{pr.hitl_outcome ?? "—"}</td>
                    <td className="mono">{pr.finding_count}</td>
                    <td className="mono">{new Date(pr.created_at).toLocaleString("en-US")}</td>
                    <td className="loc mono">{pr.head_sha.slice(0, 10)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </main>
  );
}

export const dynamic = "force-dynamic";
