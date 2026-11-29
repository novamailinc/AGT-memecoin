"""Phase 3, N1 regression tests — execution RPC on the ledger.

Offline only: the transport (``_post_json_mainnet``) is monkeypatched
in every test, so no live provider is ever called, no transaction is
sent, and no real key material exists anywhere here. Usage/health
state goes to ``tmp_path`` homes only — never the real
``FOREX_AGENT_HOME``.

Covers:
- a Helius execution call lands in the usage store with provider /
  account / credential source / method / cost (1 credit for getSlot);
- a public-endpoint call lands as public/public with cost None
  (unmetered) and a keyless credential source;
- failed calls (RPC error body, HTTP 429 transport error) are
  recorded too, with the health monitor degrading to ``down`` after
  5/5 errors — an execution-path outage is visible in the same
  snapshot shape the router uses;
- a host outside the attribution mapping is recorded as
  ``unattributed`` explicitly, never silently dropped, and the
  journal carries no key material;
- a broken usage store / health monitor never breaks the RPC call
  itself (a successful send must not look failed) — the failure is
  counted in ``accounting_failures`` instead;
- ``HealthMonitor.persist()`` merges writers: a router-side persist
  and an execution-side persist in the same home both survive in
  ``acquisition_provider_health.json`` (neither erases the other);
- ``MainnetExecutor`` passes an injected usage store through to the
  ``MainnetRPC`` it builds from ``rpc_url`` (and attaches it to an
  injected ``MainnetRPC``), without touching its dry-run default or
  any admission gate.
"""

import json
import os

import pytest

from broker import BrokerError
from broker.memecoin.execution import rpc as rpc_mod
from daemon.intelligence.acquisition.provider_health import (
    HealthMonitor,
    read_durable_statuses,
)
from daemon.intelligence.acquisition.provider_usage import UsageStore

HELIUS_URL = "https://mainnet.helius-rpc.com/?api-key=<redacted>"
PUBLIC_URL = "https://api.mainnet-beta.solana.com"


def _journal(home):
    path = os.path.join(home, "acquisition_provider_usage.jsonl")
    with open(path) as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _rpc(url, home, **kw):
    store = UsageStore(home=str(home))
    monitor = HealthMonitor(home=str(home))
    client = rpc_mod.MainnetRPC(url, usage_store=store,
                                health_monitor=monitor, **kw)
    return client, store, monitor


def _ok_body(result):
    return {"jsonrpc": "2.0", "id": 1, "result": result}


def test_helius_call_recorded_with_provider_account_and_cost(
        tmp_path, monkeypatch):
    client, store, _mon = _rpc(HELIUS_URL, tmp_path)
    monkeypatch.setattr(rpc_mod, "_post_json_mainnet",
                        lambda url, payload, timeout: _ok_body(123456))
    assert client.get_slot() == 123456
    rec = store.get("helius_main")
    assert rec["calls"] == 1 and rec["ok"] == 1
    assert rec["cost_spent"] == 1  # getSlot = 1 Helius credit
    assert rec["by_method"]["getSlot"]["calls"] == 1
    assert rec["by_feature"]["standard_rpc"]["calls"] == 1
    lines = _journal(tmp_path)
    assert len(lines) == 1
    line = lines[0]
    assert line["account"] == "helius_main"
    assert line["provider"] == "helius"
    assert line["method"] == "getSlot"
    assert line["workload"] == "execution"
    assert line["cost"] == 1 and line["kind"] == "ok"
    assert "helius_main" in (line.get("credential_source") or "")
    assert "api-key=" not in json.dumps(lines)
    assert "<redacted>" not in json.dumps(lines)
    assert client.accounting_failures == 0


def test_public_call_recorded_with_cost_none(tmp_path, monkeypatch):
    client, store, _mon = _rpc(PUBLIC_URL, tmp_path)
    monkeypatch.setattr(rpc_mod, "_post_json_mainnet",
                        lambda url, payload, timeout: _ok_body("ok"))
    assert client.get_health() == "ok"
    rec = store.get("public")
    assert rec["calls"] == 1 and rec["ok"] == 1
    assert rec["cost_spent"] == 0  # public is unmetered: None cost
    lines = _journal(tmp_path)
    assert lines[0]["account"] == "public"
    assert lines[0]["provider"] == "public"
    assert lines[0]["cost"] is None
    assert lines[0]["credential_source"] == "none (keyless public endpoint)"
    assert client.accounting_failures == 0


