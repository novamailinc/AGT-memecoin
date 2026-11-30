"""Nov 28 entry-price fix tests: re-quote at entry, refusal without a
live quote, and auto-exclusion of deviating closes from qualification.

All tests are offline and deterministic: no network, no keys. The
re-quote producer is tested with injected fake fetchers; the entry
path is driven in-process with the same stub harness as
tests/test_grad_demo_exec.py (patched safety/veto/killswitch/quote,
guard-fixture paper account, temp homes). The demo-mode entry test
reuses that file's FakeJup filler so the gate is proven on the path
the Stage B demo actually executes (grad-select-trader -> grad_select
-> grad._consider_candidate -> demo fill).
"""
import importlib
import os
import sys
import tempfile
import time
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "daemon", "launch_scanner"))
sys.path.insert(0, REPO_ROOT)

import pytest

from daemon.launch_scanner import entry_requote as ER
from daemon.launch_scanner import grad as G
from daemon.launch_scanner import killswitch as KS

import tests._guard_fixture as _GF

PRICE = 0.00007
NOW = 1796040000.0


# ---------------------------------------------------------------------
# Producer unit tests (no grad import needed beyond the module itself)
# ---------------------------------------------------------------------

def _jup_ok(mints, now=None):
    now = NOW if now is None else now
    return {m: (PRICE, now - 2.0) for m in mints}


def _jup_stale(mints, now=None):
    now = NOW if now is None else now
    return {m: (PRICE, now - 120.0) for m in mints}


def _jup_empty(mints, now=None):
    return {}


def _jup_raises(mints, now=None):
    raise OSError("network blocked in tests")


def _tape_fresh(mint):
    return {"price_usd": PRICE, "source_asof": NOW - 1.0,
            "received_at": NOW - 1.0, "tape_source": "dexscreener"}


def _tape_stale(mint):
    return {"price_usd": PRICE, "source_asof": NOW - 300.0,
            "received_at": NOW - 300.0, "tape_source": "dexscreener"}


def _tape_none(mint):
    return None


def test_requote_accepts_fresh_quote_reread():
    """A fresh quote_price re-read is a live quote (second source):
    Jupiter down, tape unpriced, quote_fn returns a price."""
    rec, why = ER.requote(
        "MINT1", now=NOW,
        jupiter_fn=lambda m: (_ for _ in ()).throw(
            RuntimeError("no network")),
        tape_fn=lambda m: None,
        quote_fn=lambda m: 0.00007)
    assert rec is not None and rec["price_usd"] == 0.00007
    assert rec["source"] == "quote_price_reread"
    assert rec["age_s"] == 0.0


def test_requote_quote_fn_failure_falls_through_to_tape():
    """A raising quote_fn is no quote from that source, never a
    price: the tape still serves."""
    rec, why = ER.requote(
        "MINT1", now=NOW,
        jupiter_fn=lambda m: (_ for _ in ()).throw(
            RuntimeError("no network")),
        tape_fn=_tape_fresh,
        quote_fn=lambda m: (_ for _ in ()).throw(
            RuntimeError("quote down")))
    assert rec is not None and rec["price_usd"] == PRICE
    assert rec["source"] == "dexscreener"  # the tape row's own source


def test_requote_accepts_fresh_jupiter_price():
    rec, why = ER.requote("MINT1", now=NOW, jupiter_fn=_jup_ok,
                          tape_fn=_tape_fresh)
    assert why == ""
    assert rec["price_usd"] == PRICE
    assert rec["source"] == "jupiter_price_v3"
    assert rec["age_s"] == pytest.approx(2.0)
    assert rec["fetched_at"] == NOW - 2.0


def test_requote_rejects_stale_jupiter_price():
    rec, why = ER.requote("MINT1", now=NOW, jupiter_fn=_jup_stale,
                          tape_fn=_tape_none)
    assert rec is None
    assert "30" in why


def test_requote_falls_back_to_fresh_tape():
    rec, why = ER.requote("MINT1", now=NOW, jupiter_fn=_jup_empty,
                          tape_fn=_tape_fresh)
    assert why == ""
    assert rec["price_usd"] == PRICE
    assert rec["source"] == "dexscreener"


def test_requote_refuses_when_no_live_quote():
    rec, why = ER.requote("MINT1", now=NOW, jupiter_fn=_jup_empty,
                          tape_fn=_tape_none)
    assert rec is None
    assert why


