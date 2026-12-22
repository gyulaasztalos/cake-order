"""SEO: robots, sitemap, LLM summary, per-page meta, and JSON-LD ↔ CSP-hash consistency."""

from __future__ import annotations

import base64
import hashlib
import re

from fastapi.testclient import TestClient

from app.config import settings
from app.i18n import CAKE_TYPES, FLAVORS, SPONGES, t
from app.main import app
from app.routers.orders import _SITEMAP_PATHS
from app.seo import AREA_SERVED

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
    for path in _SITEMAP_PATHS:
        assert f"<loc>{BASE}{path}</loc>" in xml
    # hreflang alternates present (at least hu + x-default).
    assert 'hreflang="hu"' in xml
    assert 'hreflang="x-default"' in xml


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
    for path in _SITEMAP_PATHS:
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
