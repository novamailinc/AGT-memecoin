#!/usr/bin/env python3
"""Tests for the Batch 4 wiring: paper_account.start_balance() reads
the owner-approved demo_starting_balance_usd (Phase 3 Wave 2 Batch 4).

Proves the resolution order documented on start_balance():
  1. explicit PAPER_ACCOUNT_START env override wins when valid
     (tests/tuning); an invalid env value warns and falls through
     instead of masking the owner value;
  2. the owner-approved demo_starting_balance_usd in
     daemon/owner_config (set by Zenas 2026-11-28, $10 simulated);
  3. DEFAULT_START (10.00) when the owner value is unset.

An unset owner value does NOT refuse fail-closed (a starting
balance is initial simulated capital, not a safety limit); an
invalid owner value (negative, zero, non-numeric, non-finite)
warns and falls back to the documented default, never a silently
invented number. A fresh account ledger records the wired value;
an existing ledger keeps its recorded start_balance untouched
when the owner value later changes. trade_amount_usd is a
separate key and is never touched by this wiring.

Run: python3 tests/test_paper_account_start_balance.py
"""
import importlib
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import tests._guard_fixture as _gf  # noqa: E402
_gf.block_network()  # no network in tests

from daemon import owner_config  # noqa: E402

FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def fresh(home, env_start=None):
    """Reload the paper-account module against a fresh scratch home."""
    os.environ["FOREX_AGENT_HOME"] = home
    if env_start is None:
        os.environ.pop("PAPER_ACCOUNT_START", None)
    else:
        os.environ["PAPER_ACCOUNT_START"] = str(env_start)
    import daemon.launch_scanner.paper_account as pa
    pa = importlib.reload(pa)
    return _gf.install(pa)


def set_owner(home, key, value):
    """Set one owner value in HOME's own file (FOREX_AGENT_HOME must
    point at that home first, or set_value would write the real
    operator home)."""
    os.environ["FOREX_AGENT_HOME"] = home
    return owner_config.set_value(key, value)


def write_owner_raw(home, data):
    """Write owner_config.json directly, bypassing validation, to
    simulate a hand-edited file (the only way an invalid value can
    be present: set_value() refuses it)."""
    os.makedirs(home, exist_ok=True)
    with open(os.path.join(home, "owner_config.json"), "w") as fh:
        json.dump(data, fh)


def journal_events(home):
    p = os.path.join(home, "paper_account", "events.jsonl")
    if not os.path.exists(p):
        return []
    out = []
    with open(p) as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


# ---- 1. owner value is read when set, no env override --------------
home1 = tempfile.mkdtemp(prefix="pa-start-owner-")
set_owner(home1, "demo_starting_balance_usd", "25")
pa1 = fresh(home1)
check("owner value 25.0 is read when set and no env override is present",
      pa1.start_balance() == 25.0)

# ---- 2. env override still wins ------------------------------------
pa1e = fresh(home1, env_start="100")
check("explicit PAPER_ACCOUNT_START env override still wins over owner",
      pa1e.start_balance() == 100.0)

# ---- 3. unset owner value falls back to DEFAULT_START --------------
home2 = tempfile.mkdtemp(prefix="pa-start-unset-")
pa2 = fresh(home2)
check("unset owner value falls back to DEFAULT_START 10.00, not a refusal",
      pa2.start_balance() == 10.00
      and pa2.DEFAULT_START == 10.00)

# ---- 4. invalid owner values fall back, never invent a number ------
for bad in (-5, 0, "abc"):
    homeb = tempfile.mkdtemp(prefix="pa-start-bad-")
    write_owner_raw(homeb, {"demo_starting_balance_usd": bad})
    pab = fresh(homeb)
    check("invalid owner value %r falls back to DEFAULT_START 10.00"
          % (bad,), pab.start_balance() == 10.00)
home_inf = tempfile.mkdtemp(prefix="pa-start-inf-")
write_owner_raw(home_inf, {"demo_starting_balance_usd": float("inf")})
pa_inf = fresh(home_inf)
check("non-finite owner value (inf) falls back to DEFAULT_START 10.00",
      pa_inf.start_balance() == 10.00)

# ---- 5. invalid env falls through to the owner value ---------------
home3 = tempfile.mkdtemp(prefix="pa-start-badenv-")
set_owner(home3, "demo_starting_balance_usd", "25")
pa3 = fresh(home3, env_start="not-a-number")
check("invalid env value warns and falls through to the owner value",
      pa3.start_balance() == 25.0)

# ---- 6. fresh ledger records the wired value -----------------------
# Re-fresh with no env override: the section 2 override (100) must
# not leak into the ledger created here.
pa1 = fresh(home1)
snap = pa1.snapshot()
check("fresh account ledger records the wired owner value 25.0",
      snap is not None and snap["start_balance"] == 25.0
      and snap["cash"] == 25.0 and snap["cash_spendable"] == 25.0
      and snap["book_value"] == 25.0)
creates = [e for e in journal_events(home1)
           if e.get("event") == "create"]
check("create journal event records the wired start_balance 25.0",
      len(creates) == 1 and creates[0].get("start_balance") == 25.0)

# ---- 7. existing ledgers keep their recorded start_balance ---------
# Change the owner value after the ledger exists, reload the module,
# and confirm the stored book does not move.
set_owner(home1, "demo_starting_balance_usd", "40")
pa1b = fresh(home1)
snap1b = pa1b.snapshot()
check("existing ledger keeps start_balance 25.0 after owner value "
      "changes to 40.0",
      snap1b is not None and snap1b["start_balance"] == 25.0
      and snap1b["cash"] == 25.0)
check("start_balance() now reports the new owner value 40.0 for "
      "FUTURE fresh accounts only",
      pa1b.start_balance() == 40.0)
os.unlink(os.path.join(home1, "owner_config.json"))
pa1c = fresh(home1)
snap1c = pa1c.snapshot()
check("existing ledger keeps start_balance 25.0 after owner value "
      "is unset again",
      snap1c is not None and snap1c["start_balance"] == 25.0
      and snap1c["cash"] == 25.0)

# ---- 8. trade_amount_usd is untouched by this wiring ---------------
home4 = tempfile.mkdtemp(prefix="pa-start-tradesize-")
set_owner(home4, "demo_starting_balance_usd", "25")
set_owner(home4, "trade_amount_usd", "7")
pa4 = fresh(home4)
check("trade_amount_usd stays a separate key: start 25.0, size 7.0",
      pa4.start_balance() == 25.0
      and pa4.configured_trade_size() == 7.0)

# ---- 9. owner_config description no longer claims inert ------------
check("KEY_SPEC no longer describes the balance as inert",
      "inert" not in owner_config.KEY_SPEC["demo_starting_balance_usd"][1])
check("demo_starting_balance_usd is NOT in the entry-gate "
      "ENFORCED_OWNER_KEYS (it is read at account creation, not by a gate)",
      "demo_starting_balance_usd" not in pa4.ENFORCED_OWNER_KEYS)

print()
if FAILS:
    print("FAILURES:", FAILS)
    sys.exit(1)
print("ALL PAPER ACCOUNT START BALANCE TESTS PASSED")
