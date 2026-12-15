"""Review worker: pulls jobs off the queue and runs the review.

Locally the queue is an asyncio.Queue inside the same process. On Azure it
becomes Service Bus and this runs as its own container (README §6.3).

Every step is written to the append-only audit log (README §6.9).
"""

import asyncio

import httpx

from grizzly_review.audit import store
from grizzly_review.github.auth import get_installation_token
from grizzly_review.github.client import get_pr, get_pr_files, post_review
from grizzly_review.github.diff_lines import commentable_lines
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
    render_inline,
    review_diff,
)

MAX_INLINE_COMMENTS = 10


def split_inline(
    findings: list[dict], valid_lines: dict[str, set[int]], limit: int = MAX_INLINE_COMMENTS
) -> tuple[list[dict], list[dict]]:
    """Separate findings that can be posted on an exact diff line from the rest.

    A finding goes inline only if its file is in the PR and its line is one
    GitHub will accept (an added or context line on the new side). Everything
    else (no line, line 0, a line outside the diff, or past the limit) goes in
    the summary, so nothing is lost.
    """
    inline: list[dict] = []
    summary: list[dict] = []
    for f in findings:
        line = f.get("line")
        ok = isinstance(line, int) and line > 0 and line in valid_lines.get(str(f.get("file")), set())
        if ok and len(inline) < limit:
            inline.append(f)
        else:
            summary.append(f)
    return inline, summary


async def handle_job(job: ReviewJob) -> None:
    """Log in as the GitHub App, fetch the PR's changes, redact, review, comment."""
    audit = store.audit
    job_id = audit.start_job(job.delivery_id, job.full_name, job.pr_number, job.head_sha, job.author)
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            token = await get_installation_token(job.installation_id, client)

            # Fetch the PR from GitHub rather than trusting text from the queue.
            pr = await get_pr(client, token, job.owner, job.repo, job.pr_number)
            current_sha = (pr.get("head") or {}).get("sha", "")
            if pr.get("state") != "open" or current_sha != job.head_sha:
                # Closed, or new commits were pushed since this ticket was queued;
                # a newer ticket covers the latest code.
                reason = "closed" if pr.get("state") != "open" else f"stale (head is now {current_sha[:7]})"
                audit.job_event(job_id, "skipped", reason)
                print(f"SKIPPED: {job.full_name}#{job.pr_number}: {reason}")
                return
            title = str(pr.get("title") or "")
            description = str(pr.get("body") or "")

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

            review, call = await review_diff(job, diff, title, description)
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

            # Inline comments only on lines GitHub will accept; the rest go in the summary.
            valid_lines = {f["filename"]: commentable_lines(f["patch"]) for f in redacted_files}
            shown = [f for f in review["findings"] if f.get("confidence", 0) >= MIN_CONFIDENCE]
            inline, summary_only = split_inline(shown, valid_lines)

            # Last line of defense: scrub everything outgoing in case anything leaked.
            body = redact_text(render_comment({**review, "findings": summary_only},
                                              inline_count=len(inline)))
            comments = []
            scrubbed = dict(body.counts)
            for f in inline:
                text = redact_text(render_inline(f))
                for k, v in text.counts.items():
                    scrubbed[k] = scrubbed.get(k, 0) + v
                comments.append({"path": f["file"], "line": f["line"], "side": "RIGHT",
                                 "body": text.text})
            if scrubbed:
                print(f"SCRUBBED OUTPUT: {scrubbed}")

            resp = await post_review(client, token, job.owner, job.repo, job.pr_number,
                                     job.head_sha, body.text, comments)
            if resp.status_code == 422 and comments:
                # GitHub rejected an inline comment: never lose the review, post it as summary only.
                print(f"INLINE REJECTED (422): {resp.text[:200]} -> posting summary only")
                audit.job_event(job_id, "inline_rejected", resp.text[:300])
                fallback = redact_text(render_comment({**review, "findings": shown}))
                resp = await post_review(client, token, job.owner, job.repo, job.pr_number,
                                         job.head_sha, fallback.text)
                inline = []
            resp.raise_for_status()
            audit.job_event(job_id, "posted",
                            f"findings={len(review['findings'])} inline={len(inline)}")
            print(f"POSTED: review on {job.full_name}#{job.pr_number} "
                  f"({len(inline)} inline, {len(shown) - len(inline)} in summary)")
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
