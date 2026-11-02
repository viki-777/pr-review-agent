"""Shared exception types for the orchestration layer."""


class WorkflowNotFoundError(Exception):
    """Raised by `WorkflowEngine.resume()` when `workflow_id` has no checkpoint."""
