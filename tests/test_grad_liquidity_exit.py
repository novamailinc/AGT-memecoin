#!/usr/bin/env python3
"""Liquidity-deterioration emergency exit (Phase 3 Wave 2 Batch 8,
item 3, section 8) + exit timing (item 5) on the grad lane, sim path.

When the exit quote has no route, or its price impact is over the
cap, the leg / remainder exits at the last real observed price
(mirroring the F2 doctrine: F2 dust/upside guards apply, the sim
quote is not retried) with reason liquidity_exit_no_route /
liquidity_exit_impact_over_cap, priced as a stale estimate, and
exit_timing records the liquidity signal. Any OTHER exit-quote
failure keeps the existing pending behavior (see
tests/test_grad_demo_exec.py section C for the generic failure).
A healthy quote triggers nothing: the ladder sells through the
sim as before.

No network: every feed is stubbed (FakeJup). Temp ledger only.
"""
import os
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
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


TMPD = tempfile.mkdtemp(prefix="grad-liq-exit-")
G.LEDGER_PATH = os.path.join(TMPD, "grad_ledger.json")


class FakeKS:
    def __init__(self):
        self.halted = set()
        self.recorded = []
        self.halt_reasons = {}

    def is_halted(self, lane):
        return lane in self.halted

    def gate(self, lane):
        return not self.is_halted(lane)

    def record_trade(self, lane, pnl, ts=None):
        self.recorded.append(pnl)

    def check_lane(self, lane):
        return {"lane": lane}

    def halt_lane(self, lane, reason=""):
        if lane not in self.halted:
            self.halted.add(lane)
            self.halt_reasons[lane] = reason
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
    return (p1, p2, p3, p4, p5, p6), m_veto, m_safety


def _cand(mint="AAA111pump", age_s=60.0, dex="pumpswap", **kw):
    c = {"mint": mint, "symbol": "TKN", "name": "TKN / SOL",
         "chain": "solana", "dex": dex,
         "created_ts": time.time() - age_s,
         "pool_address": "POOL1", "reserve_usd": 6_000.0,
         "fdv_usd": 69_000.0, "price_usd": 0.00007,
         "source": "gecko-new-pool"}
    c.update(kw)
    return c


# DISCLOSED: guard fixture (TEST-FIXTURE limits, not owner values), same pattern as test_grad_demo_exec.
import importlib as _il, tempfile as _tf
os.environ["PAPER_ACCOUNT_ENABLED"] = "1"
import tests._guard_fixture as _GF
os.environ["FOREX_AGENT_HOME"] = _tf.mkdtemp(prefix="shared-acct-home-")
os.environ["PAPER_ACCOUNT_START"] = "100"
os.environ.pop("PAPER_ACCOUNT_LANE_CAP", None)
os.environ.pop("PAPER_ACCOUNT_TRADE_SIZE_USD", None)
import daemon.launch_scanner.paper_account as _pa
_pa = _il.reload(_pa)
_GF.install(_pa)
os.environ["PAPER_ACCOUNT_MAX_DATA_AGE_S"] = "100000"

from daemon.launch_scanner import demo_fill as DF
from broker import BrokerError, BROKER_UNAVAILABLE
SOLM = "So11111111111111111111111111111111111111112"

# Module-level patches (entry gates stubbed), same as
# tests/test_grad_demo_exec.py line 166: they stay on for the file.
_ps, _mv, _ms = _patch_all()


class FakeJup:
    def __init__(self):
        self.calls = []
        self.fail_sell_reason = None   # DemoSkip reason to raise
        self.mult = 1.0
        self.bmult = 1.0
        self.sell_impact = 0.004      # ratio: 0.004 = 0.4%

    def get_quote(self, inp, out, amount, slippage_bps=100):
        self.calls.append((inp, out, amount))
        if inp != SOLM and self.fail_sell_reason:
            raise BrokerError(BROKER_UNAVAILABLE, "no route",
                              detail={"reason": self.fail_sell_reason})
        if inp == SOLM:
            o = int(amount / 1e9 / 0.00001 * 1e6 * self.bmult)
            impact = 0.004
        else:
            o = int(amount / 1e6 * 0.00001 * self.mult * 1e9)
            impact = self.sell_impact
        return {"outAmount": str(o), "priceImpactPct": impact,
                "routePlan": [{"swapInfo": {"label": "FakeAMM"}}]}


