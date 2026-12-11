"""LLM gateway: one function for every model call, whichever provider runs it.

Review code calls ``complete()`` and never imports a provider SDK directly, so
switching models is a config change (README §6.6, ADR-0004):

    GR_LLM_PROVIDER=ollama      # local open-weight model: free, nothing leaves the machine
    GR_LLM_PROVIDER=anthropic   # Claude: stronger reviews, metered cost

The spend budget ($1/week by default) is enforced here, so it covers every provider.
"""

import time
from dataclasses import dataclass, replace
from typing import Any

import httpx
from anthropic import AsyncAnthropic

from grizzly_review.settings import settings
from grizzly_review.worker.budget import SpendBudget, estimate_cost

budget = SpendBudget(settings.weekly_spend_usd, settings.max_calls_per_day)


class BudgetExceeded(RuntimeError):
    """Raised instead of calling the model when a spend or call cap is reached."""


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int
    output_tokens: int
    provider: str
    model: str
    cost_usd: float = 0.0
    latency_ms: int = 0


async def complete(
    system: str, user: str, max_tokens: int = 2000, json_schema: dict[str, Any] | None = None
) -> Completion:
    """Send one prompt to the configured provider and return its reply.

    Args:
        json_schema: Optional JSON schema for the reply. Ollama enforces it
            during generation (structured outputs), so small local models
            can't drift from the expected shape. Claude follows it from the
            system prompt.

    Raises:
        BudgetExceeded: if the weekly spend cap or daily call cap is reached.
        RuntimeError: if the chosen provider isn't configured.
    """
    allowed, reason = budget.allow()
    if not allowed:
        raise BudgetExceeded(reason)

    started = time.monotonic()
    if settings.llm_provider == "ollama":
        result = await _ollama(system, user, max_tokens, json_schema)
    elif settings.llm_provider == "anthropic":
        result = await _anthropic(system, user, max_tokens)
    else:
        raise RuntimeError(f"unknown GR_LLM_PROVIDER '{settings.llm_provider}'")

    cost = 0.0
    if result.provider == "anthropic":
        cost = estimate_cost(
            result.input_tokens, result.output_tokens,
            settings.anthropic_input_usd_per_mtok, settings.anthropic_output_usd_per_mtok,
        )
    budget.record(cost)
    result = replace(result, cost_usd=cost, latency_ms=int((time.monotonic() - started) * 1000))
    print(
        f"USAGE: provider={result.provider} model={result.model} "
        f"in={result.input_tokens} out={result.output_tokens} cost=${cost:.4f} "
        f"week=${budget.spent_this_week:.4f}/${budget.weekly_usd:.2f} "
        f"calls_today={budget.calls_today}/{budget.daily_calls}"
    )
    return result


async def _anthropic(system: str, user: str, max_tokens: int) -> Completion:
    if not settings.anthropic_api_key:
        raise RuntimeError("GR_ANTHROPIC_API_KEY is not configured")
    if settings.anthropic_input_usd_per_mtok <= 0 or settings.anthropic_output_usd_per_mtok <= 0:
        # Fail closed: without prices, spend can't be measured, so the $1/week cap can't work.
        raise RuntimeError("set GR_ANTHROPIC_INPUT/OUTPUT_USD_PER_MTOK before using Claude")
    client = AsyncAnthropic(api_key=settings.anthropic_api_key)
    message = await client.messages.create(
        model=settings.anthropic_model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    text = "".join(block.text for block in message.content if block.type == "text")
    return Completion(
        text, message.usage.input_tokens, message.usage.output_tokens,
        "anthropic", settings.anthropic_model,
    )


async def _ollama(
    system: str, user: str, max_tokens: int, json_schema: dict[str, Any] | None
) -> Completion:
    """Call Ollama's /api/chat with structured output.

    - ``format`` gets the JSON schema when one is given, so the reply must match it.
    - ``think: false``: reasoning models (e.g. Gemma 4) otherwise spend the
      token budget "thinking" and can return an empty reply. The schema
      already provides the structure. Models without a thinking mode reject
      the option, so the call is retried once without it.
    - Local tokens are free, so the output cap is at least 8,000.
    """
    num_predict = max(max_tokens, 8000)
    body: dict[str, Any] = {
        "model": settings.ollama_model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "format": json_schema or "json",
        "stream": False,
        "think": False,
        "options": {"num_predict": num_predict, "temperature": 0.1},
    }
    async with httpx.AsyncClient(timeout=300) as client:
        resp = await client.post(f"{settings.ollama_url}/api/chat", json=body)
        if resp.status_code == 400 and "think" in resp.text.lower():
            body.pop("think")
            resp = await client.post(f"{settings.ollama_url}/api/chat", json=body)
        resp.raise_for_status()
        data = resp.json()

    content = data.get("message", {}).get("content", "")
    if not content.strip():
        reason = data.get("done_reason", "unknown")
        hint = (f"hit the {num_predict}-token output limit" if reason == "length"
                else f"done_reason={reason}")
        raise RuntimeError(f"Ollama returned an empty reply ({hint})")
    return Completion(
        content,
        data.get("prompt_eval_count", 0),
        data.get("eval_count", 0),
        "ollama",
        settings.ollama_model,
    )
