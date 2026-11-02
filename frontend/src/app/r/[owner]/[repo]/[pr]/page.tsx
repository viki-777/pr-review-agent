import Link from "next/link";
import ReviewActions from "../../../../ReviewActions";
import { getPRReviews, getFindings, getReviewCost, formatCost } from "@/lib/db";
import StripChart, { type ChartLane } from "../../../../StripChart";

export default async function Page({
  params,
}: {
  params: Promise<{ owner: string; repo: string; pr: string }>;
}) {
  const { owner, repo: repoParam, pr } = await params;
  const repo = `${owner}/${repoParam}`;
  // The route segment is arbitrary user input. Unguarded, `Number("abc")` is
  // NaN and a value past 2^31 overflows, and either reaches Postgres as an
  // invalid integer — which surfaces as a 500 whose dev-mode payload carries
  // the raw driver error, the calling function's name, and absolute paths.
  // A PR number that is not a positive 32-bit integer simply does not exist,
  // so it gets the same empty state as one that never had a review.
  const prNumber = Number(pr);
  const isRealPrNumber =
    Number.isInteger(prNumber) && prNumber > 0 && prNumber <= 2147483647;
  const reviews = isRealPrNumber ? await getPRReviews(repo, prNumber) : [];
  const now = Date.now();

  const withDetail = await Promise.all(
    reviews.map(async (review) => {
      const [findings, cost] = await Promise.all([getFindings(review.id), getReviewCost(review.id)]);
      return { review, findings, cost };
    })
  );

  const lanes: ChartLane[] = [
    {
      key: `${repo}-${prNumber}`,
      label: `PR #${prNumber}`,
      sublabel: `${withDetail.length} review${withDetail.length === 1 ? "" : "s"}`,
      emptyText: "No reviews yet",
      marks: withDetail.map(({ review, findings }) => ({
        key: review.id,
        time: new Date(review.created_at).getTime(),
        confidence: review.overall_confidence === null ? null : Number(review.overall_confidence),
        severity: (findings[0]?.severity as ChartLane["marks"][number]["severity"]) ?? null,
        filled: review.hitl_outcome === "posted",
        href: `#review-${review.id}`,
        label: `Review ${review.status}, ${new Date(review.created_at).toLocaleString("en-US")}`,
      })),
    },
  ];

  return (
    <main>
      <p className="crumb">
        <Link href={`/r/${encodeURIComponent(owner)}/${encodeURIComponent(repoParam)}`}>&larr; {repo}</Link>
      </p>
      <h1>{`PR #${prNumber}`}</h1>

      {withDetail.length === 0 ? (
        <div className="empty">No reviews yet for this PR.</div>
      ) : (
        <>
          <StripChart lanes={lanes} now={now} />

          {withDetail.map(({ review, findings, cost }) => (
            <section key={review.id} id={`review-${review.id}`}>
              <h2>
                Review &middot; {new Date(review.created_at).toLocaleString("en-US")}
              </h2>
              <p className="lede" style={{ marginBottom: 20 }}>
                <code>{review.head_sha.slice(0, 10)}</code> &middot; <code>{review.id}</code>
              </p>

              <div className="readout">
                <div className="readout-item">
                  <p className="readout-label">Status</p>
                  <p className="readout-value">{review.status}</p>
                </div>
                <div className="readout-item">
                  <p className="readout-label">Confidence</p>
                  <p className="readout-value">{review.overall_confidence ?? "—"}</p>
                </div>
                <div className="readout-item">
                  <p className="readout-label">HITL outcome</p>
                  <p className="readout-value">{review.hitl_outcome ?? "—"}</p>
                </div>
                <div className="readout-item">
                  <p className="readout-label">Queue reason</p>
                  <p className="readout-value">{review.queue_reason ?? "—"}</p>
                </div>
                <div className="readout-item">
                  <p className="readout-label">Cost</p>
                  <p className="readout-value cost">{formatCost(cost?.total_cost_usd)}</p>
                </div>
              </div>

              {["queued", "uncertain", "posting"].includes(review.hitl_outcome ?? "") && <ReviewActions id={review.id} />}
              {findings.length === 0 ? (
                <div className="empty">No findings for this review.</div>
              ) : (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Severity</th>
                        <th>Location</th>
                        <th>Agent</th>
                        <th>Confidence</th>
                        <th>Finding</th>
                      </tr>
                    </thead>
                    <tbody>
                      {findings.map((f) => (
                        <tr key={f.id}>
                          <td className={`severity severity-${f.severity}`}>{f.severity}</td>
                          <td className="loc mono">
                            {f.file_path}
                            {f.line_start
                              ? `:${f.line_start}${f.line_end && f.line_end !== f.line_start ? `-${f.line_end}` : ""}`
                              : ""}
                          </td>
                          <td className="mono">{f.agent_type}</td>
                          <td className="mono">{f.confidence}</td>
                          <td>
                            <div>{f.summary}</div>
                            {f.rationale && <div className="rationale">{f.rationale}</div>}
                            {f.suggestion && <div className="rationale">Suggestion: {f.suggestion}</div>}
                            <details><summary>Record feedback</summary><ReviewActions id={f.id} finding /></details>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          ))}
        </>
      )}
    </main>
  );
}

export const dynamic = "force-dynamic";
