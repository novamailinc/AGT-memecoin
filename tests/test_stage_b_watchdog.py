#!/usr/bin/env python3
"""Stage B watchdog tests (2026-12-02, owner order: heartbeat 5s,
trigger 15s, deep pass every 5 min, recovery verified by the
trader's own beat, never by the supervisor heartbeat alone).

Proves scripts/stage_b/stage_b_watchdog.py:
- a heartbeat older than 15s fires a relaunch;
- a heartbeat 6s old, and a single missed beat, do NOT;
- a verified relaunch is reported only when the heartbeat is
  fresh and advancing again (a failed verification says FAILED,
  never success);
- the deep pass runs on its 5 minute cadence even though the
  cron fires every 2 minutes;
- a trader down while the supervisor is alive restarts the
  supervisor (never a trader directly), then verifies the trader
  beat is fresh and advancing;
- paused-gate and halted-verdict never relaunch.

No network, no real supervisor, no real trader: every launch is
a recorded fake, every heartbeat a temp file. pytest style.
"""
import json
import os
import subprocess
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STAGE_B = os.path.join(REPO_ROOT, "scripts", "stage_b")
sys.path.insert(0, STAGE_B)

import stage_b_watchdog as wd


def _write(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)


class _Env:
    """A fake run dir + trader home for one test."""

    def __init__(self, tmp_path, monkeypatch):
        self.run = tmp_path / "run"
        self.home = tmp_path / "home"
        self.run.mkdir()
        (self.home / "run").mkdir(parents=True)
        monkeypatch.setattr(wd, "RUN_DIR", str(self.run))
        monkeypatch.setattr(wd, "HEARTBEAT", str(self.run / "heartbeat.json"))
        monkeypatch.setattr(wd, "LOCK", str(self.run / "supervisor.lock"))
        monkeypatch.setattr(wd, "STATE_FILE", str(self.run / "watchdog_state.json"))
        monkeypatch.setattr(wd, "TRADER_BEAT", str(self.home / "run" / "heartbeat.json"))
        monkeypatch.setattr(wd, "LANE_LEDGER", str(self.home / "grad_select_ledger.json"))
        self.relaunches = []
        self.restarts = []
        monkeypatch.setattr(wd, "_relaunch_supervisor",
                            lambda: self.relaunches.append(1))
        monkeypatch.setattr(wd, "_restart_supervisor",
                            lambda pid: self.restarts.append(pid) or True)
        self.monkeypatch = monkeypatch

    def fake_verify(self, result=(True, {"proof": "fake-ok"})):
        self.monkeypatch.setattr(
            wd, "_verify_recovery", lambda *a, **k: result)

    def sup_hb(self, age_s, pid=None, state="running"):
        _write(wd.HEARTBEAT, {
            "ts": time.time() - age_s,
            "supervisor_pid": pid if pid is not None else os.getpid(),
            "trader_pid": os.getpid(),
            "trader_state": state,
            "restarts": 0,
        })

    def trader_beat(self, age_s, poll_count, pid=None):
        _write(wd.TRADER_BEAT, {"beats": {"grad-select-trader": {
            "ts": time.time() - age_s,
            "pid": pid if pid is not None else os.getpid(),
            "poll_count": poll_count,
        }}})

    def ledger(self, state="active"):
        _write(wd.LANE_LEDGER, {"state": state, "bankroll": 100.0})

    def deep_due(self, seconds_ago=301):
        _write(wd.STATE_FILE, {"last_deep_pass_ts": time.time() - seconds_ago})

    def deep_not_due(self, seconds_ago=60):
        self.deep_due(seconds_ago)


def test_constants_are_the_rule():
    assert wd.HEARTBEAT_S == 5.0
    assert wd.TRIGGER_S == 15.0
    assert wd.DEEP_PASS_EVERY_S == 300.0
    assert wd.VERIFY_WAIT_S == 180.0
    assert wd.DEEP_PASS_GAP_S == 130.0


def test_trigger_fires_after_15s(tmp_path, monkeypatch, capsys):
    env = _Env(tmp_path, monkeypatch)
    env.fake_verify()
    env.sup_hb(age_s=16.0, pid=os.getpid())
    assert wd.main() == 0
    assert len(env.relaunches) == 1
    assert "relaunched supervisor, verified" in capsys.readouterr().out


def test_no_relaunch_at_6s(tmp_path, monkeypatch, capsys):
    env = _Env(tmp_path, monkeypatch)
    env.sup_hb(age_s=6.0)
    env.deep_not_due()
    assert wd.main() == 0
    assert env.relaunches == []
    assert "supervisor alive" in capsys.readouterr().out


