"""Intake API: receives GitHub webhooks, decides, enqueues, replies fast.

Checks run cheapest first (README §6.2):
    1. Signature valid?            no  -> 401
    2. Delivery ID seen before?    yes -> drop (replay or redelivery)
    3. Worth reviewing?            no  -> skip (wrong event/action, draft, bot, closed)
    4. Commit already reviewed?    yes -> skip (same code)
    5. Enqueue job, return 202. The worker does the slow part.

Every decision, including rejections, is written to the audit log.

Queue backends (GR_QUEUE_BACKEND):
- memory:     local development. An asyncio.Queue plus the worker loop in this process.
- servicebus: Azure. Tickets go to Service Bus; a separate worker pulls them.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from grizzly_review.audit import store
from grizzly_review.intake.dedupe import TTLDeduper
from grizzly_review.intake.filters import should_review
from grizzly_review.intake.security import verify_signature
from pydantic import ValidationError

from grizzly_review.models import ReviewJob
from grizzly_review.queue.servicebus import ServiceBusSender
from grizzly_review.settings import settings

delivery_deduper = TTLDeduper(ttl_seconds=3600)
commit_deduper = TTLDeduper(ttl_seconds=24 * 3600)
queue: "asyncio.Queue[ReviewJob]" = asyncio.Queue()
sender: ServiceBusSender | None = None


async def enqueue(job: ReviewJob) -> None:
    """Hand a ticket to whichever queue backend is configured."""
    if sender is not None:
        await sender.send(job)
    else:
        await queue.put(job)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """memory: run the worker loop in this process (local dev).
    servicebus: open the Service Bus sender; the worker runs elsewhere."""
    global sender
    if settings.queue_backend == "servicebus":
        sender = ServiceBusSender(settings.servicebus_fqdn, settings.servicebus_queue)
        await sender.start()
        print(f"INTAKE: sending tickets to {settings.servicebus_fqdn}/{settings.servicebus_queue}")
        yield
        await sender.close()
        sender = None
    else:
        from grizzly_review.worker.consumer import run_consumer

        worker = asyncio.create_task(run_consumer(queue))
        yield
        worker.cancel()


app = FastAPI(title="grizzly-review intake", lifespan=lifespan)


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness check used by Azure Container Apps."""
    return {"status": "ok"}


@app.post("/webhooks")
async def webhooks(request: Request) -> JSONResponse:
    """Receive one GitHub webhook delivery."""
    body = await request.body()  # raw bytes first: the signature covers these exact bytes

    # 1. Authenticity + integrity
    if not verify_signature(settings.webhook_secret, body, request.headers.get("X-Hub-Signature-256")):
        print("REJECTED: invalid signature")
        store.audit.intake("rejected", request.headers.get("X-GitHub-Delivery", ""),
                           request.headers.get("X-GitHub-Event", ""), "invalid signature")
        raise HTTPException(status_code=401, detail="invalid signature")

    event = request.headers.get("X-GitHub-Event", "")
    delivery_id = request.headers.get("X-GitHub-Delivery", "")
    if not delivery_id:
        raise HTTPException(status_code=400, detail="missing delivery id")

    # 2. Same message again?
    if delivery_deduper.seen_before(delivery_id):
        print(f"DUPLICATE: delivery={delivery_id} dropped")
        store.audit.intake("duplicate", delivery_id, event, "delivery ID seen before")
        return JSONResponse({"status": "duplicate"}, status_code=200)

    payload = json.loads(body)

    # 3. Worth reviewing?
    decision = should_review(event, payload)
    if not decision.review:
        print(f"SKIPPED: delivery={delivery_id} reason={decision.reason}")
        store.audit.intake("skipped", delivery_id, event, decision.reason)
        return JSONResponse({"status": "skipped", "reason": decision.reason}, status_code=200)

    try:
        job = ReviewJob.from_payload(delivery_id, payload)
    except (KeyError, TypeError, ValidationError):
        print(f"SKIPPED: delivery={delivery_id} reason=payload missing or invalid fields")
        store.audit.intake("skipped", delivery_id, event, "invalid payload fields")
        return JSONResponse({"status": "skipped", "reason": "invalid payload"}, status_code=200)

    # 4. Same code already reviewed?
    if commit_deduper.seen_before(job.commit_key):
        print(f"SKIPPED: {job.full_name}#{job.pr_number} sha={job.head_sha[:7]} already reviewed")
        store.audit.intake("skipped", delivery_id, event, "commit already reviewed",
                           job.full_name, job.pr_number, job.head_sha)
        return JSONResponse({"status": "skipped", "reason": "commit already reviewed"}, status_code=200)

    # 5. Hand off to the worker and reply immediately
    try:
        await enqueue(job)
    except Exception as exc:  # queue unreachable: let GitHub's redelivery retry it
        delivery_deduper.forget(delivery_id)
        commit_deduper.forget(job.commit_key)
        print(f"ENQUEUE FAILED: {job.full_name}#{job.pr_number} ({type(exc).__name__})")
        store.audit.intake("failed", delivery_id, event, f"enqueue failed: {type(exc).__name__}",
                           job.full_name, job.pr_number, job.head_sha)
        return JSONResponse({"status": "queue unavailable"}, status_code=503)
    print(f"QUEUED: {job.full_name}#{job.pr_number} sha={job.head_sha[:7]}")
    store.audit.intake("queued", delivery_id, event, "", job.full_name, job.pr_number, job.head_sha)
    return JSONResponse({"status": "queued"}, status_code=202)
