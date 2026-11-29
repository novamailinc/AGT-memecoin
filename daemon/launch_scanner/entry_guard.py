"""Mandatory capital-gate entry guard (offline fix; no activation).

Spec: every proposed trade must pass enforceable checks; Telegram can
never override mandatory safety (owner master directive section 11).

Contract:
  * A paper ENTRY is refused unless ALL hold: the shared paper account is
    enabled (PAPER_ACCOUNT_ENABLED == "1"), the paper_account module
    imports, its account gates are enabled (PAPER_ACCOUNT_GATES_ENABLED
    == "1"), and every mandatory gate limit (daily loss, drawdown,
    exposure) resolves to a value. Anything else returns a refusal
    reason. There is no acknowledgement, config key or env override that
    skips this check.
  * Lanes call this through a FUNCTION-LOCAL import at the entry site, so
    a variant that execs a lane file and rebinds its module-level hooks
    (e.g. _safety_ok, _paper_account) cannot neuter it.
  * Exits, credits and recovery never call this.
  * This closes the capital-gate bypass only. It is not a complete risk
    engine: trade-size, simultaneous positions, token exposure, slippage,
    price impact, failed attempts and data age are separate open items.
"""
import logging
import os

logger = logging.getLogger("forex_agent.daemon.launch_scanner.entry_guard")

# -- global degraded / no-trade state (Phase 3 Wave 2, N5) ------------
# The intelligence runtime's DEGRADED signal, consumed here via
# daemon.intelligence.runtime.intelligence_usable(home), is a HARD
# BLOCK on entries: when intelligence is not usable (missing, stale,
# unconfigured, degraded, store error, or unreadable) every lane is
# refused fail-closed. This lives in mandatory_entry_refusal, the one
# choke point every lane's entry path traverses (grad x3, ceo,
# momentum, mirror, tranche, tranche_protect, watcher all call it
# before any debit), so no lane can bypass it. It is separate from,
# and on top of, the opt-in env-gated provider-health gate in
# paper_account (default OFF, unchanged by this change).
#
# CONSEQUENCE BY DESIGN: with no INTELLIGENCE_STREAMS configured the
# daemon reports "unconfigured" and intelligence_usable fails, so on
# a deployment without streams configured this block refuses ALL
# entries. That is the intended fail-closed behaviour, not a bug: do
# not soften it without a reviewed change and an owner decision.
INTEL_DIRNAME = "intelligence"
INTEL_STATE_FILE = "entry_block_state.json"
INTEL_TRANSITIONS_FILE = "entry_block_transitions.jsonl"


def _agent_home():
    """Operator home, resolved per call (tests rebind the env var)."""
    return os.environ.get("FOREX_AGENT_HOME") or os.path.expanduser(
        "~/.forex-agent")


def _intelligence_state(home):
    """(state, reason) for the global degraded / no-trade block.

    Fail closed: any failure consulting the runtime is
    ("unavailable", <detail>) and the caller refuses the entry."""
    try:
        from daemon.intelligence.runtime import (
            intelligence_usable as _usable)
        ok, reason = _usable(home)
    except Exception as exc:
        return ("unavailable",
                "intelligence_status_unavailable:%s"
                % type(exc).__name__)
    if ok:
        return "ok", reason
    if reason == "no_status":
        return "missing", reason
    if reason == "stale_status":
        return "stale", reason
    if reason.startswith("state_"):
        return reason[len("state_"):], reason
    return "not_usable", reason


def _record_intelligence_transition(home, state, reason, now=None):
    """Append one journal entry per change of the entry-block state.

    Entry: {"ts", "before", "after", "reason"} in
    <home>/intelligence/entry_block_transitions.jsonl, deduplicated
    via the durable last-state file entry_block_state.json, so
    repeated checks in the same state write nothing. Best effort: a
    journal write failure is logged and never changes the gate
    decision (the gate does not depend on the journal). Returns the
    entry dict, or None when nothing changed / the write failed."""
    import json
    import time
    now = time.time() if now is None else now
    try:
        d = os.path.join(home, INTEL_DIRNAME)
        os.makedirs(d, exist_ok=True)
        state_path = os.path.join(d, INTEL_STATE_FILE)
        before = "unknown"
        try:
            with open(state_path) as fh:
                before = json.load(fh).get("state") or "unknown"
        except (OSError, ValueError):
            before = "unknown"
        if before == state:
            return None
        entry = {"ts": now, "before": before, "after": state,
                 "reason": reason}
        with open(os.path.join(d, INTEL_TRANSITIONS_FILE), "a") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
        tmp = "%s.tmp.%d" % (state_path, os.getpid())
        with open(tmp, "w") as fh:
            json.dump({"state": state, "reason": reason, "ts": now},
                      fh, sort_keys=True)
        os.replace(tmp, state_path)
        return entry
    except Exception:
        logger.warning("intelligence transition journal write failed",
                       exc_info=True)
        return None


