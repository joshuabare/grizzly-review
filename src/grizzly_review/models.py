"""Messages passed between intake and the worker."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# GitHub login, org and repo names: letters, digits, '-', '_', '.' only.
_NAME = r"^[A-Za-z0-9._-]{1,100}$"


class ReviewJob(BaseModel):
    """One unit of review work, put on the queue by intake.

    Identifiers only: no code, no PR title, no PR description. Those are
    attacker-controllable text, so the worker fetches them itself from GitHub's
    API with a fresh installation token. A forged or tampered ticket can
    therefore carry no injected text, and can only point at repos the GitHub
    App is installed on.

    Parsing is strict (unknown fields rejected, every field validated), because
    the worker reads these from a queue and must treat them as untrusted input.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    delivery_id: str = Field(pattern=r"^[A-Za-z0-9-]{1,100}$")
    installation_id: int = Field(gt=0)
    owner: str = Field(pattern=_NAME)
    repo: str = Field(pattern=_NAME)
    repo_id: int = Field(gt=0)
    pr_number: int = Field(gt=0)
    head_sha: str = Field(pattern=r"^[0-9a-f]{7,64}$")
    author: str = Field(default="", pattern=r"^[A-Za-z0-9._\[\]-]{0,100}$")

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def commit_key(self) -> str:
        """Repo + PR + commit: 'have I already reviewed this exact code?'"""
        return f"{self.repo_id}:{self.pr_number}:{self.head_sha}"

    @classmethod
    def from_payload(cls, delivery_id: str, payload: dict[str, Any]) -> "ReviewJob":
        """Pull the identifiers the worker needs out of a pull_request webhook payload."""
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
            author=(pr.get("user") or {}).get("login", ""),
        )
