"""Middleware: ?lang= handling, its open-redirect guard + /metrics host gate."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import _safe_redirect_path, app

client = TestClient(app)


def test_safe_redirect_path_blocks_open_redirects():
    # The httpx TestClient normalizes URLs, so the raw-ASGI-path vector (a path
    # starting with // reaching the app un-normalized) is unit-tested directly.
    assert _safe_redirect_path("//evil.example/x") == "/"
    assert _safe_redirect_path("/\\evil.example") == "/"
    assert _safe_redirect_path("https://evil.example") == "/"
    assert _safe_redirect_path("/rolam") == "/rolam"
    assert _safe_redirect_path("/") == "/"


def test_lang_switch_serves_the_language_and_persists_it():
    visitor = TestClient(app)
    r = visitor.get("/rolam?lang=en", follow_redirects=False)
    assert r.status_code == 200
    assert '<html lang="en"' in r.text
    assert "Content-Security-Policy" in r.headers
    # The clean internal links keep the choice...
    assert '<html lang="en"' in visitor.get("/tortak").text
    # ...?lang= wins over the cookie, and switching back lands on the clean URL.
    r = visitor.get("/rolam?lang=hu", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/rolam"
    assert '<html lang="hu"' in visitor.get("/rolam").text


@pytest.mark.parametrize("lang", ["de", "xx", "", "<script>"])
def test_unavailable_lang_goes_to_clean_path_and_keeps_the_choice(monkeypatch, lang):
    monkeypatch.setattr(settings, "enabled_locales", ("hu", "en"))
    r = TestClient(app).get("/rolam", params={"lang": lang}, follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/rolam"
    assert "set-cookie" not in r.headers


@pytest.mark.parametrize("path", ["/verify/some-token", "/llms.txt", "/nope"])
def test_lang_on_other_paths_redirects_to_clean_path(path):
    # Notably /verify: it must not run (and confirm the order) for this request.
    r = TestClient(app).get(f"{path}?lang=en", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == path
    assert r.cookies["lang"] == "en"


def test_metrics_blocked_on_public_hosts(monkeypatch):
    monkeypatch.setattr(
        settings, "public_hosts", frozenset({"anitatortai.hu", "www.anitatortai.hu"})
    )
    assert client.get("/metrics", headers={"host": "anitatortai.hu"}).status_code == 404
    assert client.get("/metrics", headers={"host": "www.anitatortai.hu:443"}).status_code == 404
    # In-cluster scrapers (service name / IP host) still get metrics.
    ok = client.get("/metrics", headers={"host": "cake-order.cake-order.svc.cluster.local"})
    assert ok.status_code == 200
