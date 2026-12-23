"""DB-backed sliding-window rate limiting (PLANNING §3.4).

Budgets are counted over RATE_WINDOW_MINUTES from the append-only RATE_EVENTS
table, so limits survive restarts and need no extra infrastructure. Keys are
salted hashes (services.security.hash_value) — never raw IPs or addresses.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
from typing import Any, cast

from sqlalchemy import CursorResult, delete, func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import RateEvent
from app.services.security import hash_value

KIND_ORDER_IP = "order_ip"
KIND_ORDER_EMAIL = "order_email"


def allow(session: Session, kind: str, raw_key: str, budget: int) -> bool:
    """True (and records the event) if `raw_key` is within its budget.

    The advisory lock makes count-then-insert atomic per key: parallel requests
    queue up here instead of all reading the same count. It is released when the
    caller commits, so commit soon after.
    """
    key = hash_value(raw_key)
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"{kind}:{key}", 0))))
    window_start = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=settings.rate_window_minutes)
    count = session.execute(
        select(func.count())
        .select_from(RateEvent)
        .where(RateEvent.kind == kind, RateEvent.key == key, RateEvent.entry_date >= window_start)
    ).scalar_one()
    if count >= budget:
        return False
    session.add(RateEvent(kind=kind, key=key))
    return True


def purge_expired(session: Session) -> int:
    """Delete events older than the window; called by the retention job."""
    cutoff = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=settings.rate_window_minutes)
    result = cast(
        "CursorResult[Any]", session.execute(delete(RateEvent).where(RateEvent.entry_date < cutoff))
    )
    return result.rowcount or 0


def client_ip(forwarded_for: str | None, direct: str | None) -> str:
    """Client key for rate limiting.

    Behind our ingress the LAST X-Forwarded-For entry is the one the trusted
    proxy appended; earlier entries are client-forgeable and ignored.

    The address is then normalised by `_rate_key`, so an IPv6 client is counted
    per /64 rather than per address.
    """
    if forwarded_for:
        return _rate_key(forwarded_for.rsplit(",", 1)[-1].strip())
    return _rate_key(direct) if direct else "unknown"


def _rate_key(address: str) -> str:
    """Normalise a client address to the unit a per-IP budget should bind to.

    An IPv6 subscriber gets a whole /64 and can rotate through it freely
    (privacy addresses do it by design), so a per-address budget would not bind:
    IPv6 is counted per /64. An IPv4-mapped IPv6 address counts as its IPv4
    address. Anything unparsable is kept verbatim, as before.
    """
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return str(ip.ipv4_mapped)
        return str(ipaddress.IPv6Network((ip, 64), strict=False))
    return str(ip)
