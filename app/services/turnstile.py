"""Cloudflare Turnstile: server-side verification of the form's widget token.

The widget (managed mode) runs in the visitor's browser and adds a
`cf-turnstile-response` field to the form; this module checks that token with
Cloudflare's Siteverify API before an offer request is accepted.

Failure policy — the form is the business's only intake, so:
- the VISITOR's token missing, invalid, expired or reused → reject (fail closed);
- OUR side broken (Siteverify unreachable, 5xx, a bad/missing secret) → accept
  and log loudly (fail open). The honeypot, signed form token and rate limits
  still apply, and a Cloudflare outage must not take quote requests down.
"""

from __future__ import annotations

import logging

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
_TIMEOUT = httpx.Timeout(5.0)

# Siteverify error codes that mean our configuration is wrong, not the visitor.
_OUR_FAULT = frozenset({"missing-input-secret", "invalid-input-secret", "internal-error"})


def verify(token: str) -> bool:
    """True if the submission may proceed. Always True when Turnstile is off."""
    if not settings.turnstile_active:
        return True
    if not token:
        logger.info("turnstile token missing")
        return False
    try:
        response = httpx.post(
            SITEVERIFY_URL,
            data={"secret": settings.turnstile_secret_key, "response": token},
            timeout=_TIMEOUT,
            trust_env=False,
        )
        response.raise_for_status()
        result = response.json()
    except httpx.HTTPError, ValueError:
        logger.exception("turnstile siteverify unavailable — failing open")
        return True

    if result.get("success") is True:
        return True
    codes = set(result.get("error-codes") or [])
    if codes & _OUR_FAULT:
        logger.error("turnstile misconfigured (%s) — failing open", sorted(codes))
        return True
    logger.info("turnstile rejected: %s", sorted(codes))
    return False
