"""Severity/category/agent-type enums for the Finding contract (design doc
L2/3.4: "severity + category — CRITICAL down to INFO; a category like
'injection' or 'missing-test'").
"""
from __future__ import annotations

from enum import Enum


class AgentType(str, Enum):
    SECURITY = "security"
    QUALITY = "quality"
    TESTS = "tests"
    DOCS = "docs"


class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"


class Category(str, Enum):
    """ponytail: the design doc gives examples ("injection", "missing-test"),
    not an exhaustive list. This covers the four specialists' domains;
    extend it when a real prompt surfaces a category that doesn't fit."""

    INJECTION = "injection"
    AUTH = "auth"
    SECRETS = "secrets"
    STYLE = "style"
    COMPLEXITY = "complexity"
    PERFORMANCE = "performance"
    MISSING_TEST = "missing-test"
    FLAKY_TEST = "flaky-test"
    MISSING_DOCS = "missing-docs"
    STALE_DOCS = "stale-docs"
