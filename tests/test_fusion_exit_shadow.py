"""Pytest: Batch 8 item 1 -- exit-side fusion shadow
(Phase 3 Wave 2, section 8).

When a new token_trade or token_liquidity_* event lands for a mint
the grad lane holds, the shadow fusion verdict is recorded
alongside the live ladder's decision in the comparison journal
(the DecisionJournal at <home>/intelligence/fusion_shadow.db).
The ladder's exit decision must NOT change: fusion output is
journal-only, never a gate, veto, filter or exit trigger.
"""
import os

import pytest

from daemon.intelligence.events.event_models import LogicalEvent
from daemon.intelligence.signals.decision_journal import DecisionJournal
from daemon.launch_scanner import fusion_exit_shadow as FXS

MINT = "ExitMint1111111111111111111111111111111111"
OTHER = "OtherMint111111111111111111111111111111111"


def _pos(mint=MINT):
    return {"mint": mint, "entry_price": 0.00007,
            "peak_price": 0.00014, "entry_ts": 1000000.0,
            "legs": {"a": {"done": True}, "b": {"done": False},
                     "c": {"done": False, "peak": 0.00014}},
            "quote_journal": [{"ts": 1999990.0, "px": 0.00013}]}


def _event(etype, mint=MINT):
    return LogicalEvent(
        signature="sig-" + etype + "-" + mint[:8], slot=1,
        event_type=etype, lifecycle_status="confirmed",
        verification_status="verified",
        normalized_accounts={"mint": mint}, providers=["p1"])


def _journal(home):
    return DecisionJournal(os.path.join(
        str(home), "intelligence", "fusion_shadow.db"))


def _records(home, mint):
    with _journal(home) as j:
        return j.list_by_mint(mint)


