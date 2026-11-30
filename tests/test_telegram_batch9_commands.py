"""Phase 3 Wave 2 Batch 9, items 1-4 (sections 15, 16), Telegram
surface. Pytest style.

  * /status reads the authoritative mode record (no UNKNOWN).
  * /positions serves the portfolio read model.
  * /providers reads the durable provider health record.
  * /failures reads the demo-fill journal.
  * /demo_reset: two-step confirm, refuses on kill switch and on
    open positions unless explicitly acknowledged, archives the
    old ledger.

Fake transport only: no network, no real token, no live sends.
"""

import importlib
import importlib.util
import json
import os
import re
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

os.environ.setdefault("TELEGRAM_ALLOWED_CHAT_ID", "6883056760")
os.environ.setdefault("TELEGRAM_ALLOWED_USER_ID", "111222333")

from daemon.telegram import security as tg_security  # noqa: E402
from daemon.telegram import commands as tg_commands  # noqa: E402

CHAT, USER = 6883056760, 111222333
MINT_A = "MintA111111111111111111111111111111111111111"
_ORIG_HOME = os.environ.get("FOREX_AGENT_HOME")


class FakeTelegramClient:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text, reply_markup=None,
                     disable_notification=False):
        self.sent.append((chat_id, text, reply_markup))
        return {"message_id": len(self.sent)}


class FakeTools:
    def forex_get_health(self):
        return {"mode": "paper", "kill_switch": "clear",
                "checks": {"db": True}}

    def forex_get_signals(self, limit=20):
        return {"signals": []}

    def forex_get_signal(self, signal_id):
        return {"signal": {}}

    def forex_get_positions(self):
        return {"positions": []}

    def forex_get_account(self):
        return {"account": {"balance": 10.0, "equity": 10.0,
                            "margin": 0.0}}

    def forex_get_performance(self, lookback_days=30):
        return {"trades": 0}

    def forex_get_trade_history(self, symbol=None, limit=10):
        return {"trades": []}

    def forex_get_risk(self):
        return {"kill_switch_engaged": False,
                "kill_switch_source": None}

    def forex_request_trade(self, *a, **k):
        return {"ok": True}

    def forex_close_position(self, ticket, request_id=None):
        return {"ok": True}

    def forex_kill_switch(self, engage=True, reason=None):
        return {"ok": True, "engaged": engage, "source": "test"}


def make_ctx(client, state=None):
    sec = tg_security.SecurityContext({} if state is None else state)
    published = []
    audit = []
    ctx = tg_commands.HandlerContext(
        send=lambda chat_id, text, markup: client.send_message(
            chat_id, text, reply_markup=markup),
        security=sec,
        tools=FakeTools(),
        publish=lambda e, sev=None: published.append((e, sev)),
        audit_log=audit,
    )
    return ctx


class Runner:
    """Drive handle_message with fresh update ids per send."""

    def __init__(self):
        self.client = FakeTelegramClient()
        self.ctx = make_ctx(self.client)
        self._next = 1

    def send(self, text):
        uid = self._next
        self._next += 1
        tg_commands.handle_message(self.ctx, CHAT, USER, uid, text)
        return self.client.sent[-1][1] if self.client.sent else ""

    def pair(self):
        return self.send("/start")

    def confirm_code(self, text):
        match = re.search(r"/confirm ([0-9A-F]+)", text)
        assert match, "no confirm code in: %r" % text
        return match.group(1)


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_ID", str(CHAT))
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", str(USER))
    run = Runner()
    assert "Paired" in run.pair()
    return run


@pytest.fixture
def paper_home(tmp_path, monkeypatch):
    """Scratch home with the paper account module reloaded onto
    it. Restores the ambient home and module afterwards.
    """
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


@pytest.fixture
def kill_clear(monkeypatch):
    import daemon.launch_scanner.killswitch as ks
    monkeypatch.setattr(ks, "_human_halt_engaged",
                        lambda: False)
    return ks


