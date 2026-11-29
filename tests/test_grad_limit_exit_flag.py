#!/usr/bin/env python3
"""Limit-model / cover promotion behind AGT_LIMIT_EXIT_ENABLED
(Phase 3 Wave 2 Batch 8, item 2, section 8) + exit timing
(item 5) on the grad lane.

Flag OFF (default): the limit model's time-stop / trailing
triggers and the cover layer's CUT_COVER stay journal-only --
the ladder behaves exactly as before.
Flag ON: a limit time stop closes with reason limit_time_stop, a
limit trailing closes leg C with reason limit_trail_30pct, and a
cover CUT_COVER closes with reason cover_cut_<cover reason> --
each through the same _close_leg / _close_remaining / _finalize
path, with exit_timing recorded on the close. The existing ladder
legs still fire in their order (A at 2x, B at 3x, C on the trail).

No network: every feed is stubbed. Temp ledger only.
"""
import os
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import os
import sys
import tempfile
import time
from unittest.mock import patch

REPO = _REPO_ROOT
sys.path.insert(0, os.path.join(REPO, "daemon", "launch_scanner"))
sys.path.insert(0, REPO)

from daemon.launch_scanner import grad as G

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


# DISCLOSED TEST EDIT (stale vs the mandatory entry guard, baseline red): entries are refused unless the shared account is
# enabled. TEST-FIXTURE limits (not owner values); no guard waived or patched. Same setup as the already-migrated tests/test_grad.py.
import importlib as _il, tempfile as _tf
os.environ["PAPER_ACCOUNT_ENABLED"] = "1"
import tests._guard_fixture as _GF
os.environ["FOREX_AGENT_HOME"] = _tf.mkdtemp(prefix="shared-acct-home-")
os.environ["PAPER_ACCOUNT_START"] = "1000"
os.environ.pop("PAPER_ACCOUNT_LANE_CAP", None)
os.environ.pop("PAPER_ACCOUNT_TRADE_SIZE_USD", None)
import daemon.launch_scanner.paper_account as _pa
_pa = _il.reload(_pa)
_GF.install(_pa)
os.environ["PAPER_ACCOUNT_MAX_DATA_AGE_S"] = "100000"

TMPD = tempfile.mkdtemp(prefix="limit-exit-flag-")
G.LEDGER_PATH = os.path.join(TMPD, "grad_ledger.json")


class FakeKS:
    def __init__(self):
        self.halted = set()
        self.recorded = []

    def is_halted(self, lane):
        return lane in self.halted

    def gate(self, lane):
        return not self.is_halted(lane)

    def record_trade(self, lane, pnl, ts=None):
        self.recorded.append(pnl)

    def check_lane(self, lane):
        return {"lane": lane}

    def halt_lane(self, lane, reason=""):
        self.halted.add(lane)
        return {"lane": lane, "action": "HALTED"}


FAKE_KS = FakeKS()
SAFETY_OK = {"passed": True, "unknown": False, "score": 7,
             "flags": [], "fails": [], "source": "rugcheck"}
TAPE_OK = {"fetched_at": __import__("time").time(), "received_at": __import__("time").time(),  # freshness stamps (TEST-FIXTURE)
   "usd_liquidity": 8_000.0, "usd_market_cap": 69_000.0,
           "chg_m5": 3.0, "price_usd": 0.00007,
           "tape_source": "dexscreener"}


def _patch_all(price=0.00007):
    p1 = patch.object(G, "_veto")
    p2 = patch.object(G, "_safety")
    p3 = patch.object(G, "_ks", FAKE_KS)
    p4 = patch.object(G, "quote_price", return_value=price)
    p5 = patch.object(G, "_fresh_tape", return_value=dict(TAPE_OK))
    p6 = patch.object(G, "QUOTE_RETRY_GAP_S", 0.0)
    m_veto, m_safety = p1.start(), p2.start()
    for p in (p3, p4, p5, p6):
        p.start()
    m_veto.veto_check.return_value = {"passed": True, "vetoes": []}
    m_safety.check_token.return_value = dict(SAFETY_OK)
    return (p1, p2, p3, p4, p5, p6)


def _unpatch(ps):
    for p in ps:
        p.stop()


def _fresh(price=0.00007):
    if os.path.exists(G.LEDGER_PATH):
        os.remove(G.LEDGER_PATH)
    FAKE_KS.halted = set()
    FAKE_KS.recorded = []
    ps = _patch_all(price=price)
    G.ensure_ledger()
    return ps


