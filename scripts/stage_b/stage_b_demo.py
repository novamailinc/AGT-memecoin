#!/usr/bin/env python3
"""Stage B demo supervisor/launcher for AGT-memecoin.

Supervises ONE trader only: scripts/grad-select-trader, against the
fresh stage-b home (FOREX_AGENT_HOME, default
/home/hatch/.forex-agent-stage-b) with PAPER_ACCOUNT_START=100.
It also supervises ONE non trading child, the intelligence daemon
(python3 -m daemon.intelligence), which writes
<intelligence/status.json> under the same home so the entry
guard's intelligence block clears on its own terms; the daemon
never trades and keeps running through paused-gate and
halted-verdict.

Pattern: BAL autopilot (exclusive lock, child restart with backoff
and storm guard, heartbeat JSON). Enforces the section 13 gates
each poll from the paper-account ledger plus DexScreener marks:
daily realized loss worse than -$3.00 or drawdown worse than -10%
stops the trader with NO restart and writes gate_breach.json.
A lane killswitch halt (the 100-close pre-registered verdict)
also stops the trader with no restart (state halted-verdict).
A gate input that is unavailable fails closed: marks missing for
more than 600s while positions are open stops the trader the same
way; the report must say so, never invent a mark.

Usage: python3 scripts/stage_b/stage_b_demo.py
Env overrides (tests only): STAGE_B_RUN_DIR, STAGE_B_HOME.
Exit codes: 0 clean shutdown, 2 supervisor already running.
"""
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
HOME = os.environ.get("STAGE_B_HOME") or os.environ.get(
    "FOREX_AGENT_HOME") or "/home/hatch/.forex-agent-stage-b"
RUN_DIR = os.environ.get(
    "STAGE_B_RUN_DIR") or os.path.join(REPO_ROOT, "run", "stage-b")
CONFIG_PATH = os.path.join(REPO_ROOT, "scripts", "stage_b",
                           "stage_b_config.json")

TRADER = os.path.join(REPO_ROOT, "scripts", "grad-select-trader")
# Intelligence daemon (Dec 3 2026, owner order Path A): the entry
# guard refuses ALL entries while intelligence status is
# no_status, and nothing in Stage B wrote status.json, because
# INTELLIGENCE_STREAMS was never configured. The supervisor runs
# daemon.intelligence as a second, non trading child with these
# streams so status.json goes ok and the guard clears on its own
# terms. The streams are the repo's canonical program IDs for the
# programs the trader's tokens flow through: the Pump.fun program
# (the PumpPortal new token stream) and the Raydium AMM v4 program
# (the GeckoTerminal new pool backfill). The code names no Stage B
# stream list; this mapping is the address form of the trader's
# own live sources.
INTEL_STREAMS = (
    "pump=6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P,"
    "raydium=675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8")
INTEL_CRASH_LOOP_EXITS = 5
INTEL_CRASH_LOOP_WINDOW_S = 300.0
INTEL_HOLD_S = 300.0
LANE_LEDGER = os.path.join(HOME, "grad_select_ledger.json")
PAPER_LEDGER = os.path.join(HOME, "paper_account", "ledger.json")
KILLSWITCH_STATE = os.path.join(HOME, "killswitch", "state.json")
DEPLOYMENT_MARKER = os.path.join(HOME, "live", "deployment.json")