@pytest.fixture
def kill_engaged(monkeypatch):
    import daemon.launch_scanner.killswitch as ks
    monkeypatch.setattr(ks, "_human_halt_engaged", lambda: True)
    return ks


def _load_provider_health():
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(repo, "daemon", "intelligence",
                        "acquisition", "provider_health.py")
    spec = importlib.util.spec_from_file_location(
        "_test_batch9_provider_health", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ----------------------------------------------------------------------
# /status mode record
# ----------------------------------------------------------------------
def test_status_shows_authoritative_mode(runner):
    text = runner.send("/status")
    assert "Mode: live market demo (simulated)" in text
    assert "Mode: UNKNOWN" not in text
    assert "Qualification: UNKNOWN" in text
    assert "mode_record.json" in text


# ----------------------------------------------------------------------
# /providers
# ----------------------------------------------------------------------
def test_providers_unknown_without_health_file(runner):
    text = runner.send("/providers")
    assert "unknown" in text.lower()
    assert "never assumed ok" in text


def test_providers_reads_durable_record(runner, tmp_path):
    ph = _load_provider_health()
    home = str(tmp_path)
    mon = ph.HealthMonitor(home=home)
    p = mon.provider("helius")
    p.configured = True
    p.calls = 10
    p.errors = 0
    p.last_success = time.time()
    mon.persist()
    text = runner.send("/providers")
    assert "helius: ok" in text
    assert "Record age:" in text


def test_providers_stale_flag(runner, tmp_path):
    home = str(tmp_path)
    stale = {"ts": time.time() - 3600,
             "providers": {"helius": {"configured": True, "calls": 5,
                                      "errors": 5, "rpc_429s": 0,
                                      "wss_handshake_429s": 0,
                                      "wss_subscription_429s": 0,
                                      "timeouts": 0,
                                      "monthly_quota_down": False,
                                      "last_success": None,
                                      "last_error": time.time()}}}
    with open(os.path.join(home, "acquisition_provider_health.json"),
              "w") as fh:
        json.dump(stale, fh)
    text = runner.send("/providers")
    assert "helius: down" in text
    assert "stale" in text


# ----------------------------------------------------------------------
# /failures
# ----------------------------------------------------------------------
def test_failures_none_without_journal(runner):
    text = runner.send("/failures")
    assert "none recorded" in text


def test_failures_lists_journal_attempts(runner, tmp_path):
    journal = {"fills": {}, "attempts": [
        {"op_id": "op-1", "side": "buy", "mint": MINT_A,
         "reason": "confirm_timeout",
         "detail": {"fee_lamports_lost": 5000,
                    "fee_booked": True},
         "ts": 1700000000},
        {"op_id": "op-2", "side": "sell", "mint": MINT_A,
         "reason": "slippage", "detail": {}, "ts": 1700000100},
    ]}
    with open(os.path.join(str(tmp_path), "demo_fill_journal.json"),
              "w") as fh:
        json.dump(journal, fh)
    text = runner.send("/failures")
    assert "Total failed attempts: 2" in text
    assert "confirm_timeout" in text
    assert "slippage" in text


def test_failures_corrupt_journal_is_unknown(runner, tmp_path):
    with open(os.path.join(str(tmp_path), "demo_fill_journal.json"),
              "w") as fh:
        fh.write("{broken")
    text = runner.send("/failures")
    assert "unknown" in text.lower()
    assert "Total failed attempts" not in text


# ----------------------------------------------------------------------
# /positions portfolio view
# ----------------------------------------------------------------------
def test_positions_serves_portfolio_view(runner, paper_home,
                                         kill_clear):
    home, pa = paper_home
    ok, why, _pos = pa.try_debit("grad", MINT_A, 1.0, 100.0,
                                 "op-pos-1")
    assert ok, why
    text = runner.send("/positions demo")
    assert "Portfolio (SIMULATED" in text
    assert "Exposure by lane: grad $1.00" in text
    assert "Reserved capital (holds): $0.00" in text
    assert "Marked equity: unavailable" in text
    assert "exit urgency none" in text


# ----------------------------------------------------------------------
# /demo_reset
# ----------------------------------------------------------------------
def test_demo_reset_nothing_without_ledger(runner, paper_home,
                                           kill_clear):
    # The fixture has not touched the ledger, so no ledger file
    # exists yet: nothing to reset, and the check must not create
    # one as a side effect.
    text = runner.send("/demo_reset")
    assert "nothing to reset" in text
    assert not os.path.exists(os.path.join(
        paper_home[0], "paper_account", "ledger.json"))


def test_demo_reset_refuses_open_positions(runner, paper_home,
                                           kill_clear):
    home, pa = paper_home
    ok, why, _pos = pa.try_debit("grad", MINT_A, 1.0, 100.0,
                                 "op-reset-2")
    assert ok, why
    text = runner.send("/demo_reset")
    assert "Reset refused" in text
    assert "/demo_reset open" in text
    # The ledger is untouched by a refusal.
    assert pa.snapshot()["cost_exposure"] == 1.0


def test_demo_reset_open_confirms_and_archives(runner, paper_home,
                                               kill_clear):
    home, pa = paper_home
    ok, why, _pos = pa.try_debit("grad", MINT_A, 1.0, 100.0,
                                 "op-reset-3")
    assert ok, why
    proposal = runner.send("/demo_reset open")
    assert "WILL BE ABANDONED" in proposal
    code = runner.confirm_code(proposal)
    done = runner.send("/confirm %s" % code)
    assert "Demo ledger reset" in done
    assert "archived at" in done
    snap = pa.snapshot()
    assert snap["cash"] == 10.0
    assert snap["cost_exposure"] == 0.0
    arch_root = os.path.join(home, "paper_account", "archive")
    assert os.path.isdir(arch_root)
    assert len(os.listdir(arch_root)) == 1
    archived = os.path.join(arch_root, os.listdir(arch_root)[0])
    assert os.path.exists(os.path.join(archived, "ledger.json"))
    assert os.path.exists(os.path.join(archived, "manifest.json"))


def test_demo_reset_empty_ledger_confirms(runner, paper_home,
                                          kill_clear):
    home, pa = paper_home
    assert pa.snapshot()["cash"] == 10.0
    proposal = runner.send("/demo_reset")
    assert "No open positions" in proposal
    code = runner.confirm_code(proposal)
    done = runner.send("/confirm %s" % code)
    assert "Demo ledger reset" in done
    assert pa.snapshot()["cash"] == 10.0


def test_demo_reset_refuses_while_halt_engaged(runner, paper_home,
                                                kill_engaged):
    home, pa = paper_home
    assert pa.snapshot()["cash"] == 10.0  # a ledger must exist first
    text = runner.send("/demo_reset")
    assert "Reset refused" in text
    assert "kill switch ENGAGED" in text


def test_demo_reset_refuses_positions_opened_after_proposal(
        runner, paper_home, kill_clear):
    home, pa = paper_home
    assert pa.snapshot()["cash"] == 10.0
    proposal = runner.send("/demo_reset")
    code = runner.confirm_code(proposal)
    ok, why, _pos = pa.try_debit("grad", MINT_A, 1.0, 100.0,
                                 "op-reset-4")
    assert ok, why
    done = runner.send("/confirm %s" % code)
    assert "Reset refused" in done
    assert "appeared since the proposal" in done
    assert pa.snapshot()["cost_exposure"] == 1.0


def test_demo_reset_live_word_refused(runner):
    # The dispatcher hard-refuses live words before any handler
    # runs, so a reset can never be smuggled in beside one.
    text = runner.send("/demo_reset live")
    assert "Refused" in text
    assert "never enable live" in text
