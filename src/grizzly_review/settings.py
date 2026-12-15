"""Runtime configuration, read once from environment variables (prefix GR_).

Locally these come from .env. On Azure they come from Container Apps settings,
with secrets pulled from Key Vault through a managed identity.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    webhook_secret: str
    github_app_id: str
    github_private_key_path: Path
    # Configurable so the same code runs on github.com or GitHub Enterprise Server.
    github_api_url: str
    anthropic_api_key: str
    # Model ID lives in config, not code: swapping models is a config change.
    anthropic_model: str
    # Which model provider the gateway uses: "ollama" (local) or "anthropic" (Claude).
    llm_provider: str = "ollama"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "gemma3"
    # Queue: "memory" (intake + worker in one local process) or "servicebus" (Azure).
    queue_backend: str = "memory"
    servicebus_fqdn: str = ""          # e.g. sb-grizzlyrev-abc123.servicebus.windows.net
    servicebus_queue: str = "review-jobs"
    # Append-only audit log (SQLite locally; PostgreSQL on Azure).
    audit_db_path: str = "data/audit.db"
    # Spend caps (backstop behind the Anthropic workspace spend limit).
    weekly_spend_usd: float = 1.00
    max_calls_per_day: int = 20
    # Claude prices in USD per million tokens. Copy them from Anthropic's pricing
    # page for the model you use. While these are 0, Claude calls are refused
    # (fail closed), because spend couldn't be measured. Ollama always costs $0.
    anthropic_input_usd_per_mtok: float = 0.0
    anthropic_output_usd_per_mtok: float = 0.0

def load_settings() -> Settings:
    """Build settings from the environment. Missing values become empty strings,
    and every consumer treats empty as "not configured" and fails closed."""
    return Settings(
        webhook_secret=os.environ.get("GR_GITHUB_WEBHOOK_SECRET", ""),
        github_app_id=os.environ.get("GR_GITHUB_APP_ID", ""),
        github_private_key_path=Path(os.environ.get("GR_GITHUB_PRIVATE_KEY_PATH", "")),
        github_api_url=os.environ.get("GR_GITHUB_API_URL", "https://api.github.com").rstrip("/"),
        anthropic_api_key=os.environ.get("GR_ANTHROPIC_API_KEY", ""),
        anthropic_model=os.environ.get("GR_ANTHROPIC_MODEL", "claude-sonnet-5-5"),
        llm_provider=os.environ.get("GR_LLM_PROVIDER", "ollama").lower(),
        ollama_url=os.environ.get("GR_OLLAMA_URL", "http://localhost:11434").rstrip("/"),
        ollama_model=os.environ.get("GR_OLLAMA_MODEL", "gemma3"),
        queue_backend=os.environ.get("GR_QUEUE_BACKEND", "memory").lower(),
        servicebus_fqdn=os.environ.get("GR_SERVICEBUS_FQDN", ""),
        servicebus_queue=os.environ.get("GR_SERVICEBUS_QUEUE", "review-jobs"),
        audit_db_path=os.environ.get("GR_AUDIT_DB_PATH", "data/audit.db"),
        weekly_spend_usd=float(os.environ.get("GR_WEEKLY_SPEND_USD", "1.00")),
        max_calls_per_day=int(os.environ.get("GR_MAX_CALLS_PER_DAY", "20")),
        anthropic_input_usd_per_mtok=float(os.environ.get("GR_ANTHROPIC_INPUT_USD_PER_MTOK", "0")),
        anthropic_output_usd_per_mtok=float(os.environ.get("GR_ANTHROPIC_OUTPUT_USD_PER_MTOK", "0")),
    )


settings = load_settings()
