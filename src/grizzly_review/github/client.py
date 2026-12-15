"""Calls to GitHub's REST API, made as the GitHub App (my server -> GitHub)."""

from typing import Any

import httpx

from grizzly_review.github.auth import API_HEADERS
from grizzly_review.settings import settings


def _headers(token: str) -> dict[str, str]:
    return {**API_HEADERS, "Authorization": f"Bearer {token}"}


async def get_pr(
    client: httpx.AsyncClient, token: str, owner: str, repo: str, pr_number: int
) -> dict[str, Any]:
    """Fetch the PR itself (title, description, state, current head commit).

    The worker gets these from GitHub, not from the queue ticket, so queue
    messages never carry attacker-controllable text.
    """
    resp = await client.get(
        f"{settings.github_api_url}/repos/{owner}/{repo}/pulls/{pr_number}",
        headers=_headers(token),
    )
    resp.raise_for_status()
    data: dict[str, Any] = resp.json()
    return data


async def get_pr_files(
    client: httpx.AsyncClient, token: str, owner: str, repo: str, pr_number: int
) -> list[dict[str, Any]]:
    """List the PR's changed files, each with its unified-diff ``patch``.

    Paginates 100 files at a time. Binary or very large files have no
    ``patch`` field; callers should skip those.
    """
    files: list[dict[str, Any]] = []
    page = 1
    while True:
        resp = await client.get(
            f"{settings.github_api_url}/repos/{owner}/{repo}/pulls/{pr_number}/files",
            headers=_headers(token),
            params={"per_page": 100, "page": page},
        )
        resp.raise_for_status()
        batch = resp.json()
        files.extend(batch)
        if len(batch) < 100:
            return files
        page += 1


async def post_review(
    client: httpx.AsyncClient,
    token: str,
    owner: str,
    repo: str,
    pr_number: int,
    commit_sha: str,
    body: str,
    comments: list[dict[str, Any]] | None = None,
) -> httpx.Response:
    """Post one PR review: a summary body plus optional inline comments.

    Each inline comment is ``{"path", "line", "side": "RIGHT", "body"}`` and must
    point at a line in the diff, or GitHub rejects the whole review (422).
    The event is always COMMENT. The GitHub App's Pull requests write
    permission could technically APPROVE; this function never does, and
    branch protection requires a human approval to merge.

    Returns the response so the caller can fall back on a 422.
    """
    payload: dict[str, Any] = {"commit_id": commit_sha, "body": body, "event": "COMMENT"}
    if comments:
        payload["comments"] = comments
    return await client.post(
        f"{settings.github_api_url}/repos/{owner}/{repo}/pulls/{pr_number}/reviews",
        headers=_headers(token),
        json=payload,
    )
