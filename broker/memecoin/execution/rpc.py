"""Devnet-only Solana JSON-RPC client.

The client refuses to talk to anything that is not a Solana devnet
endpoint. This is a hard allowlist, not a suggestion: there is no
code path in this package that can send a transaction to mainnet.

HTTP via stdlib urllib only (repo convention — see
test_no_broker_sdk_import_anywhere_in_repo).
"""

import json
import logging
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from broker import BROKER_UNAVAILABLE, CONFIG_INVALID, BrokerError

logger = logging.getLogger("broker.memecoin.execution.rpc")

DEFAULT_DEVNET_RPC = "https://api.devnet.solana.com"

# Hosts this client will ever talk to. api.devnet.solana.com is the
# public devnet endpoint; the wildcard covers provider devnet hosts.
_DEVNET_HOST_SUFFIXES = ("devnet.solana.com",)


def _ensure_devnet_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise BrokerError(CONFIG_INVALID,
                          "devnet RPC URL is empty — refusing to proceed")
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        host = ""
    if not host or not any(host == s or host.endswith("." + s)
                           for s in _DEVNET_HOST_SUFFIXES):
        raise BrokerError(
            CONFIG_INVALID,
            f"refusing non-devnet RPC host {host!r} — this client is "
            f"devnet-only by design")
    return url


def _post_json(url: str, payload: Dict[str, Any],
               timeout: float) -> Any:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json",
                 "User-Agent": "forex-agent-memecoin-devnet/1.0",
                 "Connection": "close"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise BrokerError(BROKER_UNAVAILABLE,
                          f"devnet RPC HTTP {exc.code}",
                          detail={"reason": "rpc_http_error",
                                  "http_status": exc.code}) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise BrokerError(
            BROKER_UNAVAILABLE,
            f"devnet RPC unreachable ({type(exc).__name__}) — "
            f"check network egress to {urlparse(url).hostname}",
            detail={"reason": "rpc_unreachable"}) from exc
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise BrokerError(BROKER_UNAVAILABLE,
                          "devnet RPC returned non-JSON response",
                          detail={"reason": "rpc_bad_response"}) from exc


class DevnetRPC:
    """Minimal JSON-RPC client pinned to Solana devnet."""

    def __init__(self, url: str = DEFAULT_DEVNET_RPC,
                 timeout: float = 30.0):
        self._url = _ensure_devnet_url(url)
        self._timeout = float(timeout)
        self._id = 0

    @property
    def url(self) -> str:
        return self._url

    def call(self, method: str, params: Optional[list] = None) -> Any:
        """Raw JSON-RPC call. Raises BROKER_UNAVAILABLE on transport or
        RPC-level errors (never leaks request bodies into the message)."""
        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id,
                   "method": method, "params": params or []}
        body = _post_json(self._url, payload, self._timeout)
        if not isinstance(body, dict):
            raise BrokerError(BROKER_UNAVAILABLE,
                              "devnet RPC returned malformed response",
                              detail={"reason": "rpc_bad_response"})
        if body.get("error"):
            err = body["error"]
            raise BrokerError(BROKER_UNAVAILABLE,
                              "devnet RPC error: "
                              f"{str(err.get('message', err))[:160]}",
                              detail={"reason": "rpc_error"})
        return body.get("result")

    # -- convenience methods -------------------------------------------
    def get_health(self) -> str:
        return self.call("getHealth")

    def get_slot(self) -> int:
        return int(self.call("getSlot"))

    def get_latest_blockhash(self) -> Dict[str, Any]:
        res = self.call("getLatestBlockhash", [{"commitment": "confirmed"}])
        return res["value"]  # {"blockhash": ..., "lastValidBlockHeight": ...}

    def get_balance(self, pubkey: str) -> int:
        res = self.call("getBalance", [pubkey, {"commitment": "confirmed"}])
        return int(res["value"])  # lamports

    def send_transaction(self, b64_tx: str) -> str:
        res = self.call("sendTransaction",
                        [b64_tx, {"encoding": "base64",
                                 "preflightCommitment": "confirmed"}])
        return str(res)  # base58 signature

    def get_signature_statuses(self, signatures: List[str]) -> List[Any]:
        res = self.call("getSignatureStatuses",
                        [signatures, {"searchTransactionHistory": True}])
        return res["value"]

    def request_airdrop(self, pubkey: str,
                        lamports: int) -> str:
        return str(self.call("requestAirdrop", [pubkey, lamports]))


