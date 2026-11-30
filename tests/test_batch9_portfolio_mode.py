"""Phase 3 Wave 2 Batch 9, items 1, 2, 5 (sections 15, 16).

Pytest style (collected by pytest, not the script runner).

  * Portfolio view: one read model from the ledger plus marks.
  * Authoritative mode record: durable trading_mode plus
    qualification state plus armed flag, with honest defaults.
  * Entry prioritization: fusion strength, then conviction, then
    execution feasibility, with first to debit on absent inputs
    and ties.
  * Demo reset: the paper account create-new-ledger path that
    preserves the old ledger.

No live sends, no network, no real money: every fixture is a
synthetic snapshot or a scratch operator home.
"""

import importlib
import json
import os
import sys
import tempfile
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import tests._guard_fixture as _gfb  # noqa: E402


@pytest.fixture(autouse=True)
def _no_network():
    """Block network per test, then restore it: the block
    monkeypatches socket globally, so a module level call would
    leak into every other test file and break the loopback HTTP
    tests. Per test blocking keeps the guard without poisoning
    the session."""
    _gfb.block_network()
    try:
        yield
    finally:
        _gfb.unblock_network()

from daemon import mode_record  # noqa: E402
from daemon import owner_config  # noqa: E402
from daemon.launch_scanner import entry_priority as ep  # noqa: E402
from daemon.launch_scanner import portfolio_view as pv  # noqa: E402

MINT_A = "MintA111111111111111111111111111111111111111"
MINT_B = "MintB222222222222222222222222222222222222222"
DEPLOYER = "Deployer9999999999999999999999999999999999"

_ORIG_HOME = os.environ.get("FOREX_AGENT_HOME")


def _snap(lanes=None, cash=10.0, held_cash=0.0, holds=None):
    return {
        "cash": cash,
        "cash_spendable": cash - held_cash,
        "cash_estimated": 0.0,
        "cost_exposure": 0.0,
        "book_value": cash,
        "start_balance": 10.0,
        "realized_pnl": 0.0,
        "day_realized_pnl": 0.0,
        "marks_status": "unavailable",
        "marked_equity": None,
        "marked_equity_conservative": None,
        "unrealized_pnl": None,
        "pending_sol": [],
        "pending_sol_basis": 0.0,
        "holds": holds or {},
        "held_cash": held_cash,
        "degraded": None,
        "lanes": lanes or {},
    }


def _pos(mint, basis=1.0, qty=100.0, pos_id="grad/ABC/1"):
    return {"mint": mint, "qty": qty, "basis": basis,
            "pos_id": pos_id}


# ----------------------------------------------------------------------
# Portfolio view
# ----------------------------------------------------------------------
def test_portfolio_unavailable_when_no_snapshot(monkeypatch):
    monkeypatch.setattr(pv, "_snapshot", lambda marks: None)
    view = pv.build_portfolio_view(snapshot=None, marks=None,
                                   home=None)
    # No ledger under the test home: the view says so, it never
    # invents a portfolio.
    assert view["available"] is False
    assert "unreadable" in view["reason"]


def test_portfolio_exposure_by_lane_mint_and_deployer():
    snap = _snap(lanes={
        "grad": {"positions": [_pos(MINT_A, 1.5),
                               _pos(MINT_B, 2.5,
                                    pos_id="grad/DEF/2")]},
        "ceo": {"positions": [_pos(MINT_A, 0.5,
                                   pos_id="ceo/GHI/3")]},
    })
    snap["cost_exposure"] = 4.5
    details = {(("grad", MINT_A)): {"deployer": DEPLOYER},
               (("grad", MINT_B)): {"deployer": DEPLOYER}}
    view = pv.build_portfolio_view(
        snapshot=snap, home="/tmp/no-such-home-batch9",
        details=details, check_fusion=False)
    assert view["available"] is True
    assert view["open_positions"] == 3
    assert view["exposure_by_lane"] == {"grad": 4.0, "ceo": 0.5}
    assert view["exposure_by_mint"] == {MINT_A: 2.0, MINT_B: 2.5}
    assert view["exposure_by_deployer"][DEPLOYER] == 4.0
    unknown = pv.UNKNOWN_DEPLOYER
    assert view["exposure_by_deployer"][unknown] == 0.5
    by_pos = {(p["lane"], p["mint"]): p
              for p in view["positions"]}
    assert by_pos[("grad", MINT_A)]["deployer"] == DEPLOYER
    assert by_pos[("ceo", MINT_A)]["deployer"] is None


