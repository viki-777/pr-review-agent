"""Specialist execution with explicit status, per-call usage, and bounded telemetry."""
from __future__ import annotations
import asyncio
import time
import uuid
import json
import re
from typing import Protocol
from backend.economics.budget import BudgetExceededError, BudgetGuard, BudgetUnknownError
from backend.models.findings import Finding
from backend.models.results import CompletionResult, LLMUsage, SpecialistResult
from backend.observability.events import emit_agent_event

_budget_guard = BudgetGuard(background=False)

class LLMClient(Protocol):
    async def complete(self, *, agent_type: str, prompt: str) -> list[dict]: ...

async def budget_guard_check():
    await _budget_guard.check()

async def retrieve_context(diff, file_paths, *, retriever=None, repo=None, agent_type=None, revision=None):
    if retriever is None or repo is None:
        return diff
    from backend.agents.openai_llm_client import PERSONAS
    from backend.settings import get_settings
    identifiers = " ".join(dict.fromkeys(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}",diff)))[:2000]
    query = f"{PERSONAS.get(agent_type,'')} {' '.join(file_paths[:30])} {identifiers}"
    kwargs = {"revision":revision} if revision and hasattr(retriever,"_tiger") else {}
    chunks = await retriever.retrieve(repo, query, top_k=5, **kwargs)
    memory = {}
    if getattr(getattr(retriever,"_tiger",None),"model_id",None):
        from backend.memory.review_memory import retrieve_review_memory
        memory = await retrieve_review_memory(repo,agent_type)
    budget = max(0,get_settings().max_input_chars-len(diff)-200)
    blob = json.dumps({"repository_evidence":[{"id":str(c['id']),"path":c['path'],"line_start":c.get('line_start'),"content":c['content']} for c in chunks],"review_memory":memory},default=str)
    # Omit excess retrieval data, never silently truncate the actual change.
    return f"DIFF:\n{diff}\n\nCONTEXT:\n{blob[:budget]}"

async def _emit(*args, **kwargs):
    try:
        await asyncio.wait_for(emit_agent_event(*args, **kwargs), 2)
    except Exception:
        pass  # Financial reservations are authoritative, not this best-effort trace.

class BaseAgent:
    agent_type: str

    def __init__(self, llm_client, *, retriever=None, repo=None):
        self._llm, self._retriever, self._repo = llm_client, retriever, repo

    async def review(self, review_id, diff, file_paths, *, parent_span=None, repo=None):
        return (await self.review_result(review_id, diff, file_paths, parent_span=parent_span, repo=repo)).findings

    async def review_result(self, review_id, diff, file_paths, *, parent_span=None, repo=None, revision=None):
        repo = repo or self._repo
        span_id, started = uuid.uuid4(), time.monotonic()
        await _emit(review_id, self.agent_type, "span.start", span_id=span_id, parent_span=parent_span)
        result = SpecialistResult(status="ok")
        try:
            await budget_guard_check()
            try:
                context = await retrieve_context(diff, file_paths, retriever=self._retriever, repo=repo, agent_type=self.agent_type, revision=revision)
            except Exception as error:
                context = diff
                result.status, result.reason = "degraded", "retrieval_failed"
                await _emit(review_id, self.agent_type, "decision", span_id=span_id, outcome="retrieval_failed",payload={"error_type":type(error).__name__})
            reservation = None
            from backend.agents.diff_batches import redact_secrets
            context = redact_secrets(context)
            if getattr(self._llm, "requires_reservation", False):
                from backend.economics.ledger import reserve
                settings = self._llm._settings
                ceiling = ((len(context.encode('utf-8'))+4000)*settings.input_price + settings.max_output_tokens*settings.output_price)/1_000_000
                reservation = await reserve(review_id,self.agent_type,ceiling*(2 if settings.groq_fallback_model else 1),settings.daily_budget)
            if hasattr(self._llm, "complete_result"):
                completion = await self._llm.complete_result(agent_type=self.agent_type, prompt=context)
            else:
                raw = await self._llm.complete(agent_type=self.agent_type, prompt=context)
                completion = CompletionResult(findings=raw, usage=getattr(self._llm, "last_usage", None))
            result.simulated = completion.simulated
            result.retryable = completion.retryable
            result.retry_after_seconds = completion.retry_after_seconds
            if completion.error:
                result.status, result.reason = "failed", completion.error
            result.findings = [Finding(agent_type=self.agent_type, **f) for f in completion.findings]
            for finding in result.findings:
                finding.model_id = completion.usage.model if completion.usage else None
            usage = completion.usage
            if reservation and usage and completion.usage_complete:
                from backend.economics.ledger import settle
                await settle(reservation,usage.cost_usd)
            await _emit(review_id, self.agent_type, "llm.call", span_id=span_id, parent_span=parent_span,
                        model=usage.model if usage else None, tokens_in=usage.tokens_in if usage else None,
                        tokens_out=usage.tokens_out if usage else None, cost_usd=usage.cost_usd if usage else None,
                        outcome="error" if completion.error else "ok")
            for attempt in completion.attempts:
                await _emit(review_id,self.agent_type,"provider.attempt",span_id=span_id,
                    model=attempt.get("model"),latency_ms=attempt.get("latency_ms"),
                    outcome=attempt.get("error_type","ok"),payload={key:value for key,value in attempt.items() if key not in ('model','latency_ms')})
        except BudgetUnknownError:
            result.status, result.reason = "budget_blocked", "budget_unknown"
        except BudgetExceededError:
            result.status, result.reason = "budget_blocked", "budget_exceeded"
        except Exception:
            result.status, result.reason = "failed", "agent_error"
        result.latency_ms = int((time.monotonic() - started) * 1000)
        await _emit(review_id, self.agent_type, "span.end", span_id=span_id, parent_span=parent_span,
                    latency_ms=result.latency_ms, outcome=result.reason or result.status)
        return result
