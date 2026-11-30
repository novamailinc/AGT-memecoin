#!/usr/bin/env python3
"""Stage A evidence: the Live10 $10 demo funding model cannot fund a trade.

The Live10 mirror splits $10 across four lanes at $2.50 each
(SHARE_START) but only mirrors a close while the lane balance holds
at least $10.00 (MIN_BALANCE, the next $10 stake). A fresh ledger
therefore starts with all four lanes unfunded, and unfunded closes
contribute $0, so balances never move: the account is deadlocked
from creation. This script proves it by running the real mirror code
(new_ledger + apply_close) against a fresh ledger in a temp home and
mirroring five winning paper closes.

Usage: python3 scripts/stage_a/live10_funding_proof.py
Exits 0 only when the deadlock is demonstrated (every close
unfunded, every balance still $2.50, zero funded closes).
"""

import importlib.machinery
import importlib.util
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
MERGED = os.path.dirname(os.path.dirname(HERE))


def _load_mirror():
    path = os.path.join(MERGED, "scripts", "live10-demo-mirror")
    loader = importlib.machinery.SourceFileLoader("live10_demo_mirror", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def main():
    tmp = tempfile.mkdtemp(prefix="stage_a_live10_proof_")
    os.environ["FOREX_AGENT_HOME"] = tmp
    mirror = _load_mirror()
    led = mirror.new_ledger()
    print("fresh ledger lanes:")
    for lane, st in sorted(led["lanes"].items()):
        print("  %-16s start=%s balance=%s" % (
            lane, st.get("start"), st.get("balance")))
    print("SHARE_START=%s MIN_BALANCE=%s STAKE=%s"
          % (mirror.SHARE_START, mirror.MIN_BALANCE, mirror.STAKE))
    for i in range(5):
        close = {"mint": "MINT%d" % i, "symbol": "WIN%d" % i,
                 "close_ts": 1796000000.0 + i, "pnl_usd": 100.0,
                 "entry_notional_usd": 25.0, "closed_reason": "tp"}
        entry = mirror.apply_close(led, "grad_select", close)
        print("close %d: paper_pnl=+$100.00 scaled_pnl=%s funded=%s "
              "contributed=%s balance_after=%s"
              % (i, entry["scaled_pnl"], entry["funded"],
                 entry["contributed"], entry["balance_after"]))
    lane = led["lanes"]["grad_select"]
    print("final grad_select balance=%s funded_closes=%s closes=%s net=%s"
          % (lane.get("balance"), lane.get("funded_closes"),
             lane.get("closes"), lane.get("net")))
    deadlocked = (
        all(float(st.get("balance") or 0) == mirror.SHARE_START
            for st in led["lanes"].values())
        and int(led["combined"].get("closes") or 0) == 0
        and int(led["combined"].get("net") or 0) == 0)
    print("DEADLOCK DEMONSTRATED: %s" % deadlocked)
    return 0 if deadlocked else 1


if __name__ == "__main__":
    sys.exit(main())