def test_requote_refuses_when_both_sources_stale():
    rec, why = ER.requote("MINT1", now=NOW, jupiter_fn=_jup_stale,
                          tape_fn=_tape_stale)
    assert rec is None


def test_requote_never_raises_and_falls_back():
    rec, why = ER.requote("MINT1", now=NOW, jupiter_fn=_jup_raises,
                          tape_fn=_tape_fresh)
    assert rec is not None
    assert rec["source"] == "dexscreener"


def test_requote_rejects_future_dated_observation():
    def _jup_future(mints, now=None):
        return {m: (PRICE, NOW + 60.0) for m in mints}
    rec, why = ER.requote("MINT1", now=NOW, jupiter_fn=_jup_future,
                          tape_fn=_tape_none)
    assert rec is None


def test_deviation_pct():
    assert ER.deviation_pct(1.25, 1.0) == pytest.approx(25.0)
    assert ER.deviation_pct(0.75, 1.0) == pytest.approx(25.0)
    assert ER.deviation_pct(1.0, 1.0) == pytest.approx(0.0)
    assert ER.deviation_pct(0, 1.0) is None
    assert ER.deviation_pct(1.0, 0) is None
    assert ER.deviation_pct(None, 1.0) is None
    assert ER.deviation_pct(1.0, None) is None


def test_constants_match_the_fix():
    assert ER.ENTRY_REQUOTE_MAX_AGE_S == 30.0
    assert ER.ENTRY_PRICE_EXCLUDE_PCT == 25.0


# ---------------------------------------------------------------------
# Exclusion predicate
# ---------------------------------------------------------------------

def _close(pnl, **kw):
    c = {"mint": "MINT", "pnl_usd": pnl, "notional_usd": 1.0,
         "frozen_verdict_notional_compatible": True,
         "entry_features": {}}
    c.update(kw)
    return c


def test_excluded_on_dq_deviation_status():
    c = _close(10.0, entry_features={
        "payload_verify": {"status": "dq_deviation",
                           "deviation_pct": 40.0,
                           "live_price": 1.4, "payload_price": 1.0}})
    assert ER.is_entry_price_excluded(c) is True


def test_excluded_on_recorded_deviation_over_25():
    c = _close(10.0, entry_features={
        "payload_verify": {"status": "ok", "deviation_pct": 40.0,
                           "live_price": 1.4, "payload_price": 1.0}})
    assert ER.is_entry_price_excluded(c) is True


def test_excluded_on_requote_deviation_over_25():
    c = _close(10.0, entry_features={
        "requote": {"price_usd": 1.4, "deviation_pct": 40.0}})
    assert ER.is_entry_price_excluded(c) is True


def test_excluded_on_explicit_stamp():
    assert ER.is_entry_price_excluded(
        _close(10.0, entry_price_excluded=True)) is True


def test_not_excluded_at_exactly_25():
    c = _close(10.0, entry_features={
        "payload_verify": {"status": "ok", "deviation_pct": 25.0,
                           "live_price": 1.25, "payload_price": 1.0}})
    assert ER.is_entry_price_excluded(c) is False


def test_not_excluded_without_verify_data():
    assert ER.is_entry_price_excluded(_close(10.0)) is False


def test_not_excluded_on_dq_unverifiable():
    # Unknown price is not proven deviation.
    c = _close(10.0, entry_features={
        "payload_verify": {"status": "dq_unverifiable",
                           "deviation_pct": None,
                           "live_price": 0, "payload_price": 1.0}})
    assert ER.is_entry_price_excluded(c) is False


def test_not_excluded_on_garbage_input():
    assert ER.is_entry_price_excluded(None) is False
    assert ER.is_entry_price_excluded("not a close") is False
    assert ER.is_entry_price_excluded({}) is False


# ---------------------------------------------------------------------
# Verdict exclusion (in-process, fabricated ledger dicts)
# ---------------------------------------------------------------------

def _ledger(closes):
    return {"closes": list(closes), "verdict": None,
            "bankroll": 100.0}


