"""Review worker: pulls jobs off the queue and runs the review.

Locally the queue is an asyncio.Queue inside the same process. On Azure it
becomes Service Bus and this runs as its own container (README §6.3).
"""

import asyncio

import httpx

from grizzly_review.github.auth import get_installation_token
from grizzly_review.github.client import get_pr_files, post_review_comment
from grizzly_review.models import ReviewJob
from grizzly_review.worker.reviewer import build_diff, render_comment, review_diff


async def handle_job(job: ReviewJob) -> None:
    """Log in as the GitHub App, fetch the PR's changes, review, and comment."""
    async with httpx.AsyncClient(timeout=30) as client:
        token = await get_installation_token(job.installation_id, client)
        files = await get_pr_files(client, token, job.owner, job.repo, job.pr_number)
        print(f"FETCHED: {job.full_name}#{job.pr_number} files={len(files)}")
        for f in files:
            print(f"  {f['status']:>9}  {f['filename']}  +{f['additions']} -{f['deletions']}")

        diff = build_diff(files)
        if not diff:
            print("SKIPPED: no reviewable text changes")
            return

        review = await review_diff(job, diff)
        print(f"REVIEWED: findings={len(review.get('findings', []))}")

        await post_review_comment(
            client, token, job.owner, job.repo, job.pr_number, job.head_sha,
            render_comment(review),
        )
        print(f"POSTED: review comment on {job.full_name}#{job.pr_number}")


async def run_consumer(queue: "asyncio.Queue[ReviewJob]") -> None:
    """Process jobs forever. One failing job must never stop the loop."""
    while True:
        job = await queue.get()
        try:
            await handle_job(job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - log and keep going
            print(f"FAILED: {job.full_name}#{job.pr_number}: {type(exc).__name__}: {exc}")
        finally:
            queue.task_done()
