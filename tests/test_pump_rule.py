#!/usr/bin/env python3
"""Pump rule tests (2026-12-02, owner order: any coin whose signal
shows a pump starting is entered immediately and sold on the first
pullback before it loses money).

Proves the pump rule in daemon/launch_scanner/grad.py, enabled
per-engine for the SELECT lane in grad_select.make_engine():
- a 10% pullback from the running peak closes the FULL position
  with reason pump_pullback;
- a winner that pumped then pulled back is banked in profit, and
  a later deeper fall cannot touch it (it is already closed);
- the -50% hard stop still fires first on a gap down (the
  backstop is unchanged);
- noise (a pullback under 10%) does not trigger it;
- the ladder legs still bank on a clean pump with no pullback,
  and the first pullback after them closes the rest via the pump
  rule, not the 30% leg-C trail;
- the trail tracks the RUNNING peak, not the entry price;
- the raw control lane (grad.py default, flag off) keeps the old
  exits: the same price path leaves the position open.

No network (every price is a fake price_fn), no live ledger
(temp ledgers only), no Helius. Plain script — run directly,
not via pytest.
"""
import os
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import sys
import tempfile
import time

REPO = _REPO_ROOT
sys.path.insert(0, os.path.join(REPO, "daemon", "launch_scanner"))
sys.path.insert(0, REPO)

from daemon.launch_scanner import grad_select as GS
from daemon.launch_scanner import grad as G

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


NOW = time.time()
ENTRY = 0.001  # fake entry price; multiples are what matter


class _FakeKS:
    def __init__(self):
        self.recorded = []

    def record_trade(self, lane, pnl, ts=None):
        self.recorded.append(pnl)

    def check_lane(self, lane):
        return {"lane": lane}

    def is_halted(self, lane):
        return False

    def gate(self, lane):
        return not self.is_halted(lane)

    def halt_lane(self, lane, reason=""):
        return {"lane": lane, "action": "HALTED"}


def _grad_position(mint, entry_ts):
    return {"mint": mint, "symbol": "TKN", "chain": "solana",
            "source": "graduation", "entry_price": ENTRY,
            "entry_ts": entry_ts, "peak_price": ENTRY,
            "tokens": 25000.0, "realized_usd": 0.0,
            "legs": {"a": {"done": False, "frac": 0.50,
                           "target": 2.0, "exit_price": 0,
                           "realized_usd": 0, "exit_reason": ""},
                     "b": {"done": False, "frac": 0.25,
                           "target": 3.0, "exit_price": 0,
                           "realized_usd": 0, "exit_reason": ""},
                     "c": {"done": False, "frac": 0.25,
                           "peak": ENTRY,
                           "trail": 0.30, "exit_price": 0,
                           "realized_usd": 0, "exit_reason": ""}},
            "entry_snapshot": {"liquidity": 15000.0},
            "entry_features": {}}


def _open_position(eng, mint):
    tmp = tempfile.mkdtemp(prefix="pump-rule-")
    eng.LEDGER_PATH = os.path.join(tmp, "ledger.json")
    eng._ks = _FakeKS()
    eng._jup = None
    eng._reserves = None
    eng._lessons = None
    eng.ensure_ledger()
    with eng._ledger_lock():
        d = eng._read()
        d["positions"][mint] = _grad_position(mint, time.time() - 60)
        eng._write(d)
    return tmp


def _poll(eng, mult):
    return eng.poll_exits(lambda c, m, s: mult * ENTRY)


def _closes(eng):
    return eng._read().get("closes") or []


def _open(eng, mint):
    return eng._read()["positions"].get(mint)


# ---------------- the flag itself ----------------
check("grad.py default: pump trail OFF (control lane untouched)",
      G.PUMP_TRAIL_ENABLED is False)
check("pump trail value is 10 percent",
      abs(G.PUMP_TRAIL_PCT - 0.10) < 1e-9)
check("pump trail reason is pump_pullback",
      G.PUMP_TRAIL_REASON == "pump_pullback")
_sel_eng = GS.make_engine()
check("SELECT engine: pump trail ON",
      _sel_eng.PUMP_TRAIL_ENABLED is True)

# ---------------- 1. first pullback closes it all ----------------
eng = GS.make_engine()
mint = "PUMP1pullback11111111111111111111111111pump"
_open_position(eng, mint)
c = _poll(eng, 1.40)  # pump to 1.40x: new peak, no exit
check("pump: rise to 1.40x does not exit", c == []
      and _open(eng, mint) is not None)
c = _poll(eng, 1.26)  # 10% below the 1.40x peak: first pullback
check("pump: 10% pullback closes the full position",
      len(c) == 1 and _open(eng, mint) is None)
rec = _closes(eng)[-1] if _closes(eng) else {}
check("pump: close reason is pump_pullback",
      rec.get("closed_reason") == "pump_pullback")
check("pump: the pullback close banks a profit",
      rec.get("realized_usd", 0) > 0
      and rec.get("pnl_usd", 0) > 0)

