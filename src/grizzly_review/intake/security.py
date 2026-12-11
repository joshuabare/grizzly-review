"""Webhook signature verification (HMAC-SHA256, shared webhook secret).

Proves authenticity (sent by GitHub) and integrity (body unchanged).
Does not prove freshness: replays are handled by delivery-ID dedupe.
"""

import hashlib
import hmac

SIGNATURE_PREFIX = "sha256="


def compute_signature(secret: str, body: bytes) -> str:
    """Signature GitHub would send for this exact raw body."""
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return SIGNATURE_PREFIX + digest


def verify_signature(secret: str, body: bytes, signature_header: str | None) -> bool:
    """True only if the header matches the HMAC of the raw body.

    Fails closed on an empty secret and compares in constant time.
    """
    if not secret or not signature_header:
        return False
    if not signature_header.startswith(SIGNATURE_PREFIX):
        return False
    return hmac.compare_digest(compute_signature(secret, body), signature_header)
