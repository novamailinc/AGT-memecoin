#!/usr/bin/env python3
"""Stage B demo watchdog (cron-callable, no args).

Checks the Stage B demo supervisor heartbeat at
run/stage-b/heartbeat.json and relaunches the supervisor detached
if it is dead or its heartbeat is older than 15s (3 missed 5
second beats), only when the supervisor lock is free. It never
launches a second supervisor, and never relaunches the trader
when the state is paused-gate or halted-verdict. After any
relaunch, it verifies the work: the supervisor heartbeat must be
fresh and advancing again before the run ends, and the trader
beat must be fresh with an advancing poll count; if verification
fails, that is reported plainly instead of claiming success.

Every 5 minutes it also runs a full verification pass:
supervisor alive, trader process alive, trader beat fresh and
advancing, ledger readable with state active, supervisor
heartbeat advancing across two reads. The last deep pass is
tracked in run/stage-b/watchdog_state.json so it runs on the
5 minute cadence even though the cron fires every 2 minutes.

The heartbeat carries live state (poll count, positions, closes,
last signal time), not just a time stamp: the deep pass and the
relaunch verification read the trader's own beat, never the
supervisor heartbeat alone, because the supervisor writes a
fresh heartbeat every 5 seconds even when the trader is dead.

The watchdog never starts a trader directly. When the trader is
down while the supervisor is alive, it restarts the supervisor
(SIGTERM, then SIGKILL if it will not go), and the fresh
supervisor brings the trader back.

Exit 0 with a one-line status; exit 1 when a relaunch or a deep
pass failed verification, so the failure is visible instead of
silent. Never changes demo config, never touches a credential.
"""
import fcntl
import json
import os
import signal
import subprocess
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
RUN_DIR = os.environ.get(
    "STAGE_B_RUN_DIR") or os.path.join(REPO_ROOT, "run", "stage-b")
HEARTBEAT = os.path.join(RUN_DIR, "heartbeat.json")
LOCK = os.path.join(RUN_DIR, "supervisor.lock")
DEMO = os.path.join(REPO_ROOT, "scripts", "stage_b", "stage_b_demo.py")
SUPERVISOR_LOG = os.path.join(RUN_DIR, "supervisor.log")
STATE_FILE = os.path.join(RUN_DIR, "watchdog_state.json")
TRADER_HOME = os.environ.get(
    "FOREX_AGENT_HOME") or "/home/hatch/.forex-agent-stage-b"
TRADER_BEAT = os.path.join(TRADER_HOME, "run", "heartbeat.json")
LANE_LEDGER = os.path.join(TRADER_HOME, "grad_select_ledger.json")

# Hardcoded (2026-12-02, owner order: heartbeat 5s, cron 2 min,
# watchdog deep pass 5 min). These numbers ARE the rule: the
# trigger is 3 missed 5 second beats, the deep pass runs every
# 5 minutes, and neither drifts nor weakens.
# The verify wait and the deep-pass gap are sized to the
# trader's real single-poll latency, not to the heartbeat
# cadence: one poll does a GeckoTerminal backfill of up to
# 5 pages at a 15s HTTP timeout each (75s worst case) plus
# the evaluation, so a new trader's first poll can take well
# over a minute. A 90s verify wait failed a healthy relaunch
# (2026-12-02: poll still at 16 when the window closed, the
# restart had landed), and a 6s deep-pass gap mistakes a slow
# poll for a dead trader. The 180s verify wait and the 130s
# gap sit above the 120s supervisor stall window.
HEARTBEAT_S = 5.0
TRIGGER_S = 15.0
DEEP_PASS_EVERY_S = 300.0
VERIFY_WAIT_S = 180.0
TRADER_BEAT_STALE_S = 15.0
DEEP_PASS_GAP_S = 130.0
SUPERVISOR_STOP_WAIT_S = 15.0
SUPERVISOR_STOP_KILL_AFTER_S = 10.0


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _read_supervisor_hb():
    hb = _read_json(HEARTBEAT)
    return hb if isinstance(hb, dict) else None


def _read_trader_beat():
    doc = _read_json(TRADER_BEAT)
    beats = (doc or {}).get("beats") or {}
    rec = beats.get("grad-select-trader")
    return rec if isinstance(rec, dict) else None


def _read_lane_ledger():
    doc = _read_json(LANE_LEDGER)
    return doc if isinstance(doc, dict) else None


def _read_state():
    st = _read_json(STATE_FILE)
    return st if isinstance(st, dict) else {}