def _cand(mint="AAA111pump", age_s=60.0, dex="pumpswap", **kw):
    c = {"mint": mint, "symbol": "TKN", "name": "TKN / SOL",
         "chain": "solana", "dex": dex,
         "created_ts": time.time() - age_s,
         "pool_address": "POOL1", "reserve_usd": 6_000.0,
         "fdv_usd": 69_000.0, "price_usd": 0.00007,
         "source": "gecko-new-pool"}
    c.update(kw)
    return c


def _age_position(mint, age_s):
    """Move a live position's entry (and its limit model's entry)
    age_s into the past, persisted. The live time stop and the
    model time stop then agree the position is past 24h."""
    d = G._load()
    pos = d["positions"][mint]
    pos["entry_ts"] = time.time() - age_s
    lm = pos.get("limit_model") or {}
    if lm:
        lm["entry_ts"] = time.time() - age_s
    G._write(d)


# ---------------- flag defaults off ----------------
check("flag: default is off (env unset)",
      os.environ.get("AGT_LIMIT_EXIT_ENABLED") is None
      and G._limit_exits_enabled() is False)
os.environ["AGT_LIMIT_EXIT_ENABLED"] = "0"
check("flag: explicit 0 is off", G._limit_exits_enabled() is False)
os.environ["AGT_LIMIT_EXIT_ENABLED"] = "1"
check("flag: 1 is on", G._limit_exits_enabled() is True)
os.environ.pop("AGT_LIMIT_EXIT_ENABLED", None)
check("flag: unset again is off",
      G._limit_exits_enabled() is False)

# ---------------- flag OFF: fast loser stays journal-only ----------------
ps = _fresh()
G.consider_candidate(_cand(mint="LXF111pump"))
entry = G._load()["positions"]["LXF111pump"]["entry_price"]
closes = G.poll_exits(lambda c, m, s: entry * 0.60)
pos = G._load()["positions"].get("LXF111pump") or {}
check("flag off: cover CUT_COVER journaled, position lives",
      closes == []
      and (pos.get("cover_last") or {}).get("action") == "CUT_COVER"
      and (pos.get("cover_last") or {}).get("reason") == "fast_loser"
      and "LXF111pump" in G._load()["positions"])
# Close it out (hard stop) so the shared account is flat for the
# next block: a lane-ledger wipe while the account still holds the
# position orphans it and the next entry's marks gate refuses
# (pre-existing harness behavior, not this batch).
closes = G.poll_exits(lambda c, m, s: entry * 0.49)
rec = (G._load()["closes"] or [{}])[-1]
check("flag off: the fast loser still hard-stops normally",
      len(closes) == 1 and rec.get("closed_reason") == "hard_stop_-50pct")
_unpatch(ps)

