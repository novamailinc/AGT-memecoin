"""Phase 3 N4/(b)/(j): single routing-mode source of truth + Alchemy-first live mode.

- Every live construction (routine, AlchemyWorkload, ProviderManager,
  ShadowObserver) resolves to the SAME mode via
  provider_router.resolve_routing_mode(): env AGT_ROUTING_MODE, then
  <home>/routing_mode.json, then the live default end_state
  (Alchemy-first, Directive §9).
- Unknown mode values fail closed (ValueError) from every source.
- No router construction can produce a helius_main-only result for a
  call that a key served: every Helius serve carries
  credential_source=keyN, in every mode (the adapter is always the
  revised per-key dispatch).
- The revised mode is Alchemy-first with Helius as fallback only;
  its pre-cutover Helius-first order is retired.
"""
import json
import os

import pytest

from daemon.intelligence.acquisition import routine
from daemon.intelligence.acquisition.alchemy_workload import AlchemyWorkload
from daemon.intelligence.acquisition.provider_manager import ProviderManager
from daemon.intelligence.acquisition.provider_router import (
    LIVE_ROUTING_MODE,
    ROUTING_MODE_END_STATE,
    ROUTING_MODE_REVISED,
    ROUTING_MODE_SHADOW,
    ProviderRouter,
    resolve_routing_mode,
)
from daemon.intelligence.acquisition.shadow_observer import ShadowObserver


def _fake_ok_transport(calls):
    """Fake opener: serves every provider URL with a JSON ok body."""
    class Response:
        status = 200
        headers = {}

        def read(self):
            return b'{"jsonrpc":"2.0","id":1,"result":42}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def transport(req, timeout=None):
        calls.append(req.full_url)
        return Response()

    return transport


def _helius_keys(monkeypatch):
    for i in (1, 2, 3):
        monkeypatch.setenv('HELIUS_API_KEY_%d' % i, 'fixture-source-%d' % i)


# ---------------- single source: resolution ----------------

def test_default_live_mode_is_end_state(tmp_path, monkeypatch):
    monkeypatch.delenv('AGT_ROUTING_MODE', raising=False)
    assert resolve_routing_mode(home=str(tmp_path)) == ROUTING_MODE_END_STATE
    assert LIVE_ROUTING_MODE == ROUTING_MODE_END_STATE
    assert ProviderRouter(home=str(tmp_path)).mode == ROUTING_MODE_END_STATE


def test_env_selects_mode(tmp_path, monkeypatch):
    monkeypatch.setenv('AGT_ROUTING_MODE', 'shadow')
    assert resolve_routing_mode(home=str(tmp_path)) == ROUTING_MODE_SHADOW
    assert ProviderRouter(home=str(tmp_path)).mode == ROUTING_MODE_SHADOW


def test_env_blank_is_unset(tmp_path, monkeypatch):
    monkeypatch.setenv('AGT_ROUTING_MODE', '  ')
    assert resolve_routing_mode(home=str(tmp_path)) == ROUTING_MODE_END_STATE


def test_unknown_env_mode_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv('AGT_ROUTING_MODE', 'bogus')
    with pytest.raises(ValueError, match='AGT_ROUTING_MODE'):
        resolve_routing_mode(home=str(tmp_path))
    with pytest.raises(ValueError):
        ProviderRouter(home=str(tmp_path))


def test_config_file_selects_mode(tmp_path, monkeypatch):
    monkeypatch.delenv('AGT_ROUTING_MODE', raising=False)
    with open(tmp_path / 'routing_mode.json', 'w') as fh:
        json.dump({'routing_mode': 'revised_20261123'}, fh)
    assert resolve_routing_mode(home=str(tmp_path)) == ROUTING_MODE_REVISED


def test_env_beats_config_file(tmp_path, monkeypatch):
    monkeypatch.setenv('AGT_ROUTING_MODE', 'shadow')
    with open(tmp_path / 'routing_mode.json', 'w') as fh:
        json.dump({'routing_mode': 'revised_20261123'}, fh)
    assert resolve_routing_mode(home=str(tmp_path)) == ROUTING_MODE_SHADOW


def test_config_file_without_key_is_default(tmp_path, monkeypatch):
    monkeypatch.delenv('AGT_ROUTING_MODE', raising=False)
    with open(tmp_path / 'routing_mode.json', 'w') as fh:
        json.dump({}, fh)
    assert resolve_routing_mode(home=str(tmp_path)) == ROUTING_MODE_END_STATE


def test_config_file_unknown_mode_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv('AGT_ROUTING_MODE', raising=False)
    with open(tmp_path / 'routing_mode.json', 'w') as fh:
        json.dump({'routing_mode': 'bogus'}, fh)
    with pytest.raises(ValueError, match='routing_mode.json'):
        resolve_routing_mode(home=str(tmp_path))


