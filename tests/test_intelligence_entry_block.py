"""Pytest: N5 global degraded / no-trade block (Phase 3 Wave 2) and
item D, the canonical fusion journal filename.

The N5 block lives in entry_guard.mandatory_entry_refusal, the one
choke point every lane's entry path traverses before any debit. When
daemon.intelligence.runtime.intelligence_usable(home) is not ok
(missing / stale / unconfigured / degraded / store-error status, or
any error consulting the runtime) entries are refused fail-closed.
Every transition into/out of the blocked state is journaled to
<intelligence>/entry_block_transitions.jsonl with before/after
states, the reason from intelligence_usable, and a timestamp.
"""
import json
import os
import time

import pytest

from daemon.launch_scanner import entry_guard as eg
from daemon.launch_scanner import paper_account as pa


def _write_status(home, state, age_s=0):
    d = os.path.join(str(home), "intelligence")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "status.json"), "w") as fh:
        json.dump({"v": 1, "ts": time.time() - age_s, "state": state},
                  fh)


def _good_account(monkeypatch):
    monkeypatch.setenv("PAPER_ACCOUNT_ENABLED", "1")
    monkeypatch.setattr(pa, "gates_enabled", lambda: True)
    monkeypatch.setattr(pa, "max_daily_loss_usd", lambda: 1.0)
    monkeypatch.setattr(pa, "max_drawdown_pct", lambda: 5.0)
    monkeypatch.setattr(pa, "max_exposure_pct", lambda: 50.0)


def _transitions(home):
    p = os.path.join(str(home), "intelligence",
                     "entry_block_transitions.jsonl")
    if not os.path.exists(p):
        return []
    with open(p) as fh:
        return [json.loads(line) for line in fh if line.strip()]


def test_entry_refused_when_status_missing(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    _good_account(monkeypatch)
    r = eg.mandatory_entry_refusal("t")
    assert r is not None and "intelligence not usable" in r
    assert "no_status" in r


def test_entry_refused_when_status_stale(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    _good_account(monkeypatch)
    _write_status(tmp_path, "ok", age_s=600)
    r = eg.mandatory_entry_refusal("t")
    assert r is not None and "stale_status" in r


def test_entry_refused_when_state_degraded(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    _good_account(monkeypatch)
    _write_status(tmp_path, "degraded")
    r = eg.mandatory_entry_refusal("t")
    assert r is not None and "state_degraded" in r


def test_entry_refused_when_state_unconfigured(tmp_path, monkeypatch):
    # Batch 1 consequence, by design: with no INTELLIGENCE_STREAMS
    # configured the daemon reports "unconfigured" and the block
    # refuses ALL entries. Do not soften this.
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    _good_account(monkeypatch)
    _write_status(tmp_path, "unconfigured")
    r = eg.mandatory_entry_refusal("t")
    assert r is not None and "state_unconfigured" in r


def test_entry_allowed_when_status_ok_and_fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    _good_account(monkeypatch)
    _write_status(tmp_path, "ok")
    assert eg.mandatory_entry_refusal("t") is None


def test_transition_journal_entry_per_change(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    _good_account(monkeypatch)
    # missing -> ok -> degraded, one journal entry per change.
    assert eg.mandatory_entry_refusal("t") is not None
    _write_status(tmp_path, "ok")
    assert eg.mandatory_entry_refusal("t") is None
    _write_status(tmp_path, "degraded")
    assert eg.mandatory_entry_refusal("t") is not None
    rows = _transitions(tmp_path)
    assert [(r["before"], r["after"]) for r in rows] == [
        ("unknown", "missing"), ("missing", "ok"), ("ok", "degraded")]
    assert rows[0]["reason"] == "no_status"
    assert rows[1]["reason"] == "ok"
    assert rows[2]["reason"] == "state_degraded"
    assert all(isinstance(r["ts"], float) for r in rows)
    # Repeated checks in the same state write nothing more.
    assert eg.mandatory_entry_refusal("t") is not None
    assert eg.mandatory_entry_refusal("t") is not None
    assert len(_transitions(tmp_path)) == 3


def test_consult_error_refuses_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    _good_account(monkeypatch)
    _write_status(tmp_path, "ok")
    import daemon.intelligence.runtime as rt

    def _boom(home, max_age_s=300.0, now=None):
        raise RuntimeError("store gone")
    monkeypatch.setattr(rt, "intelligence_usable", _boom)
    r = eg.mandatory_entry_refusal("t")
    assert r is not None and "intelligence not usable" in r
    assert "unavailable" in r


def test_decision_journal_default_is_runtime_path(tmp_path, monkeypatch):
    # Item D: one canonical fusion journal filename, the runtime's
    # fusion_shadow.db. The DecisionJournal default must match the
    # path the runtime opens in build_runtime.
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    from daemon.intelligence.events.event_store import STATE_DIR
    from daemon.intelligence.signals.decision_journal import (
        DecisionJournal, default_db_path)
    expected = os.path.join(str(tmp_path), STATE_DIR, "fusion_shadow.db")
    assert default_db_path() == expected
    assert DecisionJournal().path == expected
    assert "fusion_decisions.db" not in default_db_path()