# ---------------------------------------------------------------------
# Mainnet (live path only). The exact inverse of the devnet allowlist:
# only the two free mainnet hosts are reachable; devnet and every
# other host are refused. MainnetRPC owns SENDS (sendTransaction,
# simulateTransaction, confirm polling); read-only pricing reuses
# daemon/launch_scanner/reserves.py's failover rpc() where it fits.
# The Helius API key is never logged — only the hostname ever
# appears in messages (the Helius URL carries an api-key query
# parameter).
# ---------------------------------------------------------------------

DEFAULT_MAINNET_RPC = "https://api.mainnet-beta.solana.com"

_MAINNET_HOSTS = ("mainnet.helius-rpc.com",
                  "api.mainnet-beta.solana.com")


def _ensure_mainnet_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise BrokerError(CONFIG_INVALID,
                          "mainnet RPC URL is empty — refusing to proceed")
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        host = ""
    if not host or host not in _MAINNET_HOSTS:
        raise BrokerError(
            CONFIG_INVALID,
            f"refusing non-mainnet RPC host {host!r} — this client "
            f"is mainnet-only by design (Helius or public "
            f"mainnet-beta)")
    return url


def _post_json_mainnet(url: str, payload: Dict[str, Any],
                       timeout: float) -> Any:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json",
                 "User-Agent": "forex-agent-memecoin-mainnet/1.0",
                 "Connection": "close"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise BrokerError(BROKER_UNAVAILABLE,
                          f"mainnet RPC HTTP {exc.code}",
                          detail={"reason": "rpc_http_error",
                                  "http_status": exc.code}) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise BrokerError(
            BROKER_UNAVAILABLE,
            f"mainnet RPC unreachable ({type(exc).__name__}) — "
            f"check network egress to {urlparse(url).hostname}",
            detail={"reason": "rpc_unreachable"}) from exc
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise BrokerError(BROKER_UNAVAILABLE,
                          "mainnet RPC returned non-JSON response",
                          detail={"reason": "rpc_bad_response"}) from exc


# ---------------------------------------------------------------------
# Phase 3, N1 — execution-path usage accounting + health.
# ---------------------------------------------------------------------

EXECUTION_WORKLOAD = "execution"
# request_scheduler.PRIORITY_CRITICAL ("critical"); spelled out here
# so this module does not import the acquisition package at import
# time (lazy imports only, on first call — see MainnetRPC).
EXECUTION_PRIORITY = "critical"
UNATTRIBUTED_ACCOUNT = "unattributed"

# (provider, account, credential_source, health-monitor name) per
# allowlisted host. The credential_source is a LABEL, never key
# material: the Helius URL may carry an api key and the key itself
# must never be logged or persisted (see MainnetRPC docstring).
_EXECUTION_ATTRIBUTION = {
    "mainnet.helius-rpc.com": (
        "helius", "helius_main",
        "helius_main (key source not visible from this layer; "
        "per-key attribution unavailable — same rotation caveat "
        "as the reserves transport; no second allowance assumed)",
        "execution_helius"),
    "api.mainnet-beta.solana.com": (
        "public", "public", "none (keyless public endpoint)",
        "execution_public"),
}


def _execution_attribution(url: str):
    """Attribution for an execution RPC URL. Unknown hosts — which
    the allowlist refuses at construction — fall back to the
    explicit unattributed record, never a silent drop."""
    try:
        host = (urlparse(url or "").hostname or "").lower()
    except Exception:
        host = ""
    return _EXECUTION_ATTRIBUTION.get(host, (
        "unknown", UNATTRIBUTED_ACCOUNT,
        "unattributed (host not in the execution allowlist mapping)",
        "execution_unattributed"))


def _execution_cost(provider: str, method: str):
    """Per-call cost in the provider's own unit, from
    ``provider_capabilities.METHOD_COSTS`` (single source).
    None when the method/provider cost is unknown or UNVERIFIED —
    never assumed 0 or 1. Never raises."""
    try:
        from daemon.intelligence.acquisition import \
            provider_capabilities as caps
        costs = caps.method_cost(provider, method)
        if costs is None:
            return None
        idx = {"helius": 0, "public": 3}.get(provider)
        if idx is None:
            return None
        return costs[idx]
    except Exception:
        return None