def _write_state(state):
    try:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def _lock_free():
    try:
        fh = open(LOCK, "a+")
    except OSError:
        return False
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return True
    except OSError:
        return False
    finally:
        fh.close()


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def _supervisor_healthy(hb, now):
    """Fresh heartbeat (at most 3 missed 5s beats) and a live
    supervisor pid. A heartbeat 6s old is healthy: one transient
    miss never flaps the trader."""
    if hb is None:
        return False
    pid = hb.get("supervisor_pid")
    if not pid or not _pid_alive(pid):
        return False
    return now - float(hb.get("ts") or 0) <= TRIGGER_S


def _trader_beat_healthy(beat, now):
    """The trader's own beat, fresh. Returns (ok, reason)."""
    if beat is None:
        return False, "trader beat missing"
    age = now - float(beat.get("ts") or 0)
    if age > TRADER_BEAT_STALE_S:
        return False, "trader beat stale (age %.0fs)" % age
    return True, ""


def _verify_recovery(wait_s=VERIFY_WAIT_S, sleep_fn=time.sleep):
    """After a (re)launch: the supervisor heartbeat must be fresh
    AND advancing across two reads, and the trader beat must be
    fresh with an advancing poll count (or, for a trader that
    predates the live-state beat, a fresh and advancing beat ts).
    Returns (ok, proof-or-reason). Never claims success on the
    supervisor heartbeat alone: a live supervisor with a dead
    trader is a failed recovery."""
    deadline = time.time() + wait_s
    first_sup_ts = None
    first_beat_ts = None
    first_poll = None
    last_reason = "no heartbeat seen yet"
    while True:
        now = time.time()
        hb = _read_supervisor_hb()
        beat = _read_trader_beat()
        sup_ok = False
        if hb is not None:
            age = now - float(hb.get("ts") or 0)
            ts = float(hb.get("ts") or 0)
            if first_sup_ts is None:
                first_sup_ts = ts
            sup_ok = age <= TRIGGER_S and ts > first_sup_ts
            last_reason = ("supervisor heartbeat age %.0fs"
                           % age) if not sup_ok else last_reason
        else:
            last_reason = "no supervisor heartbeat yet"
        trader_ok = False
        if beat is not None:
            age = now - float(beat.get("ts") or 0)
            ts = float(beat.get("ts") or 0)
            poll = beat.get("poll_count")
            if first_beat_ts is None:
                first_beat_ts = ts
                first_poll = poll
            if isinstance(poll, (int, float)) and isinstance(
                    first_poll, (int, float)):
                trader_ok = age <= TRADER_BEAT_STALE_S and \
                    ts > first_beat_ts and int(poll) > int(first_poll)
            else:
                trader_ok = age <= TRADER_BEAT_STALE_S and \
                    ts > first_beat_ts
            if not trader_ok:
                last_reason = "trader beat age %.0fs poll %s" % (
                    age, poll)
        else:
            last_reason = "no trader beat yet"
        if sup_ok and trader_ok:
            return True, {
                "supervisor": "fresh and advancing",
                "trader": "beat fresh, poll %s -> %s" % (
                    first_poll, beat.get("poll_count")),
            }
        if now >= deadline:
            return False, last_reason
        sleep_fn(2.0)


def _deep_pass(now, sleep_fn=time.sleep):
    """Full verification, every 5 minutes. Returns
    (ok, kind, detail): kind is 'ok', 'trader-down' (the
    supervisor must be restarted so it brings the trader back),
    or 'failed' (report plainly, no restart fixes it)."""
    hb1 = _read_supervisor_hb()
    beat1 = _read_trader_beat()
    if hb1 is None:
        return False, "failed", "no supervisor heartbeat"
    pid = hb1.get("supervisor_pid")
    if not pid or not _pid_alive(pid):
        return False, "failed", "supervisor pid %s not alive" % pid
    if now - float(hb1.get("ts") or 0) > TRIGGER_S:
        return False, "failed", "supervisor heartbeat stale"
    trader_pid = hb1.get("trader_pid")
    if trader_pid and not _pid_alive(trader_pid):
        return False, "trader-down", "trader process %s dead" % (
            trader_pid)
    sleep_fn(DEEP_PASS_GAP_S)
    now2 = time.time()
    hb2 = _read_supervisor_hb()
    beat2 = _read_trader_beat()
    if hb2 is None or float(hb2.get("ts") or 0) <= float(
            hb1.get("ts") or 0):
        return False, "failed", \
            "supervisor heartbeat not advancing across two reads"
    if beat1 is None or beat2 is None:
        return False, "trader-down", "trader beat missing"
    ok, reason = _trader_beat_healthy(beat2, now2)
    if not ok:
        return False, "trader-down", reason
    if float(beat2.get("ts") or 0) <= float(beat1.get("ts") or 0):
        return False, "trader-down", "trader beat not advancing"
    p1, p2 = beat1.get("poll_count"), beat2.get("poll_count")
    if isinstance(p1, (int, float)) and isinstance(
            p2, (int, float)) and int(p2) <= int(p1):
        return False, "trader-down", \
            "trader poll count not advancing (%s -> %s)" % (p1, p2)
    ledger = _read_lane_ledger()
    if ledger is None:
        return False, "failed", "lane ledger unreadable"
    if ledger.get("state") != "active":
        return False, "failed", "lane ledger state=%s (not active)" % (
            ledger.get("state"))
    return True, "ok", {
        "supervisor_pid": pid, "trader_pid": trader_pid,
        "trader_poll_count": p2, "ledger_state": "active"}


