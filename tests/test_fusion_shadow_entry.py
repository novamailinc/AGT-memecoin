"""Pytest: (k) fusion into the entry gate, SHADOW FIRST
(Phase 3 Wave 2).

For each candidate a lane considers, the shadow fusion verdict is
recorded alongside the lane's own decision in the comparison journal
(the DecisionJournal at <home>/intelligence/fusion_shadow.db).
The lane's entry decision must NOT change: fusion output is
journal-only, never a gate, veto, or filter.
"""
import os

import pytest

import daemon.launch_scanner.grad as GR
import daemon.launch_scanner.momentum_lane as MO
from daemon.intelligence.signals.decision_journal import DecisionJournal
from daemon.launch_scanner import fusion_shadow as FS

MINT_A = "FusionA11111111111111111111111111111111111"
MINT_B = "FusionB11111111111111111111111111111111111"


def _cand(mint):
    return {"mint": mint, "symbol": "TKN", "dex": "pumpswap",
            "pool_address": "POOL" + mint, "created_ts": 1000.0,
            "first_seen_ts": 1000.0, "reserve_usd": 6000.0,
            "fdv_usd": 69000.0}


def _journal(home):
    return DecisionJournal(os.path.join(
        str(home), "intelligence", "fusion_shadow.db"))


def _records(home, mint):
    with _journal(home) as j:
        return j.list_by_mint(mint)


def test_fusion_verdict_recorded_for_considered_candidate(
        tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_SHADOW", "1")
    monkeypatch.setattr(
        GR, "_consider_candidate",
        lambda cand, now: (False, "safety: bad mint", True))
    result = GR.consider_candidate(_cand(MINT_A))
    assert result == (False, "safety: bad mint", True)
    rows = _records(tmp_path, MINT_A)
    assert len(rows) == 1
    row = rows[0]
    assert row["lane"] == "grad"
    assert row["decision"] in (
        "BLOCK", "SKIP", "REVIEW", "WATCH", "QUALIFIED")
    assert row["mode"] == "shadow"
    assert row["lane_decision"]["decision"] == "refuse"
    assert row["lane_decision"]["reason"] == "safety: bad mint"
    assert row["lane_decision"]["evidence"]["mint"] == MINT_A


def test_lane_decision_identical_with_wiring_on_vs_off(
        tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setattr(
        GR, "_consider_candidate",
        lambda cand, now: (True, "opened", True))
    monkeypatch.setenv("AGT_FUSION_SHADOW", "1")
    on = GR.consider_candidate(_cand(MINT_A))
    assert on == (True, "opened", True)
    assert len(_records(tmp_path, MINT_A)) == 1
    monkeypatch.setenv("AGT_FUSION_SHADOW", "0")
    off = GR.consider_candidate(_cand(MINT_A))
    assert off == on
    # Wiring off records nothing more.
    assert len(_records(tmp_path, MINT_A)) == 1


def test_comparison_journal_queryable_per_mint(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_SHADOW", "1")
    rec_a = FS.observe_candidate(
        MINT_A, "grad", "refuse", "veto at entry",
        evidence=_cand(MINT_A), home=str(tmp_path))
    rec_b = FS.observe_candidate(
        MINT_B, "grad", "allow", "opened",
        evidence=_cand(MINT_B), home=str(tmp_path))
    assert rec_a is not None and rec_b is not None
    rows_a = _records(tmp_path, MINT_A)
    assert len(rows_a) == 1
    assert rows_a[0]["lane_decision"]["decision"] == "refuse"
    assert rows_a[0]["lane_decision"]["evidence"]["mint"] == MINT_A
    assert rows_a[0]["decision"] in (
        "BLOCK", "SKIP", "REVIEW", "WATCH", "QUALIFIED")
    rows_b = _records(tmp_path, MINT_B)
    assert len(rows_b) == 1
    assert rows_b[0]["lane_decision"]["decision"] == "allow"
    assert _records(tmp_path, "NoSuchMint11111111111111111111") == []


def test_momentum_lane_records_shadow_verdict(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_SHADOW", "1")
    monkeypatch.setattr(
        MO, "_consider_candidate",
        lambda cand, now: (False, "momentum deps missing", False))
    assert MO.consider_candidate(_cand(MINT_B)) == (
        False, "momentum deps missing", False)
    rows = _records(tmp_path, MINT_B)
    assert len(rows) == 1
    assert rows[0]["lane"] == "momentum"
    assert rows[0]["lane_decision"]["decision"] == "refuse"


def test_shadow_disabled_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_SHADOW", "0")
    assert FS.observe_candidate(
        MINT_A, "grad", "refuse", "veto", evidence=_cand(MINT_A),
        home=str(tmp_path)) is None
    assert not os.path.exists(os.path.join(
        str(tmp_path), "intelligence", "fusion_shadow.db"))


def test_shadow_never_breaks_the_lane(tmp_path, monkeypatch):
    # Unwritable home: the observation fails silently and the lane
    # decision is returned exactly as the lane made it.
    bad_home = tmp_path / "not-a-dir"
    bad_home.write_text("x")
    monkeypatch.setenv("FOREX_AGENT_HOME", str(bad_home))
    monkeypatch.setenv("AGT_FUSION_SHADOW", "1")
    monkeypatch.setattr(
        GR, "_consider_candidate",
        lambda cand, now: (False, "no live quote", False))
    assert GR.consider_candidate(_cand(MINT_A)) == (
        False, "no live quote", False)