def _is_rate_limit_error(err) -> bool:
    """JSON-RPC error object signalling a 429 (HTTP 429, or the
    -32005/-32029 rate-limit codes)."""
    if not isinstance(err, dict):
        return False
    return err.get("code") in (429, -32005, -32029)


def _classify_transport_error(exc: BrokerError) -> str:
    """Health kind for a transport-level BrokerError from
    ``_post_json_mainnet``: ``rate_limited`` on HTTP 429, ``timeout``
    on a timeout (best-effort: the type name is carried in the
    message), ``error`` otherwise. Classification only — the
    original error is always re-raised unchanged."""
    detail = getattr(exc, "detail", None) or {}
    if detail.get("http_status") == 429:
        return "rate_limited"
    if "TimeoutError" in str(exc) or "timed out" in str(exc).lower():
        return "timeout"
    return "error"


class MainnetRPC:
    """Minimal JSON-RPC client pinned to Solana mainnet (free hosts
    only). Refuses devnet and every other host.

    Phase 3, N1 — execution RPC is on the ledger: every ``call``
    (success or failure) is recorded in the persistent usage store
    (``daemon/intelligence/acquisition/provider_usage.UsageStore``)
    with provider, account, credential source, method and cost, and
    in the provider health monitor (``provider_health.HealthMonitor``)
    under a SEPARATE ``execution_*`` provider name, so an
    execution-path outage is visible the same way a router-path
    outage is (durable file ``acquisition_provider_health.json``,
    readable via ``provider_health.read_durable_statuses()``).

    Attribution (host -> provider/account; the URL itself is never
    logged or persisted — a Helius URL may carry an api key):
    - ``mainnet.helius-rpc.com`` -> provider ``helius``, account
      ``helius_main``. Which key served the call is NOT visible from
      this layer (same rotation caveat as the reserves transport),
      so the journal carries that caveat as the credential source;
      no second allowance is assumed.
    - ``api.mainnet-beta.solana.com`` -> provider ``public``,
      account ``public`` (keyless, unmetered, cost None).
    - Anything else cannot occur (the allowlist refuses it at
      construction), but the defensive fallback records it as
      provider ``unknown`` / account ``unattributed`` explicitly —
      never silently dropped.

    Cost comes from ``provider_capabilities.METHOD_COSTS`` (the
    single source); an unknown method costs None (UNVERIFIED, never
    assumed 0 or 1). Workload is ``"execution"`` and priority is
    ``"critical"`` (``request_scheduler.PRIORITY_CRITICAL``) for
    every execution-path call.

    Recording never raises and never changes the call's outcome:
    a usage-store/health failure is logged, counted in
    ``accounting_failures`` and surfaced by ``usage_stats()`` /
    ``health_snapshot()``. Raising after a successful
    ``sendTransaction`` would make a landed send look failed and
    invite a duplicate send (§18) — the D-07 pattern used by the
    parsed-events / parsed-streams clients. Accounting is
    best-effort at call time; a coordinator decision is needed if
    a fail-closed (refuse the call when accounting is down) gate
    is wanted instead.

    The store/monitor are created lazily on the first ``call`` (so
    constructing a client writes nothing), from ``home`` /
    ``FOREX_AGENT_HOME`` / ``~/.forex-agent`` — the same home the
    router's store uses. Inject a ``UsageStore`` / ``HealthMonitor``
    (or a duck-typed fake) for tests or for a shared home.
    """

    def __init__(self, url: str = DEFAULT_MAINNET_RPC,
                 timeout: float = 30.0, usage_store=None,
                 health_monitor=None, home=None):
        self._url = _ensure_mainnet_url(url)
        self._timeout = float(timeout)
        self._id = 0
        self._usage_store = usage_store
        self._usage_store_failed = False
        self._health_monitor = health_monitor
        self._health_failed = False
        self._home = home
        self._accounting_failures = 0
        self._last_accounting_error = None
        self._last_persisted_health_status = {}

    @property
    def url(self) -> str:
        return self._url

    @property
    def accounting_failures(self) -> int:
        """Usage/health recording failures so far (0 = ledger clean).
        A non-zero value means at least one call was NOT recorded —
        inspect the log / ``usage_stats()`` and reconcile, do not
        assume the ledger is complete."""
        return self._accounting_failures

    def attach_accounting(self, usage_store=None,
                          health_monitor=None, home=None):
        """Attach a usage store / health monitor after construction
        (used by ``MainnetExecutor`` when it builds this client from
        ``rpc_url``). Only fills slots that are still empty — an
        explicitly configured store/monitor is never overridden.
        Returns self."""
        if usage_store is not None and self._usage_store is None:
            self._usage_store = usage_store
        if health_monitor is not None \
                and self._health_monitor is None:
            self._health_monitor = health_monitor
        if home is not None and self._home is None:
            self._home = home
        return self

    # -- N1 accounting -------------------------------------------------
    def _attribution(self):
        """(provider, account, credential_source, health_name) for
        this client's URL. Never raises; unknown hosts fall back to
        the explicit unattributed record."""
        return _execution_attribution(self._url)

    def _get_usage_store(self):
        if self._usage_store is not None:
            return self._usage_store
        if self._usage_store_failed:
            return None
        try:
            from daemon.intelligence.acquisition.provider_usage \
                import UsageStore
            self._usage_store = UsageStore(home=self._home)
            return self._usage_store
        except Exception as exc:
            self._usage_store_failed = True
            self._note_accounting_failure(exc, "usage store unavailable")
            return None

    def _get_health_monitor(self):
        if self._health_monitor is not None:
            return self._health_monitor
        if self._health_failed:
            return None
        try:
            from daemon.intelligence.acquisition.provider_health \
                import HealthMonitor
            self._health_monitor = HealthMonitor(home=self._home)
            return self._health_monitor
        except Exception as exc:
            self._health_failed = True
            self._note_accounting_failure(exc, "health monitor unavailable")
            return None

    def _note_accounting_failure(self, exc, what):
        self._accounting_failures += 1
        self._last_accounting_error = "%s: %s" % (what, type(exc).__name__)
        logger.warning("execution RPC accounting failed (%s: %s) — "
                       "call NOT recorded in the usage ledger",
                       what, type(exc).__name__)

    def _record_call(self, method, kind, elapsed):
        """Record one call in the usage store AND the health
        monitor. Never raises; a failure is counted/logged (see
        class docstring) so it is visible instead of silent."""
        provider, account, credential_source, health_name = \
            self._attribution()
        cost = _execution_cost(provider, method)
        store = self._get_usage_store()
        if store is None:
            # No store (creation failed): count it — the call went
            # unrecorded and the ledger must not be assumed complete.
            if not self._usage_store_failed:
                self._note_accounting_failure(
                    RuntimeError("no usage store"), "usage store unavailable")
        else:
            try:
                store.record(
                    account, provider, method, EXECUTION_WORKLOAD,
                    EXECUTION_PRIORITY, cost=cost, kind=kind,
                    elapsed=elapsed, credential_source=credential_source)
            except TypeError:
                # A tracker-like store without the N1
                # credential_source parameter: record without it
                # rather than dropping the call (account/provider/
                # method/cost are still recorded).
                try:
                    store.record(
                        account, provider, method, EXECUTION_WORKLOAD,
                        EXECUTION_PRIORITY, cost=cost, kind=kind,
                        elapsed=elapsed)
                except Exception as exc:
                    self._note_accounting_failure(exc, "usage record failed")
            except Exception as exc:
                self._note_accounting_failure(exc, "usage record failed")
        monitor = self._get_health_monitor()
        if monitor is not None:
            try:
                monitor.set_configured(health_name, True)
                monitor.record_rpc({"provider": health_name,
                                    "kind": kind, "elapsed": elapsed})
                status = monitor.provider(health_name).status()
                # Persist durably when the status changed or the call
                # failed, so an execution outage is visible to other
                # processes promptly; a steady stream of ok calls
                # does not rewrite the file every time.
                if status != self._last_persisted_health_status.get(
                        health_name) or kind != "ok":
                    monitor.persist()
                    self._last_persisted_health_status[health_name] = status
            except Exception as exc:
                self._note_accounting_failure(exc, "health record failed")

    def health_snapshot(self):
        """In-memory health for the execution providers recorded by
        this client ({} when nothing has been recorded yet), plus
        the accounting-failure count. Durable cross-process state
        lives in ``acquisition_provider_health.json`` — see
        ``provider_health.read_durable_statuses()``."""
        monitor = self._health_monitor
        snap = {}
        if monitor is not None:
            try:
                snap = monitor.snapshot()
            except Exception:
                snap = {}
        return {"execution_providers": snap,
                "accounting_failures": self._accounting_failures,
                "last_accounting_error": self._last_accounting_error}

    def usage_stats(self):
        """Attribution + persistent counters for this client's
        account (None counters when no store is attached), plus the
        accounting-failure count. Never raises."""
        provider, account, credential_source, health_name = \
            self._attribution()
        out = {"provider": provider, "account": account,
               "credential_source": credential_source,
               "health_provider": health_name,
               "workload": EXECUTION_WORKLOAD,
               "accounting_failures": self._accounting_failures,
               "last_accounting_error": self._last_accounting_error,
               "persistent": None}
        store = self._usage_store
        if store is not None:
            try:
                rec = store.get(account)
                out["persistent"] = {
                    "calls": rec.get("calls"),
                    "ok": rec.get("ok"),
                    "errors": rec.get("errors"),
                    "cost_spent": rec.get("cost_spent"),
                    "month": rec.get("month")}
            except Exception:
                pass
        return out

    def call(self, method: str, params: Optional[list] = None) -> Any:
        """Raw JSON-RPC call. Raises BROKER_UNAVAILABLE on transport or
        RPC-level errors (never leaks request bodies into the message,
        and never logs the URL — it may carry an api key). Every
        attempt is recorded in the usage ledger + health monitor
        (see class docstring) before the result / error is returned
        to the caller."""
        self._id += 1
        payload = {"jsonrpc": "2.0", "id": self._id,
                   "method": method, "params": params or []}
        start = time.monotonic()
        try:
            body = _post_json_mainnet(self._url, payload, self._timeout)
        except BrokerError as exc:
            elapsed = time.monotonic() - start
            self._record_call(method,
                              _classify_transport_error(exc), elapsed)
            raise
        elapsed = time.monotonic() - start
        if not isinstance(body, dict):
            self._record_call(method, "error", elapsed)
            raise BrokerError(BROKER_UNAVAILABLE,
                              "mainnet RPC returned malformed response",
                              detail={"reason": "rpc_bad_response"})
        if body.get("error"):
            err = body["error"]
            kind = "rate_limited" if _is_rate_limit_error(err) \
                else "error"
            self._record_call(method, kind, elapsed)
            raise BrokerError(BROKER_UNAVAILABLE,
                              "mainnet RPC error: "
                              f"{str(err.get('message', err))[:160]}",
                              detail={"reason": "rpc_error"})
        self._record_call(method, "ok", elapsed)
        return body.get("result")

    # -- convenience methods -------------------------------------------
    def get_health(self) -> str:
        return self.call("getHealth")

    def get_slot(self) -> int:
        return int(self.call("getSlot"))

    def get_latest_blockhash(self) -> Dict[str, Any]:
        res = self.call("getLatestBlockhash", [{"commitment": "confirmed"}])
        return res["value"]  # {"blockhash": ..., "lastValidBlockHeight": ...}

    def get_balance(self, pubkey: str) -> int:
        res = self.call("getBalance", [pubkey, {"commitment": "confirmed"}])
        return int(res["value"])  # lamports

    def send_transaction(self, b64_tx: str) -> str:
        res = self.call("sendTransaction",
                        [b64_tx, {"encoding": "base64",
                                 "preflightCommitment": "confirmed"}])
        return str(res)  # base58 signature

    def simulate_transaction(self, b64_tx: str,
                             sig_verify: bool = True) -> Dict[str, Any]:
        """Simulate a transaction WITHOUT sending it. Returns the
        simulation result dict (contains 'err' on failure).

        sig_verify False simulates an UNSIGNED transaction (the
        local swap builder step: build unsigned, then simulate,
        then size, then sign). The default True keeps the existing
        behaviour for the executor, which simulates after signing.
        """
        return self.call("simulateTransaction",
                         [b64_tx, {"encoding": "base64",
                                  "commitment": "confirmed",
                                  "sigVerify": bool(sig_verify)}])

    def get_signature_statuses(self, signatures: List[str]) -> List[Any]:
        res = self.call("getSignatureStatuses",
                        [signatures, {"searchTransactionHistory": True}])
        return res["value"]

    def get_token_account_balance(self, pubkey: str) -> Dict[str, Any]:
        """Token-account balance. Raises BROKER_UNAVAILABLE when the
        account does not exist (callers that treat a missing account
        as zero must catch it)."""
        res = self.call("getTokenAccountBalance",
                        [pubkey, {"commitment": "confirmed"}])
        return res["value"]  # {"amount": str, "decimals": int, ...}
