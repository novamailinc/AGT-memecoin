"""Pytest: Batch 8 (Phase 3 Wave 2, section 8) pure units.

Covers the pieces that need no lane harness:
  * LimitModel.last_triggers (item 2) -- which rules fired on a
    quote, in firing order, without changing note_quote's fills.
  * exit_provenance.classify_reason for the liquidity emergency
    reasons (item 3) -- a stale-price estimate, never a
    current-price fill and never a write-down.
  * exit_timing (item 5) -- first-signal-wins stamping, decision
    stamping, and the timing dict (recognize + exit) with None
    where nothing is measurable.
"""
import os

import pytest

from daemon.launch_scanner import exit_provenance as EP
from daemon.launch_scanner import exit_timing as ET
from daemon.launch_scanner import limit_exits as LE


# ---------------- LimitModel.last_triggers (item 2) ----------------

def test_triggers_rung_then_trailing_in_order():
    m = LE.LimitModel(entry_price=1.0, entry_ts=1000000.0)
    assert m.last_triggers == []
    assert m.note_quote(1.99, now=1000001.0) == []
    assert m.last_triggers == []
    fills = m.note_quote(2.0, now=1000002.0)
    assert len(fills) == 1 and m.last_triggers == ["rung_a"]
    fills = m.note_quote(3.0, now=1000003.0)
    assert len(fills) == 1 and m.last_triggers == ["rung_b"]
    fills = m.note_quote(2.05, now=1000004.0)
    assert len(fills) == 1 and fills[0]["leg"] == "c"
    assert m.last_triggers == ["trailing"]


def test_triggers_time_stop_only_at_expiry():
    m = LE.LimitModel(entry_price=1.0, entry_ts=1000000.0)
    assert m.note_quote(1.2, now=1000000.0 + 86399.0) == []
    assert m.last_triggers == []
    fills = m.note_quote(1.2, now=1000000.0 + 86400.0)
    assert len(fills) == 3 and m.last_triggers == ["time_stop"]


def test_triggers_hard_stop_not_trailing_on_gap():
    m = LE.LimitModel(entry_price=1.0, entry_ts=1000000.0)
    m.note_quote(2.0, now=1000001.0)
    fills = m.note_quote(0.40, now=1000002.0)
    assert len(fills) == 2 and m.last_triggers == ["hard_stop"]


def test_triggers_empty_on_bad_quote_and_restored_model():
    m = LE.LimitModel(entry_price=1.0, entry_ts=1000000.0)
    assert m.note_quote(0.0, now=1000001.0) == []
    assert m.last_triggers == []
    assert m.note_quote(None, now=1000001.0) == []
    assert m.last_triggers == []
    restored = LE.LimitModel.from_dict(m.to_dict())
    assert restored.last_triggers == []
    assert "last_triggers" not in restored.to_dict()


def test_triggers_rung_and_trailing_together():
    # One quote banks leg A at the rung AND trails leg C: both
    # rules are reported, in firing order.
    m = LE.LimitModel(entry_price=1.0, entry_ts=1000000.0)
    m.note_quote(3.0, now=1000001.0)   # banks A + B, peak 3.0
    assert m.last_triggers == ["rung_a", "rung_b"]
    fills = m.note_quote(2.05, now=1000002.0)
    assert [f["leg"] for f in fills] == ["c"]
    assert m.last_triggers == ["trailing"]


# ---------------- provenance for liquidity exits (item 3) ----------------

def test_liquidity_exit_reasons_are_stale_estimates():
    assert EP.classify_reason("liquidity_exit_no_route") == EP.STALE
    assert EP.classify_reason(
        "liquidity_exit_impact_over_cap") == EP.STALE


def test_liquidity_exit_reasons_are_not_write_downs():
    # They do not end in "unquotable": the emergency exit IS a sale
    # at a real price, not a zero write-down.
    assert EP.classify_reason("liquidity_exit_no_route") != EP.WRITEDOWN
    assert EP.classify_reason(
        "liquidity_exit_impact_over_cap") != EP.WRITEDOWN


def test_other_reasons_unchanged():
    assert EP.classify_reason("leg_a_2x") == EP.CURRENT
    assert EP.classify_reason("limit_time_stop") == EP.CURRENT
    assert EP.classify_reason("cover_cut_fast_loser") == EP.CURRENT
    assert EP.classify_reason(
        "f2_unquotable_last_price") == EP.STALE
    assert EP.classify_reason(
        "time_stop_24h_unquotable") == EP.WRITEDOWN
    assert EP.classify_reason("") == EP.UNKNOWN


# ---------------- exit_timing (item 5) ----------------

def test_timing_records_recognize_and_exit():
    pos = {"mint": "M1"}
    ET.stamp_signal(pos, "limit", 1000.0, {"trigger": "trailing"})
    ET.stamp_decision(pos, 1005.0)
    got = ET.timing_for_close(pos, 1006.0)
    assert got == {"signal_kind": "limit", "signal_ts": 1000.0,
                   "decision_ts": 1005.0, "executed_ts": 1006.0,
                   "time_to_recognize_s": 5.0,
                   "time_to_exit_s": 1.0}


def test_timing_first_signal_wins():
    pos = {"mint": "M1"}
    ET.stamp_signal(pos, "limit", 1000.0, {"trigger": "trailing"})
    ET.stamp_signal(pos, "liquidity_quote", 1004.0, {})
    assert pos["exit_signal"]["signal_ts"] == 1000.0
    assert pos["exit_signal"]["kind"] == "limit"


def test_timing_decision_overwrites():
    pos = {"mint": "M1"}
    ET.stamp_decision(pos, 1001.0)
    ET.stamp_decision(pos, 1005.0)
    assert pos["exit_decision_ts"] == 1005.0


def test_timing_no_signal_measures_exit_only():
    pos = {"mint": "M1"}
    ET.stamp_decision(pos, 1005.0)
    got = ET.timing_for_close(pos, 1006.0)
    assert got["signal_kind"] is None
    assert got["signal_ts"] is None
    assert got["time_to_recognize_s"] is None
    assert got["decision_ts"] == 1005.0
    assert got["time_to_exit_s"] == 1.0


def test_timing_nothing_measurable_is_none():
    assert ET.timing_for_close({}, 1006.0) is None
    assert ET.timing_for_close({"mint": "M1"}, 1006.0) is None


def test_timing_never_raises_on_garbage():
    assert ET.timing_for_close(
        {"exit_signal": {"signal_ts": "junk"},
         "exit_decision_ts": "junk"}, 1006.0) is None
    ET.stamp_signal(None, "limit", 1000.0)
    ET.stamp_decision(None, 1000.0)
    ET.stamp_signal([], "limit", 1000.0)
