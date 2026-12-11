"""Review worker: pulls jobs off the queue and runs the review.

Locally the queue is an asyncio.Queue inside the same process. On Azure it
becomes Service Bus and this runs as its own container (README §6.3).
"""

import asyncio

import httpx

from grizzly_review.guardrails.redaction import redact_patch, redact_text, secret_findings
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

        # Guardrails: redact every patch BEFORE anything is sent to a model.
        hits = []
        redacted_files = []
        for f in files:
            if not f.get("patch"):
                continue
            result = redact_patch(f["filename"], f["patch"])
            hits.extend(result.hits)
            redacted_files.append({**f, "patch": result.text})
        if hits:
            counts: dict[str, int] = {}
            for h in hits:
                counts[h.kind] = counts.get(h.kind, 0) + 1
            print(f"REDACTED: {counts}")  # types and counts only, never values

        diff = build_diff(redacted_files)
        if not diff:
            print("SKIPPED: no reviewable text changes")
            return

        review = await review_diff(job, diff)
        # Secret findings come from the guardrails, so they're reliable and value-free.
        review["findings"] = secret_findings(hits) + review.get("findings", [])
        print(f"REVIEWED: findings={len(review['findings'])}")

        # Last line of defense: scrub the outgoing comment in case anything leaked.
        comment = redact_text(render_comment(review))
        if comment.hits:
            print(f"SCRUBBED OUTPUT: {comment.counts}")

        await post_review_comment(
            client, token, job.owner, job.repo, job.pr_number, job.head_sha, comment.text,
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