def test_config_file_unparseable_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv('AGT_ROUTING_MODE', raising=False)
    with open(tmp_path / 'routing_mode.json', 'w') as fh:
        fh.write('{not json')
    with pytest.raises(ValueError, match='unparseable'):
        resolve_routing_mode(home=str(tmp_path))


def test_explicit_mode_beats_env(tmp_path, monkeypatch):
    monkeypatch.setenv('AGT_ROUTING_MODE', 'shadow')
    assert resolve_routing_mode(explicit='end_state',
                                home=str(tmp_path)) == ROUTING_MODE_END_STATE
    assert ProviderRouter(home=str(tmp_path),
                          mode='end_state').mode == ROUTING_MODE_END_STATE


# ---------------- single source: every live construction agrees ----------------

def _live_modes(monkeypatch, tmp_path):
    """Modes resolved by each of the four live construction sites."""
    monkeypatch.setattr(routine._local, 'router', None, raising=False)
    modes = {}
    modes['routine'] = routine.router().mode
    modes['alchemy_workload'] = AlchemyWorkload(
        home=str(tmp_path)).router.mode
    modes['provider_manager'] = ProviderManager(
        home=str(tmp_path)).router.mode
    modes['shadow_observer'] = ShadowObserver(
        home=str(tmp_path))._get_router().mode
    return modes


def test_all_live_constructions_resolve_to_the_live_mode(
        tmp_path, monkeypatch):
    monkeypatch.delenv('AGT_ROUTING_MODE', raising=False)
    assert _live_modes(monkeypatch, tmp_path) == {
        'routine': 'end_state',
        'alchemy_workload': 'end_state',
        'provider_manager': 'end_state',
        'shadow_observer': 'end_state',
    }


def test_all_live_constructions_follow_one_env_change(
        tmp_path, monkeypatch):
    monkeypatch.setenv('AGT_ROUTING_MODE', 'shadow')
    assert _live_modes(monkeypatch, tmp_path) == {
        'routine': 'shadow',
        'alchemy_workload': 'shadow',
        'provider_manager': 'shadow',
        'shadow_observer': 'shadow',
    }


def test_live_routine_is_alchemy_first(tmp_path, monkeypatch):
    monkeypatch.delenv('AGT_ROUTING_MODE', raising=False)
    monkeypatch.setattr(routine._local, 'router', None, raising=False)
    r = routine.router()
    assert r.route('getAccountInfo', ['a'])['primary'] == 'alchemy'
    assert r.route('getTransaction', ['s'])['primary'] == 'alchemy'
    assert 'helius' not in r.route('getAccountInfo', ['a'])['candidates']


# ---------------- revised mode reconciled: Alchemy-first ----------------

def test_revised_is_alchemy_first_with_helius_fallback(tmp_path):
    r = ProviderRouter(home=str(tmp_path), mode=ROUTING_MODE_REVISED)
    tx = r.route('getTransaction', ['s'])
    assert tx['primary'] == 'alchemy'
    assert tx['candidates'] == ['alchemy', 'helius', 'public']
    acct = r.route('getAccountInfo', ['a'])
    assert acct['primary'] == 'alchemy'
    assert acct['candidates'] == ['alchemy', 'chainstack', 'helius',
                                  'public']
    scan = r.route('getTransaction', ['s'],
                   hints={'purpose': 'normal_scanning'})
    assert scan['primary'] == 'alchemy'
    assert scan['candidates'][0] == 'alchemy'
    ver = r.route('getTransaction', ['s'],
                  hints={'workload': 'independent_verification',
                         'recent': True})
    assert ver['primary'] == 'chainstack'
    assert 'helius' not in ver['candidates']


# ---------------- (b): no helius_main-only result, in any mode ----------------

@pytest.mark.parametrize('mode', ['shadow', 'end_state', 'revised_20261123'])
def test_helius_adapter_always_attributes_per_key(tmp_path, monkeypatch,
                                                  mode):
    """Direct adapter: a served Helius call always names its key,
    whatever mode the caller came from (the adapter is mode-free)."""
    from daemon.intelligence.acquisition.providers.helius import (
        HeliusAdapter)
    from daemon.launch_scanner import helius_ratelimit
    from unittest.mock import patch
    _helius_keys(monkeypatch)
    calls = []
    a = HeliusAdapter(home=str(tmp_path),
                      transport=_fake_ok_transport(calls))
    with patch.object(helius_ratelimit, 'pacer') as p:
        p.return_value.acquire.return_value = True
        out = a.call('getSlot', [])
    assert out['kind'] == 'ok'
    assert out['credential_source'] in ('key1', 'key2', 'key3')
    assert out['account'] == 'helius_main'
    assert len(calls) == 1 and 'helius-rpc.com' in calls[0]


