"""The MX check on the offer form: refuse only what DNS proves wrong. No network."""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import dns.exception
import dns.resolver
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import orders
from app.services.orders import domain_takes_mail  # the real one: conftest stubs orders.*
from app.services.security import issue_form_token


def _answer_with(monkeypatch, result) -> list[str]:
    asked: list[str] = []

    def resolve(domain, rdtype, **_kwargs):
        asked.append(f"{domain} {rdtype}")
        if isinstance(result, Exception):
            raise result
        return [SimpleNamespace(exchange=exchange) for exchange in result]

    monkeypatch.setattr(dns.resolver, "resolve", resolve)
    return asked


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (["mx1.example.net.", "mx2.example.net."], True),
        (["."], False),  # null MX: the domain says it takes no mail
        (dns.resolver.NXDOMAIN(), False),  # no such domain, e.g. gmail.con
        # Not proof. Pi-hole answers "no records" for a blocklisted mail domain.
        (dns.resolver.NoAnswer(), True),
        (dns.resolver.NoNameservers(), True),
        (dns.resolver.NoResolverConfiguration(), True),
        (dns.exception.Timeout(), True),
    ],
)
def test_domain_takes_mail(monkeypatch, result, expected):
    asked = _answer_with(monkeypatch, result)
    assert domain_takes_mail("eva@example.net") is expected
    assert asked == ["example.net MX"]


def test_form_explains_a_domain_that_takes_no_mail(fast_form, outbox, monkeypatch):
    monkeypatch.setattr(orders, "domain_takes_mail", lambda email: False)
    r = TestClient(app).post(
        "/ajanlatkeres",
        data={
            "name": "Kovács Éva",
            "email": "eva@gmail.con",
            "due_date": (dt.date.today() + dt.timedelta(days=14)).isoformat(),
            "cake_type": "birthday",
            "portions": "16",
            "description": "epres torta",
            "consent": "true",
            "form_token": issue_form_token(),
        },
    )
    assert r.status_code == 422
    assert "nincs-e elírva" in r.text
    assert 'value="eva@gmail.con"' in r.text  # kept, so it only needs correcting
    assert "epres torta" in r.text
    assert outbox == []
