"""Phase 3 item (m): intelligence daemon supervision — roster,
scheduler health-check job, and the restart drill.

The drill itself lives in scripts/intelligence-restart-drill (a
script, not a pytest module: it spawns a real supervisor + daemon).
This file runs it as a subprocess against a scratch home and
asserts restart + registry rebuild; it also unit-tests the
health-check script against crafted status files (no daemon
needed) and asserts the roster/scheduler wiring.
"""
import importlib.util
import json
import os
import subprocess
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
DRILL = os.path.join(SCRIPTS, "intelligence-restart-drill")
HEALTH = os.path.join(SCRIPTS, "intelligence-health-check")


def _load_supervisor():
    path = os.path.join(SCRIPTS, "supervisor")
    spec = importlib.util.spec_from_loader("supervisor_mod", loader=None)
    mod = importlib.util.module_from_spec(spec)
    mod.__dict__["__file__"] = path
    with open(path) as fh:
        exec(compile(fh.read(), path, "exec"), mod.__dict__)
    return mod


def _load_scheduler():
    path = os.path.join(ROOT, "deploy", "agt", "scheduler.py")
    spec = importlib.util.spec_from_loader("agt_scheduler", loader=None)
    mod = importlib.util.module_from_spec(spec)
    mod.__dict__["__file__"] = path
    with open(path) as fh:
        exec(compile(fh.read(), path, "exec"), mod.__dict__)
    return mod


def test_supervisor_roster_has_intelligence():
    sup = _load_supervisor()
    entries = [s for s in sup.ROSTER if s.name == "intelligence"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.argv == ["python3", "-m", "daemon.intelligence"]
    assert entry.token == "daemon.intelligence"
    assert entry.log_path.endswith(os.path.join("log",
                                                "intelligence.log"))
    assert len(sup.ROSTER) == 29


def test_scheduler_has_intelligence_health_check():
    sched = _load_scheduler()
    jobs = [j for j in sched.JOBS if j["id"] == "intelligence-health-check"]
    assert len(jobs) == 1
    job = jobs[0]
    assert job["command"] == ["python3",
                              "scripts/intelligence-health-check"]
    assert job["cadence"] == {"kind": "interval", "every_s": 300}
    assert job["status"] == "ready"
    assert job["timeout_s"] == 300
    assert len(sched.JOBS) == 20


def _run_health(home, extra_env=None):
    env = dict(os.environ)
    env["FOREX_AGENT_HOME"] = str(home)
    if extra_env:
        env.update(extra_env)
    return subprocess.run([sys.executable, HEALTH], capture_output=True,
                          text=True, env=env, cwd=ROOT, timeout=120)


def test_health_check_no_status_is_unhealthy(tmp_path):
    proc = _run_health(tmp_path)
    assert proc.returncode == 1
    assert "no_status" in proc.stdout or "unhealthy" in proc.stdout


def test_health_check_ok_status_is_healthy(tmp_path):
    intel = tmp_path / "intelligence"
    intel.mkdir()
    (intel / "status.json").write_text(json.dumps({
        "v": 1, "ts": time.time(), "state": "ok", "streams": {},
        "rebuilt_from_store": 1, "registry_tokens": 1}))
    proc = _run_health(tmp_path)
    assert proc.returncode == 0, proc.stdout
    assert "healthy" in proc.stdout


def test_health_check_unconfigured_and_stale_are_unhealthy(tmp_path):
    intel = tmp_path / "intelligence"
    intel.mkdir()
    (intel / "status.json").write_text(json.dumps({
        "v": 1, "ts": time.time(), "state": "unconfigured",
        "streams": {}, "rebuilt_from_store": 1, "registry_tokens": 1}))
    proc = _run_health(tmp_path)
    assert proc.returncode == 1
    assert "unconfigured" in proc.stdout
    (intel / "status.json").write_text(json.dumps({
        "v": 1, "ts": time.time() - 3600, "state": "ok", "streams": {},
        "rebuilt_from_store": 1, "registry_tokens": 1}))
    proc = _run_health(tmp_path)
    assert proc.returncode == 1
    assert "stale_status" in proc.stdout


def test_restart_drill(tmp_path):
    """End-to-end drill: supervisor restarts the killed daemon and
    the new process rebuilds its registry from the canonical store."""
    home = tmp_path / "drill-home"
    proc = subprocess.run(
        [sys.executable, DRILL, "--home", str(home), "--timeout", "240"],
        capture_output=True, text=True, cwd=ROOT, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "DRILL PASS" in proc.stdout
    assert "intelligence/events.db" in proc.stdout
    assert "rebuilt_from_store=1" in proc.stdout
    assert (home / "intelligence" / "events.db").exists()
