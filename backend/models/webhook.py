from pydantic import BaseModel, Field


class Repository(BaseModel):
    full_name: str = Field(pattern=r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')


class Head(BaseModel):
    sha: str = Field(pattern=r'^[0-9a-fA-F]{40}$')


class PullRequest(BaseModel):
    number: int = Field(gt=0)
    draft: bool = False
    state: str = "open"
    title: str | None = None
    html_url: str | None = None
    head: Head | None = None


class WebhookEvent(BaseModel):
    """GitHub pull_request webhook payload, trimmed to what M1 needs.

    ponytail: extra GitHub fields are ignored (pydantic default); widen this
    model when a later milestone's agents actually need more of the payload.
    """

    action: str
    pull_request: PullRequest | None = None
    repository: Repository | None = None