def test_portfolio_reserved_capital_and_marks():
    holds = {"hold-1": {"amount": 1.25, "lane": "grad"}}
    snap = _snap(lanes={"grad": {"positions": [_pos(MINT_A, 1.5)]}},
                 cash=10.0, held_cash=1.25, holds=holds)
    snap["cost_exposure"] = 1.5
    snap["marks_status"] = "ok"
    snap["marked_equity"] = 11.0
    snap["marked_equity_conservative"] = 10.75
    snap["unrealized_pnl"] = 0.5
    marks = {"grad": {MINT_A: {"value": 2.0, "ts": time.time(),
                               "source": "jup-v3", "qty": 100.0,
                               "pos_id": "grad/ABC/1"}}}
    view = pv.build_portfolio_view(
        snapshot=snap, marks=marks, home="/tmp/no-such-home-batch9",
        check_fusion=False)
    assert view["reserved_capital"]["held_cash"] == 1.25
    assert view["reserved_capital"]["holds"][0]["op_id"] == "hold-1"
    assert view["marked_equity"] == 11.0
    assert view["unrealized_pnl"] == 0.5
    assert view["positions"][0]["mark_value"] == 2.0


def test_portfolio_marks_unavailable_without_marks():
    snap = _snap(lanes={"grad": {"positions": [_pos(MINT_A, 1.5)]}})
    view = pv.build_portfolio_view(
        snapshot=snap, home="/tmp/no-such-home-batch9",
        check_fusion=False)
    assert view["marked_equity"] is None
    assert view["unrealized_pnl"] is None
    assert view["marks_status"] == "unavailable"


def test_portfolio_urgency_from_stamped_signals():
    snap = _snap(lanes={
        "grad": {"positions": [
            _pos(MINT_A, 1.0, pos_id="grad/AAA/1"),
            _pos(MINT_B, 1.0, pos_id="grad/BBB/2")]},
    })
    details = {
        ("grad", MINT_A): {"exit_signal": {
            "kind": "liquidity_quote", "signal_ts": 1000.0}},
        ("grad", MINT_B): {"exit_signal": {
            "kind": "limit", "signal_ts": 1000.0,
            "detail": {"trigger": "trailing"}}},
    }
    view = pv.build_portfolio_view(
        snapshot=snap, home="/tmp/no-such-home-batch9",
        details=details, check_fusion=False)
    urg = {p["mint"]: p["exit_urgency"] for p in view["positions"]}
    assert urg[MINT_A]["level"] == "critical"
    assert urg[MINT_A]["signal_kind"] == "liquidity_quote"
    assert urg[MINT_B]["level"] == "elevated"
    assert urg[MINT_B]["signal_kind"] == "limit"
    assert urg[MINT_A]["sources"] == ["lane_positions"]


def test_portfolio_urgency_from_fusion_signal():
    snap = _snap(lanes={"grad": {"positions": [_pos(MINT_A, 1.0)]}})

    def _sig(mint, home):
        return {"kind": "fusion_exit", "signal_ts": 2000.0,
                "decision": "BLOCK",
                "trigger_event_type": "token_liquidity_remove"}

    view = pv.build_portfolio_view(
        snapshot=snap, home="/tmp/no-such-home-batch9",
        fusion_signal_fn=_sig)
    urg = view["positions"][0]["exit_urgency"]
    assert urg["level"] == "critical"
    assert urg["fusion_decision"] == "BLOCK"
    assert "fusion_journal" in urg["sources"]

    def _skip(mint, home):
        return {"kind": "fusion_exit", "signal_ts": 2000.0,
                "decision": "SKIP",
                "trigger_event_type": "token_trade"}

    view = pv.build_portfolio_view(
        snapshot=snap, home="/tmp/no-such-home-batch9",
        fusion_signal_fn=_skip)
    assert view["positions"][0]["exit_urgency"]["level"] == "elevated"