BACKOFF_LADDER = (1.0, 2.0, 5.0, 15.0, 60.0)
STORM_MAX_STARTS = 6
STORM_WINDOW_S = 600.0
STORM_HOLD_S = 300.0
HEARTBEAT_EVERY_S = 5.0
# Trader watch (2026-12-02, owner order: auto recovery hardened
# to the trader itself, heartbeat 5s / trigger 15s / deep pass
# 5 min). The supervisor heartbeat alone cannot prove the trader
# is alive: this process writes it every 5s even when the trader
# is dead. So the supervisor watches the trader's own beat (2s
# cadence, in HOME/run/heartbeat.json) and its poll count, and
# restarts the trader itself when that proof goes stale. These
# numbers are hardcoded: they are the rule, not a tuning knob.
# The stall window and grace are sized to the trader's real
# single-poll latency, not to the heartbeat cadence: one poll
# does a GeckoTerminal backfill of up to 5 pages at a 15s HTTP
# timeout each (75s worst case) plus the evaluation, so a
# legitimate poll can take well over a minute. A 10s window
# killed a healthy-but-slow trader on its first poll, and the
# restart repeated the same slow poll forever (2026-12-02,
# 13 restarts, no trades). The 120s window sits above the
# 75s backfill worst case plus evaluation; the 60s grace
# covers startup plus the first poll getting underway; the
# 180s recovery timeout lets a slow first poll verify.
TRADER_BEAT_STALE_S = 15.0
TRADER_START_GRACE_S = 60.0
TRADER_POLL_STALL_WINDOW_S = 120.0
TRADER_FORCED_RESTART_GAP_S = 10.0
CRASH_LOOP_EXITS = 3
CRASH_LOOP_WINDOW_S = 120.0
TRADER_RECOVERY_VERIFY_TIMEOUT_S = 180.0
POLL_EVERY_S = 2.0
MARKS_FAIL_CLOSED_S = 600.0
LOG_MAX_BYTES = 50 * 1024 * 1024
DEXSCREENER_URL = "https://api.dexscreener.com/tokens/v1/solana/%s"