def test_verdict_excludes_deviating_closes():
    # 100 qualifying closes lose 0.10 each; 5 deviating closes win
    # 100.00 each. Without the exclusion the phantom wins would
    # flip the verdict to SURVIVED; with it the lane halts.
    closes = [_close(-0.10) for _ in range(100)]
    closes += [_close(100.0, entry_features={
        "payload_verify": {"status": "dq_deviation",
                           "deviation_pct": 40.0,
                           "live_price": 1.4, "payload_price": 1.0}})
        for _ in range(5)]
    d = _ledger(closes)
    assert G._verdict_check(d) is True
    v = d["verdict"]
    assert v["n_closes"] == 105
    assert v["n_sample_closes"] == 100
    assert v["n_excluded_deviation"] == 5
    assert v["expectancy"] == pytest.approx(-0.10)
    assert v["action"].startswith("HALT")


def test_verdict_waits_for_100_qualifying_closes():
    closes = [_close(0.10) for _ in range(99)]
    closes += [_close(100.0, entry_features={
        "payload_verify": {"status": "dq_deviation",
                           "deviation_pct": 40.0,
                           "live_price": 1.4, "payload_price": 1.0}})
        for _ in range(5)]
    d = _ledger(closes)
    assert G._verdict_check(d) is False
    assert d.get("verdict") is None


def test_verdict_clean_sample_unchanged():
    closes = [_close(0.10) for _ in range(100)]
    d = _ledger(closes)
    assert G._verdict_check(d) is False
    v = d["verdict"]
    assert v["n_closes"] == 100
    assert v["n_sample_closes"] == 100
    assert v["n_excluded_deviation"] == 0
    assert v["expectancy"] == pytest.approx(0.10)
    assert v["action"].startswith("SURVIVED")


def test_verdict_never_re_evaluated():
    closes = [_close(0.10) for _ in range(100)]
    d = _ledger(closes)
    G._verdict_check(d)
    first = dict(d["verdict"])
    d["closes"] += [_close(-100.0) for _ in range(50)]
    assert G._verdict_check(d) is False
    assert d["verdict"] == first


# ---------------------------------------------------------------------
# Entry-path harness (mirrors tests/test_grad_demo_exec.py)
# ---------------------------------------------------------------------

class _FakeKS:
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


SAFETY_OK = {"passed": True, "unknown": False, "score": 7,
             "flags": [], "fails": [], "source": "rugcheck"}


def _tape_ok():
    now = time.time()
    return {"fetched_at": now, "received_at": now,
            "usd_liquidity": 8000.0, "usd_market_cap": 69000.0,
            "chg_m5": 3.0, "price_usd": PRICE,
            "tape_source": "dexscreener"}


def _cand(mint="AAA111pump", age_s=60.0, dex="pumpswap", **kw):
    c = {"mint": mint, "symbol": "TKN", "name": "TKN / SOL",
         "chain": "solana", "dex": dex,
         "created_ts": time.time() - age_s,
         "pool_address": "POOL1", "reserve_usd": 6000.0,
         "fdv_usd": 69000.0, "price_usd": PRICE,
         "source": "gecko-new-pool"}
    c.update(kw)
    return c


@pytest.fixture
def entry_harness(monkeypatch, tmp_path):
    """Guard-fixture paper account + stubbed grad entry path."""
    home = str(tmp_path / "home")
    monkeypatch.setenv("FOREX_AGENT_HOME", home)
    monkeypatch.setenv("PAPER_ACCOUNT_ENABLED", "1")
    monkeypatch.setenv("PAPER_ACCOUNT_START", "100")
    monkeypatch.setenv("PAPER_ACCOUNT_MAX_DATA_AGE_S", "100000")
    for k, v in _GF.LIMITS.items():
        monkeypatch.setenv(k, v)
    _GF.mark_intelligence_usable(home)
    import daemon.launch_scanner.paper_account as pa
    importlib.reload(pa)
    feed = _GF.install_price_feed(at_cost=True)
    ks_tmp = tempfile.mkdtemp(prefix="grad-ks-")
    KS.STATE_DIR = ks_tmp
    KS.STATE_FILE = os.path.join(ks_tmp, "state.json")
    KS.SHADOW_FILE = os.path.join(ks_tmp, "shadow.json")
    KS.LOCK_FILE = os.path.join(ks_tmp, "state.lock")
    ledger = str(tmp_path / "grad_ledger.json")
    old_ledger = G.LEDGER_PATH
    G.LEDGER_PATH = ledger
    G._RECOVERY_DONE = False
    G._ENTRY_BLOCKED = False
    fake_ks = _FakeKS()
    patches = [
        patch.object(G, "_veto"),
        patch.object(G, "_safety"),
        patch.object(G, "_ks", fake_ks),
        patch.object(G, "quote_price", return_value=PRICE),
        patch.object(G, "_fresh_tape", return_value=_tape_ok()),
        patch.object(G, "QUOTE_RETRY_GAP_S", 0.0),
    ]
    mocks = [p.start() for p in patches]
    mocks[0].veto_check.return_value = {"passed": True, "vetoes": []}
    mocks[1].check_token.return_value = dict(SAFETY_OK)
    G.ensure_ledger()
    yield {"home": home, "pa": pa, "ledger": ledger}
    for p in patches:
        p.stop()
    feed.uninstall()
    G.LEDGER_PATH = old_ledger


