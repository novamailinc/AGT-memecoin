"""Phase 3 Wave 2 Batch 9, item 1 (section 15): the status
dashboard serves the portfolio read model. Pytest style.

The dashboard stays stdlib only: the portfolio section loads
paper_account by file path for the requested home, never the
daemon package, and never consults the fusion journal.
"""

import importlib.util
import json
import os
import sys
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

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGT = os.path.join(REPO, "deploy", "agt")
MINT_A = "MintA111111111111111111111111111111111111111"

sys.path.insert(0, AGT)
import status_server as DASH  # noqa: E402


def _fresh_home(tmp_path):
    home = str(tmp_path)
    os.makedirs(os.path.join(home, "run"), exist_ok=True)
    now = time.time()
    with open(os.path.join(home, "supervisor_state.json"), "w") as fh:
        json.dump({"pid": 1234, "ts": now, "daemons": {}}, fh)
    with open(os.path.join(home, "run", "heartbeat.json"), "w") as fh:
        json.dump({"checked_at": now, "beats": {"x": {"ts": now}},
                   "actions": [], "daemons": {}}, fh)
    return home


def _load_paper_account(home):
    path = os.path.join(REPO, "daemon", "launch_scanner",
                        "paper_account.py")
    prev = os.environ.get("FOREX_AGENT_HOME")
    try:
        os.environ["FOREX_AGENT_HOME"] = home
        spec = importlib.util.spec_from_file_location(
            "_test_batch9_pa", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if prev is None:
            os.environ.pop("FOREX_AGENT_HOME", None)
        else:
            os.environ["FOREX_AGENT_HOME"] = prev


def test_portfolio_section_from_shared_ledger(tmp_path, monkeypatch):
    home = _fresh_home(tmp_path)
    # Gates on with the same test-fixture thresholds the gate
    # tests use: gates off refuses every entry fail-closed.
    monkeypatch.setenv("PAPER_ACCOUNT_START", "10.0")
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
    pa = _load_paper_account(home)
    pa._central_marks = lambda: {}
    assert pa.snapshot()["cash"] == 10.0
    ok, why, _pos = pa.try_debit("grad", MINT_A, 1.0, 100.0,
                                 "op-dash-1")
    assert ok, why
    status = DASH.collect_status(home)
    section = status["portfolio"]
    assert section["status"] == "ok"
    data = section["data"]
    assert data["available"] is True
    assert data["open_positions"] == 1
    assert data["exposure_by_lane"] == {"grad": 1.0}
    assert data["exposure_by_mint"] == {MINT_A: 1.0}
    assert data["reserved_capital"]["held_cash"] == 0.0
    # The dashboard does no live price reads and no fusion reads.
    assert data["marked_equity"] is None
    assert data["fusion_checked"] is False
    pos = data["positions"][0]
    assert pos["mint"] == MINT_A
    # Lane detail was consulted (no stamped signal) and the
    # fusion journal was not: checked, nothing found.
    assert pos["exit_urgency"]["level"] == "none"
    assert pos["exit_urgency"]["sources"] == ["lane_positions"]
    assert "fusion_journal" not in pos["exit_urgency"]["sources"]


def test_portfolio_section_unavailable_without_ledger(tmp_path):
    home = _fresh_home(tmp_path)
    status = DASH.collect_status(home)
    section = status["portfolio"]
    assert section["status"] == "unavailable"
    assert "reason" in section