def test_liquidity_removal_journals_deterioration_verdict(
        tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_EXIT_SHADOW", "1")
    rec = FXS.observe_exit_event(
        _event("token_liquidity_remove"),
        positions={MINT: _pos()}, home=str(tmp_path), now=2000000.0)
    assert rec is not None
    assert rec["decision"] == "SKIP"
    assert rec["negative_signals"] == [
        {"name": "event_token_liquidity_remove",
         "contribution": 1.0}]
    assert rec["mode"] == "shadow"
    assert rec["exit_shadow"]["trigger_event_type"] == \
        "token_liquidity_remove"
    assert rec["exit_shadow"]["deterioration"] is True
    live = rec["exit_shadow"]["live_decision"]
    assert live["decision"] == "hold"
    assert live["reason"] == "position_open_no_exit_fired"
    assert live["legs_done"] == ["a"]
    rows = _records(tmp_path, MINT)
    assert len(rows) == 1
    assert rows[0]["exit_shadow"]["deterioration"] is True


def test_liquidity_add_journals_no_spurious_exit_signal(
        tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_EXIT_SHADOW", "1")
    rec = FXS.observe_exit_event(
        _event("token_liquidity_add"),
        positions={MINT: _pos()}, home=str(tmp_path), now=2000000.0)
    assert rec is not None
    assert rec["exit_shadow"]["deterioration"] is False
    assert rec.get("negative_signals") == []
    assert rec["decision"] != "SKIP"
    assert rec["decision"] != "BLOCK"
    rows = _records(tmp_path, MINT)
    assert len(rows) == 1
    assert rows[0]["exit_shadow"]["deterioration"] is False


def test_trade_event_journals_verdict_not_deterioration(
        tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_EXIT_SHADOW", "1")
    rec = FXS.observe_exit_event(
        _event("token_trade"),
        positions={MINT: _pos()}, home=str(tmp_path), now=2000000.0)
    assert rec is not None
    assert rec["exit_shadow"]["deterioration"] is False
    assert rec["exit_shadow"]["trigger_event_type"] == "token_trade"


def test_unheld_mint_journals_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_EXIT_SHADOW", "1")
    assert FXS.observe_exit_event(
        _event("token_liquidity_remove"),
        positions={}, home=str(tmp_path), now=2000000.0) is None
    assert FXS.observe_exit_event(
        _event("token_liquidity_remove", OTHER),
        positions={MINT: _pos()}, home=str(tmp_path),
        now=2000000.0) is None
    assert not os.path.exists(os.path.join(
        str(tmp_path), "intelligence", "fusion_shadow.db"))


def test_created_event_is_entry_side_only(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_EXIT_SHADOW", "1")
    assert FXS.observe_exit_event(
        _event("token_created"),
        positions={MINT: _pos()}, home=str(tmp_path),
        now=2000000.0) is None
    assert not os.path.exists(os.path.join(
        str(tmp_path), "intelligence", "fusion_shadow.db"))


def test_exit_shadow_disabled_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_EXIT_SHADOW", "0")
    assert FXS.observe_exit_event(
        _event("token_liquidity_remove"),
        positions={MINT: _pos()}, home=str(tmp_path),
        now=2000000.0) is None
    assert not os.path.exists(os.path.join(
        str(tmp_path), "intelligence", "fusion_shadow.db"))


def test_exit_shadow_never_raises(tmp_path, monkeypatch):
    # Unwritable home and garbage events: the observation fails
    # silently and returns None.
    bad_home = tmp_path / "not-a-dir"
    bad_home.write_text("x")
    monkeypatch.setenv("FOREX_AGENT_HOME", str(bad_home))
    monkeypatch.setenv("AGT_FUSION_EXIT_SHADOW", "1")
    assert FXS.observe_exit_event(
        _event("token_liquidity_remove"),
        positions={MINT: _pos()}, home=str(bad_home),
        now=2000000.0) is None
    assert FXS.observe_exit_event(
        None, positions={MINT: _pos()}, home=str(tmp_path),
        now=2000000.0) is None
    assert FXS.observe_exit_event(
        {"event_type": "token_trade"},
        positions={MINT: _pos()}, home=str(tmp_path),
        now=2000000.0) is None


def test_latest_deterioration_signal_reads_exit_records_only(
        tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_EXIT_SHADOW", "1")
    assert FXS.latest_deterioration_signal(MINT,
                                           home=str(tmp_path)) is None
    FXS.observe_exit_event(
        _event("token_liquidity_add"),
        positions={MINT: _pos()}, home=str(tmp_path), now=2000000.0)
    # An add is journaled but is not deterioration.
    assert FXS.latest_deterioration_signal(MINT,
                                           home=str(tmp_path)) is None
    FXS.observe_exit_event(
        _event("token_liquidity_remove"),
        positions={MINT: _pos()}, home=str(tmp_path), now=2000001.0)
    sig = FXS.latest_deterioration_signal(MINT, home=str(tmp_path))
    assert sig is not None
    assert sig["kind"] == "fusion_exit"
    assert sig["decision"] == "SKIP"
    assert sig["trigger_event_type"] == "token_liquidity_remove"
    assert sig["signal_ts"] > 0


def test_latest_deterioration_signal_missing_journal_is_none(
        tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    assert FXS.latest_deterioration_signal(
        MINT, home=str(tmp_path)) is None
    # The lookup is read-only: it must not create the journal.
    assert not os.path.exists(os.path.join(
        str(tmp_path), "intelligence", "fusion_shadow.db"))


def test_is_deterioration_definition():
    assert FXS.is_deterioration({"decision": "SKIP"}) is True
    assert FXS.is_deterioration({"decision": "BLOCK"}) is True
    assert FXS.is_deterioration(
        {"decision": "REVIEW",
         "negative_signals": [{"name": "x"}]}) is True
    assert FXS.is_deterioration({"decision": "REVIEW"}) is False
    assert FXS.is_deterioration({"decision": "WATCH"}) is False
    assert FXS.is_deterioration({}) is False
    assert FXS.is_deterioration(None) is False


# ---------------- runtime hook ----------------

class _FakeFusion(object):
    def __init__(self):
        self.calls = []
        self.journal = None

    def run(self, mint, lane=None, signal_provider=None, **kw):
        self.calls.append((mint, lane))
        return {"decision_id": "fake-" + mint, "mint": mint,
                "lane": lane, "decision": "SKIP",
                "reason": "verified_negative",
                "score": -1.0, "negative_signals": [
                    {"name": "event_token_liquidity_remove",
                     "contribution": 1.0}],
                "positive_signals": [], "per_signal": [],
                "conflicts": [], "conflicts_flagged": False,
                "preliminary_excluded": [], "stale_excluded": [],
                "flags": [], "restrictions": {},
                "cost_check": {}, "mode": "shadow",
                "engine": {}, "input": {"signals": [], "events": [],
                                        "conflicts": [],
                                        "restrictions": {},
                                        "cost_check": {}},
                "created_at": 2000000.0}


class _FakeStore(object):
    def __init__(self, event):
        self._event = event

    def get_event(self, event_id):
        return self._event


def _runtime(tmp_path, fusion, event):
    from daemon.intelligence import runtime as rt
    return rt.IntelligenceRuntime(
        str(tmp_path), _FakeStore(event), lambda *a, **k: None, [],
        fusion_runner=fusion)


def test_runtime_shadow_fuse_ignores_trade_for_unheld_mint(
        tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_EXIT_SHADOW", "1")
    fusion = _FakeFusion()
    r = _runtime(tmp_path, fusion, _event("token_trade"))
    r._shadow_fuse("ev-trade")
    assert fusion.calls == []
    assert r.counters["fusion_exit_journaled"] == 0
    assert r.counters["fusion_errors"] == 0


def test_runtime_shadow_fuse_exit_side_for_held_mint(
        tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_EXIT_SHADOW", "1")
    import daemon.launch_scanner.grad as GR
    monkeypatch.setattr(GR, "open_positions",
                        lambda: {MINT: _pos()})
    fusion = _FakeFusion()
    r = _runtime(tmp_path, fusion,
                 _event("token_liquidity_remove"))
    r._shadow_fuse("ev-remove")
    assert fusion.calls == [(MINT, "grad")]
    assert r.counters["fusion_exit_journaled"] == 1
    rows = _records(tmp_path, MINT)
    assert len(rows) == 1
    assert rows[0]["exit_shadow"]["deterioration"] is True


def test_runtime_shadow_fuse_created_still_entry_side(
        tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    fusion = _FakeFusion()
    r = _runtime(tmp_path, fusion, _event("token_created"))
    r._shadow_fuse("ev-create")
    assert fusion.calls == [(MINT, "shadow")]
    assert r.counters["fusion_journaled"] == 1
    assert r.counters["fusion_exit_journaled"] == 0
