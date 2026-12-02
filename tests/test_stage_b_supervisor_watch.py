#!/usr/bin/env python3
"""Stage B supervisor trader-watch tests (2026-12-02, owner order:
auto recovery hardened to the trader itself).

Proves scripts/stage_b/stage_b_demo.py:
- a dead trader (beat stale) is restarted while the supervisor
  stays up, and the restart is journaled with the reason;
- a trader whose beat is fresh but whose poll count is frozen
  (wedged main loop) is restarted too;
- a crash-looping trader (3 exits in 120s) is flagged in the
  journal;
- a healthy trader is never restarted;
- every recovery is verified by the trader's own fresh beat and
  advancing poll count, and an unverified recovery says so
  plainly instead of claiming success;
- the supervisor never restarts the trader when the state is
  paused-gate or halted-verdict;
- the supervisor heartbeat carries live state (poll count,
  trader poll count, last signal time).

No network, no real trader: the child is a fake process and the
trader beat is a temp file. pytest style.
"""
import json
import os
import subprocess
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STAGE_B = os.path.join(REPO_ROOT, "scripts", "stage_b")
sys.path.insert(0, STAGE_B)

import stage_b_demo as sbd


class FakeProc:
    def __init__(self, pid, exit_code=None):
        self.pid = pid
        self._exit_code = exit_code
        self.terminated = False

    def poll(self):
        return self._exit_code

    def terminate(self):
        self.terminated = True
        self._exit_code = -15

    def wait(self, timeout=None):
        return self._exit_code

    def kill(self):
        self.terminated = True
        self._exit_code = -9


def _dead_pid():
    """A pid that is certainly not alive: spawn and reap sleep."""
    proc = subprocess.Popen(["sleep", "0.01"])
    proc.wait()
    return proc.pid


class _Env:
    def __init__(self, tmp_path, monkeypatch):
        self.run = tmp_path / "run"
        self.home = tmp_path / "home"
        self.run.mkdir()
        (self.home / "run").mkdir(parents=True)
        monkeypatch.setattr(sbd, "RUN_DIR", str(self.run))
        monkeypatch.setattr(sbd, "HOME", str(self.home))
        monkeypatch.setattr(sbd, "LANE_LEDGER",
                            str(self.home / "grad_select_ledger.json"))
        monkeypatch.setattr(sbd, "PAPER_LEDGER",
                            str(self.home / "paper_account" / "ledger.json"))
        monkeypatch.setattr(sbd, "KILLSWITCH_STATE",
                            str(self.home / "killswitch" / "state.json"))
        monkeypatch.setattr(sbd, "DEPLOYMENT_MARKER",
                            str(self.home / "live" / "deployment.json"))
        self.sup = sbd.Supervisor()
        self.sup.state = "running"
        self.starts = []
        self.stops = []
        sup = self.sup

        def _fake_start():
            proc = FakeProc(os.getpid())
            sup.child = proc
            sup.child_pid = proc.pid
            sup._child_started_ts = time.time()
            sup._last_trader_poll = None
            sup._last_trader_poll_ts = 0.0
            sup.starts.append(time.time())
            sup.state = "running"
            self.starts.append(proc.pid)

        def _fake_stop(timeout=15):
            self.stops.append(1)
            sup.child = None
            sup.child_pid = None

        sup._start_child = _fake_start
        sup._stop_child = _fake_stop
        # Past the start grace period, so the watch judges the beat.
        sup._child_started_ts = time.time() - 60.0
        sup.child = FakeProc(os.getpid())
        sup.child_pid = os.getpid()

    def beat(self, age_s, poll_count, pid=None):
        path = os.path.join(str(self.home), "run", "heartbeat.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"beats": {"grad-select-trader": {
                "ts": time.time() - age_s,
                "pid": pid if pid is not None else os.getpid(),
                "poll_count": poll_count,
                "last_signal_ts": time.time() - 5.0,
            }}}, fh)

    def journal(self):
        path = os.path.join(str(self.run), "trader_recovery.jsonl")
        try:
            with open(path, encoding="utf-8") as fh:
                return [json.loads(line) for line in fh if line.strip()]
        except OSError:
            return []

    def events(self):
        return [rec["event"] for rec in self.journal()]


