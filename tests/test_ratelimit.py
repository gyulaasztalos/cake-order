"""Unit tests for the rate-limit client key (no database needed)."""

from __future__ import annotations

import pytest

from app.services.ratelimit import client_ip


@pytest.mark.parametrize(
    ("forwarded_for", "direct", "expected"),
    [
        # IPv4 is counted per address, unchanged.
        ("203.0.113.7", None, "203.0.113.7"),
        # Only the LAST X-Forwarded-For entry (appended by our proxy) counts.
        ("198.51.100.1, 203.0.113.7", None, "203.0.113.7"),
        # Two different addresses in the same IPv6 /64 share one budget.
        ("2001:db8:1:2::1", None, "2001:db8:1:2::/64"),
        ("2001:db8:1:2:a1b2:c3d4:e5f6:789", None, "2001:db8:1:2::/64"),
        # A different /64 is a different client.
        ("2001:db8:1:3::1", None, "2001:db8:1:3::/64"),
        # IPv4-mapped IPv6 counts as the IPv4 address it wraps.
        ("::ffff:203.0.113.7", None, "203.0.113.7"),
        # Without X-Forwarded-For the direct peer is used, normalised the same way.
        (None, "2001:db8:1:2::99", "2001:db8:1:2::/64"),
        (None, "10.0.0.5", "10.0.0.5"),
        # Unparsable input is kept verbatim; nothing at all is "unknown".
        ("not-an-ip", None, "not-an-ip"),
        (None, None, "unknown"),
    ],
)
def test_client_ip(forwarded_for: str | None, direct: str | None, expected: str) -> None:
    assert client_ip(forwarded_for, direct) == expected