def test_failed_calls_recorded_and_health_goes_down(
        tmp_path, monkeypatch):
    client, store, monitor = _rpc(HELIUS_URL, tmp_path)
    calls = {"n": 0}

    def _fail(url, payload, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"jsonrpc": "2.0", "id": 1,
                    "error": {"code": -32602, "message": "bad params"}}
        raise BrokerError("rpc_error", "mainnet RPC HTTP 429",
                          detail={"reason": "rpc_http_error",
                                  "http_status": 429})

    monkeypatch.setattr(rpc_mod, "_post_json_mainnet", _fail)
    with pytest.raises(BrokerError):
        client.get_slot()
    for _ in range(4):
        with pytest.raises(BrokerError):
            client.get_slot()
    rec = store.get("helius_main")
    assert rec["calls"] == 5
    assert rec["errors"] == 1 and rec["rate_limited"] == 4
    assert rec["cost_spent"] == 5  # failed calls still cost 1 credit
    lines = _journal(tmp_path)
    assert [line["kind"] for line in lines] == \
        ["error", "rate_limited", "rate_limited", "rate_limited",
         "rate_limited"]
    snap = monitor.snapshot()["execution_helius"]
    assert snap["calls"] == 5 and snap["errors"] == 5
    assert snap["rpc_429s"] == 4
    assert snap["status"] == "down"
    # Durable: the outage survives in the same file the router's
    # read_durable_statuses() consumes.
    view = read_durable_statuses(home=str(tmp_path))
    assert view is not None
    assert view["providers"]["execution_helius"] == "down"


def test_unattributed_host_recorded_explicitly(tmp_path, monkeypatch):
    client, store, monitor = _rpc(HELIUS_URL, tmp_path)
    # Defensive branch: the allowlist refuses unknown hosts at
    # construction, so simulate a host the mapping does not know by
    # retargeting an already-built client (test-only manipulation).
    client._url = "https://rpc.example.invalid/"
    monkeypatch.setattr(rpc_mod, "_post_json_mainnet",
                        lambda url, payload, timeout: _ok_body("ok"))
    assert client.get_health() == "ok"
    lines = _journal(tmp_path)
    assert len(lines) == 1
    assert lines[0]["account"] == "unattributed"
    assert lines[0]["provider"] == "unknown"
    assert lines[0]["credential_source"].startswith("unattributed")
    assert lines[0]["cost"] is None
    assert store.get("unattributed")["calls"] == 1
    assert monitor.snapshot()["execution_unattributed"]["calls"] == 1


def test_recording_failure_never_breaks_the_call(
        tmp_path, monkeypatch):
    class _FailingStore:
        def record(self, *args, **kwargs):
            raise OSError("disk gone")

        def get(self, account):
            raise OSError("disk gone")

    class _FailingMonitor:
        def set_configured(self, *args, **kwargs):
            raise OSError("disk gone")

        def record_rpc(self, *args, **kwargs):
            raise OSError("disk gone")

        def snapshot(self):
            raise OSError("disk gone")

    client = rpc_mod.MainnetRPC(
        HELIUS_URL, usage_store=_FailingStore(),
        health_monitor=_FailingMonitor())
    monkeypatch.setattr(rpc_mod, "_post_json_mainnet",
                        lambda url, payload, timeout: _ok_body(7))
    # The RPC result still comes back: a successful call must never
    # be turned into an apparent failure by accounting (§18: no
    # duplicate send because the first send "looked" failed).
    assert client.get_slot() == 7
    assert client.accounting_failures >= 1
    assert client.usage_stats()["last_accounting_error"] is not None


def test_health_persist_merges_router_and_execution_writers(tmp_path):
    router_monitor = HealthMonitor(home=str(tmp_path))
    router_monitor.set_configured("helius", True)
    router_monitor.record_rpc({"provider": "helius", "kind": "ok",
                               "elapsed": 0.2})
    router_monitor.persist()
    exec_monitor = HealthMonitor(home=str(tmp_path))
    exec_monitor.set_configured("execution_helius", True)
    exec_monitor.record_rpc({"provider": "execution_helius",
                             "kind": "error", "elapsed": 0.5})
    exec_monitor.persist()
    # Neither persist erased the other writer's providers.
    restored = HealthMonitor(home=str(tmp_path))
    view = restored.restore()
    assert view["helius"]["calls"] == 1
    assert view["execution_helius"]["calls"] == 1
    assert view["execution_helius"]["status"] == "degraded"
    # And a later router persist still keeps the execution entry.
    router_monitor.persist()
    view2 = HealthMonitor(home=str(tmp_path)).restore()
    assert view2["execution_helius"]["calls"] == 1
    assert view2["helius"]["calls"] == 1


def test_executor_passes_accounting_to_rpc_built_from_url(tmp_path):
    from broker.memecoin.execution.mainnet_executor import MainnetExecutor

    class _KeyProvider:
        def get_key(self, chain_name):
            return "x" * 64

        def describe_source(self, chain_name):
            return "test"

    store = UsageStore(home=str(tmp_path))
    monitor = HealthMonitor(home=str(tmp_path))
    executor = MainnetExecutor(
        key_provider=_KeyProvider(), rpc_url=HELIUS_URL,
        live_home=str(tmp_path), usage_store=store,
        health_monitor=monitor)
    # Dry-run default and gates untouched by the N1 pass-through.
    assert executor.dry_run is True
    assert executor._rpc._usage_store is store
    assert executor._rpc._health_monitor is monitor
    # Same attachment for an injected MainnetRPC.
    injected = rpc_mod.MainnetRPC(PUBLIC_URL)
    executor2 = MainnetExecutor(
        key_provider=_KeyProvider(), rpc=injected,
        live_home=str(tmp_path), usage_store=store)
    assert injected._usage_store is store
    assert executor2.dry_run is True
