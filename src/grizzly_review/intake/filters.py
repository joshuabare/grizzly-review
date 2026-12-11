"""Decide which webhook events are worth a review.

Runs after the signature and delivery-ID checks, before any expensive work.
Every skip returns a reason so the logs explain every decision.
"""

from dataclasses import dataclass
from typing import Any

# PR actions that mean "there is code to review".
REVIEWABLE_ACTIONS = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})

# Authors whose PRs are reviewed automatically. Outside contributors on public
# repos are skipped so strangers can't trigger paid model calls.
AUTO_REVIEW_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


@dataclass(frozen=True)
class FilterResult:
    review: bool
    reason: str


def should_review(event: str, payload: dict[str, Any]) -> FilterResult:
    """Return whether this event needs a review, and why or why not."""
    if event != "pull_request":
        return FilterResult(False, f"event '{event}' is not reviewed")

    action = payload.get("action", "")
    if action not in REVIEWABLE_ACTIONS:
        return FilterResult(False, f"action '{action}' has no new code")

    pr = payload.get("pull_request") or {}
    if pr.get("state") != "open":
        return FilterResult(False, "pull request is not open")
    if pr.get("draft"):
        return FilterResult(False, "pull request is a draft")

    user = pr.get("user") or {}
    if user.get("type") == "Bot":
        return FilterResult(False, f"author '{user.get('login')}' is a bot")

    association = pr.get("author_association", "NONE")
    if association not in AUTO_REVIEW_ASSOCIATIONS:
        return FilterResult(False, f"author association '{association}' is not auto-reviewed")

    return FilterResult(True, "ok")