def test_portfolio_urgency_none_and_unknown():
    snap = _snap(lanes={"grad": {"positions": [_pos(MINT_A, 1.0)]}})
    # Lane detail consulted (empty: no stamped signal) and no
    # fusion signal: checked, nothing found.
    view = pv.build_portfolio_view(
        snapshot=snap, home="/tmp/no-such-home-batch9",
        details={}, check_fusion=False)
    urg = view["positions"][0]["exit_urgency"]
    assert urg["level"] == "none"
    assert urg["sources"] == ["lane_positions"]
    # Nothing consulted at all: unknown, never a guessed none.
    view = pv.build_portfolio_view(snapshot=snap, home=None,
                                   details=None, check_fusion=False)
    assert view["positions"][0]["exit_urgency"]["level"] == "unknown"


def test_lane_details_from_home(tmp_path):
    ledger = {"positions": {
        MINT_A: {"deployer": DEPLOYER, "entry_price": 0.01,
                 "exit_signal": {"kind": "limit",
                                 "signal_ts": 1000.0}},
        MINT_B: {"entry_price": 0.02}}}
    with open(os.path.join(str(tmp_path), "grad_ledger.json"),
              "w") as fh:
        json.dump(ledger, fh)
    got = pv.lane_details_from_home(str(tmp_path), ["grad", "nope"])
    assert got[("grad", MINT_A)]["deployer"] == DEPLOYER
    assert got[("grad", MINT_B)]["entry_price"] == 0.02
    assert pv.lane_details_from_home("/tmp/no-such-home-batch9",
                                     ["grad"]) == {}


def test_portfolio_format_lines():
    snap = _snap(lanes={"grad": {"positions": [_pos(MINT_A, 1.5)]}})
    snap["cost_exposure"] = 1.5
    view = pv.build_portfolio_view(
        snapshot=snap, home="/tmp/no-such-home-batch9",
        details={}, check_fusion=False)
    lines = pv.format_lines(view)
    text = "\n".join(lines)
    assert "Portfolio (SIMULATED" in text
    assert "Exposure by lane: grad $1.50" in text
    assert "Marked equity: unavailable" in text
    assert "exit urgency none" in text


# ----------------------------------------------------------------------
# Authoritative mode record
# ----------------------------------------------------------------------
def test_mode_record_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    record = mode_record.refresh(str(tmp_path))
    assert record["trading_mode"] == "demo"
    assert "default demo" in record["sources"]["trading_mode"]
    assert record["qualification_state"] == "UNKNOWN"
    assert record["armed"] is False
    assert record["mainnet_enabled"] is False
    path = os.path.join(str(tmp_path), "mode_record.json")
    assert os.path.exists(path)
    assert (os.stat(path).st_mode & 0o777) == 0o600
    lines = mode_record.render_lines(str(tmp_path))
    assert "Mode: live market demo (simulated)" in "\n".join(lines)