def test_single_missed_beat_does_not_relaunch(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.sup_hb(age_s=10.0)  # one 5s beat missed, plus jitter
    env.deep_not_due()
    assert wd.main() == 0
    assert env.relaunches == []


def test_no_heartbeat_file_relaunches_when_lock_free(
        tmp_path, monkeypatch, capsys):
    env = _Env(tmp_path, monkeypatch)
    env.fake_verify()
    assert wd.main() == 0
    assert len(env.relaunches) == 1
    assert "no heartbeat file yet" in capsys.readouterr().out


def test_verification_failure_reported_plainly(
        tmp_path, monkeypatch, capsys):
    env = _Env(tmp_path, monkeypatch)
    monkeypatch.setattr(
        wd, "_verify_recovery",
        lambda *a, **k: (False, "supervisor heartbeat not fresh"))
    env.sup_hb(age_s=30.0)
    assert wd.main() == 1
    assert len(env.relaunches) == 1
    out = capsys.readouterr().out
    assert "VERIFICATION FAILED" in out
    assert "verified:" not in out


def test_deep_pass_runs_on_cadence(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.sup_hb(age_s=2.0)
    calls = []
    monkeypatch.setattr(wd, "_deep_pass",
                        lambda now, sleep_fn=time.sleep: calls.append(1) or (True, "ok", {}))
    env.deep_not_due(seconds_ago=60)
    assert wd.main() == 0
    assert calls == []
    env.deep_due(seconds_ago=301)
    assert wd.main() == 0
    assert len(calls) == 1


def test_trader_down_restarts_supervisor_not_trader(
        tmp_path, monkeypatch, capsys):
    env = _Env(tmp_path, monkeypatch)
    env.fake_verify()
    env.sup_hb(age_s=2.0)
    env.deep_due()
    monkeypatch.setattr(
        wd, "_deep_pass",
        lambda now, sleep_fn=time.sleep: (
            False, "trader-down", "trader beat stale (age 40s)"))
    assert wd.main() == 0
    assert len(env.restarts) == 1
    assert env.relaunches == []  # the restart path relaunches it
    out = capsys.readouterr().out
    assert "trader verified back" in out


def test_paused_gate_never_relaunches(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.sup_hb(age_s=999.0, state="paused-gate")
    assert wd.main() == 0
    assert env.relaunches == []
    assert env.restarts == []


def test_halted_verdict_never_relaunches(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    env.sup_hb(age_s=999.0, state="halted-verdict")
    assert wd.main() == 0
    assert env.relaunches == []


def test_deep_pass_advancing_proof(tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    now = time.time()
    sup_calls = {"n": 0}
    beat_calls = {"n": 0}

    def _sup():
        sup_calls["n"] += 1
        return {"ts": now - 7 + 2 * sup_calls["n"],
                "supervisor_pid": os.getpid(),
                "trader_pid": os.getpid(), "trader_state": "running"}

    def _beat():
        beat_calls["n"] += 1
        return {"ts": now - 5 + 2 * beat_calls["n"],
                "pid": os.getpid(),
                "poll_count": 10 + beat_calls["n"]}

    monkeypatch.setattr(wd, "_read_supervisor_hb", _sup)
    monkeypatch.setattr(wd, "_read_trader_beat", _beat)
    env.ledger("active")
    ok, kind, detail = wd._deep_pass(now, sleep_fn=lambda s: None)
    assert ok is True and kind == "ok", detail


def test_deep_pass_frozen_poll_count_is_trader_down(
        tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    now = time.time()
    sup_calls = {"n": 0}
    beat_calls = {"n": 0}

    def _sup():
        sup_calls["n"] += 1
        return {"ts": now - 7 + 2 * sup_calls["n"],
                "supervisor_pid": os.getpid(),
                "trader_pid": os.getpid(), "trader_state": "running"}

    def _beat():
        beat_calls["n"] += 1
        return {"ts": now - 5 + 2 * beat_calls["n"],
                "pid": os.getpid(),
                "poll_count": 10}  # frozen: the beat moves, the polls do not

    monkeypatch.setattr(wd, "_read_supervisor_hb", _sup)
    monkeypatch.setattr(wd, "_read_trader_beat", _beat)
    env.ledger("active")
    ok, kind, detail = wd._deep_pass(now, sleep_fn=lambda s: None)
    assert ok is False and kind == "trader-down", detail
    assert "poll count" in detail


def test_verify_recovery_needs_advancing_proof(
        tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    now = time.time()
    sup_calls = {"n": 0}
    beat_calls = {"n": 0}

    def _sup():
        sup_calls["n"] += 1
        return {"ts": now - 7 + 2 * sup_calls["n"],
                "supervisor_pid": os.getpid()}

    def _beat():
        beat_calls["n"] += 1
        return {"ts": now - 5 + 2 * beat_calls["n"],
                "pid": os.getpid(),
                "poll_count": 20 + beat_calls["n"]}

    monkeypatch.setattr(wd, "_read_supervisor_hb", _sup)
    monkeypatch.setattr(wd, "_read_trader_beat", _beat)
    ok, proof = wd._verify_recovery(wait_s=30.0,
                                    sleep_fn=lambda s: None)
    assert ok is True, proof
    assert "poll 21 -> 22" in str(proof.get("trader"))


def test_verify_recovery_fails_on_frozen_heartbeat(
        tmp_path, monkeypatch):
    env = _Env(tmp_path, monkeypatch)
    now = time.time()
    monkeypatch.setattr(wd, "_read_supervisor_hb",
                        lambda: {"ts": now - 2,
                                 "supervisor_pid": os.getpid()})
    monkeypatch.setattr(wd, "_read_trader_beat",
                        lambda: {"ts": now - 1, "pid": os.getpid(),
                                 "poll_count": 5})
    ok, reason = wd._verify_recovery(wait_s=0.5,
                                     sleep_fn=lambda s: None)
    assert ok is False, reason