# ---------------- 2. winner not held into a loss ----------------
eng = GS.make_engine()
mint = "PUMP2winner1111111111111111111111111111pump"
_open_position(eng, mint)
_poll(eng, 1.40)
c = _poll(eng, 1.26)  # banked at +26%
# realized_mult is proceeds/notional (1.26x quote, less the
# engine's 0.5% simulated-fill haircut), pnl is the profit.
check("winner: pullback banks at about +26 percent",
      len(c) == 1 and 1.20 < c[0].get("realized_mult", 0) < 1.26
      and c[0].get("pnl_usd", 0) > 0)
c2 = _poll(eng, 0.90)  # the coin then falls below entry
check("winner: already closed, the later fall cannot touch it",
      c2 == [] and len(_closes(eng)) == 1)
_exit_px = ((_closes(eng)[-1].get("legs") or {}).get("a", {}).get(
    "exit_price", 0))
check("winner: exit price is the pullback print (within the "
      "engine's 0.5% simulated-fill haircut), not the low",
      0.99 * 1.26 * ENTRY <= _exit_px <= 1.26 * ENTRY
      and _exit_px > 0.90 * ENTRY)

# ---------------- 3. hard stop still works ----------------
eng = GS.make_engine()
mint = "PUMP3hardstop11111111111111111111111111pump"
_open_position(eng, mint)
c = _poll(eng, 0.49)  # straight gap to -51%: hard stop, not pump
check("hard stop: gap to 0.49x closes the position",
      len(c) == 1 and _open(eng, mint) is None)
rec = _closes(eng)[-1] if _closes(eng) else {}
check("hard stop: reason is hard_stop_-50pct (checked first)",
      rec.get("closed_reason") == "hard_stop_-50pct")

# ---------------- 4. noise does not trigger ----------------
eng = GS.make_engine()
mint = "PUMP4noise111111111111111111111111111111pump"
_open_position(eng, mint)
c = _poll(eng, 0.95)
check("noise: 5 percent dip does not exit",
      c == [] and _open(eng, mint) is not None)
c = _poll(eng, 0.91)
check("noise: 9 percent dip does not exit",
      c == [] and _open(eng, mint) is not None)
c = _poll(eng, 0.90)
check("noise: exactly 10 percent down exits",
      len(c) == 1 and _open(eng, mint) is None
      and _closes(eng)[-1].get("closed_reason") == "pump_pullback")

# ---------------- 5. ladder legs still bank ----------------
eng = GS.make_engine()
mint = "PUMP5ladder1111111111111111111111111111pump"
_open_position(eng, mint)
c = _poll(eng, 2.0)  # clean pump to 2x, no pullback on the way
pos = _open(eng, mint)
check("ladder: leg A banks 50 percent at 2x",
      c == [] and pos is not None
      and pos["legs"]["a"]["done"] is True)
c = _poll(eng, 3.0)  # clean pump to 3x
pos = _open(eng, mint)
check("ladder: leg B banks 25 percent at 3x",
      c == [] and pos is not None
      and pos["legs"]["b"]["done"] is True)
c = _poll(eng, 2.70)  # 10% below the 3.0x peak: pump rule fires
check("ladder: first pullback after the legs closes the rest "
      "via pump_pullback, not the 30 percent leg-C trail",
      len(c) == 1 and _open(eng, mint) is None
      and _closes(eng)[-1].get("closed_reason") == "pump_pullback")

# ---------------- 6. trail tracks the running peak ----------------
eng = GS.make_engine()
mint = "PUMP6peak1111111111111111111111111111111pump"
_open_position(eng, mint)
_poll(eng, 1.40)
_poll(eng, 1.50)  # new peak 1.50x
c = _poll(eng, 1.36)  # 9.3% below the 1.50x peak: not a pullback yet
check("peak: 1.36x is above the 10 percent line from 1.50x",
      c == [] and _open(eng, mint) is not None)
c = _poll(eng, 1.35)  # exactly 10% below the 1.50x peak
check("peak: 1.35x is the 10 percent line from 1.50x, exits",
      len(c) == 1 and _open(eng, mint) is None
      and _closes(eng)[-1].get("closed_reason") == "pump_pullback")

# ---------------- 7. control lane unchanged ----------------
mint = "PUMP7control11111111111111111111111111pump"
tmp = tempfile.mkdtemp(prefix="pump-control-")
G.LEDGER_PATH = os.path.join(tmp, "ledger.json")
G._ks = _FakeKS()
G._jup = None
G._reserves = None
G._lessons = None
G.ensure_ledger()
with G._ledger_lock():
    d = G._read()
    d["positions"][mint] = _grad_position(mint, time.time() - 60)
    G._write(d)
c = G.poll_exits(lambda cc, m, s: 1.40 * ENTRY)
c = G.poll_exits(lambda cc, m, s: 1.26 * ENTRY)
check("control: same price path leaves the position open "
      "(pump rule off for the raw lane)",
      c == [] and G._read()["positions"].get(mint) is not None)

print()
print("%d failures" % len(fails))
sys.exit(1 if fails else 0)
