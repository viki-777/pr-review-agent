"use client";
import { useState } from "react";
import { useRouter } from "next/navigation";

export default function ReviewActions({ id, finding = false }: { id: string; finding?: boolean }) {
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const router = useRouter();
  async function submit(action: string) {
    setBusy(true); setMessage("");
    try {
      const response = await fetch(`/api/operator/${finding ? "findings" : "reviews"}/${id}/${finding ? "feedback" : "decision"}`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(finding ? { disputed: action === "dispute", comment } : { action, comment }),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Action failed");
      setMessage(finding ? "Feedback recorded" : `Review ${result.outcome}`);
      setComment(""); router.refresh();
    } catch (error) { setMessage(error instanceof Error ? error.message : "Action failed"); }
    finally { setBusy(false); }
  }
  return <div style={{ margin: "16px 0" }}>
    <label>{finding ? "Finding feedback" : "Decision reason"}
      <textarea aria-label={finding ? "Finding feedback" : "Decision reason"} value={comment} onChange={event => setComment(event.target.value)} maxLength={4000} rows={2} style={{ display: "block", width: "100%" }} />
    </label>
    <button disabled={busy || !comment.trim()} onClick={() => submit(finding ? "confirm" : "approve")}>{finding ? "Confirm finding" : "Approve and post review"}</button>{" "}
    <button disabled={busy || !comment.trim()} onClick={() => submit(finding ? "dispute" : "reject")}>{finding ? "Dispute finding" : "Reject review"}</button>
    <p role="status">{busy ? "Saving…" : message}</p>
  </div>;
}
