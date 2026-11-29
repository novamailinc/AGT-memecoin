"""Durable provider/router health + dashboard snapshots (Wave 2
Batch 7, Item 2).

The acquisition router writes provider health counters to the
durable file acquisition_provider_health.json under the operator
home (HealthMonitor.persist, merged across the router and the
execution path writers) and restores them on startup. The status
server must report that real health instead of "unimplemented",
and must keep its own durable last known good snapshot
(status_snapshot.json) so a restart does not blank history.

The dashboard stays read only: no endpoint may mutate state,
start anything, or arm anything. Snapshot writes happen only in
the server background thread (snapshot_loop) or the explicit
--snapshot-once CLI, never inside a request handler.
"""

import http.client
import importlib.util
import json
import os
import sys
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGT = os.path.join(REPO, "deploy", "agt")

sys.path.insert(0, AGT)
import status_server as DASH  # noqa: E402


def _load_provider_health():
    path = os.path.join(
        REPO, "daemon", "intelligence", "acquisition",
        "provider_health.py")
    spec = importlib.util.spec_from_file_location(
        "_test_provider_health", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PH = _load_provider_health()


def _fresh_home(tmp_path):
    """A home whose supervisor + heartbeat are fresh, so
    collect_status reports _health ok (the snapshot precondition)."""
    home = str(tmp_path)
    os.makedirs(os.path.join(home, "run"), exist_ok=True)
    now = time.time()
    with open(os.path.join(home, "supervisor_state.json"), "w") as fh:
        json.dump({"pid": 1234, "ts": now, "daemons": {}}, fh)
    with open(os.path.join(home, "run", "heartbeat.json"), "w") as fh:
        json.dump({"checked_at": now, "beats": {"x": {"ts": now}},
                   "actions": [], "daemons": {}}, fh)
    return home


def _write_router_health(home, entries):
    """entries: {provider: (calls, errors, rpc_429s, monthly_down)}.
    Returns the HealthMonitor used, after persist."""
    mon = PH.HealthMonitor(home=home)
    for name, (calls, errors, rpc_429s, down) in entries.items():
        p = mon.provider(name)
        p.configured = True
        p.calls = calls
        p.errors = errors
        p.rpc_429s = rpc_429s
        p.monthly_quota_down = down
        p.last_success = time.time()
    mon.persist()
    return mon


def test_router_health_reported_from_durable_file(tmp_path):
    home = _fresh_home(tmp_path)
    _write_router_health(home, {
        "helius": (10, 0, 0, False),
        "alchemy": (10, 3, 1, False),
    })
    section = DASH.read_provider_health(home)
    assert section["status"] == "ok"
    router = section["data"]["router"]
    assert router is not None
    assert router["providers"]["helius"] == "ok"
    assert router["providers"]["alchemy"] == "degraded"
    assert router["stale"] is False
    assert "unimplemented" not in (section.get("reason") or "").lower()
    assert "no durable router health" not in \
        (section.get("reason") or "").lower()


def test_router_health_survives_collector_restart(tmp_path):
    home = _fresh_home(tmp_path)
    _write_router_health(home, {
        "helius": (12, 1, 0, False),
        "chainstack": (5, 5, 0, True),
    })
    before = DASH.read_provider_health(home)["data"]["router"]
    # Restart the collector: a brand new HealthMonitor restores
    # the counters from the durable file, and the dashboard reads
    # the same health back.
    restarted = PH.HealthMonitor(home=home)
    restored = restarted.restore()
    assert restored["helius"]["calls"] == 12
    assert restored["helius"]["errors"] == 1
    assert restored["chainstack"]["monthly_quota_down"] is True
    after = DASH.read_provider_health(home)["data"]["router"]
    assert after["providers"] == before["providers"]
    assert after["providers"]["helius"] == "ok"
    assert after["providers"]["chainstack"] == "down"


def test_router_health_missing_file_is_unavailable(tmp_path):
    home = _fresh_home(tmp_path)
    section = DASH.read_provider_health(home)
    assert section["status"] == "unavailable"
    assert section["data"]["router"] is None
    assert "acquisition_provider_health.json" in \
        (section.get("reason") or "")


def test_router_health_stale_is_flagged_last_known(tmp_path):
    home = _fresh_home(tmp_path)
    _write_router_health(home, {"helius": (10, 0, 0, False)})
    path = os.path.join(home, "acquisition_provider_health.json")
    with open(path) as fh:
        data = json.load(fh)
    data["ts"] = time.time() - 3600
    with open(path, "w") as fh:
        json.dump(data, fh)
    section = DASH.read_provider_health(home)
    router = section["data"]["router"]
    assert router is not None
    assert router["stale"] is True
    assert router["age_s"] >= 3600
    assert "stale" in (section.get("reason") or "").lower()


def test_execution_providers_surfaced_separately(tmp_path):
    home = _fresh_home(tmp_path)
    _write_router_health(home, {
        "helius": (10, 0, 0, False),
        "execution_helius": (5, 5, 0, False),
    })
    section = DASH.read_provider_health(home)
    assert section["data"]["execution"] == {"execution_helius": "down"}
    assert section["data"]["router"]["providers"]["helius"] == "ok"


def test_accounting_pending_markers_counted(tmp_path):
    home = _fresh_home(tmp_path)
    pending_dir = os.path.join(home, "helius_accounting_pending")
    os.makedirs(pending_dir)
    with open(os.path.join(pending_dir, "abc123.pending"), "w") as fh:
        json.dump({"id": "abc123", "state": "unresolved"}, fh)
    section = DASH.read_provider_health(home)
    assert section["data"]["accounting_pending_markers"] == 1
    assert "pending marker" in (section.get("reason") or "").lower()


def test_snapshot_survives_restart(tmp_path):
    home = _fresh_home(tmp_path)
    status = DASH.collect_status(home)
    assert status["_health"] == "ok"
    written, _reason = DASH.write_status_snapshot(home, status)
    assert written is True
    # Restart: a fresh collect reads the previous snapshot back.
    again = DASH.collect_status(home)
    history = again["status_history"]
    assert history["status"] == "ok"
    assert history["data"]["health"] == "ok"
    assert history["data"]["checks"]["provider_health"] in (
        "ok", "unavailable")
    assert history["data"]["stale"] is False


def test_snapshot_not_overwritten_by_degraded_status(tmp_path):
    home = _fresh_home(tmp_path)
    status = DASH.collect_status(home)
    assert DASH.write_status_snapshot(home, status)[0] is True
    path = os.path.join(home, "status_snapshot.json")
    with open(path) as fh:
        before = fh.read()
    degraded = dict(status)
    degraded["_health"] = "degraded"
    written, _reason = DASH.write_status_snapshot(home, degraded)
    assert written is False
    with open(path) as fh:
        assert fh.read() == before


def test_snapshot_history_missing_is_unavailable(tmp_path):
    home = _fresh_home(tmp_path)
    history = DASH.read_status_history(home)
    assert history["status"] == "unavailable"


def test_snapshot_once_cli(tmp_path):
    home = _fresh_home(tmp_path)
    rc = DASH.main(["--snapshot-once", "--home", home])
    assert rc == 0
    assert os.path.exists(os.path.join(home, "status_snapshot.json"))
    # A degraded home refuses to overwrite the last known good.
    stale_home = str(tmp_path / "stale")
    os.makedirs(stale_home)
    rc = DASH.main(["--snapshot-once", "--home", stale_home])
    assert rc == 1
    assert not os.path.exists(
        os.path.join(stale_home, "status_snapshot.json"))


def _dir_fingerprint(home):
    out = {}
    for root, _dirs, files in os.walk(home):
        for name in files:
            path = os.path.join(root, name)
            out[os.path.relpath(path, home)] = (
                os.path.getmtime(path), os.path.getsize(path))
    return out


def test_dashboard_endpoints_do_not_mutate_state(tmp_path):
    home = _fresh_home(tmp_path)
    _write_router_health(home, {"helius": (10, 0, 0, False)})
    before = _dir_fingerprint(home)
    assert "status_snapshot.json" not in before
    server = DASH.make_server(home=home, port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        for path in ("/", "/health", "/status"):
            conn.request("GET", path)
            resp = conn.getresponse()
            assert resp.status == 200, path
            resp.read()
        conn.request("POST", "/status", body="{}")
        resp = conn.getresponse()
        assert resp.status == 405
        resp.read()
        conn.request("PUT", "/health")
        resp = conn.getresponse()
        assert resp.status == 405
        resp.read()
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
    after = _dir_fingerprint(home)
    assert after == before, (
        "dashboard requests mutated state: %s"
        % {k: (before.get(k), after.get(k))
           for k in set(before) | set(after)
           if before.get(k) != after.get(k)})