def intelligence_entry_refusal(home=None, now=None):
    """N5 hard block: None when intelligence is usable, else a reason.

    Every transition into/out of the blocked state is journaled (see
    _record_intelligence_transition). Any error consulting the runtime
    refuses the entry fail-closed."""
    home = home or _agent_home()
    state, reason = _intelligence_state(home)
    _record_intelligence_transition(home, state, reason, now=now)
    if state == "ok":
        return None
    return ("intelligence not usable (%s); entries blocked fail-closed "
            "(global degraded / no-trade state)" % reason)


def mandatory_entry_refusal(lane):
    """Return None when an entry may proceed to try_debit, else a reason."""
    if os.environ.get("PAPER_ACCOUNT_ENABLED") != "1":
        return ("mandatory entry guard: shared paper account not enabled; "
                "entries blocked (no private-counter capital)")
    try:
        try:
            from daemon.launch_scanner import paper_account as _pa
        except ImportError:
            import paper_account as _pa
    except Exception:
        return ("mandatory entry guard: paper account unavailable; "
                "entries blocked fail-closed")
    try:
        if not _pa.gates_enabled():
            return ("mandatory entry guard: account risk gates are off; "
                    "entries blocked fail-closed")
        unset = [n for n, v in (("max_daily_loss_usd", _pa.max_daily_loss_usd()),
                                ("max_drawdown_pct", _pa.max_drawdown_pct()),
                                ("max_exposure_pct", _pa.max_exposure_pct()))
                 if v is None]
    except Exception:
        return ("mandatory entry guard: limit resolution failed; "
                "entries blocked fail-closed")
    if unset:
        return ("mandatory entry guard: no owner-approved limit for %s; "
                "entries blocked fail-closed" % ", ".join(unset))
    # Global degraded / no-trade state (N5, Phase 3 Wave 2): the
    # intelligence runtime must be usable or no lane enters. This is
    # a hard block on top of the capital limits above, and on top of
    # the separate opt-in provider-health gate in paper_account.
    _why_intel = intelligence_entry_refusal()
    if _why_intel:
        return "mandatory entry guard: " + _why_intel
    # Commit-time cycle fault check (R1). Flag off: nothing below runs. Flag on: a registered lane with an unresolved fault refuses, and a broken
    # import refuses (fail closed). Fault files only; no ledger lock is taken here (the caller already holds the lane ledger lock).
    if os.environ.get("AGT_GRAD_CYCLE_ENABLED") == "1":
        try:
            try:
                from daemon import grad_trader_cycle as _gtc
            except ImportError:
                import grad_trader_cycle as _gtc
            _why = _gtc.commit_refusal(lane)
        except Exception:
            return ("mandatory entry guard: cycle fault check unavailable with "
                    "AGT_GRAD_CYCLE_ENABLED=1; entries blocked fail-closed")
        if _why:
            return "mandatory entry guard: " + _why
    return None


ENTRY_ACCOUNT_WAIT_S = 0.5   # bound on the ACCOUNT flock ACQUIRE inside the entry commit barrier (paper_account.bounded_lock_wait); I/O inside the account critical section is not bounded
ENTRY_FAULT_WAIT_S = 0.5   # entry commits hold the LANE LEDGER LOCK while waiting: keep the wait short; a timeout REFUSES the entry (fail closed) instead of delaying exits behind it


def commit_barrier(engine, wait_s=None):
    """Context manager for an entry-like ledger commit that does not go through the opener (the tranche buyback). Flag off: a no-op. Flag on: the cycle's
    cross-thread/cross-process FAULT LOCK (grad_cycle._fault_lock: a leaf lock, reentrant per thread, bounded acquire). Take it INSIDE the lane ledger lock
    (documented order ledger -> fault, the same as the poll-abort hook) and hold it across BOTH the mandatory_entry_refusal read and the ledger write: every
    fault writer holds the same lock for its whole write, so a fault is either fully recorded before the guard reads it, or is recorded only after this
    commit finished. A lock timeout or an import failure RAISES, and the caller must treat that as a refusal (fail closed). The guard's own fault reads
    may re-enter the lock safely (reentrant). It never takes the cycle or ledger lock."""
    import contextlib
    if os.environ.get("AGT_GRAD_CYCLE_ENABLED") != "1":
        return contextlib.nullcontext()
    try:
        from daemon import grad_cycle as _gcb
    except ImportError:
        import grad_cycle as _gcb
    return _gcb._fault_lock(engine, wait_s)