# ---------------- flag ON: cover CUT_COVER closes ----------------
os.environ["AGT_LIMIT_EXIT_ENABLED"] = "1"
try:
    ps = _fresh()
    G.consider_candidate(_cand(mint="LXC111pump"))
    entry = G._load()["positions"]["LXC111pump"]["entry_price"]
    closes = G.poll_exits(lambda c, m, s: entry * 0.60)
    d = G._load()
    rec = (d["closes"] or [{}])[-1]
    check("flag on: cover CUT_COVER closes the position",
          len(closes) == 1 and "LXC111pump" not in d["positions"])
    check("flag on: close reason is cover_cut_fast_loser",
          rec.get("closed_reason") == "cover_cut_fast_loser")
    legs = rec.get("legs") or {}
    check("flag on: every leg carries the cover reason",
          all((legs[k] or {}).get("exit_reason")
              == "cover_cut_fast_loser" for k in ("a", "b", "c")))
    et = rec.get("exit_timing") or {}
    check("flag on: exit_timing recorded with limit signal",
          et.get("signal_kind") == "limit"
          and et.get("time_to_recognize_s") is not None
          and et.get("time_to_recognize_s") >= 0
          and et.get("time_to_exit_s") is not None
          and et.get("time_to_exit_s") >= 0)
    _unpatch(ps)

    # ---------------- flag ON: limit time stop ----------------
    ps = _fresh()
    G.consider_candidate(_cand(mint="LXT111pump"))
    entry = G._load()["positions"]["LXT111pump"]["entry_price"]
    G.poll_exits(lambda c, m, s: entry * 1.0)   # creates the model
    _age_position("LXT111pump", 90000.0)
    closes = G.poll_exits(lambda c, m, s: entry * 1.0)
    d = G._load()
    rec = (d["closes"] or [{}])[-1]
    check("flag on: limit time stop closes past 24h",
          len(closes) == 1 and "LXT111pump" not in d["positions"])
    check("flag on: close reason is limit_time_stop",
          rec.get("closed_reason") == "limit_time_stop")
    et = rec.get("exit_timing") or {}
    check("flag on: time-stop exit_timing has limit signal",
          et.get("signal_kind") == "limit"
          and et.get("time_to_recognize_s") is not None
          and et.get("time_to_exit_s") is not None)
    _unpatch(ps)

    # ---------------- flag ON: limit trailing, legs in order ----------------
    ps = _fresh()
    G.consider_candidate(_cand(mint="LXG111pump"))
    entry = G._load()["positions"]["LXG111pump"]["entry_price"]
    G.poll_exits(lambda c, m, s: entry * 2.05)
    pos = G._load()["positions"].get("LXG111pump") or {}
    check("flag on: leg A still fires first at 2.05x (leg_a_2x)",
          (pos.get("legs") or {}).get("a", {}).get("done")
          and (pos.get("legs") or {}).get("a", {}).get("exit_reason")
          == "leg_a_2x")
    G.poll_exits(lambda c, m, s: entry * 3.05)
    pos = G._load()["positions"].get("LXG111pump") or {}
    check("flag on: leg B still fires second at 3.05x (leg_b_3x)",
          (pos.get("legs") or {}).get("b", {}).get("done")
          and (pos.get("legs") or {}).get("b", {}).get("exit_reason")
          == "leg_b_3x")
    closes = G.poll_exits(lambda c, m, s: entry * 2.0)
    d = G._load()
    rec = (d["closes"] or [{}])[-1]
    check("flag on: trailing completes the ladder",
          len(closes) == 1 and rec.get("closed_reason")
          == "ladder_complete")
    check("flag on: leg C reason is limit_trail_30pct",
          ((rec.get("legs") or {}).get("c") or {}).get("exit_reason")
          == "limit_trail_30pct")
    check("flag on: legs A/B keep their ladder reasons",
          ((rec.get("legs") or {}).get("a") or {}).get("exit_reason")
          == "leg_a_2x"
          and ((rec.get("legs") or {}).get("b") or {}).get(
              "exit_reason") == "leg_b_3x")
    et = rec.get("exit_timing") or {}
    check("flag on: trail exit_timing has limit signal",
          et.get("signal_kind") == "limit"
          and et.get("time_to_recognize_s") is not None
          and et.get("time_to_exit_s") is not None)
    _unpatch(ps)
finally:
    os.environ.pop("AGT_LIMIT_EXIT_ENABLED", None)

# ---------------- flag OFF: time stop + trailing keep live reasons ----------------
ps = _fresh()
G.consider_candidate(_cand(mint="LXO111pump"))
entry = G._load()["positions"]["LXO111pump"]["entry_price"]
G.poll_exits(lambda c, m, s: entry * 1.0)
_age_position("LXO111pump", 90000.0)
closes = G.poll_exits(lambda c, m, s: entry * 1.0)
rec = (G._load()["closes"] or [{}])[-1]
check("flag off: aged position still closes as time_stop_24h",
      len(closes) == 1 and rec.get("closed_reason") == "time_stop_24h")
_unpatch(ps)

ps = _fresh()
G.consider_candidate(_cand(mint="LXR111pump"))
entry = G._load()["positions"]["LXR111pump"]["entry_price"]
G.poll_exits(lambda c, m, s: entry * 2.05)
G.poll_exits(lambda c, m, s: entry * 3.05)
closes = G.poll_exits(lambda c, m, s: entry * 2.0)
rec = (G._load()["closes"] or [{}])[-1]
check("flag off: trailing still closes leg C as leg_c_trail_30pct",
      len(closes) == 1 and rec.get("closed_reason") == "ladder_complete"
      and ((rec.get("legs") or {}).get("c") or {}).get("exit_reason")
      == "leg_c_trail_30pct")
et = rec.get("exit_timing") or {}
check("flag off: plain ladder close still records time_to_exit, no signal",
      et.get("signal_kind") is None
      and et.get("time_to_recognize_s") is None
      and et.get("decision_ts") is not None
      and et.get("time_to_exit_s") is not None
      and et.get("time_to_exit_s") >= 0)
_unpatch(ps)

print()
if fails:
    print("FAILURES: %d" % len(fails))
    for f in fails:
        print(" - " + f)
    sys.exit(1)
print("ALL LIMIT-EXIT-FLAG TESTS PASSED")
