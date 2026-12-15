"""Run the review worker against Azure Service Bus.

    python -m grizzly_review.worker

Pulls job tickets from the queue and reviews them with the configured model
(Ollama on this machine for Option C). Every connection starts from here:
Service Bus, GitHub's API and the local model. Nothing connects in.

Authenticates to Service Bus ONLY as the receive-only service principal from
Terraform (AZURE_CLIENT_ID / AZURE_TENANT_ID / AZURE_CLIENT_SECRET in .env),
never as your own `az login`.
It can read this one queue and nothing else in the Azure account.
"""

import asyncio
import signal

from grizzly_review.audit import store
from grizzly_review.queue.servicebus import process_message
from grizzly_review.settings import settings
from grizzly_review.worker.consumer import handle_job
from grizzly_review.worker.llm import BudgetExceeded


async def run() -> None:
    import os

    from azure.identity.aio import EnvironmentCredential
    from azure.servicebus.aio import AutoLockRenewer, ServiceBusClient

    if not settings.servicebus_fqdn:
        raise SystemExit("GR_SERVICEBUS_FQDN is not set (see DEPLOY.md, step 7)")
    missing = [v for v in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET") if not os.environ.get(v)]
    if missing:
        # Deliberately NOT DefaultAzureCredential: that would quietly fall back to your
        # `az login`, which can do far more than read one queue. Fail closed instead.
        raise SystemExit(f"Missing {', '.join(missing)} in .env (see DEPLOY.md, step 7)")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    print(f"WORKER: pulling from {settings.servicebus_fqdn}/{settings.servicebus_queue} "
          f"(provider={settings.llm_provider}); Ctrl+C to stop")
    async with EnvironmentCredential() as credential, \
            ServiceBusClient(settings.servicebus_fqdn, credential) as client:
        # Reviews can take longer than the message lock; keep renewing it while we work.
        renewer = AutoLockRenewer(max_lock_renewal_duration=900)
        async with client.get_queue_receiver(settings.servicebus_queue,
                                             auto_lock_renewer=renewer) as receiver:
            while not stop.is_set():
                messages = await receiver.receive_messages(max_message_count=1, max_wait_time=20)
                for message in messages:
                    outcome = await process_message(
                        receiver, message, handle_job,
                        already_posted=lambda job: store.audit.already_posted(
                            job.full_name, job.pr_number, job.head_sha),
                        budget_error=BudgetExceeded,
                    )
                    print(f"SETTLED: {outcome}")
        await renewer.close()
    print("WORKER: stopped")


if __name__ == "__main__":
    asyncio.run(run())
