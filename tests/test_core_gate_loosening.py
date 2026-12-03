#!/usr/bin/env python3
"""Core gate loosening tests (2026-12-02, owner order: loosen it
to the core).

Proves the Dec 2 2026 loosening of grad_select.py: the four
evidence filters (serial deployer, copycat ticker, curve stats,
fast curve) and the canonical fallback no longer reject. Each
former reject now passes the filter with its measured value
journaled as a flag, and the candidate reaches the conviction
gate (which still decides: block, review, or pass) and Rule A.
What still rejects, unchanged: a proven noncanonical pool, a
slow entry under Rule A, and any check that errors or times out
(the pipeline still refuses with the check's unavailable_reason,
so error fail-closed survives the loosening).

No network. Plain script — run directly, not via pytest.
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
from tests.fixture_guarantee import admit_in_script_process, fixture_proof  # noqa: E402
admit_in_script_process(GS)
from daemon.launch_scanner import saturation as S

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


NOW = time.time()
MINT_OK = "LooseMintOK111111111111111111111111111111pump"
MINT_SER = "LooseMintSer1111111111111111111111111111pump"
MINT_COPY = "LooseMintCopy1111111111111111111111111111pump"
MINT_SLOW = "LooseMintSlow1111111111111111111111111111pump"
MINT_MANY = "LooseMintMany1111111111111111111111111111pump"
MINT_NC = "LooseMintNC111111111111111111111111111111pump"
MINT_UNK = "LooseMintUnk11111111111111111111111111111pump"
TRADER_OK = "LooseTraderOK11111111111111111111111111111"
TRADER_SER = "LooseTraderSer1111111111111111111111111111"

# ---------------- engine + stubbed data sources ----------------
eng = GS.make_engine()
_tmp = tempfile.mkdtemp(prefix="loosening-ledger-")
eng.LEDGER_PATH = os.path.join(_tmp, "grad_select_ledger.json")
eng.ensure_ledger()

GS._index_refresh = lambda now: None
GS._INDEX["available"] = True
GS._INDEX["coverage_start"] = NOW - 90000
GS._INDEX["event_ts"] = [NOW - 86400 + i * 300 for i in range(289)]
_AUTH_HIST = {}
GS._AUTHORITATIVE_LAUNCHES_24H = lambda creator, now: \
    fixture_proof(GS, creator, _AUTH_HIST.get(creator, 0), now)


def _birth(mint, trader, ts, curve="LooseCurve111"):
    GS._INDEX["by_mint"][mint] = {
        "trader": trader, "ts": ts, "bonding_curve": curve}


_birth(MINT_OK, TRADER_OK, NOW - 600)
GS._INDEX["by_trader"][TRADER_OK] = [NOW - 600]
_AUTH_HIST[TRADER_OK] = 1
_birth(MINT_SER, TRADER_SER, NOW - 300)
GS._INDEX["by_trader"][TRADER_SER] = [NOW - 3600, NOW - 3500, NOW - 300]
_birth(MINT_COPY, "LooseTraderCopy1111111111111111111111111",
       NOW - 900)
_birth(MINT_SLOW, "LooseTraderSlow1111111111111111111111111",
       NOW - 7200)
_birth(MINT_MANY, "LooseTraderMany1111111111111111111111111",
       NOW - 400)
_birth(MINT_NC, "LooseTraderNC11111111111111111111111111111",
       NOW - 300)
GS._INDEX["by_mig"][MINT_NC] = {"pool": "RealPool", "ts": NOW - 60}

_CURVE = {
    MINT_OK: {"trades": 80, "created_ts": NOW - 600,
              "oldest_sig": "sig-ok", "capped": False,
              "exhausted": True},
    MINT_SER: {"trades": 90, "created_ts": NOW - 300,
               "oldest_sig": "sig-ser", "capped": False,
               "exhausted": True},
    MINT_COPY: {"trades": 70, "created_ts": NOW - 900,
                "oldest_sig": "sig-copy", "capped": False,
                "exhausted": True},
    MINT_SLOW: {"trades": 50, "created_ts": NOW - 7200,
                "oldest_sig": "sig-slow", "capped": False,
                "exhausted": True},
    MINT_MANY: {"trades": 900, "created_ts": None,
                "oldest_sig": None, "capped": True,
                "exhausted": False},
    MINT_NC: {"trades": 60, "created_ts": NOW - 300,
              "oldest_sig": "sig-nc", "capped": False,
              "exhausted": True},
    MINT_UNK: {"trades": None, "created_ts": None,
               "oldest_sig": None, "capped": False,
               "exhausted": False},
}


def _fake_curve_stats(addr):
    return _CURVE[_fake_curve_stats.mint]


GS._curve_stats = _fake_curve_stats
GS._creator_from_oldest_tx = lambda sig: None
# Chain fallback stubbed to fail closed so this suite stays
# offline: an unresolvable migration is the unknown_canonical
# flag case, and a pool absent from the migration tx is the
# noncanonical_pool reject case (covered by the recorder hit
# below, which needs no chain call at all).
GS._canonical_pool_from_chain = \
    lambda curve_addr, pool, created_ts: None


class _FakeSat:
    def __init__(self, launches):
        self.launches = launches
        self.updated = NOW

    def _refresh_if_stale(self):
        return {"updated": self.updated, "wm_ts": NOW * 1000,
                "launches": dict(self.launches)}

    def _norm(self, s):
        return str(s or "").strip().upper().lstrip("$").strip()

    def rolling_count(self, state, symbol, window_s=86400, now_s=None):
        return S.rolling_count(state, symbol, window_s, now_s)


_SAT = _FakeSat({})
GS._saturation = _SAT


def _stream_cand(mint, symbol):
    return {"mint": mint, "symbol": symbol, "created_ts": NOW,
            "dex": "pumpswap", "pool_address": "PoolX",
            "migration_sig": "", "reserve_usd": 0.0, "fdv_usd": 0.0,
            "source": "pumpportal-migration"}


def _eval(mint, symbol):
    _fake_curve_stats.mint = mint
    return GS.evaluate_candidate(eng, _stream_cand(mint, symbol), NOW)


# ---------------- the loosened filters ----------------
# Serial deployer: the filter no longer rejects. The flag is
# journaled and the candidate reaches conviction, which blocks
# this fixture, so the verdict is still a reject, but the reason
# is conviction_block, never serial_deployer.
v = _eval(MINT_SER, "SERONE")
check("loosen: serial deployer flagged, filter does not reject",
      v["verdict"] == "reject" and v["reason"] == "conviction_block"
      and v["values"].get("serial_deployer_flag") == "serial_deployer"
      and v["values"].get("deployer_launches_24h") >= 3)

# Copycat ticker: same shape, the flag is journaled and the
# candidate reaches conviction, which blocks this fixture.
_SAT.launches = {"COPYCAT": [int(NOW * 1000) - 100000,
                             int(NOW * 1000) - 200000,
                             int(NOW * 1000) - 300000,
                             int(NOW * 1000) - 400000]}
v = _eval(MINT_COPY, "CopyCat")
check("loosen: copycat ticker flagged, filter does not reject",
      v["verdict"] == "reject" and v["reason"] == "conviction_block"
      and v["values"].get("copycat_flag") == "copycat_ticker"
      and v["values"].get("ticker_others_24h") == 3)
_SAT.launches = {}

# Slow curve: flagged, conviction reviews the weak fixture
# instead of passing it; the filter itself never rejects.
v = _eval(MINT_SLOW, "SLOWONE")
check("loosen: slow curve flagged, filter does not reject",
      v["verdict"] == "review" and v["reason"] == "conviction_review"
      and v["values"].get("curve_flag") == "slow_curve"
      and abs(v["values"].get("ttg_s", -1) - 7200) < 2)

# Many-trades curve: flagged, conviction reviews the weak
# fixture; the filter itself never rejects.
v = _eval(MINT_MANY, "MANYONE")
check("loosen: many-trades curve flagged, filter does not reject",
      v["verdict"] == "review" and v["reason"] == "conviction_review"
      and v["values"].get("curve_flag") == "many_trades_curve"
      and v["values"].get("curve_trades") == 900)

# Unmeasurable curve: both unknowns journaled as flags and the
# candidate passes outright.
v = _eval(MINT_UNK, "UNKONE")
check("loosen: unmeasurable curve flagged, PASSES",
      v["verdict"] == "pass"
      and v["values"].get("serial_deployer_flag") == "unknown_serial"
      and v["values"].get("curve_flag") == "unknown_curve")

# Unresolvable migration (backfill, fresh age so Rule A passes):
# flagged unknown_canonical and passes the canonical filter.
gt_unk = {"mint": MINT_UNK, "symbol": "UNKONE", "created_ts": NOW,
          "dex": "pumpswap", "pool_address": "AnyPool",
          "reserve_usd": 8000.0, "fdv_usd": 70000.0,
          "source": "geckoterminal-backfill"}
_fake_curve_stats.mint = MINT_UNK
v = GS.evaluate_candidate(eng, gt_unk, NOW)
check("loosen: unknown canonical flagged, filter does not reject",
      v["reason"] != "unknown_canonical"
      and v["values"].get("canonical_flag") == "unknown_canonical"
      and v["values"].get("canonical_basis") == "chain_unresolvable")

# ---------------- what still rejects ----------------
# A proven noncanonical pool still rejects.
gt_nc = {"mint": MINT_NC, "symbol": "NCONE", "created_ts": NOW,
         "dex": "pumpswap", "pool_address": "FakePool",
         "reserve_usd": 8000.0, "fdv_usd": 70000.0,
         "source": "geckoterminal-backfill"}
_fake_curve_stats.mint = MINT_NC
v = GS.evaluate_candidate(eng, gt_nc, NOW)
check("kept: backfill pool != migration pool still REJECTS noncanonical",
      v["verdict"] == "reject" and v["reason"] == "noncanonical_pool")

# Rule A: an entry 121s after graduation still rejects.
_fake_curve_stats.mint = MINT_OK
c_old = _stream_cand(MINT_OK, "OKONE")
c_old["created_ts"] = NOW - 121
v = GS.evaluate_candidate(eng, c_old, NOW)
check("kept: Rule A entry at 121s still REJECTS slow_entry",
      v["verdict"] == "reject" and v["reason"] == "slow_entry")

# A check that errors still refuses fail-closed through the
# pipeline with the check's unavailable_reason.
_prev_curve_stats = GS._curve_stats


def _raising_curve_stats(addr):
    raise RuntimeError("curve source down")


GS._curve_stats = _raising_curve_stats
_fake_curve_stats.mint = MINT_OK
v = GS.evaluate_candidate(eng, _stream_cand(MINT_OK, "OKONE"), NOW)
check("kept: a failing curve check still refuses fail-closed",
      v["verdict"] == "reject" and v["reason"] == "unknown_curve")
GS._curve_stats = _prev_curve_stats

# Clean fast graduation still passes with no flags set.
v = _eval(MINT_OK, "OKONE")
check("loosen: clean fast graduation PASSES with no flags",
      v["verdict"] == "pass"
      and "serial_deployer_flag" not in v["values"]
      and "copycat_flag" not in v["values"]
      and "curve_flag" not in v["values"]
      and "canonical_flag" not in v["values"])

print("\n%d failures" % len(fails))
sys.exit(1 if fails else 0)
