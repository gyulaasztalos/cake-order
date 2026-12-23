"""The privacy notice must match what the app and its deployment really do."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


@pytest.mark.parametrize(
    ("locale", "providers"),
    [("hu", "szolgáltatót"), ("en", "outside"), ("de", "externe Dienstleister")],
)
def test_notice_states_retention_and_service_providers(monkeypatch, locale, providers):
    monkeypatch.setattr(settings, "enabled_locales", ("hu", "en", "de"))
    monkeypatch.setattr(settings, "pending_retention_hours", 51)
    monkeypatch.setattr(settings, "confirmed_retention_days", 37)
    html = TestClient(app, cookies={"lang": locale}).get("/privacy").text
    assert f'<html lang="{locale}"' in html
    # The configured retention, not a number typed into the template.
    assert "51" in html
    assert "37" in html
    # Outside providers carry the traffic and the mail: say so, without naming them.
    assert providers in html
