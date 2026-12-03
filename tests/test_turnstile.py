"""Cloudflare Turnstile: activation, Siteverify policy, CSP, form wiring."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import TURNSTILE_ORIGIN, _build_csp, app
from app.services import turnstile
from app.services.security import issue_form_token

client = TestClient(app)


@pytest.fixture
def active(monkeypatch):
    """Turnstile on, with (Cloudflare's always-pass) test keys."""
    from app.config import settings

    monkeypatch.setattr(settings, "turnstile_enabled", True)
    monkeypatch.setattr(settings, "turnstile_site_key", "1x00000000000000000000AA")
    monkeypatch.setattr(settings, "turnstile_secret_key", "1x0000000000000000000000000000000AA")


def _siteverify(monkeypatch, *, json=None, status=200, raises=None) -> list[dict]:
    """Stub httpx.post for Siteverify; returns the list of posted form bodies."""
    calls: list[dict] = []

    def fake_post(url, data, **_):
        assert url == turnstile.SITEVERIFY_URL
        calls.append(data)
        if raises:
            raise raises
        return httpx.Response(status, json=json, request=httpx.Request("POST", url))

    monkeypatch.setattr(turnstile.httpx, "post", fake_post)
    return calls


# --- activation ---------------------------------------------------------------


def test_inactive_unless_enabled_and_both_keys_set():
    s = Settings()
    s.turnstile_enabled = True
    s.turnstile_site_key = "site"
    assert s.turnstile_active is False  # secret missing
    s.turnstile_secret_key = "secret"  # noqa: S105 — dummy value
    assert s.turnstile_active is True
    s.turnstile_enabled = False
    assert s.turnstile_active is False


def test_verify_is_a_noop_when_inactive(monkeypatch):
    calls = _siteverify(monkeypatch, json={"success": False})
    assert turnstile.verify("") is True
    assert calls == []


# --- Siteverify policy -------------------------------------------------------


def test_missing_token_fails_without_calling_cloudflare(active, monkeypatch):
    calls = _siteverify(monkeypatch, json={"success": True})
    assert turnstile.verify("") is False
    assert calls == []


def test_valid_token_passes_and_sends_secret(active, monkeypatch):
    calls = _siteverify(monkeypatch, json={"success": True})
    assert turnstile.verify("tok") is True
    assert calls == [{"secret": "1x0000000000000000000000000000000AA", "response": "tok"}]


@pytest.mark.parametrize(
    "codes", [["invalid-input-response"], ["timeout-or-duplicate"], ["bad-request"]]
)
def test_visitor_side_failure_fails_closed(active, monkeypatch, codes):
    _siteverify(monkeypatch, json={"success": False, "error-codes": codes})
    assert turnstile.verify("tok") is False


@pytest.mark.parametrize("codes", [["invalid-input-secret"], ["internal-error"]])
def test_our_misconfiguration_fails_open(active, monkeypatch, codes):
    _siteverify(monkeypatch, json={"success": False, "error-codes": codes})
    assert turnstile.verify("tok") is True


def test_cloudflare_unreachable_fails_open(active, monkeypatch):
    _siteverify(monkeypatch, raises=httpx.ConnectTimeout("down"))
    assert turnstile.verify("tok") is True


def test_cloudflare_5xx_fails_open(active, monkeypatch):
    _siteverify(monkeypatch, status=503, json={})
    assert turnstile.verify("tok") is True


# --- CSP -----------------------------------------------------------------------


def test_csp_has_no_turnstile_origin_when_inactive():
    csp = _build_csp()
    assert TURNSTILE_ORIGIN not in csp
    assert "frame-src" not in csp


def test_csp_allows_only_turnstile_script_and_frame_when_active(active):
    csp = _build_csp()
    assert f"{TURNSTILE_ORIGIN}; connect-src" in csp  # last script-src source
    assert f"frame-src {TURNSTILE_ORIGIN};" in csp
    assert "default-src 'self';" in csp
    assert "frame-ancestors 'none'" in csp


# --- form wiring ----------------------------------------------------------------


def test_form_renders_managed_widget_and_script_when_active(active):
    html = client.get("/ajanlatkeres").text
    assert 'class="cf-turnstile' in html
    assert 'data-sitekey="1x00000000000000000000AA"' in html
    assert 'data-appearance="interaction-only"' in html
    assert f'src="{TURNSTILE_ORIGIN}/turnstile/v0/api.js"' in html
    assert "<noscript>" in html


def test_form_has_no_widget_when_inactive():
    html = client.get("/ajanlatkeres").text
    assert "cf-turnstile" not in html
    assert TURNSTILE_ORIGIN not in html


def test_privacy_page_discloses_turnstile_only_when_active(active):
    assert "turnstile-privacy-policy" in client.get("/privacy").text


def test_privacy_page_has_no_turnstile_when_inactive():
    assert "turnstile-privacy-policy" not in client.get("/privacy").text


def test_failed_challenge_rerenders_form_and_sends_nothing(active, fast_form, outbox, monkeypatch):
    seen: list[str] = []

    def fake_verify(token: str) -> bool:
        seen.append(token)
        return False

    monkeypatch.setattr(turnstile, "verify", fake_verify)
    due = (dt.date.today() + dt.timedelta(days=14)).isoformat()
    r = client.post(
        "/ajanlatkeres",
        data={
            "name": "Kovács Éva",
            "email": "eva@example.com",
            "due_date": due,
            "cake_type": "birthday",
            "flavor": "oreo",
            "portions": "16",
            "description": "16 szeletes epres torta, vintage szív díszítéssel.",
            "consent": "true",
            "form_token": issue_form_token(),
            "website": "",
            "cf-turnstile-response": "widget-token",
        },
    )
    assert r.status_code == 400
    assert seen == ["widget-token"]
    assert "robot" in r.text  # the error.turnstile banner
    assert outbox == []