def unrouted_opener_refusal(lane):
    """Openers that keep their OWN ledger (mirror, challenge-trader) and do
    not yet reserve cash from the single shared $10 account. Per the owner
    spec every entry must pass the shared mandatory path, and none exists
    for them yet, so their ENTRIES are refused unconditionally (exits,
    credits and recovery are not routed here). Remove only when the opener
    reserves through paper_account and passes mandatory_entry_refusal."""
    return ("mandatory entry guard: %s opens on its own ledger and is not "
            "routed through the shared account; entries blocked until it is"
            % lane)


def quote_age_refusal(row, cap_s, now):
    """Entry freshness gate for a quote/tape row. ONE age, no double count:
    age = now - (source_asof if the source gave one, else fetched_at, the
    request start, which already contains fetch latency). Unknown (missing,
    non-finite, future-dated stamp) or unset cap refuses. Returns a refusal
    string or None."""
    import math
    if cap_s is None or not (cap_s > 0):
        return "gate: no owner-approved limit for max_data_age_s (data age); entry blocked fail-closed"
    if not isinstance(row, dict):
        return "data age unknown (no quote/tape row); entry blocked fail-closed"
    base = row.get("source_asof")
    if base is None:
        base = row.get("fetched_at")
    try:
        base = float(base)
        recv = float(row.get("received_at"))
    except (TypeError, ValueError):
        return "data age unknown (missing timestamp stamps); entry blocked fail-closed"
    if not (math.isfinite(base) and math.isfinite(recv) and math.isfinite(now)):
        return "data age unknown (non-finite stamp); entry blocked fail-closed"
    age = now - base
    if age < -1.0:
        return "data age invalid (future-dated stamp, %.1fs); entry blocked fail-closed" % -age
    if age > cap_s:
        return "data age %.1fs exceeds max_data_age_s %.1fs; entry blocked" % (age, cap_s)
    return None


def post_quote_refusal(fill, prior, committed, cap_s, now):
    """POST-QUOTE timing gate (commit-time). `prior` is the durable journal fill for this op read BEFORE the buy
    call (None if none). If prior is not None the returned fill must EQUAL it (a replay of the original economics
    from the durable journal; never re-aged, never re-quoted); any difference refuses. Otherwise the fill is NEW and
    its provenance.quote_requested_at (an OBSERVATION time: how long ago we asked, not the market's age) must be
    within the owner's mandatory max_data_age_s at commit. A caller-claimed old timestamp never proves a replay.
    Fail closed: unset/non-positive cap, missing/invalid/non-finite/bool/future request time refuse."""
    import math
    if cap_s is None or not (isinstance(cap_s, (int, float)) and not isinstance(cap_s, bool) and cap_s > 0):
        return "gate: no owner-approved limit for max_data_age_s (post-quote); entry blocked fail-closed"
    if prior is not None and committed is True:
        # replay accepted ONLY with COMMITTED account authority (the shared account shows the debit for this op and
        # nothing settled it). A journaled fill alone proves nothing: buy() persists a NEW fill before this gate runs.
        if isinstance(fill, dict) and fill == prior:
            return None
        return "post-quote: fill differs from the committed journaled original; entry blocked fail-closed"
    # no prior, or a persisted-but-UNCOMMITTED prior (refused/crashed before debit): the fill is aged like a new one
    prov = fill.get("provenance") if isinstance(fill, dict) else None
    req = prov.get("quote_requested_at") if isinstance(prov, dict) else None
    if not isinstance(req, (int, float)) or isinstance(req, bool) or not math.isfinite(req) or not math.isfinite(now):
        return "post-quote: quote request time unknown; entry blocked fail-closed"
    age = now - req
    if age < -1.0:
        return "post-quote: quote request time in the future (%.1fs); entry blocked fail-closed" % -age
    if age > cap_s:
        return "post-quote: quote age %.1fs at commit exceeds max_data_age_s %.1fs; entry blocked" % (age, cap_s)
    return None
