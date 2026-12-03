"""Rule A entry age is 120 seconds (owner order Dec 3 2026).

Zenas tapped "Loosen the 30 second rule" after Nova reported 63
evaluation rounds since the paper account fix with 0 opens, nearly
every round rejecting as slow_entry, measured arrival ages 55 to
103 seconds. ENTRY_MAX_AGE_S moves 30.0 to 120.0: 120 covers the
measured arrivals with margin while keeping a freshness bound.
Unknown age still fails closed, and the entry price requote rule
(30s freshness, a separate rule) is untouched.

Regression: the constant, the Stage B config live description,
and the 119s pass / 121s reject boundary must agree. The bear
score entry speed band and the lessons fast/slow band stay at the
original 30s calibration bar (journal and lesson analysis only,
they never gate an entry); they are not the live rule.
"""
import contextlib
import json
import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(
    REPO_ROOT, "scripts", "stage_b", "stage_b_config.json")

from daemon.launch_scanner import conviction as _conviction  # noqa: E402
from daemon.launch_scanner import grad_select as gs  # noqa: E402


class _FakeEngine:
    def __init__(self, d):
        self._d = d

    @contextlib.contextmanager
    def _ledger_lock(self):
        yield

    def _read(self):
        return self._d

    def _write(self, d):
        self._d = d


NOW = 1_000_000.0


def _cand(mint, age_s):
    return {"mint": mint, "symbol": "S" + mint[-2:],
            "source": "pumpportal-migration",
            "created_ts": NOW - age_s}


def test_entry_max_age_is_120():
    assert gs.ENTRY_MAX_AGE_S == 120.0, gs.ENTRY_MAX_AGE_S


def test_config_agrees_entry_max_age_is_120():
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        config = json.load(fh)
    entry = config["entry_gate_and_exit_ladder"]["entry"]
    assert "ENTRY_MAX_AGE_S 120.0" in entry, entry
    assert "Rule A 120s entry rule" in entry, entry
    record = config["entry_max_age_loosening_dec_3_2026"]
    assert record["date"] == "2026-12-03"
    assert "120.0" in record["what_changed"]


def test_recheck_boundary_119_passes_121_rejects():
    cands = [_cand("age119", 119), _cand("age121", 121)]
    ledger = {"watchlist": {c["mint"]: dict(c) for c in cands},
              "dead_mints": {}}
    eng = _FakeEngine(ledger)
    out = {"select_rejected": 0, "select_reasons": {}}
    kept = gs.recheck_entry_age(cands, eng, out, entry_now=NOW)
    assert {c["mint"] for c in kept} == {"age119"}
    assert out["select_reasons"] == {"slow_entry": 1}
    dead = eng._read()["dead_mints"]
    assert dead["age121"]["reason"] == "select: slow_entry"


def test_measured_arrival_ages_now_pass():
    # The arrivals that were rejected every round since the paper
    # account fix (55s, 90s, 103s) must pass Rule A at 120s.
    cands = [_cand("age55", 55), _cand("age90", 90),
             _cand("age103", 103)]
    ledger = {"watchlist": {c["mint"]: dict(c) for c in cands},
              "dead_mints": {}}
    eng = _FakeEngine(ledger)
    out = {"select_rejected": 0, "select_reasons": {}}
    kept = gs.recheck_entry_age(cands, eng, out, entry_now=NOW)
    assert len(kept) == 3
    assert out["select_rejected"] == 0


def test_conviction_bar_agrees_with_rule_a():
    # Conviction carries its own defence in depth age block; it
    # must read Rule A's bar, not a second hardcoded 30s, or the
    # loosening would die in the gate after passing Rule A.
    strong = {"grad_age_s": 3.0, "mcap": 20000.0,
              "deployer_launches_24h": 1, "ttg_s": 30.0,
              "curve_trades": 50, "ticker_others_24h": 0,
              "bear_score": 10, "liquidity": 10000.0}
    assert _conviction.score_candidate(
        dict(strong, grad_age_s=90.0))["tier"] == "STRONG"
    aged = _conviction.score_candidate(
        dict(strong, grad_age_s=121.0))
    assert aged["tier"] == "BLOCK"
    assert aged["components"]["grad_age_s"] == -10
    assert "slow_entry" in aged["reasons"]
