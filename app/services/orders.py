"""Order intake business logic: validation, token lifecycle, verification.

The raw verification token exists only in the e-mail link; the DB stores its
SHA-256 digest (PLANNING §3.2). Validation returns i18n error KEYS — the router
renders them via t() in the visitor's language.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import secrets
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

import dns.exception
import dns.resolver
from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.i18n import CAKE_TYPES, FLAVORS, PORTIONS_REQUIRED_TYPES, SPONGES
from app.models import Order

# Permissive on purpose: digits, spaces, +, -, /, parentheses. It is a contact
# convenience, not an identifier.
_PHONE_RE = re.compile(r"^[0-9+\-/() ]{6,32}$")
# Any C0/C1 control char (incl. CR/LF) or Unicode line/paragraph separator. The
# name reaches an e-mail Subject header, and EmailMessage refuses a value with any
# of these line breaks — reject at the edge.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")

_DNS_TIMEOUT = 3.0  # seconds, for the whole lookup

# Lead-time is a human deadline, so anchor it to the chef's wall clock, not the
# container's UTC — otherwise a submit just after Budapest midnight is off by a day.
_LOCAL_TZ = ZoneInfo("Europe/Budapest")


def local_today() -> dt.date:
    return dt.datetime.now(_LOCAL_TZ).date()


def earliest_due_date() -> dt.date:
    """Soonest date the form accepts. Single source for the input `min=` and
    the server-side check, so the two can never drift."""
    return local_today() + dt.timedelta(days=settings.min_lead_days)


@dataclass
class OrderInput:
    name: str = ""
    email: str = ""
    phone: str = ""
    due_date: dt.date | None = None
    cake_type: str = ""
    sponge: str = ""
    flavor: str = ""
    portions: int | None = None
    description: str = ""
    consent: bool = False
    errors: dict[str, str] = field(default_factory=dict)  # field -> i18n key


def validate(
    name: str,
    email: str,
    phone: str,
    due_date_raw: str,
    cake_type: str,
    sponge: str,
    flavor: str,
    portions_raw: str,
    description: str,
    consent: bool,
) -> OrderInput:
    data = OrderInput(
        name=name.strip()[: settings.name_max],
        email=email.strip(),
        phone=phone.strip(),
        cake_type=cake_type.strip(),
        # Optional; anything outside the fixed list (tampering) is dropped.
        sponge=sponge.strip() if sponge.strip() in SPONGES else "",
        flavor=flavor.strip() if flavor.strip() in FLAVORS else "",
        # Browsers send line breaks as CRLF but count them as one character for
        # maxlength; PostgreSQL text can't hold NUL.
        description=description.replace("\r\n", "\n").replace("\x00", "").strip(),
        consent=consent,
    )
    if not data.name or _CONTROL_RE.search(data.name):
        data.errors["name"] = "error.name_required"

    try:
        data.email = validate_email(data.email, check_deliverability=False).normalized
    except EmailNotValidError:
        data.errors["email"] = "error.email_invalid"

    if data.phone and not _PHONE_RE.fullmatch(data.phone):
        data.errors["phone"] = "error.phone_invalid"

    try:
        data.due_date = dt.date.fromisoformat(due_date_raw)
    except ValueError:
        data.errors["due_date"] = "error.due_date_invalid"
    else:
        if data.due_date < earliest_due_date():
            data.errors["due_date"] = "error.due_date_too_soon"

    if data.cake_type not in CAKE_TYPES:
        data.errors["cake_type"] = "error.cake_type_required"

    if portions_raw.strip():
        try:
            data.portions = int(portions_raw)
        except ValueError:
            data.errors["portions"] = "error.portions_invalid"
        else:
            if not 1 <= data.portions <= 500:
                data.errors["portions"] = "error.portions_invalid"
    elif data.cake_type in PORTIONS_REQUIRED_TYPES:
        # Per-slice cake types need the slice count to be quotable at all; only
        # Desszertek/Egyéb may omit it. An invalid cake_type already errored above.
        data.errors["portions"] = "error.portions_required"

    if not data.description:
        data.errors["description"] = "error.description_required"
    elif len(data.description) > settings.description_max:
        data.errors["description"] = "error.description_too_long"

    if not consent:
        data.errors["consent"] = "error.consent_required"
    return data


def domain_takes_mail(email: str) -> bool:
    """False only if DNS proves that the address can't work: its domain doesn't
    exist (gmail.con) or declares that it takes no mail (a null MX, RFC 7505).

    Everything else passes, on purpose. A domain without records is not proof: the
    cluster resolves through Pi-hole, which answers that way for a real mail domain
    on a blocklist (digikabel.hu was one). A DNS failure must not stop requests
    either; a wrong address then simply bounces.
    """
    try:
        answer = dns.resolver.resolve(email.rsplit("@", 1)[-1], "MX", lifetime=_DNS_TIMEOUT)
    except dns.resolver.NXDOMAIN:
        return False
    except dns.exception.DNSException:
        return True
    return any(str(record.exchange) != "." for record in answer)


def _new_token() -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)  # 256 bits
    return raw, hashlib.sha256(raw.encode()).hexdigest()


def create_or_refresh_pending(session: Session, data: OrderInput, locale: str) -> tuple[Order, str]:
    """Insert a pending order, or refresh the existing pending one for this
    e-mail (new token, updated fields) instead of piling up duplicates."""
    now = dt.datetime.now(dt.UTC)
    raw, digest = _new_token()
    expires = now + dt.timedelta(hours=settings.token_ttl_hours)

    values: dict[str, object] = {
        "name": data.name,
        "phone": data.phone or None,
        "due_date": data.due_date,
        "cake_type": data.cake_type,
        "sponge": data.sponge or None,
        "flavor": data.flavor or None,
        "portions": data.portions,
        "description": data.description,
        "locale": locale,
        "consent_at": now,
        "token_hash": digest,
        "token_expires_at": expires,
    }

    # FOR UPDATE: if the customer is confirming the old link right now, wait for
    # that to finish. The row is then no longer pending, so this request becomes a
    # new row; without the lock it would overwrite the confirmed one and be lost.
    pending = (
        select(Order)
        .where(Order.email == data.email, Order.status == "pending")
        .order_by(Order.id)
        .with_for_update()
    )
    order = session.scalars(pending).first()
    if order is None:
        order = Order(email=data.email, **values)
        try:
            with session.begin_nested():
                session.add(order)
            return order, raw
        except IntegrityError:
            # A concurrent submit (double-click) inserted the pending row first and
            # uq_orders_pending_email refused ours: refresh that row instead.
            order = session.scalars(pending).one()

    for column, value in values.items():
        setattr(order, column, value)
    session.flush()
    return order, raw


def find_by_token(session: Session, raw_token: str) -> tuple[str, Order | None]:
    """Resolve a verification link: ('ok'|'already'|'invalid', order).

    Locks the matched row FOR UPDATE so concurrent hits on the same link (a
    real click racing an e-mail scanner's prefetch) serialize: the first
    confirms and sends, the rest block then read 'confirmed' → 'already'.
    Without the lock both would send the chef mail and create a duplicate
    cake-pricing draft (the intake POST is not idempotent).
    """
    if not raw_token or len(raw_token) > 64:
        return "invalid", None
    digest = hashlib.sha256(raw_token.encode()).hexdigest()
    order = session.scalars(
        select(Order).where(Order.token_hash == digest).with_for_update()
    ).first()
    if order is None:
        return "invalid", None
    if order.status in ("confirmed", "forwarded"):
        return "already", order
    now = dt.datetime.now(dt.UTC)
    if order.status != "pending" or order.token_expires_at < now:
        return "invalid", None
    return "ok", order


def mark_confirmed(order: Order) -> None:
    order.status = "confirmed"
    order.verified_at = dt.datetime.now(dt.UTC)


def verification_url(raw_token: str) -> str:
    return f"{settings.base_url}/verify/{raw_token}"