def _relaunch_supervisor():
    env = dict(os.environ)
    env["FOREX_AGENT_HOME"] = env.get(
        "FOREX_AGENT_HOME") or "/home/hatch/.forex-agent-stage-b"
    env["PAPER_ACCOUNT_START"] = "100"
    env.pop("AGT_GRAD_CYCLE_ENABLED", None)
    os.makedirs(RUN_DIR, exist_ok=True)
    with open(SUPERVISOR_LOG, "ab") as log:
        subprocess.Popen(
            [sys.executable, DEMO], cwd=REPO_ROOT, env=env,
            stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True, close_fds=True)


def _restart_supervisor(pid):
    """Stop the live supervisor and relaunch it detached. The
    fresh supervisor starts a fresh trader; the watchdog never
    starts a trader directly. Returns True when a fresh
    supervisor was launched, False when the old one would not
    go (never launch a second supervisor)."""
    try:
        os.kill(int(pid), signal.SIGTERM)
    except Exception:
        return False
    killed = False
    waited = 0.0
    while waited < SUPERVISOR_STOP_WAIT_S:
        if _lock_free():
            _relaunch_supervisor()
            return True
        if waited >= SUPERVISOR_STOP_KILL_AFTER_S and not killed:
            try:
                os.kill(int(pid), signal.SIGKILL)
            except Exception:
                pass
            killed = True
        time.sleep(0.5)
        waited += 0.5
    return False


def main():
    hb = _read_supervisor_hb()
    now = time.time()
    if hb is not None:
        state = hb.get("trader_state")
        if state in ("paused-gate", "halted-verdict"):
            print("stage-b watchdog: supervisor alive, state=%s "
                  "(trader stopped by design, no relaunch)" % state)
            return 0
    if not _supervisor_healthy(hb, now):
        if hb is not None:
            print("stage-b watchdog: supervisor heartbeat stale "
                  "(age=%.0fs, pid=%s, state=%s)" % (
                      now - float(hb.get("ts") or 0),
                      hb.get("supervisor_pid"),
                      hb.get("trader_state")))
        else:
            print("stage-b watchdog: no heartbeat file yet")
        if not _lock_free():
            print("stage-b watchdog: supervisor lock held, "
                  "not relaunching")
            return 0
        _relaunch_supervisor()
        ok, proof = _verify_recovery()
        if ok:
            print("stage-b watchdog: relaunched supervisor, "
                  "verified: %s" % (proof,))
            return 0
        print("stage-b watchdog: relaunch VERIFICATION FAILED: "
              "%s (supervisor/trader may still be down)" % (proof,))
        return 1
    # Supervisor alive: deep pass on the 5 minute cadence.
    pid = hb.get("supervisor_pid")
    age = now - float(hb.get("ts") or 0)
    state = hb.get("trader_state")
    last_deep = float((_read_state() or {}).get(
        "last_deep_pass_ts") or 0)
    if now - last_deep >= DEEP_PASS_EVERY_S:
        ok, kind, detail = _deep_pass(now)
        if ok:
            _write_state({"last_deep_pass_ts": time.time(),
                          "last_deep_detail": detail})
            print("stage-b watchdog: supervisor alive pid=%s "
                  "age=%.0fs state=%s; deep pass ok (%s)"
                  % (pid, age, state, detail))
            return 0
        if kind == "trader-down":
            print("stage-b watchdog: deep pass found trader down "
                  "(%s); restarting supervisor" % (detail,))
            if not _restart_supervisor(pid):
                print("stage-b watchdog: supervisor restart "
                      "FAILED: old supervisor would not stop, no "
                      "second supervisor launched")
                return 1
            ok, proof = _verify_recovery()
            if ok:
                _write_state({"last_deep_pass_ts": time.time(),
                              "last_deep_detail": proof})
                print("stage-b watchdog: supervisor restarted, "
                      "trader verified back: %s" % (proof,))
                return 0
            print("stage-b watchdog: supervisor restart "
                  "VERIFICATION FAILED: %s" % (proof,))
            return 1
        print("stage-b watchdog: deep pass FAILED: %s" % (detail,))
        return 1
    print("stage-b watchdog: supervisor alive pid=%s age=%.0fs "
          "state=%s" % (pid, age, state))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