JUP = FakeJup()


def new_filler():
    return DF.DemoFiller(JUP, sol_usd_fn=lambda: (100.0, time.time()),
                         decimals_fn=lambda m: 6,
                         journal_path=os.path.join(tempfile.mkdtemp(prefix="dfj-"), "j.json"),
                         seed=1, hourly_vol=0.0)


FILLER = [None]


def setup(cap="2.0"):
    os.environ["FOREX_AGENT_HOME"] = _tf.mkdtemp(prefix="shared-acct-home-")
    os.environ["PAPER_ACCOUNT_START"] = "100"
    os.environ.pop("PAPER_ACCOUNT_TRADE_SIZE_USD", None)
    global _pa
    _pa = _il.reload(_pa)
    _GF.install(_pa)
    G._RECOVERY_DONE = False
    G._ENTRY_BLOCKED = False
    if os.path.exists(G.LEDGER_PATH):
        os.remove(G.LEDGER_PATH)
    G.ensure_ledger()
    os.environ["AGT_EXECUTION_MODE"] = "jupiter_quote_sim"
    if cap is None:
        os.environ.pop("PAPER_ACCOUNT_MAX_PRICE_IMPACT_PCT", None)
    else:
        os.environ["PAPER_ACCOUNT_MAX_PRICE_IMPACT_PCT"] = cap
    FILLER[0] = new_filler()
    JUP.calls.clear()
    JUP.fail_sell_reason = None
    JUP.mult = 1.0
    JUP.bmult = 1.0
    JUP.sell_impact = 0.004
    G._demo_filler = lambda: FILLER[0]
    return ()


def demo_card(mint):
    opened, why, final = G.consider_candidate(_cand(mint=mint),
                                              time.time())
    return bool(opened), why


def prices(seq):
    it = iter(seq)

    def fn(chain, mint, spot_index=None):
        try:
            return next(it)
        except StopIteration:
            return seq[-1]
    return fn


def PA_cash():
    return _il.import_module(
        "daemon.launch_scanner.paper_account").snapshot()["cash"]


# ---------------- no-route exit quote: emergency exit ----------------
ps = setup()
ok, why = demo_card("LQ1pump")
check("no-route: entry opens (%s)" % why, ok is True)
pos = G.open_positions()["LQ1pump"]
entry = pos["entry_price"]
JUP.mult = 2.0
JUP.fail_sell_reason = "no_route"
cb = PA_cash()
G.poll_exits(price_fn=prices([entry * 2.0]))
p1 = G.open_positions().get("LQ1pump") or {}
check("no-route: leg A emergency-exits at the last real price",
      p1.get("legs", {}).get("a", {}).get("done")
      and (p1["legs"]["a"].get("exit_reason")
           == "liquidity_exit_no_route")
      and abs(p1["legs"]["a"].get("exit_price", 0) - entry * 2.0)
      < 0.05 * entry * 2.0)
check("no-route: leg priced as a stale estimate, not a current fill",
      p1["legs"]["a"].get("exit_price_kind")
      == "stale_price_estimate")
check("no-route: position still open (legs B/C unsold), cash moved once",
      "LQ1pump" in G.open_positions()
      and not p1["legs"]["b"]["done"]
      and PA_cash() > cb
      and p1.get("realized_usd", 0) > 0.1)
check("no-route: no pending_exit left behind (the leg sold)",
      "pending_exit" not in p1)
# Drive the rest of the ladder through the same dead quote: B at
# 3.05x, then C on the trail at 2.0x -- each emergency-exits, and
# the close records the liquidity signal timing.
JUP.mult = 3.05
G.poll_exits(price_fn=prices([entry * 3.05]))
p1 = G.open_positions().get("LQ1pump") or {}
check("no-route: leg B emergency-exits too",
      p1.get("legs", {}).get("b", {}).get("done")
      and p1["legs"]["b"].get("exit_reason")
      == "liquidity_exit_no_route")