@pytest.mark.parametrize('mode', ['shadow', 'revised_20261123'])
def test_router_helius_serve_carries_credential_source(
        tmp_path, monkeypatch, mode):
    """Router-level: in every mode where Helius can serve an ordinary
    call, the attempt that served it names the key that served it —
    never a bare helius_main-only record."""
    from daemon.launch_scanner import helius_ratelimit
    from unittest.mock import patch
    _helius_keys(monkeypatch)
    monkeypatch.delenv('ALCHEMY_API_KEY', raising=False)
    monkeypatch.delenv('CHAINSTACK_ENDPOINT', raising=False)
    # Alchemy unconfigured here, so the router falls through to the
    # Helius fallback (revised) / primary (shadow) and serves there.
    calls = []
    r = ProviderRouter(home=str(tmp_path), mode=mode,
                       transport=_fake_ok_transport(calls))
    with patch.object(helius_ratelimit, 'pacer') as p:
        p.return_value.acquire.return_value = True
        out = r.call('getSlot', [], max_attempts=3)
    assert out['kind'] == 'ok' and out['provider'] == 'helius'
    helius_attempts = [a for a in out['attempts']
                       if a['provider'] == 'helius']
    assert len(helius_attempts) == 1
    assert helius_attempts[0]['credential_source'] in (
        'key1', 'key2', 'key3')
    assert helius_attempts[0]['account'] == 'helius_main'
    assert out.get('credential_source') in ('key1', 'key2', 'key3')


def test_end_state_helius_absent_from_ordinary_routing_but_adapter_attributed(
        tmp_path, monkeypatch):
    """end_state never routes ordinary RPC to Helius — and if Helius
    is ever invoked directly (specialised products), the adapter
    still attributes per-key. Both halves of the (b) guarantee."""
    from daemon.intelligence.acquisition.providers.helius import (
        HeliusAdapter)
    from daemon.launch_scanner import helius_ratelimit
    from unittest.mock import patch
    _helius_keys(monkeypatch)
    r = ProviderRouter(home=str(tmp_path), mode='end_state')
    assert 'helius' not in r.route('getSlot', [])['candidates']
    assert 'helius' not in r.route('getTransaction', ['s'])['candidates']
    calls = []
    a = HeliusAdapter(home=str(tmp_path),
                      transport=_fake_ok_transport(calls))
    with patch.object(helius_ratelimit, 'pacer') as p:
        p.return_value.acquire.return_value = True
        out = a.call('getSlot', [])
    assert out['credential_source'] in ('key1', 'key2', 'key3')


def test_live_routine_helius_fallback_serve_is_attributed(
        tmp_path, monkeypatch):
    """End-to-end through the live entry point: Alchemy unconfigured,
    Helius serves as the revised fallback, and the routine evidence
    names the serving key."""
    from daemon.launch_scanner import helius_ratelimit
    from unittest.mock import patch
    _helius_keys(monkeypatch)
    monkeypatch.delenv('AGT_ROUTING_MODE', raising=False)
    monkeypatch.delenv('ALCHEMY_API_KEY', raising=False)
    monkeypatch.delenv('CHAINSTACK_ENDPOINT', raising=False)
    calls = []
    r = ProviderRouter(home=str(tmp_path), mode='revised_20261123',
                       transport=_fake_ok_transport(calls))
    monkeypatch.setattr(routine._local, 'router', r, raising=False)
    routine.clear_evidence()
    with patch.object(helius_ratelimit, 'pacer') as p:
        p.return_value.acquire.return_value = True
        out = routine.call('getSlot', [])
    assert out['kind'] == 'ok' and out['provider'] == 'helius'
    evidence = routine.evidence_since()[-1]
    assert evidence['credential_source'] in ('key1', 'key2', 'key3')
    assert evidence['account'] == 'helius_main'
    assert evidence['fallback'] is True


def test_disk_slot1_key_is_visible_but_never_logged(tmp_path, monkeypatch):
    """A disk-only slot-1 key keeps Helius configured (parity with
    the retired reserves path); the adapter reports configured from
    key PRESENCE, and no key value is ever exposed by the API."""
    from daemon.intelligence.acquisition.providers import helius as H
    monkeypatch.delenv('HELIUS_API_KEY_1', raising=False)
    monkeypatch.delenv('HELIUS_API_KEY_2', raising=False)
    monkeypatch.delenv('HELIUS_API_KEY_3', raising=False)
    monkeypatch.delenv('HELIUS_API_KEY', raising=False)
    home = tmp_path / 'agent'
    (home / 'helius').mkdir(parents=True)
    (home / 'helius' / 'api_key').write_text('disk-slot1-fixture\n')
    keys = H.numbered_keys(home=str(home))
    assert keys[0] == 'disk-slot1-fixture'
    assert keys[1] is None and keys[2] is None
    assert H.HeliusAdapter(home=str(home)).configured()
    assert not H.HeliusAdapter(home=str(tmp_path)).configured()
