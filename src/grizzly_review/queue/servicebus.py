"""Azure Service Bus: the durable queue between the Azure intake and the worker.

Who can do what (enforced by Azure RBAC, set up in Terraform):
- the intake's managed identity can only SEND to the queue
- the laptop worker's service principal can only RECEIVE from it
Nobody else can read or write, and there are no shared access keys.

The worker pulls: every connection starts from the worker's side, so the
machine running it needs no open port and no tunnel (README §14, ADR-0014).

Messages are untrusted input to the worker. They are parsed strictly into a
ReviewJob (IDs only); anything else is dead-lettered without being processed.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from pydantic import ValidationError

from grizzly_review.models import ReviewJob


class _Receiver(Protocol):
    async def complete_message(self, message: Any) -> None: ...
    async def abandon_message(self, message: Any) -> None: ...
    async def dead_letter_message(
        self, message: Any, reason: str | None = None, error_description: str | None = None
    ) -> None: ...


def message_bytes(message: Any) -> bytes:
    """Body of a Service Bus message as bytes."""
    body = message.body
    if isinstance(body, (bytes, bytearray)):
        return bytes(body)
    return b"".join(bytes(part) for part in body)


def parse_job(raw: bytes) -> ReviewJob:
    """Strictly parse a queue message. Raises ValueError for anything that isn't a valid ticket."""
    if len(raw) > 4096:  # a real ticket is ~250 bytes
        raise ValueError("message too large to be a job ticket")
    try:
        return ReviewJob.model_validate_json(raw)
    except ValidationError as exc:
        raise ValueError(f"invalid job ticket: {exc.error_count()} validation error(s)") from exc


async def process_message(
    receiver: _Receiver,
    message: Any,
    handle: Callable[[ReviewJob], Awaitable[None]],
    already_posted: Callable[[ReviewJob], bool],
    budget_error: type[Exception],
) -> str:
    """Handle one message and settle it. Returns what happened, for logging and tests.

    - invalid ticket      -> dead-letter (never processed, kept for inspection)
    - already reviewed    -> complete (Service Bus delivers at least once; this
                             stops a redelivery from posting a second review)
    - success             -> complete
    - spend cap reached   -> complete (retrying before the cap resets won't help;
                             the audit log records it)
    - any other failure   -> abandon (retried; after max delivery count Service
                             Bus moves it to the dead-letter queue)
    """
    try:
        job = parse_job(message_bytes(message))
    except ValueError as exc:
        await receiver.dead_letter_message(message, reason="invalid_job",
                                           error_description=str(exc)[:200])
        print(f"DEAD-LETTERED: {exc}")
        return "dead_lettered"

    if already_posted(job):
        await receiver.complete_message(message)
        print(f"SKIPPED: {job.full_name}#{job.pr_number} sha={job.head_sha[:7]} already reviewed")
        return "duplicate"

    try:
        await handle(job)
    except budget_error as exc:
        await receiver.complete_message(message)
        print(f"BUDGET: {exc}")
        return "budget_exceeded"
    except asyncio.CancelledError:
        await receiver.abandon_message(message)
        raise
    except Exception as exc:  # noqa: BLE001 - settle the message, keep the worker alive
        await receiver.abandon_message(message)
        print(f"FAILED (will retry): {job.full_name}#{job.pr_number}: {type(exc).__name__}: {exc}")
        return "abandoned"

    await receiver.complete_message(message)
    return "completed"


class ServiceBusSender:
    """Sends job tickets from the intake. Authenticates with the container's
    managed identity, so no connection string or key exists anywhere."""

    def __init__(self, fqdn: str, queue: str) -> None:
        self._fqdn = fqdn
        self._queue = queue
        self._credential: Any = None
        self._client: Any = None
        self._sender: Any = None

    async def start(self) -> None:
        from azure.identity.aio import DefaultAzureCredential
        from azure.servicebus.aio import ServiceBusClient

        self._credential = DefaultAzureCredential()
        self._client = ServiceBusClient(self._fqdn, self._credential)
        self._sender = self._client.get_queue_sender(self._queue)
        await self._sender.__aenter__()

    async def send(self, job: ReviewJob) -> None:
        from azure.servicebus import ServiceBusMessage

        await self._sender.send_messages(
            ServiceBusMessage(job.model_dump_json(), message_id=job.delivery_id,
                              content_type="application/json")
        )

    async def close(self) -> None:
        for obj in (self._sender, self._client, self._credential):
            if obj is not None:
                await obj.close()
