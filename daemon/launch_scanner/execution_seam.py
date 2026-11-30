#!/usr/bin/env python3
"""The one explicit live execution integration seam (Phase 3 Wave 2,
item (o)).

Path, in order: fusion decision, then kill switch, then the N5
intelligence entry block, then the mandatory risk entry guard, then
the configured trade amount and impact cap, then MainnetExecutor in
dry run mode only, then an execution plan, journaled.

DRY RUN ONLY, BY CONSTRUCTION:
  * This module never calls the executor send path. It names the swap
    call the plan WOULD make (method "execute_swap" with its
    arguments) and records it; it never makes it. There is no live
    activation function here: request_live_activation() always
    refuses, loudly, because activation is owner gated per directive
    section 22 (qualification state machine, demo qualification,
    explicit owner authorization, canary). A later batch that wires
    live execution must pass through that gate; nothing in this
    module can be flipped to send.
  * The executor bound here must be a MainnetExecutor whose dry run
    flag is True at bind time. An armed executor (dry run False) or
    a non executor refuses at construction, before any decision is
    seen.
  * The seam never reads a SOL price, never quotes, never simulates:
    amount_lamports is computed only when the caller supplies an
    explicit SOL price; otherwise it stays null and the plan records
    that conversion is deferred to send time. No network call exists
    on this path, and the signing path is never touched: the seam
    holds no key reference and calls no signing function.
  * Every attempt, planned or refused, is journaled (JSONL) with
    every gate outcome. A journal write failure refuses the attempt.
  * Retry planning (Phase 3 Wave 2 Batch 10, section 18 item 3):
    plan_retry() plans a retry of a prior plan ONLY after a
    reconcile verdict is supplied, using the retry after reconcile
    policy (broker/memecoin/execution/retry_policy.py). A timeout
    alone never plans a retry; a settled or failed send never
    retries; an unlanded or unknown after expiry send retries
    once, with the same idempotency key recorded in the plan, so
    a retried send can never double spend. plan_retry() plans
    only: it never calls the executor send path, never signs,
    and the retry budget is consumed at plan time, which is the
    conservative direction (a planned but never sent retry still
    spends the budget).

What this module is not: it is not a trading lane, it does not
decide anything on its own (only QUALIFIED fusion decisions pass
the first gate), it does not change any configured amount (the
trade size and the impact cap come from the owner config through
the same read paths the paper lanes use, and an unset value
refuses), and it does not replace the executor admission gates
(deployment marker, qualification registry, owner admission),
which still stand between any future live send and the network.

The live lane module daemon/launch_scanner/live_select.py was
removed in the same batch that added this seam: it had zero
production callers, its decision source was grad candidates
rather than fusion decisions, it carried a complete live send
path that a dry run only seam must not contain, and it embedded
stale live terms (a 6 dollar bankroll, 1 dollar shots) from an
earlier challenge. The future live path, when owner authorized
per section 22, must be derived from this seam under canary
gating, not resurrected from the deleted lane.
"""
import json
import logging
import math
import os
import time

from broker.memecoin.execution.mainnet_executor import (
    MainnetExecutor, SOL_MINT)
from broker.memecoin.execution import retry_policy as _retry_policy

logger = logging.getLogger(
    "forex_agent.daemon.launch_scanner.execution_seam")

SEAM_LANE = "execution_seam"
JOURNAL_DIRNAME = "execution_seam"
JOURNAL_FILENAME = "seam_journal.jsonl"
LAMPORTS_PER_SOL = 1_000_000_000
DEFAULT_SLIPPAGE_BPS = 100  # the executor default, recorded as such

_LIVE_REFUSAL = (
    "live activation refused: execution is dry run only in Phase 3. "
    "Activation is owner gated per directive section 22 "
    "(qualification state machine, demo qualification, explicit "
    "owner authorization, canary). No function in this module can "
    "arm live sends.")


class SeamRefused(Exception):
    """The seam refused to bind, plan, or activate. Fail closed."""