JUP.mult = 2.0
closes = G.poll_exits(price_fn=prices([entry * 2.0]))
d = G._load()
rec = (d["closes"] or [{}])[-1]
check("no-route: ladder completes with every leg on the emergency reason",
      len(closes) == 1 and rec.get("closed_reason") == "ladder_complete"
      and all(((rec.get("legs") or {}).get(k) or {}).get("exit_reason")
              == "liquidity_exit_no_route" for k in ("a", "b", "c")))
check("no-route: close priced as a stale estimate",
      rec.get("exit_price_kind") == "stale_price_estimate")
et = rec.get("exit_timing") or {}
check("no-route: exit_timing records the liquidity signal",
      et.get("signal_kind") == "liquidity_quote"
      and et.get("time_to_recognize_s") is not None
      and et.get("time_to_recognize_s") >= 0
      and et.get("time_to_exit_s") is not None
      and et.get("time_to_exit_s") >= 0)
JUP.fail_sell_reason = None
JUP.mult = 1.0

# ---------------- over-cap impact exit quote: emergency exit ----------------
ps = setup()
ok, why = demo_card("LQ2pump")
check("over-cap: entry opens (%s)" % why, ok is True)
pos = G.open_positions()["LQ2pump"]
entry = pos["entry_price"]
JUP.mult = 2.0
JUP.sell_impact = 0.03   # 3.0% vs the 2.0% cap: buy (0.4%) is fine
G.poll_exits(price_fn=prices([entry * 2.0]))
p2 = G.open_positions().get("LQ2pump") or {}
check("over-cap: leg A emergency-exits at the last real price",
      p2.get("legs", {}).get("a", {}).get("done")
      and p2["legs"]["a"].get("exit_reason")
      == "liquidity_exit_impact_over_cap"
      and abs(p2["legs"]["a"].get("exit_price", 0) - entry * 2.0)
      < 0.05 * entry * 2.0)
check("over-cap: leg priced as a stale estimate",
      p2["legs"]["a"].get("exit_price_kind")
      == "stale_price_estimate")
r1 = p2.get("realized_usd", 0)
JUP.sell_impact = 0.004
G.poll_exits(price_fn=prices([entry * 2.0]))
p2 = G.open_positions().get("LQ2pump") or {}
check("over-cap: healthy re-poll sells nothing twice",
      abs(p2.get("realized_usd", 0) - r1) < 1e-9
      and p2["legs"]["a"]["done"])
JUP.mult = 1.0

# ---------------- healthy quote: nothing changes ----------------
ps = setup()
ok, why = demo_card("LQ3pump")
check("healthy: entry opens (%s)" % why, ok is True)
pos = G.open_positions()["LQ3pump"]
entry = pos["entry_price"]
JUP.mult = 2.0
G.poll_exits(price_fn=prices([entry * 2.0]))
p3 = G.open_positions().get("LQ3pump") or {}
check("healthy: leg A sells through the sim with its ladder reason",
      p3.get("legs", {}).get("a", {}).get("done")
      and p3["legs"]["a"].get("exit_reason") == "leg_a_2x")
jr = FILLER[0].get_fill("grad:exit:LQ3pump:a:%s" % pos["pa_pos_id"])
check("healthy: the sim fill is journaled (no emergency path taken)",
      bool(jr) and jr.get("status") == "filled")
JUP.mult = 0.05
for _ in range(6):
    G.poll_exits(price_fn=prices([entry * 0.05]))
check("healthy: position fully closes", "LQ3pump" not in G.open_positions())
rec = (G._load()["closes"] or [{}])[-1]
et = rec.get("exit_timing") or {}
check("healthy: close records time_to_exit with no liquidity signal",
      et.get("signal_kind") is None
      and et.get("time_to_exit_s") is not None
      and et.get("time_to_exit_s") >= 0)
JUP.mult = 1.0
os.environ.pop("AGT_EXECUTION_MODE", None)

print()
if fails:
    print("FAILURES: %d" % len(fails))
    for f in fails:
        print(" - " + f)
    sys.exit(1)
print("ALL LIQUIDITY-EXIT TESTS PASSED")