def test_mode_record_follows_owner_config(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    owner_config.set_value("trading_mode", "historical")
    record = mode_record.refresh(str(tmp_path))
    assert record["trading_mode"] == "historical"
    assert record["sources"]["trading_mode"] == \
        "owner_config trading_mode"
    lines = mode_record.render_lines(str(tmp_path))
    assert "Mode: historical testing (simulated)" in "\n".join(lines)


def test_mode_record_refuses_live_mode_value(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    with pytest.raises(ValueError):
        owner_config.set_value("trading_mode", "live")
    assert mode_record.refresh(str(tmp_path))["trading_mode"] \
        == "demo"


def test_mode_record_qualification_and_armed(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    with open(os.path.join(str(tmp_path), "qualification.json"),
              "w") as fh:
        json.dump({"v": 1, "state": "DEMO_QUALIFICATION",
                   "evidence": {}, "audit": [],
                   "binding": {"strategy_version": "x",
                               "config_hash": "y",
                               "data_period": "z"}}, fh)
    os.makedirs(os.path.join(str(tmp_path), "live"))
    with open(os.path.join(str(tmp_path), "live",
                           "deployment.json"), "w") as fh:
        json.dump({"armed": True}, fh)
    record = mode_record.refresh(str(tmp_path))
    assert record["qualification_state"] == "DEMO_QUALIFICATION"
    assert record["armed"] is True
    lines = mode_record.render_lines(str(tmp_path))
    assert "UNKNOWN/CONFLICT" in "\n".join(lines)


def test_mode_record_corrupt_file_restores_defaults(tmp_path,
                                                    monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    with open(os.path.join(str(tmp_path), "mode_record.json"),
              "w") as fh:
        fh.write("{not json")
    record = mode_record.read(str(tmp_path))
    assert record["trading_mode"] == "demo"
    assert record["qualification_state"] == "UNKNOWN"


def test_mode_record_no_rewrite_when_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    first = mode_record.refresh(str(tmp_path))
    path = os.path.join(str(tmp_path), "mode_record.json")
    mtime = os.path.getmtime(path)
    time.sleep(0.05)
    second = mode_record.refresh(str(tmp_path))
    assert second == first
    assert os.path.getmtime(path) == mtime


# ----------------------------------------------------------------------
# Entry prioritization
# ----------------------------------------------------------------------
def test_ranking_stronger_fusion_first():
    cands = [
        {"mint": "weak", "fusion_decision": "REVIEW",
         "conviction": 5, "feasibility": 0.9},
        {"mint": "strong", "fusion_decision": "QUALIFIED",
         "conviction": 1, "feasibility": 0.1},
        {"mint": "mid", "fusion_decision": "WATCH",
         "conviction": 9, "feasibility": 0.9},
    ]
    ranked = ep.rank_entry_candidates(cands)
    assert [c["mint"] for c in ranked] == \
        ["strong", "mid", "weak"]
    assert cands[0]["mint"] == "weak"  # input never mutated


def test_ranking_conviction_then_feasibility_tiebreaks():
    cands = [
        {"mint": "low-feas", "fusion_decision": "QUALIFIED",
         "conviction": 5, "feasibility": 0.2},
        {"mint": "low-conv", "fusion_decision": "QUALIFIED",
         "conviction": 1, "feasibility": 0.9},
        {"mint": "high-feas", "fusion_decision": "QUALIFIED",
         "conviction": 5, "feasibility": 0.8},
    ]
    ranked = ep.rank_entry_candidates(cands)
    assert [c["mint"] for c in ranked] == \
        ["high-feas", "low-feas", "low-conv"]


def test_ranking_ties_fall_back_to_first_to_debit():
    cands = [
        {"mint": "first", "fusion_decision": "QUALIFIED",
         "conviction": 3, "feasibility": 0.5},
        {"mint": "second", "fusion_decision": "QUALIFIED",
         "conviction": 3, "feasibility": 0.5},
        {"mint": "third", "fusion_decision": "QUALIFIED",
         "conviction": 3, "feasibility": 0.5},
    ]
    assert [c["mint"] for c in ep.rank_entry_candidates(cands)] == \
        ["first", "second", "third"]


def test_ranking_absent_inputs_keep_arrival_order():
    cands = [{"mint": "a"}, {"mint": "b"}, {"mint": "c"}]
    assert [c["mint"] for c in ep.rank_entry_candidates(cands)] == \
        ["a", "b", "c"]
    # A missing input never demotes: the candidate without a
    # fusion verdict keeps its arrival place against one with a
    # weak verdict on the other axes tied.
    mixed = [
        {"mint": "no-verdict", "conviction": 5,
         "feasibility": 0.5},
        {"mint": "skip-verdict", "fusion_decision": "SKIP",
         "conviction": 5, "feasibility": 0.5},
    ]
    assert [c["mint"] for c in
            ep.rank_entry_candidates(mixed)] == \
        ["no-verdict", "skip-verdict"]


def test_ranking_accepts_record_and_tier_forms():
    cands = [
        {"mint": "tier", "fusion": {"decision": "REVIEW"},
         "conviction": {"tier": "STRONG"},
         "execution": {"feasible": True}},
        {"mint": "score", "fusion_record": {"decision": "REVIEW"},
         "conviction": {"score": 1},
         "execution": {"feasibility": 0.1}},
    ]
    ranked = ep.rank_entry_candidates(cands)
    assert ranked[0]["mint"] == "tier"
    assert ep.ranking_key(cands[0]) == (2, 3, 1.0)


def test_ranking_rejects_non_dict_candidates():
    with pytest.raises(ValueError):
        ep.rank_entry_candidates([{"mint": "a"}, "not-a-dict"])
    with pytest.raises(ValueError):
        ep.rank_entry_candidates("not-a-list")


# ----------------------------------------------------------------------
# Demo reset (paper account create-new-ledger path)
# ----------------------------------------------------------------------
@pytest.fixture
def paper_home(tmp_path, monkeypatch):
    home = str(tmp_path)
    monkeypatch.setenv("FOREX_AGENT_HOME", home)
    monkeypatch.setenv("PAPER_ACCOUNT_START", "10.0")
    # Gates on with the same test-fixture thresholds the gate
    # tests use: gates off refuses every entry fail-closed.
    monkeypatch.setenv("PAPER_ACCOUNT_GATES_ENABLED", "1")
    for key, val in (
            ("PAPER_ACCOUNT_MAX_DAILY_LOSS_USD", "5.00"),
            ("PAPER_ACCOUNT_MAX_DRAWDOWN_PCT", "50.0"),
            ("PAPER_ACCOUNT_MAX_EXPOSURE_PCT", "60.0"),
            ("PAPER_ACCOUNT_MAX_SIMULTANEOUS", "1000"),
            ("PAPER_ACCOUNT_MAX_POSITIONS", "1000"),
            ("PAPER_ACCOUNT_MAX_DATA_AGE_S", "100000"),
            ("PAPER_ACCOUNT_MAX_TOTAL_EXPOSURE_USD", "1000000"),
            ("PAPER_ACCOUNT_MAX_TOKEN_EXPOSURE_USD", "1000000")):
        monkeypatch.setenv(key, val)
    import daemon.launch_scanner.paper_account as pa
    importlib.reload(pa)
    # Isolation: the central marks default reaches live Jupiter
    # plus a mainnet RPC probe; the fail-closed no-marks result
    # is what an unreachable source already returns.
    pa._central_marks = lambda: {}
    yield home, pa
    if _ORIG_HOME is None:
        monkeypatch.delenv("FOREX_AGENT_HOME", raising=False)
    else:
        monkeypatch.setenv("FOREX_AGENT_HOME", _ORIG_HOME)
    importlib.reload(pa)


def test_demo_reset_archives_and_starts_fresh(paper_home):
    home, pa = paper_home
    ok, why, pos_id = pa.try_debit("grad", MINT_A, 1.0, 100.0,
                                   "op-reset-1")
    assert ok, why
    assert pos_id
    ok, info = pa.reset_demo_ledger(reason="test reset")
    assert ok, info
    assert info["old_open_positions"] == 1
    assert info["old_cash"] == 9.0
    assert info["start_balance"] == 10.0
    arch = info["archived_dir"]
    assert os.path.isdir(arch)
    for name in ("ledger.json", "ledger.json.bak",
                 "events.jsonl", "manifest.json"):
        assert os.path.exists(os.path.join(arch, name)), name
    with open(os.path.join(arch, "ledger.json")) as fh:
        old = json.load(fh)
    assert MINT_A in (old.get("lanes") or {}).get("grad", {}).get(
        "open", {})
    assert old.get("account_id") == info["old_account_id"]
    snap = pa.snapshot()
    assert snap["cash"] == 10.0
    assert snap["cost_exposure"] == 0.0
    assert sum(len(st.get("positions") or [])
               for st in snap["lanes"].values()) == 0
    with open(os.path.join(home, "paper_account",
                           "events.jsonl")) as fh:
        events = [json.loads(ln) for ln in fh if ln.strip()]
    resets = [e for e in events if e.get("event") == "demo_reset"]
    assert len(resets) == 1
    assert resets[0]["archived_dir"] == arch
    assert resets[0]["old_account_id"] == info["old_account_id"]
    healthy, _msg = pa.verify_replay()
    assert healthy is True


def test_demo_reset_empty_ledger(paper_home):
    home, pa = paper_home
    snap = pa.snapshot()
    assert snap["cash"] == 10.0
    ok, info = pa.reset_demo_ledger(reason="test empty reset")
    assert ok, info
    assert info["old_open_positions"] == 0
    snap = pa.snapshot()
    assert snap["cash"] == 10.0
    assert snap["start_balance"] == 10.0