def _load_config():
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _atomic_write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def _fetch_marks(mints):
    """DexScreener marks for up to 30 mints. Returns {mint: price} or None."""
    if not mints:
        return {}
    url = DEXSCREENER_URL % ",".join(sorted(mints)[:30])
    req = urllib.request.Request(url, headers={"User-Agent": "NovaWorks/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            pairs = json.load(resp)
    except Exception:
        return None
    best = {}
    for pair in pairs or []:
        mint = (pair.get("baseToken") or {}).get("address")
        if mint not in mints:
            continue
        try:
            price = float(pair.get("priceUsd") or 0)
            liq = float((pair.get("liquidity") or {}).get("usd") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        if mint not in best or liq > best[mint][1]:
            best[mint] = (price, liq)
    return {m: v[0] for m, v in best.items()}


def _killswitch_halted():
    # Killswitch.is_halted fails closed on unreadable state, but
    # the supervisor must not halt on a merely missing file at
    # first boot (the trader materializes the lane entry). A
    # missing file here means "no halt recorded yet".
    state = _read_json(KILLSWITCH_STATE)
    if not state:
        return False
    lane = ((state.get("lanes") or {}).get("grad_select") or {})
    return bool(lane.get("halted"))


def _verdict_halted():
    ledger = _read_json(LANE_LEDGER)
    verdict = (ledger or {}).get("verdict") or {}
    action = str(verdict.get("action") or "")
    return "HALT" in action


class Supervisor:
    def __init__(self):
        self.config = _load_config()
        gates = self.config["gates_section_13"]
        self.daily_loss_limit = float(gates["daily_loss_max_usd"])
        self.drawdown_limit_pct = float(gates["max_drawdown_pct"])
        self.start_ts = time.time()
        self.restarts = 0
        self.starts = []  # timestamps of child starts (storm guard)
        self.child = None
        self.child_pid = None
        self.state = "starting"
        self.gate_status = "ok"
        # Intelligence daemon state (Dec 3 2026, Path A): a second,
        # non trading child under this supervisor. It never trades,
        # so its watch is a simple crash loop brake, not the
        # trader's verified recovery path.
        self.intel = None
        self.intel_pid = None
        self.intel_restarts = 0
        self.intel_exits = []  # intel-exit timestamps (brake window)
        self._intel_hold_until = 0.0
        self.peak_equity = None
        self.equity = None
        self.day_realized_pnl = 0.0
        self.drawdown_pct = 0.0
        self.n_closes = 0
        self.n_open = 0
        self.n_entries = 0
        self.marks_failed_since = None
        self.breach = _read_json(os.path.join(RUN_DIR, "gate_breach.json"))
        self.stop_requested = False
        # Trader watch state (2026-12-02): the supervisor restarts
        # a dead/wedged/crash-looping trader on its own and proves
        # the recovery by the trader's own beat, never by its own
        # heartbeat alone.
        self.polls = 0
        self.exits = []  # child-exit timestamps (crash-loop window)
        self._crash_loop_flagged = False
        self._last_forced_restart = 0.0
        self._child_started_ts = 0.0
        self._last_trader_poll = None
        self._last_trader_poll_ts = 0.0
        self._verify_pending = None
        self._load_peak()

    def _state_path(self):
        return os.path.join(RUN_DIR, "supervisor_state.json")

    def _load_peak(self):
        st = _read_json(self._state_path())
        if st and isinstance(st.get("peak_equity"), (int, float)):
            self.peak_equity = float(st["peak_equity"])

    def _save_peak(self):
        _atomic_write(self._state_path(), {
            "peak_equity": self.peak_equity,
            "updated_ts": time.time(),
        })

    def _trader_log_path(self):
        return os.path.join(RUN_DIR, "trader.log")

    def _rotate_log_if_needed(self):
        path = self._trader_log_path()
        try:
            if os.path.getsize(path) > LOG_MAX_BYTES:
                os.replace(path, path + ".1")
        except OSError:
            pass

    def _child_env(self):
        env = dict(os.environ)
        env["FOREX_AGENT_HOME"] = HOME
        env["PAPER_ACCOUNT_START"] = "100"
        env.pop("AGT_GRAD_CYCLE_ENABLED", None)
        # Paper-account gates are MANDATORY in current code:
        # _try_debit refuses every entry with gates off
        # ("mandatory gates off; entry blocked fail-closed"), and
        # the demo fill refuses when the impact cap or max data
        # age is unset. Thresholds are the section 13 numbers.
        # PAPER_ACCOUNT_ENABLED is required too: entry_guard
        # refuses every entry without it ("shared paper account
        # not enabled"), so leaving it unset blocks all trading
        # even with the gates on.
        env["PAPER_ACCOUNT_ENABLED"] = "1"
        env["PAPER_ACCOUNT_GATES_ENABLED"] = "1"
        env["PAPER_ACCOUNT_MAX_DAILY_LOSS_USD"] = "3.00"
        env["PAPER_ACCOUNT_MAX_DRAWDOWN_PCT"] = "10"
        env["PAPER_ACCOUNT_MAX_EXPOSURE_PCT"] = "100"
        env["PAPER_ACCOUNT_MAX_SIMULTANEOUS"] = "4"
        env["PAPER_ACCOUNT_MAX_POSITIONS"] = "4"
        env["PAPER_ACCOUNT_MAX_TOTAL_EXPOSURE_USD"] = "100"
        env["PAPER_ACCOUNT_MAX_TOKEN_EXPOSURE_USD"] = "25"
        env["PAPER_ACCOUNT_MAX_DATA_AGE_S"] = "120"
        env["PAPER_ACCOUNT_MAX_PRICE_IMPACT_PCT"] = "5"
        env["PYTHONPATH"] = REPO_ROOT + os.pathsep + env.get("PYTHONPATH", "")
        return env

    def _start_child(self):
        if os.path.exists(DEPLOYMENT_MARKER):
            raise RuntimeError(
                "deployment marker present at %s; refusing to start "
                "a demo trader on a live deployment machine"
                % DEPLOYMENT_MARKER)
        self._rotate_log_if_needed()
        log = open(self._trader_log_path(), "ab")
        proc = subprocess.Popen(
            [sys.executable, TRADER],
            cwd=REPO_ROOT, env=self._child_env(),
            stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True)
        log.close()
        self.child = proc
        self.child_pid = proc.pid
        self._child_started_ts = time.time()
        self._last_trader_poll = None
        self._last_trader_poll_ts = 0.0
        self.starts.append(time.time())
        self.starts = [t for t in self.starts
                       if time.time() - t < STORM_WINDOW_S]
        self.state = "running"

    def _stop_child(self, timeout=15):
        if self.child is None:
            return
        try:
            self.child.terminate()
            try:
                self.child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait(timeout=10)
        except Exception:
            pass
        self.child = None
        self.child_pid = None

    def _intel_log_path(self):
        return os.path.join(RUN_DIR, "intelligence.log")

    def _intel_env(self):
        """The trader's env plus INTELLIGENCE_STREAMS. The daemon
        reads FOREX_AGENT_HOME (the stage-b home) for its state
        dir and PYTHONPATH for its imports, both set by
        _child_env; the streams are the only addition."""
        env = self._child_env()
        env["INTELLIGENCE_STREAMS"] = INTEL_STREAMS
        return env

    def _start_intel(self):
        try:
            if os.path.getsize(self._intel_log_path()) > LOG_MAX_BYTES:
                os.replace(self._intel_log_path(),
                           self._intel_log_path() + ".1")
        except OSError:
            pass
        log = open(self._intel_log_path(), "ab")
        proc = subprocess.Popen(
            [sys.executable, "-m", "daemon.intelligence"],
            cwd=REPO_ROOT, env=self._intel_env(),
            stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True)
        log.close()
        self.intel = proc
        self.intel_pid = proc.pid
        self.intel_restarts += 1
        self._journal_trader_event("intel_start", {
            "intel_pid": proc.pid, "restarts": self.intel_restarts})
        print("stage-b supervisor: intelligence daemon started "
              "pid=%s" % proc.pid, flush=True)

    def _stop_intel(self, timeout=15):
        if self.intel is None:
            return
        try:
            self.intel.terminate()
            try:
                self.intel.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.intel.kill()
                self.intel.wait(timeout=10)
        except Exception:
            pass
        self.intel = None
        self.intel_pid = None

    def _maybe_restart_intel(self, now):
        """Keep the intelligence daemon running. Restarts a dead
        child; a crash loop (5 exits in 300s) holds restarts for
        300s instead of spinning. Never raises. A hold only keeps
        the entry guard's intelligence block refusing, never opens
        a trade: the daemon never trades."""
        if self.stop_requested:
            return
        if self.intel is not None and self.intel.poll() is None:
            return
        if self.intel is not None:
            ret = self.intel.poll()
            self.intel = None
            self.intel_pid = None
            self.intel_exits = [t for t in self.intel_exits
                                if now - t < INTEL_CRASH_LOOP_WINDOW_S]
            self.intel_exits.append(now)
            self._journal_trader_event("intel_exit", {
                "returncode": ret,
                "exits_in_window": len(self.intel_exits)})
            if len(self.intel_exits) >= INTEL_CRASH_LOOP_EXITS:
                self._intel_hold_until = now + INTEL_HOLD_S
                self._journal_trader_event("intel_hold", {
                    "hold_s": INTEL_HOLD_S,
                    "exits_in_window": len(self.intel_exits)})
                print("stage-b supervisor: intelligence daemon "
                      "crash-looping (%d exits in %ss); holding "
                      "restarts for %ss"
                      % (len(self.intel_exits),
                         INTEL_CRASH_LOOP_WINDOW_S, INTEL_HOLD_S),
                      flush=True)
                return
        if now < self._intel_hold_until:
            return
        self._start_intel()

    def _intel_status(self):
        """The intelligence runtime's status.json, or None. Read
        fresh each heartbeat; the supervisor heartbeat must never
        claim the guard is clear on stale state."""
        return _read_json(os.path.join(
            HOME, "intelligence", "status.json"))

    def _gate_numbers(self):
        """Returns (equity, day_realized_pnl, drawdown_pct, marks_ok).

        Equity is paper cash plus open positions marked via
        DexScreener. When positions are open and marks cannot be
        fetched, marks_ok is False and equity is None (never
        invented). With no open positions, equity is cash exactly.
        """
        paper = _read_json(PAPER_LEDGER)
        ledger = _read_json(LANE_LEDGER)
        if paper is None:
            # No paper account yet: the trader has not debited
            # anything. Equity is the starting bankroll; gates pass.
            return 100.0, 0.0, 0.0, True
        cash = float(paper.get("cash") or 0.0)
        self.day_realized_pnl = float(paper.get("day_realized_pnl") or 0.0)
        positions = (ledger or {}).get("positions") or {}
        self.n_open = len(positions)
        closes = (ledger or {}).get("closes") or []
        self.n_closes = len(closes)
        self.n_entries = self.n_closes + self.n_open
        if not positions:
            return cash, self.day_realized_pnl, 0.0, True
        mints = set()
        qtys = {}
        for mint, pos in positions.items():
            try:
                qty = float(pos.get("tokens") or 0)
            except (TypeError, ValueError):
                qty = 0.0
            if qty > 0:
                mints.add(mint)
                qtys[mint] = qty
        if not mints:
            return cash, self.day_realized_pnl, 0.0, True
        marks = _fetch_marks(mints)
        if marks is None or set(marks) != mints:
            return None, self.day_realized_pnl, 0.0, False
        equity = cash + sum(qtys[m] * marks[m] for m in mints)
        return equity, self.day_realized_pnl, 0.0, True

    def _check_gates(self):
        """Returns a breach reason string, or None."""
        if _killswitch_halted() or _verdict_halted():
            return "verdict-halt"
        equity, day_pnl, _dd, marks_ok = self._gate_numbers()
        if not marks_ok:
            now = time.time()
            if self.marks_failed_since is None:
                self.marks_failed_since = now
            self.gate_status = "degraded-marks"
            if now - self.marks_failed_since > MARKS_FAIL_CLOSED_S:
                return ("marks_unavailable: DexScreener marks missing "
                        "for >600s with open positions; failing closed")
            return None
        self.marks_failed_since = None
        self.gate_status = "ok"
        if equity is None:
            return None
        self.equity = equity
        if self.peak_equity is None or equity > self.peak_equity:
            self.peak_equity = equity
            self._save_peak()
        if self.peak_equity > 0:
            self.drawdown_pct = 100.0 * (self.peak_equity - equity) \
                / self.peak_equity
        else:
            self.drawdown_pct = 0.0
        if day_pnl < -self.daily_loss_limit:
            return ("daily-loss: day realized pnl $%.2f worse than "
                    "limit -$%.2f" % (day_pnl, self.daily_loss_limit))
        if self.drawdown_pct > self.drawdown_limit_pct:
            return ("drawdown: %.2f%% worse than limit %.2f%% "
                    "(peak $%.2f, equity $%.2f)"
                    % (self.drawdown_pct, self.drawdown_limit_pct,
                       self.peak_equity, equity))
        return None

    # ---- trader watch (2026-12-02, owner order) ----------------
    def _trader_beat_path(self):
        return os.path.join(HOME, "run", "heartbeat.json")

    def _read_trader_beat(self):
        """The trader's own beat record (grad-select-trader), or
        None. Read from the shared beats doc the trader writes
        every 2s; never from this supervisor's heartbeat."""
        doc = _read_json(self._trader_beat_path())
        beats = (doc or {}).get("beats") or {}
        rec = beats.get("grad-select-trader")
        return rec if isinstance(rec, dict) else None

    def _journal_trader_event(self, event, detail):
        try:
            path = os.path.join(RUN_DIR, "trader_recovery.jsonl")
            rec = {"ts": time.time(), "event": event}
            rec.update(detail or {})
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")
        except Exception:
            pass

    def _pid_alive(self, pid):
        try:
            os.kill(int(pid), 0)
            return True
        except Exception:
            return False

    def _trader_status(self, now):
        """(ok, reason, detail): is the trader itself alive and
        progressing? Only its own beat and poll count can answer
        this; the supervisor heartbeat cannot."""
        if self.state in ("paused-gate", "halted-verdict"):
            return True, "not-running-by-design", {}
        if self.child is None:
            return True, "no-child", {}
        if self.child.poll() is not None:
            # The run loop's exit branch owns this case; the watch
            # must not double-restart from it.
            return True, "exited-owned-by-exit-branch", {}
        if now - self._child_started_ts < TRADER_START_GRACE_S:
            return True, "starting-grace", {}
        pid = self.child_pid
        beat = self._read_trader_beat()
        beat_pid = (beat or {}).get("pid")
        if pid and not self._pid_alive(pid):
            return False, "trader-process-dead", {"trader_pid": pid}
        if beat is None:
            return False, "trader-beat-missing", {"trader_pid": pid}
        if beat_pid and pid and int(beat_pid) != int(pid):
            # A beat from a previous trader incarnation: the live
            # trader has not beaten yet, or the beat is stale.
            return False, "trader-beat-pid-mismatch", {
                "trader_pid": pid, "beat_pid": beat_pid}
        age = now - float(beat.get("ts") or 0)
        if age > TRADER_BEAT_STALE_S:
            return False, "trader-beat-stale", {
                "trader_pid": pid, "beat_age_s": round(age, 1)}
        poll = beat.get("poll_count")
        if isinstance(poll, (int, float)):
            poll = int(poll)
            if self._last_trader_poll is None:
                self._last_trader_poll = poll
                self._last_trader_poll_ts = now
            elif poll > self._last_trader_poll:
                self._last_trader_poll = poll
                self._last_trader_poll_ts = now
            elif now - self._last_trader_poll_ts >= \
                    TRADER_POLL_STALL_WINDOW_S:
                return False, "trader-poll-stalled", {
                    "trader_pid": pid, "poll_count": poll,
                    "stalled_s": round(
                        now - self._last_trader_poll_ts, 1)}
        return True, "ok", {"trader_pid": pid,
                            "beat_age_s": round(age, 1)}

    def _maybe_restart_trader(self, now):
        """Restart a dead/wedged trader while the supervisor stays
        up. Returns ok / restarted / skipped-state / cooling-down /
        storm-hold. Never runs when the state is paused-gate or
        halted-verdict: the trader is stopped by design there."""
        if self.state in ("paused-gate", "halted-verdict"):
            return "skipped-state"
        ok, reason, detail = self._trader_status(now)
        if ok:
            return "ok"
        # Storm brake: the forced path must not restart forever.
        # The 6 starts / 600s guard used to live only in the
        # child-exit branch, so a poll-stall loop restarted 13
        # times without ever holding (2026-12-02). Check it here
        # too, before any forced restart, and before the
        # cooling-down gap so a loop already over the brake
        # holds at once instead of waiting out the gap first.
        recent = [t for t in self.starts
                  if now - t < STORM_WINDOW_S]
        if len(recent) >= STORM_MAX_STARTS:
            self._journal_trader_event("trader_storm_hold", {
                "reason": reason,
                "starts_in_window": len(recent),
                "window_s": STORM_WINDOW_S,
                "hold_s": STORM_HOLD_S})
            print("stage-b supervisor: trader storm-hold "
                  "(%d starts in %ss); holding %ss instead of "
                  "restarting" % (len(recent), STORM_WINDOW_S,
                                 STORM_HOLD_S), flush=True)
            self.state = "storm-hold"
            return "storm-hold"
        if now - self._last_forced_restart < \
                TRADER_FORCED_RESTART_GAP_S:
            return "cooling-down"
        old_pid = self.child_pid
        self._stop_child()
        self._start_child()
        self._last_forced_restart = now
        self.restarts += 1
        self._verify_pending = {
            "trader_pid": self.child_pid,
            "baseline_poll": None,
            "deadline": now + TRADER_RECOVERY_VERIFY_TIMEOUT_S,
        }
        self._journal_trader_event("trader_restart", {
            "reason": reason, "old_trader_pid": old_pid,
            "new_trader_pid": self.child_pid, **detail})
        print("stage-b supervisor: trader restart (%s) old pid=%s "
              "new pid=%s" % (reason, old_pid, self.child_pid),
              flush=True)
        return "restarted"

    def _check_trader_recovery(self, now):
        """Verify a supervisor-initiated trader restart by the
        trader's OWN fresh beat and advancing poll count, never by
        the supervisor heartbeat alone. Returns None / waiting /
        recovered / unverified. An unverified recovery is journaled
        plainly, never reported as success."""
        pending = self._verify_pending
        if not pending:
            return None
        if self.state in ("paused-gate", "halted-verdict",
                          "storm-hold"):
            # The trader was stopped by design (gate breach or
            # verdict halt) while a recovery was pending: the
            # recovery is cancelled, not failed.
            self._journal_trader_event("trader_recovery_cancelled", {
                "trader_pid": pending["trader_pid"],
                "state": self.state})
            self._verify_pending = None
            return "cancelled"
        beat = self._read_trader_beat()
        if beat is not None:
            try:
                beat_pid = int(beat.get("pid") or 0)
            except (TypeError, ValueError):
                beat_pid = 0
            if beat_pid == int(pending["trader_pid"] or 0):
                age = now - float(beat.get("ts") or 0)
                poll = beat.get("poll_count")
                if age <= TRADER_BEAT_STALE_S and isinstance(
                        poll, (int, float)):
                    if pending["baseline_poll"] is None:
                        pending["baseline_poll"] = int(poll)
                        return "waiting"
                    if int(poll) > pending["baseline_poll"]:
                        self._journal_trader_event(
                            "trader_recovered", {
                                "trader_pid": pending["trader_pid"],
                                "beat_age_s": round(age, 1),
                                "poll_before": pending[
                                    "baseline_poll"],
                                "poll_after": int(poll)})
                        print("stage-b supervisor: trader recovered "
                              "pid=%s beat age=%.1fs poll %s -> %s"
                              % (pending["trader_pid"], age,
                                 pending["baseline_poll"],
                                 int(poll)), flush=True)
                        self._verify_pending = None
                        return "recovered"
        if now > pending["deadline"]:
            self._journal_trader_event("trader_recovery_unverified", {
                "trader_pid": pending["trader_pid"],
                "deadline_s": TRADER_RECOVERY_VERIFY_TIMEOUT_S})
            print("stage-b supervisor: trader recovery UNVERIFIED "
                  "pid=%s (no fresh beat with advancing poll count "
                  "within %ss)"
                  % (pending["trader_pid"],
                     TRADER_RECOVERY_VERIFY_TIMEOUT_S), flush=True)
            self._verify_pending = None
            return "unverified"
        return "waiting"

    def _handle_child_exit(self, now):
        """The trader process exited. Journals the death, flags a
        crash loop at 3 exits in 120s, and returns 'restart' or
        'storm-hold' (the 6 starts / 600s brake)."""
        self.child = None
        self.child_pid = None
        self.restarts += 1
        self.exits = [t for t in self.exits
                      if now - t < CRASH_LOOP_WINDOW_S]
        if not self.exits:
            self._crash_loop_flagged = False
        self.exits.append(now)
        self._journal_trader_event("trader_exit", {
            "restarts": self.restarts,
            "exits_in_window": len(self.exits)})
        if len(self.exits) >= CRASH_LOOP_EXITS and \
                not self._crash_loop_flagged:
            self._crash_loop_flagged = True
            self._journal_trader_event("crash_loop", {
                "exits_in_window": len(self.exits),
                "window_s": CRASH_LOOP_WINDOW_S,
                "restarts": self.restarts})
            print("stage-b supervisor: trader crash-looping "
                  "(%d exits in %ss); storm guard still applies"
                  % (len(self.exits), CRASH_LOOP_WINDOW_S),
                  flush=True)
        recent = [t for t in self.starts
                  if now - t < STORM_WINDOW_S]
        if len(recent) >= STORM_MAX_STARTS:
            return "storm-hold"
        return "restart"

    def _write_heartbeat(self):
        beat = self._read_trader_beat()
        intel_status = self._intel_status()
        hb = {
            "ts": time.time(),
            "supervisor_pid": os.getpid(),
            "trader_pid": self.child_pid,
            "trader_state": self.state,
            "intel_pid": self.intel_pid,
            "intel_state": ((intel_status or {}).get("state")
                            or ("starting" if self.intel is not None
                                else "not_running")),
            "intel_restarts": self.intel_restarts,
            "restarts": self.restarts,
            "uptime_s": round(time.time() - self.start_ts, 1),
            "poll_count": self.polls,
            "trader_poll_count": (beat or {}).get("poll_count"),
            "last_signal_ts": (beat or {}).get("last_signal_ts"),
            "entries": self.n_entries,
            "closes": self.n_closes,
            "open_positions": self.n_open,
            "cash": None,
            "equity": self.equity,
            "day_realized_pnl": self.day_realized_pnl,
            "drawdown_pct": round(self.drawdown_pct, 2),
            "gate_status": self.gate_status,
            "home": HOME,
        }
        paper = _read_json(PAPER_LEDGER)
        if paper is not None:
            hb["cash"] = float(paper.get("cash") or 0.0)
        _atomic_write(os.path.join(RUN_DIR, "heartbeat.json"), hb)
        return hb

    def _write_breach(self, reason):
        record = {
            "ts": time.time(),
            "reason": reason,
            "day_realized_pnl": self.day_realized_pnl,
            "drawdown_pct": round(self.drawdown_pct, 2),
            "equity": self.equity,
            "peak_equity": self.peak_equity,
            "closes": self.n_closes,
            "open_positions": self.n_open,
        }
        _atomic_write(os.path.join(RUN_DIR, "gate_breach.json"), record)
        self.breach = record

    def _backoff(self):
        idx = min(self.restarts, len(BACKOFF_LADDER) - 1)
        return BACKOFF_LADDER[idx]

    def _storm_hold_wait(self):
        """Wait out the storm brake, then start fresh. Used by
        both the child-exit branch and the forced-restart path:
        either way the supervisor stops trying for STORM_HOLD_S
        instead of restarting in a loop. The supervisor lock
        stays held, so the watchdog will not relaunch us while
        we hold. Stops the (stalled) trader first; on the exit
        branch the child is already gone, so the stop is a
        no-op there."""
        if self._verify_pending is not None:
            self._journal_trader_event(
                "trader_recovery_cancelled", {
                    "trader_pid": self._verify_pending.get(
                        "trader_pid"),
                    "state": "storm-hold"})
            self._verify_pending = None
        self._stop_child()
        self._write_heartbeat()
        time.sleep(STORM_HOLD_S)
        self.starts = []
        self.state = "restarting"
        if not self.stop_requested:
            self._start_child()

    def run(self):
        if self.breach is not None:
            self.state = "paused-gate"
            self.gate_status = "breach:" + str(
                self.breach.get("reason", "unknown"))
        elif _killswitch_halted() or _verdict_halted():
            self.state = "halted-verdict"
        else:
            self._start_child()
        # The intelligence daemon never trades: it runs under this
        # supervisor in every state, including paused-gate and
        # halted-verdict, so its status.json stays fresh and the
        # entry guard's intelligence block clears on its own terms
        # whenever trading resumes. Started after the trader so a
        # deployment marker refusal leaves no orphaned child.
        self._start_intel()
        last_hb = 0.0
        while not self.stop_requested:
            now = time.time()
            self.polls += 1
            if self.state == "running" and self.child is not None:
                ret = self.child.poll()
                if ret is not None:
                    action = self._handle_child_exit(now)
                    self.state = "restarting"
                    if action == "storm-hold":
                        self.state = "storm-hold"
                    else:
                        time.sleep(self._backoff())
                    if not self.stop_requested and \
                            self.state != "storm-hold":
                        self._start_child()
            # Trader watch: the supervisor heartbeat cannot prove
            # the trader is alive, so the trader's own beat and
            # poll count decide, and a restart here is verified
            # by that same proof, never by this heartbeat alone.
            if self.state in ("running", "restarting"):
                self._maybe_restart_trader(now)
            # Intelligence watch: same loop, own brake. It runs in
            # every state, not just while the trader runs.
            self._maybe_restart_intel(now)
            if self.state == "storm-hold":
                self._storm_hold_wait()
            self._check_trader_recovery(now)
            breach = None
            if self.state in ("running", "restarting", "storm-hold"):
                breach = self._check_gates()
            if breach is not None:
                if breach == "verdict-halt":
                    self._stop_child()
                    self.state = "halted-verdict"
                    self.gate_status = "halted-verdict"
                else:
                    self._stop_child()
                    self._write_breach(breach)
                    self.state = "paused-gate"
                    self.gate_status = "breach:" + breach
                self._write_heartbeat()
            if now - last_hb >= HEARTBEAT_EVERY_S:
                self._write_heartbeat()
                last_hb = now
            time.sleep(POLL_EVERY_S)
        self._stop_child()
        self._stop_intel()
        self._write_heartbeat()
        return 0


def main():
    os.makedirs(RUN_DIR, exist_ok=True)
    lock_path = os.path.join(RUN_DIR, "supervisor.lock")
    lock_fh = open(lock_path, "a+")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("stage-b supervisor already running (lock held)", file=sys.stderr)
        return 2
    sup = Supervisor()

    def _sig(_signum, _frame):
        sup.stop_requested = True

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    try:
        return sup.run()
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


if __name__ == "__main__":
    raise SystemExit(main())
