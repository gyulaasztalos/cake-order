"""SEO: robots, sitemap, LLM summary, per-page meta, and JSON-LD ↔ CSP-hash consistency."""

from __future__ import annotations

import base64
import hashlib
import re
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.i18n import CAKE_TYPES, FLAVORS, SPONGES, t
from app.main import app
from app.seo import AREA_SERVED, PUBLIC_PATHS

client = TestClient(app)
BASE = settings.base_url


def test_robots_txt():
    r = client.get("/robots.txt")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/plain")
    body = r.text
    assert "Disallow: /verify/" in body
    assert f"Sitemap: {BASE}/sitemap.xml" in body


def test_sitemap_lists_all_public_pages_with_alternates():
    r = client.get("/sitemap.xml")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/xml")
    xml = r.text
    for path in PUBLIC_PATHS:
        assert f"<loc>{BASE}{path}</loc>" in xml
    # hreflang alternates present (at least hu + x-default).
    assert 'hreflang="hu"' in xml
    assert 'hreflang="x-default"' in xml


def _head_links(html: str) -> tuple[str, dict[str, str]]:
    """(canonical, {hreflang: URL}) of a page."""
    canonicals = re.findall(r'<link rel="canonical" href="([^"]+)">', html)
    assert len(canonicals) == 1
    alternates = re.findall(r'<link rel="alternate" hreflang="([^"]+)" href="([^"]+)">', html)
    return canonicals[0], dict(alternates)


@pytest.mark.parametrize("path", PUBLIC_PATHS)
def test_every_hreflang_url_is_indexable_without_cookies(monkeypatch, path):
    monkeypatch.setattr(settings, "enabled_locales", ("hu", "en", "de"))
    _, alternates = _head_links(TestClient(app).get(path).text)
    assert alternates == {
        "hu": f"{BASE}{path}",
        "en": f"{BASE}{path}?lang=en",
        "de": f"{BASE}{path}?lang=de",
        "x-default": f"{BASE}{path}",
    }
    for hreflang, url in alternates.items():
        # A new client per request: crawlers send no cookies.
        r = TestClient(app).get(url.removeprefix(BASE), follow_redirects=False)
        assert r.status_code == 200, url
        locale = "hu" if hreflang == "x-default" else hreflang
        assert f'<html lang="{locale}"' in r.text
        # Self-referencing, and every variant lists the same set.
        assert _head_links(r.text) == (url, alternates)
        assert f'<meta property="og:url" content="{url}">' in r.text


def test_sitemap_agrees_with_the_pages(monkeypatch):
    monkeypatch.setattr(settings, "enabled_locales", ("hu", "en"))
    ns = {
        "s": "http://www.sitemaps.org/schemas/sitemap/0.9",
        "x": "http://www.w3.org/1999/xhtml",
    }
    root = ElementTree.fromstring(client.get("/sitemap.xml").text)  # noqa: S314 - our own XML
    entries = root.findall("s:url", ns)
    assert len(entries) == 2 * len(PUBLIC_PATHS)
    for entry in entries:
        loc = entry.findtext("s:loc", namespaces=ns)
        assert loc is not None
        links = {e.attrib["hreflang"]: e.attrib["href"] for e in entry.findall("x:link", ns)}
        r = TestClient(app).get(loc.removeprefix(BASE), follow_redirects=False)
        assert r.status_code == 200, loc
        assert _head_links(r.text) == (loc, links)


def test_canonical_follows_the_cookie_language():
    # The clean URL shows a returning visitor their language: it is that page.
    html = TestClient(app, cookies={"lang": "en"}).get("/rolam").text
    assert _head_links(html)[0] == f"{BASE}/rolam?lang=en"


def test_verify_pages_advertise_no_indexable_url(clean_db):
    r = client.get("/verify/no-such-token")
    assert r.status_code == 404
    assert 'rel="canonical"' not in r.text
    assert "hreflang" not in r.text


def test_home_has_seo_meta_and_og():
    html = client.get("/").text
    assert "<title>Anita Tortái — Egyedi kézműves torták | Szentendre</title>" in html
    assert '<meta name="description"' in html
    assert f'<link rel="canonical" href="{BASE}/">' in html
    assert '<meta property="og:title"' in html
    assert f'<meta property="og:image" content="{BASE}/static/img/logo-256.png">' in html
    assert 'hreflang="hu"' in html


def test_jsonld_present_and_matches_csp_hash():
    r = client.get("/")
    html = r.text
    m = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.DOTALL)
    assert m, "JSON-LD block missing"
    payload = m.group(1)
    assert '"@type":"Bakery"' in payload
    # The exact rendered bytes must hash to the value allow-listed in the CSP,
    # or the browser would block the block (whitespace drift = silent breakage).
    digest = base64.b64encode(hashlib.sha256(payload.encode("utf-8")).digest()).decode()
    assert f"'sha256-{digest}'" in r.headers["Content-Security-Policy"]


def test_llm_summary_served_and_linked():
    r = client.get("/llms.txt")
    assert r.status_code == 200
    assert r.headers["content-type"] == "text/plain; charset=utf-8"
    assert r.text.startswith("# Anita Tortái\n\n> ")
    # Every page points to it.
    assert f'href="{BASE}/llms.txt"' in client.get("/").text


def test_llm_summary_covers_pages_options_and_contact():
    body = client.get("/llms.txt").text
    for path in PUBLIC_PATHS:
        assert f"]({BASE}{path})" in body
    for field, slugs in (("cake_type", CAKE_TYPES), ("sponge", SPONGES), ("flavor", FLAVORS)):
        for slug in slugs:
            assert t(f"form.{field}.{slug}", "hu") in body
    assert settings.order_inbox in body
    assert f"Minimum notice: {settings.min_lead_days} days" in body
    # Plain text: no HTML escaping, no unresolved i18n keys.
    assert "&#39;" not in body
    assert "form." not in body


def test_area_served_matches_visible_text():
    # Structured data that the pages don't show is ignored or penalised.
    for path in ("/", "/kapcsolat", "/llms.txt"):
        body = client.get(path).text
        visible = re.sub(r"<script.*?</script>", "", body, flags=re.DOTALL)
        for town in AREA_SERVED:
            assert town in visible, f"{town} missing from {path}"


def test_home_states_notice_period():
    assert t("fit.time.title", "hu", days=settings.min_lead_days) in client.get("/").text


def test_diets_and_pricing_stated_on_home_and_in_llm_summary():
    for path in ("/", "/llms.txt"):
        body = client.get(path).text
        assert t("fit.diet.body", "hu") in body
        assert t("fit.price", "hu") in body


def test_cross_contamination_warning_and_no_gluten_free_claim():
    warning = "keresztszennyeződést nem tudom kizárni"
    for path in ("/", "/ajanlatkeres", "/llms.txt"):
        assert warning in client.get(path).text, path
    # "Gluten-free" is a regulated claim the workshop can't make (EU 828/2014).
    for path in ("/", "/ajanlatkeres"):
        assert "gluténmentes" not in client.get(path).text.lower()
