"""Vault bridge (2026-11-30 wiring): surrogates are placed exactly
where the proven endpoint-mode verify scripts place them, and the
adapters fall back to the vault only when nothing is configured.

Mocked helper only: no authd, no network, no key material.
"""

import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest  # noqa: E402

from daemon.intelligence.acquisition.providers import vault_bridge as vb  # noqa: E402
from daemon.intelligence.acquisition.providers.base import alchemy_url  # noqa: E402


class _FakeHelper:
    """dynamic_credentials stand-in: returns fixed surrogates."""

    def __init__(self, surrogate="hsurr:test:abc123"):
        self.surrogate = surrogate

    def dynamic_credential_entry(self, credential_name, entry_name="access_token"):
        return {"surrogate": self.surrogate,
                "placement": {"url_path_segment": "/{}"}}

    def url_with_surrogate_query_param(self, url, credential_name,
                                       allowed_hosts=()):
        from urllib.parse import urlencode
        return url + "?" + urlencode([("api-key", self.surrogate)])


@pytest.fixture(autouse=True)
def _fake_helper(monkeypatch):
    fake = _FakeHelper()
    monkeypatch.setattr(vb, "_load_helper", lambda: fake)
    vb.reset_for_tests()
    monkeypatch.setattr(vb, "_load_helper", lambda: fake)
    yield
    vb.reset_for_tests()


def test_raw_surrogate_unquoted():
    assert vb.raw_surrogate("custom.alchemy") == "hsurr:test:abc123"


def test_alchemy_url_places_raw_surrogate():
    assert vb.vault_alchemy_url() == (
        "https://solana-mainnet.g.alchemy.com/v2/hsurr:test:abc123")


def test_chainstack_url_places_raw_surrogate():
    assert vb.vault_chainstack_url() == (
        "https://solana-mainnet.core.chainstack.com/hsurr:test:abc123")


def test_helius_key_round_trips_through_urlencode():
    # The adapter re-encodes the bare surrogate with urlencode, so
    # the request URL must be byte-identical to the helper-built one.
    from urllib.parse import urlencode
    key = vb.vault_helius_key("custom.helius")
    assert key == "hsurr:test:abc123"
    assert ("https://mainnet.helius-rpc.com/?" +
            urlencode([("api-key", key)])) == vb.vault_helius_url()


def test_alchemy_url_vault_fallback_when_unconfigured(monkeypatch):
    monkeypatch.delenv("ALCHEMY_API_KEY", raising=False)
    monkeypatch.setattr("os.path.expanduser", lambda p: "/nonexistent-home")
    assert alchemy_url() == (
        "https://solana-mainnet.g.alchemy.com/v2/hsurr:test:abc123")


def test_alchemy_url_refuses_explicit_bad_value(monkeypatch):
    # An operator's explicit (unrecognized) value stays refused;
    # the vault never silently replaces it.
    monkeypatch.setenv("ALCHEMY_API_KEY", "bare/key")
    assert alchemy_url() is None
