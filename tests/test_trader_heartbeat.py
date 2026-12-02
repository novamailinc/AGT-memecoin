#!/usr/bin/env python3
"""Grad-select trader live-state heartbeat test (2026-12-02, owner
order: the heartbeat carries live state, not just a time stamp).

Proves scripts/grad-select-trader beats "grad-select-trader"
with poll_count, positions, closes and last_signal_ts in every
beat, so the supervisor and the watchdog can tell a live trader
from a wedged one without trusting the supervisor heartbeat.

No network, no live trader: the heartbeat module is replaced
with a capturing fake, so no real beat file is ever written.
pytest style.
"""
import importlib.util
import os
import sys
import threading
import time
import types

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_trader():
    from importlib.machinery import SourceFileLoader
    name = "grad_select_trader_under_test"
    path = os.path.join(REPO_ROOT, "scripts", "grad-select-trader")
    spec = importlib.util.spec_from_loader(
        name, SourceFileLoader(name, path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_heartbeat_state_keys():
    mod = _load_trader()
    assert set(mod._hb_state) == {
        "poll_count", "positions", "closes", "last_signal_ts"}


def test_heartbeat_loop_beats_live_state():
    mod = _load_trader()
    seen = []

    class _FakeHb:
        BEAT_INTERVAL_S = 0.05

        @staticmethod
        def beat(source, extra=None):
            seen.append((source, dict(extra or {})))
            return True

    mod._hb = _FakeHb()
    mod._hb_state.update({"poll_count": 7, "positions": 2,
                          "closes": 3,
                          "last_signal_ts": 1796244000.0})
    thread = threading.Thread(target=mod._heartbeat_loop, daemon=True)
    thread.start()
    deadline = time.time() + 5.0
    while time.time() < deadline and not seen:
        time.sleep(0.05)
    assert seen, "heartbeat loop never beat"
    source, extra = seen[0]
    assert source == "grad-select-trader"
    assert extra["poll_count"] == 7
    assert extra["positions"] == 2
    assert extra["closes"] == 3
    assert extra["last_signal_ts"] == 1796244000.0
    # The thread keeps beating into the fake only; it never
    # touches the real heartbeat file.