def _fresh_requote():
    return ({"price_usd": PRICE, "fetched_at": time.time(),
             "age_s": 0.5, "source": "jupiter_price_v3"}, "")


def _cash(harness):
    snap = harness["pa"].snapshot()
    return snap["cash"] if snap else None


def test_entry_stamps_requote_on_trade_record(entry_harness):
    with patch.object(G, "_entry_requote",
                      return_value=_fresh_requote()):
        opened, why, final = G.consider_candidate(
            _cand(mint="RQ1pump"), time.time())
    assert opened is True, why
    pos = G.open_positions().get("RQ1pump")
    assert pos is not None
    ef = pos["entry_features"]
    assert ef["requote"]["price_usd"] == PRICE
    assert ef["requote"]["source"] == "jupiter_price_v3"
    assert ef["entry_price_source"] == "live_requote"
    assert ef["entry_requote_deviation_pct"] == pytest.approx(0.0)
    assert pos["entry_snapshot"]["requote"]["price_usd"] == PRICE


def test_entry_refused_without_live_quote(entry_harness):
    cash0 = _cash(entry_harness)
    with patch.object(G, "_entry_requote",
                      return_value=(None, "no live quote")):
        opened, why, final = G.consider_candidate(
            _cand(mint="RQ2pump"), time.time())
    assert opened is False
    assert "re-quote" in why
    assert "RQ2pump" not in G.open_positions()
    assert _cash(entry_harness) == cash0


def test_entry_refused_when_live_quote_deviates(entry_harness):
    cash0 = _cash(entry_harness)
    far = ({"price_usd": PRICE * 1.5, "fetched_at": time.time(),
            "age_s": 0.5, "source": "jupiter_price_v3"}, "")
    with patch.object(G, "_entry_requote", return_value=far):
        opened, why, final = G.consider_candidate(
            _cand(mint="RQ3pump"), time.time())
    assert opened is False
    assert "deviates" in why
    assert "RQ3pump" not in G.open_positions()
    assert _cash(entry_harness) == cash0