def request_live_activation(reason=None):
    """Always refuses. There is no live activation path in Phase 3.

    Any caller that wants live execution must go through the owner
    gated section 22 process; this function exists so that attempt
    is a loud refusal instead of a silent no op. ``reason`` is
    recorded in the message when given, never acted on.
    """
    msg = _LIVE_REFUSAL
    if reason:
        msg = msg + " Caller reason recorded, not acted on: %s" % (
            str(reason)[:200],)
    raise SeamRefused(msg)


def _agent_home():
    """Operator home, resolved per call (tests rebind the env var)."""
    return os.environ.get("FOREX_AGENT_HOME") or os.path.expanduser(
        "~/.forex-agent")


def _configured_slippage_bps():
    """(slippage_bps, source) from owner config, else the default.

    The owner value, when set, is the recorded source; when unset
    the executor default of 100 bps applies and the plan says so.
    Never raises: an unreadable config falls back to the default
    with source "executor_default_unreadable_config".
    """
    try:
        from daemon import owner_config as _oc
        cfg = _oc.load()
    except Exception:
        return DEFAULT_SLIPPAGE_BPS, "executor_default_unreadable_config"
    raw = cfg.get("slippage_bps")
    if raw is None:
        return DEFAULT_SLIPPAGE_BPS, "executor_default"
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_SLIPPAGE_BPS, "executor_default_invalid_config"
    if not (math.isfinite(val) and val >= 0):
        return DEFAULT_SLIPPAGE_BPS, "executor_default_invalid_config"
    return val, "owner_config:slippage_bps"


