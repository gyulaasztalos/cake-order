"""SEO helpers: page URLs per language, and the JSON-LD block for the business.

The exact serialized JSON-LD is shared with the CSP builder (main.py) so the
inline `<script type="application/ld+json">` can be allow-listed by its sha256
hash instead of loosening the policy with 'unsafe-inline'. Keep the string
construction deterministic (sorted keys) so the hash is stable across restarts.
"""

from __future__ import annotations

import base64
import hashlib
import json

from markupsafe import Markup

from app.config import settings
from app.i18n import enabled_locales

# Public, indexable pages (the token-bearing /verify URLs are deliberately out).
# Only these are served under ?lang=, listed in the sitemap and given a canonical.
PUBLIC_PATHS = (
    "/",
    "/tortak",
    "/desszertek",
    "/rolam",
    "/kapcsolat",
    "/ajanlatkeres",
    "/privacy",
)

# Towns in the JSON-LD. Structured data must match the visible text, so keep them
# in step with the `fit.area.body` string (i18n.py) and templates/llms.txt.
AREA_SERVED = ["Szentendre", "Budakalász", "Pomáz", "Leányfalu", "Dunakanyar"]


def page_url(path: str, locale: str) -> str:
    """The one indexable URL of a page in a language: the clean path for the
    default locale, `?lang=xx` for the others. Canonical, hreflang and the sitemap
    must all use this; search engines ignore alternates that disagree."""
    query = "" if locale == settings.default_locale else f"?lang={locale}"
    return f"{settings.base_url}{path}{query}"


def alternates(path: str) -> list[tuple[str, str]]:
    """(hreflang, URL) for every language of a page, plus x-default."""
    urls = [(code, page_url(path, code)) for code in enabled_locales()]
    return [*urls, ("x-default", page_url(path, settings.default_locale))]


def _build() -> str:
    """Deterministic JSON-LD for the bakery. Sorted keys + compact separators so
    the byte content — and therefore its CSP hash — never drifts."""
    data = {
        "@context": "https://schema.org",
        "@type": "Bakery",
        "name": "Anita Tortái",
        "alternateName": "Anita Tortái — torta manufaktúra",
        "description": (
            "Egyedi, kézzel készített torták Szentendrén és környékén — "
            "születésnapi, esküvői és alkalmi torták rendelésre."
        ),
        "url": settings.base_url or "https://order.anitatortai.hu",
        "email": settings.order_inbox,
        "image": f"{settings.base_url}/static/img/logo-256.png",
        "logo": f"{settings.base_url}/static/img/logo-256.png",
        "areaServed": AREA_SERVED,
        "address": {
            "@type": "PostalAddress",
            "addressLocality": "Szentendre",
            "addressRegion": "Pest",
            "addressCountry": "HU",
        },
        "sameAs": ["https://www.facebook.com/anitatortaihu/"],
        "servesCuisine": ["Torta", "Sütemény", "Desszert"],
        "priceRange": "$$$",
    }
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


# The canonical serialized string (hashed for CSP, rendered into the template).
STRUCTURED_DATA_JSON: str = _build()


def structured_data_json() -> Markup:
    """The JSON-LD as Markup so Jinja autoescaping leaves it byte-for-byte."""
    # Safe: STRUCTURED_DATA_JSON is our own json.dumps() output (no user input);
    # rendered byte-for-byte so its CSP hash matches.
    return Markup(STRUCTURED_DATA_JSON)  # noqa: S704  # nosec B704


def structured_data_csp_hash() -> str:
    """`sha256-<base64>` of the JSON-LD, for the CSP script-src allow-list."""
    digest = hashlib.sha256(STRUCTURED_DATA_JSON.encode("utf-8")).digest()
    return f"sha256-{base64.b64encode(digest).decode('ascii')}"
