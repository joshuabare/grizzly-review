"""Messages passed between intake and the worker."""

from typing import Any

from pydantic import BaseModel


class ReviewJob(BaseModel):
    """One unit of review work, put on the queue by intake.

    Carries identifiers only, never code. The worker fetches the PR's changes
    itself with a fresh installation token, so code never sits in the queue.
    """

    delivery_id: str
    installation_id: int
    owner: str
    repo: str
    repo_id: int
    pr_number: int
    head_sha: str
    title: str
    body: str
    author: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def commit_key(self) -> str:
        """Repo + PR + commit: 'have I already reviewed this exact code?'"""
        return f"{self.repo_id}:{self.pr_number}:{self.head_sha}"

    @classmethod
    def from_payload(cls, delivery_id: str, payload: dict[str, Any]) -> "ReviewJob":
        """Pull the fields the worker needs out of a pull_request webhook payload."""
        pr = payload["pull_request"]
        repo = payload["repository"]
        return cls(
            delivery_id=delivery_id,
            installation_id=payload["installation"]["id"],
            owner=repo["owner"]["login"],
            repo=repo["name"],
            repo_id=repo["id"],
            pr_number=pr["number"],
            head_sha=pr["head"]["sha"],
            title=pr.get("title") or "",
            body=pr.get("body") or "",
            author=(pr.get("user") or {}).get("login", ""),
        )
