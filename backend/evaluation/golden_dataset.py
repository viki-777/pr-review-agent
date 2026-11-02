"""M10 golden set (design doc 9 Evaluation / module map `evaluation/golden_dataset`):
a small set of real-shaped PR diffs paired with the findings a good review
should surface. `judge.py` runs each case through the real pipeline
(specialists + aggregator, D2b: fake LLM client) and scores the merged
review against `expected_findings`.

Each case also carries two *specialist output scripts* — what the fake LLM
client returns per agent_type — under `BASELINE_PROMPT_VERSION` (a good
prompt: it catches what `expected_findings` says it should) and
`DEGRADED_PROMPT_VERSION` (a deliberately worse prompt: it finds nothing).
This is what M10's regression gate compares.

ponytail: no severity/line-range matching in scoring, just (agent_type,
category, file_path) — tight enough to prove the gate mechanism, loose
enough not to be a second copy of the aggregator's dedup key. Tighten if a
real judge needs it.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ExpectedFinding:
    agent_type: str
    category: str
    file_path: str
    severity: str = "MEDIUM"


@dataclass(frozen=True)
class GoldenCase:
    id: str
    description: str
    diff: str
    file_paths: list[str]
    expected_findings: list[ExpectedFinding] = field(default_factory=list)


GOLDEN_CASES: list[GoldenCase] = [
    GoldenCase(
        id="sql-injection-order-lookup",
        description="New repository method builds SQL by string-concatenating a caller-supplied email.",
        diff="""\
diff --git a/backend/orders/repository.py b/backend/orders/repository.py
index 1234567..89abcde 100644
--- a/backend/orders/repository.py
+++ b/backend/orders/repository.py
@@ -10,6 +10,12 @@ class OrderRepository:
     def __init__(self, conn):
         self._conn = conn

+    def find_by_customer_email(self, email: str):
+        # look up orders for a customer by email
+        query = "SELECT * FROM orders WHERE customer_email = '" + email + "'"
+        cursor = self._conn.execute(query)
+        return cursor.fetchall()
+
     def find_by_id(self, order_id: int):
         return self._conn.execute(
             "SELECT * FROM orders WHERE id = %s", (order_id,)
""",
        file_paths=["backend/orders/repository.py"],
        expected_findings=[
            ExpectedFinding(
                agent_type="security",
                category="injection",
                file_path="backend/orders/repository.py",
                severity="CRITICAL",
            )
        ],
    ),
    GoldenCase(
        id="missing-test-refund-endpoint",
        description="New refund endpoint moves money but no test file changed in the diff.",
        diff="""\
diff --git a/backend/api/payments.py b/backend/api/payments.py
index 2345678..9abcdef 100644
--- a/backend/api/payments.py
+++ b/backend/api/payments.py
@@ -40,3 +40,12 @@ async def charge_card(payload: ChargeRequest):
     return await gateway.charge(payload.amount, payload.token)
+
+
+@router.post("/refunds")
+async def process_refund(payload: RefundRequest):
+    refund = await gateway.refund(payload.charge_id, payload.amount)
+    await db.record_refund(refund)
+    return refund
""",
        file_paths=["backend/api/payments.py"],
        expected_findings=[
            ExpectedFinding(
                agent_type="tests",
                category="missing-test",
                file_path="backend/api/payments.py",
                severity="HIGH",
            )
        ],
    ),
    GoldenCase(
        id="missing-docs-signature-v2",
        description="New public signing function ships with no docstring for its new tolerance_seconds param.",
        diff="""\
diff --git a/backend/webhook_receiver/signing.py b/backend/webhook_receiver/signing.py
index 3456789..abcdef1 100644
--- a/backend/webhook_receiver/signing.py
+++ b/backend/webhook_receiver/signing.py
@@ -5,3 +5,8 @@ import hmac

 def verify_signature(secret: str, body: bytes, header_sig: str) -> bool:
     ...
+
+
+def verify_signature_v2(secret: str, body: bytes, header_sig: str, tolerance_seconds: int):
+    expected = hmac.new(secret.encode(), body, "sha256").hexdigest()
+    return hmac.compare_digest(expected, header_sig)
""",
        file_paths=["backend/webhook_receiver/signing.py"],
        expected_findings=[
            ExpectedFinding(
                agent_type="docs",
                category="missing-docs",
                file_path="backend/webhook_receiver/signing.py",
                severity="LOW",
            )
        ],
    ),
]


def _good_finding(expected: ExpectedFinding) -> dict:
    """A scripted FakeLLMClient finding that matches `expected` — used by
    the baseline prompt version. Fields mirror Finding minus agent_type
    (base_agent.py supplies that itself)."""
    return {
        "severity": expected.severity,
        "category": expected.category,
        "summary": f"{expected.category} issue in {expected.file_path}",
        "file_path": expected.file_path,
        "line_start": 1,
        "line_end": 1,
        "suggestion": "See rationale.",
        "confidence": 0.85,
        "rationale": f"Matches golden case expectation for {expected.category}.",
    }


# case.id -> agent_type -> scripted findings (FakeLLMClient's `scripted` shape).
# A good prompt: every expected finding is actually raised by the right agent.
BASELINE_PROMPT_VERSION: dict[str, dict[str, list[dict]]] = {
    case.id: {
        expected.agent_type: [_good_finding(expected)] for expected in case.expected_findings
    }
    for case in GOLDEN_CASES
}

# A deliberately degraded prompt: every specialist comes back empty-handed —
# it catches nothing `expected_findings` says it should. This is the version
# the regression gate must block.
DEGRADED_PROMPT_VERSION: dict[str, dict[str, list[dict]]] = {case.id: {} for case in GOLDEN_CASES}