def test_crash_retry_replays_original_fill_without_requote(entry_harness):
    """Crash after the debit, then retry on a moved market: the
    retry must replay the ORIGINAL fill economics, not re-quote and
    refuse. The re-quote seam is patched to return a 50%-off price
    on the retry -- if the gate ran, the entry would refuse."""
    from daemon.launch_scanner import demo_fill as DF
    SOLM = "So11111111111111111111111111111111111111112"

    class FakeJup:
        def __init__(self):
            self.calls = []
            self.bmult = 1.0

        def get_quote(self, inp, out, amount, slippage_bps=100):
            self.calls.append((inp, out, amount))
            if inp == SOLM:
                o = int(amount / 1e9 / 0.00001 * 1e6 * self.bmult)
            else:
                o = int(amount / 1e6 * 0.00001 * 1e9)
            return {"outAmount": str(o), "priceImpactPct": 0.004,
                    "routePlan": [{"swapInfo": {"label": "FakeAMM"}}]}

    jup = FakeJup()
    filler = DF.DemoFiller(
        jup, sol_usd_fn=lambda: (100.0, time.time()),
        decimals_fn=lambda m: 6,
        journal_path=os.path.join(
            tempfile.mkdtemp(prefix="dfj-"), "j.json"),
        seed=1, hourly_vol=0.0)
    cash0 = _cash(entry_harness)
    import os as _os
    _os.environ["AGT_EXECUTION_MODE"] = "jupiter_quote_sim"
    _os.environ["PAPER_ACCOUNT_MAX_PRICE_IMPACT_PCT"] = "2.0"
    old_filler = G._demo_filler
    G._demo_filler = lambda: filler
    try:
        with patch.object(G, "_entry_requote",
                          return_value=_fresh_requote()):
            with patch.object(G, "_write",
                              side_effect=RuntimeError("crash")):
                opened, why, final = G.consider_candidate(
                    _cand(mint="RQ6pump"), time.time())
        assert opened is False
        assert "crash" in why
        assert "RQ6pump" not in G.open_positions()
        assert abs((cash0 - _cash(entry_harness)) - 1.0) < 1e-9
        first = filler._locked(lambda j: dict(j["fills"]))
        assert len(first) == 1
        orig_qty = list(first.values())[0]["qty_tokens"]
        nq = len(jup.calls)
        jup.bmult = 0.5  # market moved: a fresh quote would halve tokens
        far = ({"price_usd": PRICE * 1.5, "fetched_at": time.time(),
                "age_s": 0.5, "source": "jupiter_price_v3"}, "")
        with patch.object(G, "_entry_requote", return_value=far):
            opened, why, final = G.consider_candidate(
                _cand(mint="RQ6pump"), time.time())
        assert opened is True, why
        assert len(jup.calls) == nq  # no second quote
        pos = G.open_positions().get("RQ6pump")
        assert pos is not None
        assert abs(pos.get("tokens", 0) - orig_qty) < 1e-9
        assert pos["entry_features"]["requote"]["replayed"] is True
        assert pos["entry_features"]["entry_price_source"] \
            == "live_requote_replay"
        assert abs((cash0 - _cash(entry_harness)) - 1.0) < 1e-9
    finally:
        G._demo_filler = old_filler
        _os.environ.pop("AGT_EXECUTION_MODE", None)
        _os.environ.pop("PAPER_ACCOUNT_MAX_PRICE_IMPACT_PCT", None)


def test_entry_refused_without_live_quote_before_demo_fill(entry_harness):
    """Demo mode: a missing re-quote refuses BEFORE any Jupiter
    quote is requested -- the gate sits ahead of the demo fill."""
    from daemon.launch_scanner import demo_fill as DF
    from broker import BrokerError, BROKER_UNAVAILABLE
    SOLM = "So11111111111111111111111111111111111111112"

    class FakeJup:
        def __init__(self):
            self.calls = []

        def get_quote(self, inp, out, amount, slippage_bps=100):
            self.calls.append((inp, out, amount))
            if inp == SOLM:
                o = int(amount / 1e9 / 0.00001 * 1e6)
            else:
                o = int(amount / 1e6 * 0.00001 * 1e9)
            return {"outAmount": str(o), "priceImpactPct": 0.004,
                    "routePlan": [{"swapInfo": {"label": "FakeAMM"}}]}

    jup = FakeJup()
    filler = DF.DemoFiller(
        jup, sol_usd_fn=lambda: (100.0, time.time()),
        decimals_fn=lambda m: 6,
        journal_path=os.path.join(
            tempfile.mkdtemp(prefix="dfj-"), "j.json"),
        seed=1, hourly_vol=0.0)
    cash0 = _cash(entry_harness)
    import os as _os
    _os.environ["AGT_EXECUTION_MODE"] = "jupiter_quote_sim"
    _os.environ["PAPER_ACCOUNT_MAX_PRICE_IMPACT_PCT"] = "2.0"
    old_filler = G._demo_filler
    G._demo_filler = lambda: filler
    try:
        with patch.object(G, "_entry_requote",
                          return_value=(None, "no live quote")):
            opened, why, final = G.consider_candidate(
                _cand(mint="RQ4pump"), time.time())
        assert opened is False
        assert "re-quote" in why
        assert jup.calls == []
        assert _cash(entry_harness) == cash0
        with patch.object(G, "_entry_requote",
                          return_value=_fresh_requote()):
            opened, why, final = G.consider_candidate(
                _cand(mint="RQ5pump"), time.time())
        assert opened is True, why
        pos = G.open_positions().get("RQ5pump")
        assert pos is not None
        assert pos["entry_features"]["requote"]["price_usd"] == PRICE
        assert pos["entry_features"]["entry_price_source"] \
            == "live_requote"
        assert (pos.get("execution") or {}).get("source") \
            == "jupiter_quote_sim"
    finally:
        G._demo_filler = old_filler
        _os.environ.pop("AGT_EXECUTION_MODE", None)
        _os.environ.pop("PAPER_ACCOUNT_MAX_PRICE_IMPACT_PCT", None)
