"""Typed state flowing through the review graph. Each specialist writes to
its own disjoint key, so no reducer/Annotated merge logic is needed — plain
last-write-wins per key is correct because no two nodes ever write the same
key in one superstep."""
from __future__ import annotations

from typing import TypedDict


class ReviewState(TypedDict, total=False):
    review_id: str
    parent_span: str | None
    diff: str
    file_paths: list[str]
    repo: str | None
    index_revision: str
    preflight_blockers: list[str]
    security: list
    quality: list
    tests: list
    docs: list
    aggregated: list
    overall_confidence: float
    security_result: dict
    quality_result: dict
    tests_result: dict
    docs_result: dict
    review_blockers: list[str]
    human_decision: str
