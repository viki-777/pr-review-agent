"""Per-call results; no shared mutable usage or degradation state."""
from dataclasses import dataclass, field
from typing import Literal
from pydantic import BaseModel, Field
from backend.models.findings import Finding

@dataclass(frozen=True)
class LLMUsage:
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: float

@dataclass
class CompletionResult:
    findings: list[dict] = field(default_factory=list)
    usage: LLMUsage | None = None
    error: str | None = None
    retryable: bool = False
    simulated: bool = False
    usage_complete: bool = True
    retry_after_seconds: float = 0
    attempts: list[dict] = field(default_factory=list)

class SpecialistResult(BaseModel):
    status: Literal["ok", "degraded", "failed", "budget_blocked", "skipped"]
    findings: list[Finding] = Field(default_factory=list)
    reason: str | None = None
    latency_ms: int = 0
    simulated: bool = False
    retryable: bool = False
    retry_after_seconds: float = 0
