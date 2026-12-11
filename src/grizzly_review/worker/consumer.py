"""Review worker: pulls jobs off the queue and runs the review.

Locally the queue is an asyncio.Queue inside the same process. On Azure it
becomes Service Bus and this runs as its own container (README §6.3).

Every step is written to the append-only audit log (README §6.9).
"""

import asyncio

import httpx

from grizzly_review.audit import store
from grizzly_review.github.auth import get_installation_token
from grizzly_review.github.client import get_pr_files, post_review_comment
from grizzly_review.guardrails.redaction import (
    drop_duplicate_secret_findings,
    redact_patch,
    redact_text,
    secret_findings,
)
from grizzly_review.models import ReviewJob
from grizzly_review.worker.llm import BudgetExceeded
from grizzly_review.worker.reviewer import (
    MIN_CONFIDENCE,
    PROMPT_VERSION,
    build_diff,
    render_comment,
    review_diff,
)


async def handle_job(job: ReviewJob) -> None:
    """Log in as the GitHub App, fetch the PR's changes, redact, review, comment."""
    audit = store.audit
    job_id = audit.start_job(job.delivery_id, job.full_name, job.pr_number, job.head_sha, job.author)
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            token = await get_installation_token(job.installation_id, client)
            files = await get_pr_files(client, token, job.owner, job.repo, job.pr_number)
            audit.job_event(job_id, "fetched", f"files={len(files)}")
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
            for h in hits:
                audit.redaction(job_id, h.kind, h.is_secret, h.file, h.line)
            if hits:
                counts: dict[str, int] = {}
                for h in hits:
                    counts[h.kind] = counts.get(h.kind, 0) + 1
                print(f"REDACTED: {counts}")  # types and counts only, never values

            diff = build_diff(redacted_files)
            if not diff:
                audit.job_event(job_id, "skipped", "no reviewable text changes")
                print("SKIPPED: no reviewable text changes")
                return

            review, call = await review_diff(job, diff)
            audit.llm_call(job_id, call.provider, call.model, PROMPT_VERSION,
                           call.input_tokens, call.output_tokens, call.cost_usd, call.latency_ms)

            # Secret findings come from the guardrails, so they're reliable and value-free.
            # Model findings that repeat them are dropped as duplicates (but still audited).
            model_kept, model_dropped = drop_duplicate_secret_findings(review.get("findings", []), hits)
            review["findings"] = secret_findings(hits) + model_kept
            for f in review["findings"]:
                audit.finding(job_id, f, posted=f.get("confidence", 0) >= MIN_CONFIDENCE)
            for f in model_dropped:
                audit.finding(job_id, {**f, "title": f"[duplicate of guardrails] {f.get('title', '')}"},
                              posted=False)
            if model_dropped:
                print(f"DEDUPED: dropped {len(model_dropped)} model finding(s) repeating guardrail secrets")
            print(f"REVIEWED: findings={len(review['findings'])}")

            # Last line of defense: scrub the outgoing comment in case anything leaked.
            comment = redact_text(render_comment(review))
            if comment.hits:
                print(f"SCRUBBED OUTPUT: {comment.counts}")

            await post_review_comment(
                client, token, job.owner, job.repo, job.pr_number, job.head_sha, comment.text,
            )
            audit.job_event(job_id, "posted", f"findings={len(review['findings'])}")
            print(f"POSTED: review comment on {job.full_name}#{job.pr_number}")
    except BudgetExceeded as exc:
        audit.job_event(job_id, "budget_exceeded", str(exc))
        raise
    except Exception as exc:
        audit.job_event(job_id, "failed", f"{type(exc).__name__}: {exc}"[:500])
        raise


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
