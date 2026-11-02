"""The Finding contract (design doc L2/3.4): the unit every specialist
returns and the aggregator merges. Field names match `finding_records`
(scripts/migrations/2026-06-tiger-init.sql) 1:1 so a later milestone can
insert a Finding straight into that table with no translation layer.
"""
from __future__ import annotations

from pydantic import BaseModel, Field, model_validator, field_validator

from backend.models.enums import AgentType, Category, Severity


class Finding(BaseModel):
    agent_type: AgentType
    severity: Severity
    category: str = Field(min_length=1, max_length=80)
    summary: str
    file_path: str
    line_start: int | None = Field(default=None, ge=1)
    line_end: int | None = Field(default=None, ge=1)
    suggestion: str | None = None
    suggested_replacement: str | None = None
    model_id: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    source_agents: list[str] = Field(default_factory=list)
    evidence: list[dict] = Field(default_factory=list)
    confidence_components: dict[str, float | None] = Field(default_factory=dict)

    @field_validator("file_path")
    @classmethod
    def repository_path(cls, value):
        value = value.replace("\\", "/")
        if value.startswith("/") or ":" in value or ".." in value.split("/"):
            raise ValueError("Finding paths must stay inside the repository")
        return value

    @field_validator("category", mode="before")
    @classmethod
    def normalize_category(cls, value):
        return str(value.value if isinstance(value, Category) else value).strip().lower().replace("_", "-")

    @model_validator(mode="after")
    def ordered_lines(self):
        if self.line_end is not None and (self.line_start is None or self.line_end < self.line_start):
            raise ValueError("line_end requires line_start and must not precede it")
        return self
