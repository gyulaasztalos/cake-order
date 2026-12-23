"""The privacy notice must match what the app and its deployment really do."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


@pytest.mark.parametrize("locale", ["hu", "en", "de"])
def test_notice_states_retention_and_service_providers(monkeypatch, locale):
    monkeypatch.setattr(settings, "enabled_locales", ("hu", "en", "de"))
    monkeypatch.setattr(settings, "pending_retention_hours", 51)
    monkeypatch.setattr(settings, "confirmed_retention_days", 37)
    html = TestClient(app, cookies={"lang": locale}).get("/privacy").text
    assert f'<html lang="{locale}"' in html
    # The configured retention, not a number typed into the template.
    assert "51" in html
    assert "37" in html
    # Form data passes through Cloudflare; the mailbox is on iCloud.
    assert "Cloudflare, Inc." in html
    assert "iCloud Mail" in html