class DryRunSeam:
    """One fusion decision through the risk engine to a dry run
    execution plan. Construct with a MainnetExecutor in dry run
    mode; call plan(decision) for one attempt.

    Gate callables are injectable for tests and default to the real
    implementations: killswitch_gate(lane) -> bool,
    intelligence_refusal() -> str or None,
    entry_refusal(lane) -> str or None,
    trade_size_fn() -> float or None,
    impact_cap_fn() -> float or None. In production the defaults
    are the real gates; an injected permissive gate is a test
    fixture, never a production path.
    """

    def __init__(self, executor, home=None, *,
                 killswitch_gate=None,
                 intelligence_refusal=None,
                 entry_refusal=None,
                 trade_size_fn=None,
                 impact_cap_fn=None,
                 journal_path=None,
                 retry_policy=None,
                 idempotency_store=None):
        if not isinstance(executor, MainnetExecutor):
            raise SeamRefused(
                "seam binds only to a MainnetExecutor, got %s"
                % type(executor).__name__)
        if executor.dry_run is not True:
            raise SeamRefused(
                "seam refuses an armed executor: dry run is False, "
                "and the seam only ever binds dry run executors")
        self._executor = executor
        self._home = home or _agent_home()
        if killswitch_gate is not None:
            self._killswitch_gate = killswitch_gate
        else:
            from daemon.launch_scanner import killswitch as _ks
            self._killswitch_gate = _ks.gate
        if intelligence_refusal is not None:
            self._intelligence_refusal = intelligence_refusal
        else:
            from daemon.launch_scanner import entry_guard as _eg
            home = self._home
            self._intelligence_refusal = (
                lambda: _eg.intelligence_entry_refusal(home))
        if entry_refusal is not None:
            self._entry_refusal = entry_refusal
        else:
            from daemon.launch_scanner import entry_guard as _eg
            self._entry_refusal = _eg.mandatory_entry_refusal
        if trade_size_fn is not None:
            self._trade_size_fn = trade_size_fn
        else:
            from daemon.launch_scanner import paper_account as _pa
            self._trade_size_fn = _pa.configured_trade_size
        if impact_cap_fn is not None:
            self._impact_cap_fn = impact_cap_fn
        else:
            from daemon.launch_scanner import paper_account as _pa
            self._impact_cap_fn = _pa.max_price_impact_pct
        if journal_path is not None:
            self._journal_path = journal_path
        else:
            self._journal_path = os.path.join(
                self._home, JOURNAL_DIRNAME, JOURNAL_FILENAME)
        # Retry after reconcile (Batch 10, section 18 item 3).
        # The store is durable JSON under the seam journal dir;
        # constructing it writes nothing, it only reads an
        # existing record. An injected policy/store is a test
        # fixture, never a production bypass: the policy logic
        # is identical either way.
        if idempotency_store is not None:
            self._idempotency_store = idempotency_store
        else:
            self._idempotency_store = (
                _retry_policy.IdempotencyStore(os.path.join(
                    self._home, JOURNAL_DIRNAME,
                    "idempotency.json")))
        if retry_policy is not None:
            self._retry_policy = retry_policy
        else:
            self._retry_policy = _retry_policy.RetryPolicy(
                self._idempotency_store)

    # -- public ------------------------------------------------------
    def request_live_activation(self, reason=None):
        """Always refuses; see the module level function."""
        request_live_activation(reason=reason)

    def plan(self, decision, sol_price_usd=None, now=None):
        """Route one fusion decision to a dry run execution plan.

        Returns a result dict, never raises for a gate refusal:
        {"outcome": "planned" | "refused", "decision_id", "mint",
        "lane", "gates": [{gate, passed, reason}], "plan": dict or
        None, "refusal": str or None, "mode": "dry_run",
        "executed": False, "journal_path": str}. Every attempt is
        journaled; a journal write failure turns a planned attempt
        into a refusal.
        """
        now = time.time() if now is None else now
        gates = []
        mint = None
        decision_id = None

        def _refuse(reason):
            result = {
                "outcome": "refused",
                "decision_id": decision_id,
                "mint": mint,
                "lane": SEAM_LANE,
                "gates": gates,
                "plan": None,
                "refusal": reason,
                "mode": "dry_run",
                "executed": False,
                "journal_path": self._journal_path,
            }
            self._journal(result, now)
            return result

        # Gate 1: the fusion decision itself. Only QUALIFIED passes;
        # anything else, or a malformed record, refuses here.
        ok, why, mint, decision_id = _check_decision(decision)
        gates.append({"gate": "fusion_decision", "passed": ok,
                      "reason": why})
        if not ok:
            return _refuse(why)

        # Gate 2: kill switch. Any error reading it refuses.
        try:
            open_gate = self._killswitch_gate(SEAM_LANE)
        except Exception as exc:
            gates.append({"gate": "killswitch", "passed": False,
                          "reason": "kill switch unreadable (%s)"
                          % type(exc).__name__})
            return _refuse("kill switch unreadable; entries blocked "
                           "fail closed")
        if open_gate is not True:
            gates.append({"gate": "killswitch", "passed": False,
                          "reason": "kill switch halted lane %s"
                          % SEAM_LANE})
            return _refuse("kill switch halted lane %s; entries "
                           "blocked" % SEAM_LANE)
        gates.append({"gate": "killswitch", "passed": True,
                      "reason": None})

        # Gate 3: N5 intelligence entry block (global degraded /
        # no trade state). Any refusal, or any error consulting it,
        # blocks the seam.
        try:
            intel_why = self._intelligence_refusal()
        except Exception as exc:
            gates.append({"gate": "intelligence_usable",
                          "passed": False,
                          "reason": "intelligence status unavailable "
                          "(%s)" % type(exc).__name__})
            return _refuse("intelligence status unavailable; entries "
                           "blocked fail closed")
        if intel_why:
            gates.append({"gate": "intelligence_usable",
                          "passed": False, "reason": intel_why})
            return _refuse(intel_why)
        gates.append({"gate": "intelligence_usable", "passed": True,
                      "reason": None})

        # Gate 4: mandatory risk entry guard (capital gates: shared
        # account enabled, gates enabled, every mandatory limit
        # resolvable). Any refusal blocks the seam.
        try:
            risk_why = self._entry_refusal(SEAM_LANE)
        except Exception as exc:
            gates.append({"gate": "risk_engine", "passed": False,
                          "reason": "risk engine unavailable (%s)"
                          % type(exc).__name__})
            return _refuse("risk engine unavailable; entries blocked "
                           "fail closed")
        if risk_why:
            gates.append({"gate": "risk_engine", "passed": False,
                          "reason": risk_why})
            return _refuse(risk_why)
        gates.append({"gate": "risk_engine", "passed": True,
                      "reason": None})

        # Gate 5: configured trade amount. No invented default: an
        # unset, invalid, or conflicting value refuses.
        try:
            size = self._trade_size_fn()
        except Exception as exc:
            gates.append({"gate": "trade_amount_configured",
                          "passed": False,
                          "reason": "trade size unreadable (%s)"
                          % type(exc).__name__})
            return _refuse("configured trade size unreadable; entries "
                           "blocked fail closed")
        if (not isinstance(size, (int, float))
                or isinstance(size, bool)
                or not math.isfinite(float(size))
                or float(size) <= 0):
            gates.append({"gate": "trade_amount_configured",
                          "passed": False,
                          "reason": "no configured trade amount"})
            return _refuse("no configured trade amount "
                           "(trade_amount_usd unset, invalid, or "
                           "conflicting); entries blocked fail closed")
        size = float(size)
        gates.append({"gate": "trade_amount_configured",
                      "passed": True,
                      "reason": "trade_amount_usd=%.6g" % size})

        # Gate 6: configured impact cap. Mandatory for execution
        # entries; unset refuses rather than falling back to a
        # silent default.
        try:
            cap = self._impact_cap_fn()
        except Exception as exc:
            gates.append({"gate": "impact_cap_configured",
                          "passed": False,
                          "reason": "impact cap unreadable (%s)"
                          % type(exc).__name__})
            return _refuse("configured impact cap unreadable; entries "
                           "blocked fail closed")
        if (not isinstance(cap, (int, float))
                or isinstance(cap, bool)
                or not math.isfinite(float(cap))
                or float(cap) <= 0):
            gates.append({"gate": "impact_cap_configured",
                          "passed": False,
                          "reason": "no configured impact cap"})
            return _refuse("no configured impact cap "
                           "(max_price_impact_pct unset or invalid); "
                           "entries blocked fail closed")
        cap = float(cap)
        gates.append({"gate": "impact_cap_configured", "passed": True,
                      "reason": "max_price_impact_pct=%.6g" % cap})

        # Caller supplied SOL price, when given: the only way the
        # plan carries a lamport amount. The seam never fetches a
        # price itself. An invalid supplied price refuses.
        price = None
        amount_lamports = None
        amount_source = ("deferred: no SOL price read on the dry run "
                         "path; conversion happens at send time")
        if sol_price_usd is not None:
            if (not isinstance(sol_price_usd, (int, float))
                    or isinstance(sol_price_usd, bool)
                    or not math.isfinite(float(sol_price_usd))
                    or float(sol_price_usd) <= 0):
                gates.append({"gate": "sol_price_valid",
                              "passed": False,
                              "reason": "caller supplied SOL price "
                              "invalid"})
                return _refuse("caller supplied SOL price invalid; "
                               "entries blocked fail closed")
            price = float(sol_price_usd)
            amount_lamports = int(size / price * LAMPORTS_PER_SOL)
            amount_source = "caller_supplied_sol_price_usd"
            if amount_lamports <= 0:
                gates.append({"gate": "sol_price_valid",
                              "passed": False,
                              "reason": "computed stake is not "
                              "positive"})
                return _refuse("computed stake is not positive; "
                               "entries blocked fail closed")
            gates.append({"gate": "sol_price_valid", "passed": True,
                          "reason": "sol_price_usd=%.6g" % price})
        slippage_bps, slippage_source = _configured_slippage_bps()
        ex = self._executor
        plan = {
            "mode": "dry_run",
            "executed": False,
            "signature": None,
            "idempotency_key": "seam:%s" % decision_id,
            "decision_id": decision_id,
            "mint": mint,
            "lane": SEAM_LANE,
            "fusion_lane": decision.get("lane"),
            "side": "buy",
            "input_mint": SOL_MINT,
            "output_mint": mint,
            "notional_usd": size,
            "notional_source": "owner_config:trade_amount_usd",
            "slippage_bps": slippage_bps,
            "slippage_source": slippage_source,
            "price_impact_cap_pct": cap,
            "price_impact_cap_source":
                "owner_config:max_price_impact_pct",
            "sol_price_usd": price,
            "amount_lamports": amount_lamports,
            "amount_lamports_source": amount_source,
            "would_call": {
                "method": "execute_swap",
                "args": {
                    "input_mint": SOL_MINT,
                    "output_mint": mint,
                    "amount": (amount_lamports
                               if amount_lamports is not None
                               else "deferred_until_send_time"),
                    "slippage_bps": slippage_bps,
                    "price_impact_cap_pct": cap,
                },
                "note": "recorded, never called: this seam plans "
                        "only; the call happens, if ever, through a "
                        "future owner gated live path",
            },
            "executor": {
                "class": type(ex).__name__,
                "dry_run": True,
                "wallet_pubkey": ex.wallet_pubkey,
                "note": "executor not connected by the seam: dry run "
                        "planning never connects, quotes, or sends",
            },
        }
        result = {
            "outcome": "planned",
            "decision_id": decision_id,
            "mint": mint,
            "lane": SEAM_LANE,
            "gates": gates,
            "plan": plan,
            "refusal": None,
            "mode": "dry_run",
            "executed": False,
            "journal_path": self._journal_path,
        }
        if not self._journal(result, now):
            return {
                "outcome": "refused",
                "decision_id": decision_id,
                "mint": mint,
                "lane": SEAM_LANE,
                "gates": gates,
                "plan": None,
                "refusal": "seam journal unavailable; entries "
                           "blocked fail closed",
                "mode": "dry_run",
                "executed": False,
                "journal_path": self._journal_path,
            }
        return result

    # -- retry planning (Batch 10, section 18 item 3) --------------
    def plan_retry(self, prior, reconcile_verdict=None, *,
                   signature=None, idempotency_key=None,
                   blockhash_expired=False, now=None):
        """Plan a retry of a prior seam plan, after reconcile.

        prior is a plan() result dict or a plan dict. The retry
        is planned ONLY from a reconcile verdict: settled and
        failed never retry, unlanded retries once, unknown
        retries only after blockhash expiry, and a missing
        verdict (a timeout with no reconcile) never retries.
        The retry reuses the prior plan idempotency key, and the
        planned retry consumes the retry budget in the durable
        store at plan time. Returns the same result shape as
        plan(): {"outcome": "planned" | "refused", ...}, journaled.
        It never calls the executor, never signs, never sends.
        """
        now = time.time() if now is None else now
        gates = []
        prior_plan = None
        decision_id = None
        mint = None
        if isinstance(prior, dict):
            if isinstance(prior.get("plan"), dict):
                prior_plan = prior["plan"]
                decision_id = prior.get("decision_id")
                mint = prior.get("mint")
            elif prior.get("decision_id") and prior.get("mint"):
                prior_plan = prior
                decision_id = prior.get("decision_id")
                mint = prior.get("mint")

        def _refuse(reason):
            result = {
                "outcome": "refused",
                "decision_id": decision_id,
                "mint": mint,
                "lane": SEAM_LANE,
                "gates": gates,
                "plan": None,
                "refusal": reason,
                "mode": "dry_run",
                "executed": False,
                "journal_path": self._journal_path,
            }
            self._journal(result, now)
            return result

        if prior_plan is None:
            gates.append({"gate": "prior_plan", "passed": False,
                          "reason": "no prior seam plan to retry"})
            return _refuse("no prior seam plan to retry from; a "
                           "retry needs a planned send first")
        gates.append({"gate": "prior_plan", "passed": True,
                      "reason": None})
        key = idempotency_key
        if key is None:
            key = prior_plan.get("idempotency_key")
        if key is None and decision_id:
            key = "seam:%s" % decision_id
        decision = self._retry_policy.decide(
            ({"verdict": reconcile_verdict,
              "blockhash_expired": bool(blockhash_expired)}
             if reconcile_verdict is not None else None),
            idempotency_key=key,
            timeout_only=(reconcile_verdict is None))
        if not decision.get("retry"):
            gates.append({"gate": "retry_policy", "passed": False,
                          "reason": decision.get("reason")})
            return _refuse(decision.get("reason"))
        gates.append({"gate": "retry_policy", "passed": True,
                      "reason": decision.get("reason")})
        try:
            self._idempotency_store.record_send(
                key, signature=signature,
                input_mint=prior_plan.get("input_mint"),
                output_mint=prior_plan.get("output_mint"),
                amount=prior_plan.get("amount_lamports"),
                decision_id=decision_id)
            self._idempotency_store.record_attempt(key)
        except Exception as exc:
            gates.append({"gate": "idempotency_record",
                          "passed": False,
                          "reason": "idempotency record failed "
                          "(%s)" % type(exc).__name__})
            return _refuse("idempotency record unavailable; a "
                           "retry without a durable record of the "
                           "first send is refused")
        retry_plan = dict(prior_plan)
        retry_plan["idempotency_key"] = key
        retry_plan["retry"] = {
            "attempt": decision.get("attempt"),
            "prior_attempts": decision.get("prior_attempts"),
            "reconcile_verdict": reconcile_verdict,
            "blockhash_expired": bool(blockhash_expired),
            "idempotency_key": key,
            "would_call": prior_plan.get("would_call"),
            "note": "planned only, never sent: a retry of the "
                    "prior planned send with the same idempotency "
                    "key, so it cannot double spend; the sign and "
                    "send steps stay behind the owner gated live "
                    "path",
        }
        result = {
            "outcome": "planned",
            "decision_id": decision_id,
            "mint": mint,
            "lane": SEAM_LANE,
            "gates": gates,
            "plan": retry_plan,
            "refusal": None,
            "mode": "dry_run",
            "executed": False,
            "journal_path": self._journal_path,
        }
        if not self._journal(result, now):
            return {
                "outcome": "refused",
                "decision_id": decision_id,
                "mint": mint,
                "lane": SEAM_LANE,
                "gates": gates,
                "plan": None,
                "refusal": "seam journal unavailable; entries "
                           "blocked fail closed",
                "mode": "dry_run",
                "executed": False,
                "journal_path": self._journal_path,
            }
        return result

    # -- journal -----------------------------------------------------
    def _journal(self, result, now):
        """Append one JSON line for the attempt. Returns True on
        success. A failure is logged loudly and returns False; the
        caller turns a planned attempt into a refusal, and a
        refusal stays a refusal (the journal is the audit trail,
        never the gate)."""
        entry = {
            "ts": now,
            "seam": SEAM_LANE,
            "mode": "dry_run",
            "outcome": result["outcome"],
            "decision_id": result["decision_id"],
            "mint": result["mint"],
            "gates": result["gates"],
            "plan": result["plan"],
            "refusal": result["refusal"],
        }
        try:
            parent = os.path.dirname(self._journal_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self._journal_path, "a",
                      encoding="utf-8") as fh:
                fh.write(json.dumps(entry, sort_keys=True) + "\n")
            return True
        except Exception:
            logger.error("execution seam journal write failed "
                         "(attempt %s, outcome %s)",
                         result["decision_id"], result["outcome"],
                         exc_info=True)
            return False


