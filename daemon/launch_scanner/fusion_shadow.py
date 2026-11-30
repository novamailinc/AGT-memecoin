"""Shadow-only fusion observation for the lane entry path
(Phase 3 Wave 2, item (k)).

For each candidate a lane considers, run the shadow fusion engine
(daemon.intelligence.signals.fusion.ShadowFusionRunner) on the same
candidate the lane saw and record the fusion verdict ALONGSIDE the
lane's own decision in the fusion comparison journal (the
DecisionJournal at <home>/intelligence/fusion_shadow.db, the one
canonical journal name -- see item D).

SHADOW FIRST, by construction:
  * The lane's entry decision is never changed here. This module
    returns a record (or None); no caller acts on it as a gate, veto
    or filter. The enforcing hard gate is a later batch, once
    comparison evidence exists.
  * The observation never raises and never breaks the lane: any
    failure (disabled flag, missing home, journal/import error,
    fusion error) is logged and the lane proceeds exactly as if the
    observation had not happened.
  * The wiring is behind the explicit flag AGT_FUSION_SHADOW
    (default "1": on, shadow-only). Set it to "0" to switch the
    observation off entirely; there is no value that makes fusion
    enforcing -- this module has no gate path at all.

What fusion sees today: the runner is given NO event-store handle
and NO signal provider in the lane path (the intelligence runtime
is not started anywhere yet, Phase 2 (m), so there is no live event
evidence to read), and the candidate's market facts only as
restrictions (liquidity_usd / mcap_usd floors). A shadow verdict
today is therefore typically WATCH ("no_verified_evidence") or SKIP
(below a floor) -- an honest statement that fusion had no verified
evidence for this candidate, recorded next to whatever the lane
decided. Once the runtime runs, the runner call here is the place
to hand it the event store / signal provider; the journal schema
already carries the full fusion input snapshot, so richer
observations slot in without a schema change.

Journal choice: the DecisionJournal (not the lane verdict ledger).
It is the fusion journal, replayable (replay() re-runs the engine
on the stored input), and queryable per mint via list_by_mint().
The lane's decision is attached as record["lane_decision"] (top
level, outside the replayed input snapshot, so replay() is
unaffected) with the evidence snapshot the lane saw.

Wallet-history observation (Phase 3 Wave 2 Batch 11, item 3):
the same call also reads the wallet memory for the candidate
(wallet_history.wallet_history) and hands the resulting
observation to the runner as a signal-provider observation.
The observation is shadow-only by construction: it arrives as
outcome "flag" when any wallet fact was observed (advisory,
never a qualifying positive) or "unknown" when the evidence is
insufficient, with verification "unverified", so it cannot
change the fusion verdict, let alone the lane's entry decision.
A missing wallet history reads as insufficient evidence, never
as a pass or a fail.
"""
import logging
import os
import time

logger = logging.getLogger(
    "forex_agent.daemon.launch_scanner.fusion_shadow")

ENV_FLAG = "AGT_FUSION_SHADOW"
JOURNAL_NAME = "fusion_shadow.db"


def shadow_enabled():
    """True unless AGT_FUSION_SHADOW explicitly disables it."""
    return str(os.environ.get(ENV_FLAG, "1")).strip().lower() not in (
        "0", "false", "no", "off", "")


def agent_home():
    """Operator home from the environment only.

    Returns None when FOREX_AGENT_HOME is unset: the observation is
    skipped rather than touching the real operator home from a
    context that never configured one (notably tests)."""
    return os.environ.get("FOREX_AGENT_HOME") or None


def _restrictions(evidence):
    liq = evidence.get("reserve_usd")
    mcap = evidence.get("fdv_usd")
    restrictions = {}
    try:
        if liq is not None:
            restrictions["liquidity_usd"] = float(liq)
    except (TypeError, ValueError):
        pass
    try:
        if mcap is not None:
            restrictions["mcap_usd"] = float(mcap)
    except (TypeError, ValueError):
        pass
    return restrictions


def _deployer_from_evidence(evidence):
    """The deployer wallet the lane saw for this candidate, or
    None. Candidates carry it as "creator"/"deployer", or in the
    PumpPortal create-event shape extra.trader. Never raises."""
    try:
        ev = evidence or {}
        for key in ("creator", "deployer"):
            val = ev.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        extra = ev.get("extra")
        if isinstance(extra, dict):
            val = extra.get("trader")
            if isinstance(val, str) and val.strip():
                return val.strip()
        return None
    except Exception:
        return None


def _wallet_observation(mint, evidence, home, now):
    """One wallet-history fusion observation for the candidate,
    or None when the observation cannot be built. Shadow-only:
    outcome "flag" (observed) or "unknown" (insufficient
    evidence). Never raises."""
    try:
        try:
            from daemon.launch_scanner import wallet_history as _wh
        except ImportError:
            import wallet_history as _wh
        history = _wh.wallet_history(
            mint, deployer=_deployer_from_evidence(evidence),
            home=home, now=now)
        return _wh.observation_for_fusion(history, now=now)
    except Exception:
        return None


def observe_candidate(mint, lane, lane_decision, lane_reason,
                      evidence=None, home=None, journal=None,
                      runner=None, now=None):
    """Journal one shadow fusion verdict next to a lane decision.

    ``lane_decision`` is "allow" or "refuse" (the lane's own
    verdict); ``lane_reason`` is its reason string. ``evidence`` is
    the candidate dict the lane saw (stored verbatim as the evidence
    snapshot, plus observed_at). Returns the fusion record dict, or
    None when disabled, skipped, or failed. Never raises.
    """
    try:
        if not shadow_enabled():
            return None
        home = home or agent_home()
        if not home:
            return None
        now = time.time() if now is None else now
        mint = str(mint or "")
        if not mint:
            return None
        snap = dict(evidence or {})
        snap.setdefault("mint", mint)
        snap["observed_at"] = now
        from daemon.intelligence.signals.decision_journal import (
            DecisionJournal)
        from daemon.intelligence.signals.fusion import (
            ShadowFusionRunner)
        own_journal = journal is None
        if own_journal:
            journal = DecisionJournal(os.path.join(
                home, "intelligence", JOURNAL_NAME)).open()
        try:
            if runner is None:
                runner = ShadowFusionRunner(
                    event_store=None, journal=journal)
            wallet_obs = _wallet_observation(mint, snap, home, now)
            provider = None
            if wallet_obs is not None:
                provider = lambda _m, _l, _o=wallet_obs: [_o]
            record = runner.run(
                mint, lane=lane, signal_provider=provider, events=[],
                restrictions=_restrictions(snap))
            record["lane_decision"] = {
                "decision": lane_decision,
                "reason": lane_reason,
                "lane": lane,
                "evidence": snap,
                "observed_at": now,
            }
            # runner.run already recorded the bare fusion record;
            # re-record (same deterministic decision_id) so the
            # stored row carries the lane decision alongside it.
            journal.record(record)
            return record
        finally:
            if own_journal:
                journal.close()
    except Exception:
        logger.warning("shadow fusion observation failed (ignored, "
                       "shadow only)", exc_info=True)
        return None
