"""Vault-surrogate bridge for the router's keyed providers (2026-11-30).

The three providers Zenas linked (Helius x3, Alchemy, Chainstack) live
in the secure vault as connector credentials. The router adapters
resolve keys ONLY from env vars and on-disk files, and neither exists
on this VM, so every adapter reported unconfigured and every routine
read fell through to the public RPC fallback. This module is the
bridge: it issues short-lived surrogates (``hsurr:*``) from authd and
builds request URLs from them, exactly the way the proven endpoint
mode verify scripts do. The raw key never enters this process, a log
line, or a file. Surrogates are issued fresh per call (authd is a
local socket); pacing is owned by the callers' existing buckets,
never by the surrogate value.

Placement rules (proven live 2026-11-28, do not change them):
- Helius: surrogate goes in the ``api-key`` query parameter. The URL
  is built with ``urlencode`` so it is byte-identical to the helper
  built URL the reserves path already uses.
- Alchemy / Chainstack: the RAW surrogate goes in the documented
  path position (``/v2/<value>`` for Alchemy, ``/<value>`` for
  Chainstack) inside a CONNECT tunnel to the allowlisted mainnet
  host. The bundled helper URL-quotes the surrogate in the path,
  which breaks Sentinel's literal substitution, so the surrogate is
  placed RAW here, never quoted. Sentinel swaps it for the stored
  URL verbatim; the provider reads the real key from the final path
  segment. The final request URL is therefore the stored URL nested
  in the template path, NOT the stored URL alone (strict
  pass-through needs platform support; feature request filed
  2026-11-28).

Fail-soft throughout: any failure returns None and callers fall back
to disk keys / public. Never raises; never logs a URL or a surrogate.
"""

from __future__ import annotations

import logging
import sys
import urllib.parse

logger = logging.getLogger(
    "forex_agent.daemon.intelligence.acquisition.providers.vault_bridge")

_HELPER_PATH = "/opt/muse/skills/custom-connector-setup/bin"

_HELPER = None
_HELPER_TRIED = False
_WARNED = set()

HELIUS_RPC_BASE = "https://mainnet.helius-rpc.com/"
ALCHEMY_RPC_BASE = "https://solana-mainnet.g.alchemy.com/v2/"
CHAINSTACK_RPC_BASE = "https://solana-mainnet.core.chainstack.com/"

CRED_HELIUS = "custom.helius"
CRED_HELIUS_2 = "custom.helius-2"
CRED_HELIUS_3 = "custom.helius-3"
CRED_ALCHEMY = "custom.alchemy"
CRED_CHAINSTACK = "custom.chainstack"


def _load_helper():
    """The dynamic_credentials helper (lazy; None when absent)."""
    global _HELPER, _HELPER_TRIED
    if _HELPER_TRIED:
        return _HELPER
    _HELPER_TRIED = True
    try:
        if _HELPER_PATH not in sys.path:
            sys.path.insert(0, _HELPER_PATH)
        import dynamic_credentials as helper  # noqa: PLC0415
        _HELPER = helper
    except Exception:
        _HELPER = None
    return _HELPER


def _warn_once(key, msg):
    if key not in _WARNED:
        _WARNED.add(key)
        logger.warning(msg)


def raw_surrogate(credential_name):
    """RAW surrogate string for a vault credential, or None.

    The surrogate is returned exactly as authd issued it, never
    quoted: path-segment placements break when the surrogate is
    URL-quoted (Sentinel matches it literally). Callers that place
    it in a query parameter must encode it themselves with
    ``urlencode`` so the result matches the helper-built URL.
    """
    helper = _load_helper()
    if helper is None:
        _warn_once("no-helper",
                   "vault_bridge: dynamic_credentials helper "
                   "unavailable — vault auth disabled")
        return None
    try:
        entry = helper.dynamic_credential_entry(credential_name)
        surrogate = str(entry.get("surrogate", "")).strip()
        if not surrogate.startswith("hsurr:"):
            _warn_once("bad-surrogate",
                       "vault_bridge: authd returned a non-surrogate "
                       "value for %s" % credential_name)
            return None
        return surrogate
    except Exception as exc:
        _warn_once("issue-failed",
                   "vault_bridge: surrogate issuance failed for %s "
                   "(%s)" % (credential_name, type(exc).__name__))
        return None


def vault_helius_url(credential_name=CRED_HELIUS):
    """Helius RPC URL carrying a vault surrogate, or None.

    Built with the helper's own query-param placement so it is
    byte-identical to the URL the reserves path already uses.
    """
    helper = _load_helper()
    if helper is None:
        return None
    try:
        return helper.url_with_surrogate_query_param(
            HELIUS_RPC_BASE, credential_name,
            allowed_hosts=("mainnet.helius-rpc.com", "api.helius.xyz"))
    except Exception:
        return None


def vault_helius_key(credential_name=CRED_HELIUS):
    """Bare surrogate value for a Helius vault credential, or None.

    Extracted from the helper-built URL's query parameter (decoded),
    so re-encoding it with ``urlencode`` reproduces the helper-built
    URL exactly. Used as a numbered-key slot value by the Helius
    adapter; the adapter's shared account bucket paces the calls,
    never the surrogate value.
    """
    url = vault_helius_url(credential_name)
    if not url:
        return None
    try:
        query = urllib.parse.parse_qsl(
            urllib.parse.urlsplit(url).query, keep_blank_values=True)
        for name, value in query:
            if name == "api-key":
                return value or None
        return None
    except Exception:
        return None


def vault_alchemy_url():
    """Alchemy RPC URL with the RAW vault surrogate, or None.

    ``https://solana-mainnet.g.alchemy.com/v2/<raw surrogate>``.
    Sentinel swaps the surrogate for the stored endpoint URL
    verbatim; the provider reads the real key from the final path
    segment. RAW, never quoted.
    """
    surrogate = raw_surrogate(CRED_ALCHEMY)
    if not surrogate:
        return None
    return ALCHEMY_RPC_BASE + surrogate


def vault_chainstack_url():
    """Chainstack RPC URL with the RAW vault surrogate, or None.

    ``https://solana-mainnet.core.chainstack.com/<raw surrogate>``.
    Sentinel swaps the surrogate for the stored endpoint URL
    verbatim; the provider reads the node token from the final path
    segment. RAW, never quoted.
    """
    surrogate = raw_surrogate(CRED_CHAINSTACK)
    if not surrogate:
        return None
    return CHAINSTACK_RPC_BASE + surrogate


def reset_for_tests():
    """Test hook: clear the helper cache and the once-logs."""
    global _HELPER, _HELPER_TRIED
    _HELPER = None
    _HELPER_TRIED = False
    _WARNED.clear()