def test_healthy_trader_never_restarted(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.beat(age_s=1.0, poll_count=42)
    assert env.sup._maybe_restart_trader(time.time()) == "ok"
    assert env.starts == [] and env.stops == []
    assert env.journal() == []


def test_stale_beat_restarts_trader(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.beat(age_s=40.0, poll_count=42)
    assert env.sup._maybe_restart_trader(time.time()) == "restarted"
    assert len(env.stops) == 1 and len(env.starts) == 1
    restarts = [r for r in env.journal() if r["event"] == "trader_restart"]
    assert len(restarts) == 1
    assert restarts[0]["reason"] == "trader-beat-stale"
    assert restarts[0]["old_trader_pid"] == os.getpid()
    assert env.sup._verify_pending is not None


def test_dead_process_restarts_trader(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    dead = _dead_pid()
    env.sup.child_pid = dead
    env.beat(age_s=1.0, poll_count=42, pid=dead)
    assert env.sup._maybe_restart_trader(time.time()) == "restarted"
    assert [r for r in env.journal()
            if r["event"] == "trader_restart"][0]["reason"] == \
        "trader-process-dead"


def test_missing_beat_restarts_trader(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    assert env.sup._maybe_restart_trader(time.time()) == "restarted"
    assert [r for r in env.journal()
            if r["event"] == "trader_restart"][0]["reason"] == \
        "trader-beat-missing"


def test_frozen_poll_count_restarts_wedged_trader(
        tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    now = time.time()
    env.beat(age_s=1.0, poll_count=42)
    ok, reason, _ = env.sup._trader_status(now)
    assert ok is True, reason
    # Same poll count 11s later: the beat is fresh, the main loop
    # is not progressing.
    env.beat(age_s=1.0, poll_count=42)
    assert env.sup._maybe_restart_trader(now + 11.0) == "restarted"
    assert [r for r in env.journal()
            if r["event"] == "trader_restart"][0]["reason"] == \
        "trader-poll-stalled"


def test_advancing_poll_count_is_healthy(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    now = time.time()
    env.beat(age_s=1.0, poll_count=42)
    assert env.sup._trader_status(now)[0] is True
    env.beat(age_s=1.0, poll_count=43)
    assert env.sup._maybe_restart_trader(now + 11.0) == "ok"
    assert env.starts == []


def test_crash_loop_flagged_at_three_exits(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    now = time.time()
    assert env.sup._handle_child_exit(now) == "restart"
    assert env.sup._handle_child_exit(now + 30) == "restart"
    assert env.sup._handle_child_exit(now + 60) == "restart"
    assert "crash_loop" in env.events()
    rec = [r for r in env.journal() if r["event"] == "crash_loop"][0]
    assert rec["exits_in_window"] == 3
    assert rec["window_s"] == sbd.CRASH_LOOP_WINDOW_S


def test_recovery_verified_by_advancing_poll_count(
        tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    now = time.time()
    env.sup._verify_pending = {
        "trader_pid": os.getpid(), "baseline_poll": None,
        "deadline": now + 120.0}
    env.beat(age_s=1.0, poll_count=50)
    assert env.sup._check_trader_recovery(now) == "waiting"
    env.beat(age_s=1.0, poll_count=52)
    assert env.sup._check_trader_recovery(now + 2.0) == "recovered"
    rec = [r for r in env.journal()
           if r["event"] == "trader_recovered"][0]
    assert rec["poll_before"] == 50 and rec["poll_after"] == 52
    assert rec["beat_age_s"] <= sbd.TRADER_BEAT_STALE_S


def test_recovery_unverified_after_deadline(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    now = time.time()
    env.sup._verify_pending = {
        "trader_pid": os.getpid(), "baseline_poll": None,
        "deadline": now + 120.0}
    env.beat(age_s=40.0, poll_count=50)  # stale beat, never fresh
    assert env.sup._check_trader_recovery(now + 130.0) == "unverified"
    assert "trader_recovery_unverified" in env.events()
    assert "trader_recovered" not in env.events()


def test_paused_gate_never_restarts_trader(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.sup.state = "paused-gate"
    env.beat(age_s=999.0, poll_count=42)
    assert env.sup._maybe_restart_trader(time.time()) == "skipped-state"
    assert env.starts == [] and env.journal() == []


def test_halted_verdict_never_restarts_trader(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.sup.state = "halted-verdict"
    env.beat(age_s=999.0, poll_count=42)
    assert env.sup._maybe_restart_trader(time.time()) == "skipped-state"
    assert env.starts == []


def test_supervisor_heartbeat_carries_live_state(
        tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.sup.polls = 7
    env.beat(age_s=1.0, poll_count=42)
    hb = env.sup._write_heartbeat()
    assert hb["poll_count"] == 7
    assert hb["trader_poll_count"] == 42
    assert hb["last_signal_ts"] is not None
    assert hb["trader_state"] == "running"
    with open(os.path.join(str(env.run), "heartbeat.json")) as fh:
        saved = json.load(fh)
    assert saved["trader_poll_count"] == 42


def test_constants_are_the_rule():
    assert sbd.HEARTBEAT_EVERY_S == 5.0
    assert sbd.TRADER_BEAT_STALE_S == 15.0
    assert sbd.TRADER_RECOVERY_VERIFY_TIMEOUT_S == 120.0
    assert sbd.CRASH_LOOP_EXITS == 3
