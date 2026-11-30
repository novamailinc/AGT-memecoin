#!/usr/bin/env python3
"""Stage B demo watchdog (cron-callable, no args).

Reads run/stage-b/heartbeat.json. If the supervisor is dead or its
heartbeat is older than 120s, and the supervisor lock is free,
relaunches stage_b_demo.py detached (nohup, same env). If the
state is paused-gate or halted-verdict, the trader is NOT relaunched
(the supervisor stays up heartbeating that state, or the breach
file stops a fresh supervisor from starting the trader).
Never launches a second supervisor while one holds the lock.
Exit 0 with a one-line status.
"""
import fcntl
import json
import os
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
STALE_S = 120.0


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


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
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False
    except Exception:
        return False


def main():
    hb = _read_json(HEARTBEAT)
    now = time.time()
    if hb is not None:
        age = now - float(hb.get("ts") or 0)
        state = hb.get("trader_state")
        pid = hb.get("supervisor_pid")
        if state in ("paused-gate", "halted-verdict"):
            print("stage-b watchdog: supervisor alive, state=%s "
                  "(trader stopped by design, no relaunch)" % state)
            return 0
        if age <= STALE_S and pid and _pid_alive(pid):
            print("stage-b watchdog: supervisor alive pid=%s age=%.0fs "
                  "state=%s" % (pid, age, state))
            return 0
        print("stage-b watchdog: heartbeat stale/missing "
              "(age=%s, pid=%s, state=%s)" % (
                  ("%.0fs" % age) if hb else "no heartbeat", pid, state))
    else:
        print("stage-b watchdog: no heartbeat file yet")
    if not _lock_free():
        print("stage-b watchdog: supervisor lock held, not relaunching")
        return 0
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
    print("stage-b watchdog: relaunched supervisor (detached)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