def _check_decision(decision):
    """Validate a fusion decision record.

    Returns (ok, reason, mint, decision_id). Only a dict with a
    non empty mint, a non empty decision_id, and decision exactly
    "QUALIFIED" passes. Every other decision (BLOCK, SKIP, REVIEW,
    WATCH, unknown) refuses with its own name in the reason, and a
    malformed record refuses as malformed. Fail closed: an
    exception here is a refusal, never a pass.
    """
    try:
        if not isinstance(decision, dict):
            return (False, "fusion decision malformed (not a dict)",
                    None, None)
        mint = decision.get("mint")
        mint = str(mint).strip() if mint is not None else ""
        decision_id = decision.get("decision_id")
        decision_id = (str(decision_id).strip()
                       if decision_id is not None else "")
        verdict = decision.get("decision")
        if not mint:
            return (False, "fusion decision malformed (no mint)",
                    None, decision_id or None)
        if not decision_id:
            return (False, "fusion decision malformed "
                    "(no decision_id)", mint, None)
        if verdict != "QUALIFIED":
            return (False,
                    "fusion decision %s is not QUALIFIED; seam "
                    "refuses" % (verdict,),
                    mint, decision_id)
        return (True, None, mint, decision_id)
    except Exception as exc:
        return (False,
                "fusion decision unreadable (%s)"
                % type(exc).__name__, None, None)
