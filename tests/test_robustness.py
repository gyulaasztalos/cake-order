"""Concurrency, durability and hostile-input regressions of the order flow."""

from __future__ import annotations

import datetime as dt
import logging
import socket
import threading
import time
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.config import settings
from app.main import app
from app.services import mailer, orders, ratelimit
from app.services.security import issue_form_token

client = TestClient(app)


def _form(**overrides) -> dict[str, str]:
    base = {
        "name": "Kovács Éva",
        "email": "eva@example.com",
        "due_date": (dt.date.today() + dt.timedelta(days=14)).isoformat(),
        "cake_type": "birthday",
        "portions": "16",
        "description": "epres torta",
        "consent": "true",
        "form_token": issue_form_token(),
    }
    return base | overrides


def _input(description: str = "epres torta") -> orders.OrderInput:
    f = _form(description=description)
    return orders.validate(
        f["name"],
        f["email"],
        "",
        f["due_date"],
        f["cake_type"],
        "",
        "",
        f["portions"],
        f["description"],
        True,
    )


def _submit_in_thread(description: str) -> tuple[threading.Thread, list[int]]:
    """create_or_refresh_pending + commit in a second session; collects the row id."""
    from app.db import SessionLocal

    ids: list[int] = []

    def run() -> None:
        with SessionLocal() as session:
            order, _ = orders.create_or_refresh_pending(session, _input(description), "hu")
            session.commit()
            ids.append(order.id)

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.3)  # let it reach the row/index lock held by the caller
    return thread, ids


# --- concurrency ---------------------------------------------------------------


def test_concurrent_first_submits_share_one_pending_order(clean_db):
    # A double-click: both requests see no pending row and both try to insert.
    from app.db import SessionLocal
    from app.models import Order

    with SessionLocal() as session:
        first, _ = orders.create_or_refresh_pending(session, _input("első"), "hu")
        thread, ids = _submit_in_thread("második")
        session.commit()
        thread.join(10)

        assert ids == [first.id]
        session.expire_all()
        assert session.query(Order).one().description == "második"


def test_resubmit_during_verification_is_a_new_order(clean_db):
    # The new request must not be written into the row being confirmed: its link
    # would answer "already confirmed" and the chef would never see it.
    from app.db import SessionLocal
    from app.models import Order

    with SessionLocal() as session:
        _, token = orders.create_or_refresh_pending(session, _input("első"), "hu")
        session.commit()

        state, order = orders.find_by_token(session, token)
        assert state == "ok"
        assert order is not None
        thread, _ = _submit_in_thread("második")
        orders.mark_confirmed(order)
        session.commit()
        thread.join(10)

        session.expire_all()
        rows = [(o.status, o.description) for o in session.query(Order).order_by(Order.id)]
        assert rows == [("confirmed", "első"), ("pending", "második")]


def test_rate_limit_holds_for_parallel_requests(clean_db):
    from app.db import SessionLocal

    allowed: list[bool] = []
    barrier = threading.Barrier(8)

    def run() -> None:
        with SessionLocal() as session:
            session.connection()  # connect first, so all eight really start together
            barrier.wait(10)
            ok = ratelimit.allow(session, ratelimit.KIND_ORDER_IP, "203.0.113.7", 3)
            time.sleep(0.02)
            session.commit()
            allowed.append(ok)

    threads = [threading.Thread(target=run) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(allowed) == [False] * 5 + [True] * 3


def test_email_budget_ignores_letter_case(clean_db, fast_form, outbox, monkeypatch):
    monkeypatch.setattr(settings, "rate_max_per_email", 1)
    monkeypatch.setattr(settings, "rate_max_per_ip", 100)
    assert client.post("/ajanlatkeres", data=_form(email="eva@example.com")).status_code == 200
    assert client.post("/ajanlatkeres", data=_form(email="EVA@example.com")).status_code == 429


# --- durability ----------------------------------------------------------------


def test_no_success_page_when_the_order_cannot_be_saved(clean_db, fast_form, outbox):
    from app.db import SessionLocal
    from app.models import Order

    def after_flush(session, _context) -> None:
        if any(isinstance(row, Order) for row in session.new):
            session.info["has_order"] = True

    def before_commit(session) -> None:
        if session.info.get("has_order"):
            raise RuntimeError("database went away")

    event.listen(SessionLocal, "after_flush", after_flush)
    event.listen(SessionLocal, "before_commit", before_commit)
    try:
        r = TestClient(app, raise_server_exceptions=False).post("/ajanlatkeres", data=_form())
    finally:
        event.remove(SessionLocal, "after_flush", after_flush)
        event.remove(SessionLocal, "before_commit", before_commit)
    assert r.status_code == 500


def test_order_is_confirmed_before_the_customer_is_told(clean_db, fast_form, outbox, monkeypatch):
    from app.db import SessionLocal
    from app.models import Order

    assert client.post("/ajanlatkeres", data=_form()).status_code == 200
    text = outbox[0].get_body(("plain",)).get_content()
    token = text.split("/verify/", 1)[1].split()[0]

    seen: list[str] = []

    def confirmation(_order) -> None:
        with SessionLocal() as other:
            seen.append(other.query(Order).one().status)

    monkeypatch.setattr(mailer, "send_customer_confirmation", confirmation)
    assert client.get(f"/verify/{token}").status_code == 200
    assert seen == ["confirmed"]


def test_stalled_mail_server_times_out(monkeypatch):
    # Accepts the connection, never says a word.
    with socket.create_server(("127.0.0.1", 0)) as server:
        monkeypatch.setattr(settings, "smtp_host", "127.0.0.1")
        monkeypatch.setattr(settings, "smtp_port", server.getsockname()[1])
        monkeypatch.setattr(mailer, "_TIMEOUT", 0.2)
        with pytest.raises(mailer.MailerError):
            mailer._send(EmailMessage())


# --- hostile or unusual input ----------------------------------------------------


@pytest.mark.parametrize("separator", ["\u2028", "\u2029"])
def test_unicode_line_separator_in_name_is_rejected(fast_form, separator):
    # EmailMessage refuses it in the chef mail's Subject, so /verify would 500.
    r = client.post("/ajanlatkeres", data=_form(name=f"Kovács{separator}Éva"))
    assert r.status_code == 422


def test_non_ascii_form_token_is_rejected(fast_form):
    r = client.post("/ajanlatkeres", data=_form(form_token="1.é"))  # noqa: S106
    assert r.status_code == 400


def test_nul_is_removed_from_the_description():
    assert _input("epres\x00 torta").description == "epres torta"


def test_line_break_counts_as_one_character(monkeypatch):
    # Browsers submit CRLF but count one character towards maxlength.
    monkeypatch.setattr(settings, "description_max", 5)
    assert "description" not in _input("ab\r\ncd").errors
    assert "description" in _input("ab\r\ncde").errors


def test_metrics_blocked_for_fully_qualified_host(monkeypatch):
    monkeypatch.setattr(settings, "public_hosts", frozenset({"anitatortai.hu"}))
    assert client.get("/metrics", headers={"host": "anitatortai.hu."}).status_code == 404


# --- logs and headers --------------------------------------------------------------


def test_database_errors_do_not_carry_customer_data():
    from app.db import engine

    assert engine.hide_parameters is True


def test_app_info_messages_are_logged():
    assert logging.getLogger("app.services.turnstile").isEnabledFor(logging.INFO)


def test_message_id_does_not_reveal_the_host_name():
    msg = mailer._build("eva@example.com", "s", "t", "<p>t</p>")
    assert msg["Message-ID"].endswith("@anitatortai.hu>")
