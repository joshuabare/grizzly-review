"""Log in to GitHub as the GitHub App.

Two steps (asymmetric crypto, the opposite direction from webhooks):
1. Sign a short-lived JWT with the GitHub App's RSA private key. GitHub checks
   it with the public key it kept. The JWT proves "I am the GitHub App".
2. Exchange the JWT for an installation access token, scoped to one
   installation and valid for 1 hour. All API calls use this token.

Tokens are cached per installation and refreshed shortly before they expire.
"""

import time
from datetime import datetime

import httpx
import jwt

from grizzly_review.settings import settings

API_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

# installation_id -> (token, expires_at as a unix timestamp)
_token_cache: dict[int, tuple[str, float]] = {}


def create_app_jwt(app_id: str, private_key_pem: str, now: float | None = None) -> str:
    """Create the JWT that identifies the GitHub App.

    - ``iat`` is backdated 60 seconds to allow for clock drift.
    - ``exp`` is 9 minutes out; GitHub rejects anything over 10.
    - ``iss`` is the GitHub App's ID.
    """
    now = int(now if now is not None else time.time())
    claims = {"iat": now - 60, "exp": now + 540, "iss": app_id}
    return jwt.encode(claims, private_key_pem, algorithm="RS256")


async def get_installation_token(installation_id: int, client: httpx.AsyncClient) -> str:
    """Return a valid installation token, reusing a cached one when possible."""
    cached = _token_cache.get(installation_id)
    if cached and cached[1] - time.time() > 300:  # refresh 5 minutes early
        return cached[0]

    if not settings.github_app_id or not settings.github_private_key_path.is_file():
        raise RuntimeError("GitHub App ID or private key path is not configured")

    private_key = settings.github_private_key_path.read_text()
    app_jwt = create_app_jwt(settings.github_app_id, private_key)

    resp = await client.post(
        f"{settings.github_api_url}/app/installations/{installation_id}/access_tokens",
        headers={**API_HEADERS, "Authorization": f"Bearer {app_jwt}"},
    )
    resp.raise_for_status()
    data = resp.json()
    expires_at = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00")).timestamp()
    _token_cache[installation_id] = (data["token"], expires_at)
    return data["token"]
