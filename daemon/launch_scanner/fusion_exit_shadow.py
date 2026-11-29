"""Shadow-only fusion re-evaluation for HELD positions
(Phase 3 Wave 2 Batch 8, item 1, section 8).

When a new token_trade or token_liquidity_* event lands for a mint
the grad lane currently holds, re-run the shadow fusion engine on
that mint with the new event and record the verdict ALONGSIDE what
the live ladder decided, in the same DecisionJournal the Batch 2
entry shadow uses (<home>/intelligence/fusion_shadow.db).

SHADOW FIRST, by construction:
  * The live ladder is never changed here. This module returns a
    record (or None); no caller acts on it as a gate, veto, filter
    or exit trigger. An enforcing exit is a later batch, once
    comparison evidence exists.
  * The observation never raises and never breaks the lane or the
    intelligence runtime: any failure (disabled flag, mint not
    held, missing home, journal/import error, fusion error) is
    logged and the caller proceeds exactly as if the observation
    had not happened.
  * The wiring is behind the explicit flag AGT_FUSION_EXIT_SHADOW
    (default "1": on, shadow-only). Set it to "0" to switch the
    observation off entirely; there is no value that makes fusion
    enforcing -- this module has no exit path at all.

What fusion sees today: the triggering event only (no entry
signal provider -- the verdict is event-driven, so a verified
liquidity removal reads as deterioration and a verified liquidity
add does not). No restrictions are passed: the entry liquidity /
mcap floors are an entry-qualification bar, and applying them
here would cap every low-liquidity held position at SKIP
regardless of the event. A shadow verdict today is therefore an
honest statement about the new event: a verified removal is a
negative signal (decision SKIP, deterioration True); a verified
add or trade is a single positive (decision REVIEW at most, never
a spurious exit signal).

Journal choice: the DecisionJournal, same as the entry shadow.
Each record carries an "exit_shadow" block (top level, outside
the replayed input snapshot, so replay() is unaffected) with the
triggering event, the live ladder's decision for the position at
that moment, and whether the verdict counts as deterioration.
Records WITHOUT that block are entry-side records and are never
read as exit signals (see latest_deterioration_signal).

Deterioration (is_deterioration): the fusion decision is BLOCK or
SKIP, or the record carries any verified negative signal. That is
the definition item 5 uses when it measures time-to-recognize
from a fusion exit verdict.
"""
import logging
import os
import time

logger = logging.getLogger(
    "forex_agent.daemon.launch_scanner.fusion_exit_shadow")

ENV_FLAG = "AGT_FUSION_EXIT_SHADOW"
JOURNAL_NAME = "fusion_shadow.db"

# Event types that re-trigger fusion for a held mint (Batch 5
# normalizer types; token_created stays entry-side only).
EXIT_EVENT_TYPES = ("token_trade", "token_liquidity_add",
                    "token_liquidity_remove")

DETERIORATION_DECISIONS = ("BLOCK", "SKIP")


def exit_shadow_enabled():
    """True unless AGT_FUSION_EXIT_SHADOW explicitly disables it."""
    return str(os.environ.get(ENV_FLAG, "1")).strip().lower() not in (
        "0", "false", "no", "off", "")


def agent_home():
    """Operator home from the environment only.

    Returns None when FOREX_AGENT_HOME is unset: the observation is
    skipped rather than touching the real operator home from a
    context that never configured one (notably tests)."""
    return os.environ.get("FOREX_AGENT_HOME") or None


def is_deterioration(record):
    """True when a fusion record counts as a deterioration signal
    for a held position: decision BLOCK/SKIP, or any verified
    negative signal. Never raises."""
    try:
        rec = record or {}
        if str(rec.get("decision") or "") in DETERIORATION_DECISIONS:
            return True
        return bool(rec.get("negative_signals"))
    except Exception:
        return False


def _event_data(event):
    """(event_type, mint, event_id) from a LogicalEvent or a dict.
    The mint comes from normalized_accounts, else the first token
    movement entry. Never raises; missing pieces are None."""
    try:
        data = event.to_dict() if hasattr(event, "to_dict") \
            else dict(event or {})
    except Exception:
        return None, None, None
    try:
        etype = data.get("event_type")
        mint = (data.get("normalized_accounts") or {}).get("mint")
        if not mint:
            for mv in (data.get("token_movement") or []):
                if isinstance(mv, dict) and mv.get("mint"):
                    mint = mv["mint"]
                    break
        return (str(etype) if etype else None,
                str(mint) if mint else None,
                data.get("event_id"))
    except Exception:
        return None, None, None


def _held_positions(positions_fn):
    """{mint: position} currently held by the grad lane.

    The default lookup imports grad lazily (the intelligence
    runtime must not import the lane monolith at module load) and
    reads its open positions. Any failure yields {}: an
    unknowable held set means no observation, never a guess.
    Never raises."""
    try:
        if positions_fn is not None:
            got = positions_fn()
            return dict(got or {})
        try:
            from daemon.launch_scanner import grad as _grad
        except Exception:
            import grad as _grad  # type: ignore
        return dict(_grad.open_positions() or {})
    except Exception:
        return {}


def _live_decision(pos, now):
    """What the live ladder has decided for this held position, as
    of now: still open with no exit fired, plus the state the
    ladder would act on (legs banked, multiples, age). This is
    the comparison half of the record -- the ladder's decision
    next to fusion's verdict. Never raises."""
    try:
        pos = pos if isinstance(pos, dict) else {}
        entry = pos.get("entry_price") or 0
        try:
            entry = float(entry)
        except (TypeError, ValueError):
            entry = 0.0
        legs = pos.get("legs") or {}
        done = sorted(k for k, v in legs.items()
                      if isinstance(v, dict) and v.get("done"))
        last_px = 0.0
        try:
            jq = pos.get("quote_journal") or []
            for entry_j in reversed(jq):
                if isinstance(entry_j, dict) \
                        and float(entry_j.get("px") or 0) > 0:
                    last_px = float(entry_j["px"])
                    break
        except Exception:
            last_px = 0.0
        if not last_px:
            try:
                last_px = float(pos.get("peak_price") or 0)
            except (TypeError, ValueError):
                last_px = 0.0
        peak = 0.0
        try:
            peak = float(pos.get("peak_price") or 0)
        except (TypeError, ValueError):
            peak = 0.0
        entry_ts = pos.get("entry_ts") or 0
        try:
            age = float(now) - float(entry_ts) \
                if entry_ts else None
        except (TypeError, ValueError):
            age = None
        return {
            "decision": "hold",
            "reason": "position_open_no_exit_fired",
            "legs_done": done,
            "mult": round(last_px / entry, 4)
                     if entry > 0 and last_px > 0 else None,
            "peak_mult": round(peak / entry, 4)
                         if entry > 0 and peak > 0 else None,
            "age_s": round(age, 1) if age is not None else None,
            "observed_at": now,
        }
    except Exception:
        return {"decision": "hold",
                "reason": "position_open_no_exit_fired",
                "legs_done": [], "mult": None, "peak_mult": None,
                "age_s": None, "observed_at": now}


def observe_exit_event(event, lane="grad", positions=None,
                       positions_fn=None, home=None, journal=None,
                       runner=None, signal_provider=None, now=None):
    """Journal one exit-side shadow fusion verdict for a held mint.

    ``event`` is one LogicalEvent (or dict) of type token_trade /
    token_liquidity_add / token_liquidity_remove. ``positions`` is
    an explicit {mint: position} map (tests); otherwise the grad
    lane's open positions are read. ``runner`` is a
    ShadowFusionRunner (the runtime passes its own, so the journal
    is shared); when omitted a runner is built on ``journal`` (or
    on the journal under ``home``). Returns the fusion record
    dict, or None when disabled, skipped, or failed. Never raises.
    """
    try:
        if not exit_shadow_enabled():
            return None
        etype, mint, event_id = _event_data(event)
        if etype not in EXIT_EVENT_TYPES:
            return None
        if not mint:
            return None
        now = time.time() if now is None else now
        held = positions if positions is not None \
            else _held_positions(positions_fn)
        pos = (held or {}).get(mint)
        if pos is None:
            return None
        from daemon.intelligence.signals.decision_journal import (
            DecisionJournal)
        from daemon.intelligence.signals.fusion import (
            ShadowFusionRunner)
        # Effective journal: an explicit journal wins; else a
        # passed runner's own journal; else open the journal under
        # the operator home. A runner WITH a journal needs no home.
        own_journal = False
        if journal is None and runner is not None \
                and getattr(runner, "journal", None) is not None:
            journal = runner.journal
        if journal is None:
            home = home or agent_home()
            if not home:
                return None
            journal = DecisionJournal(os.path.join(
                home, "intelligence", JOURNAL_NAME)).open()
            own_journal = True
        try:
            if runner is None:
                runner = ShadowFusionRunner(
                    event_store=None, journal=journal)
            record = runner.run(
                mint, lane=lane, signal_provider=signal_provider,
                events=[event], restrictions=None)
            record["exit_shadow"] = {
                "trigger_event_type": etype,
                "trigger_event_id": event_id,
                "live_decision": _live_decision(pos, now),
                "deterioration": is_deterioration(record),
                "observed_at": now,
            }
            # runner.run already recorded the bare fusion record;
            # re-record (same deterministic decision_id) so the
            # stored row carries the exit-side block alongside it.
            if getattr(runner, "journal", None) is not None:
                runner.journal.record(record)
            else:
                journal.record(record)
            return record
        finally:
            if own_journal:
                journal.close()
    except Exception:
        logger.warning("exit shadow fusion observation failed "
                       "(ignored, shadow only)", exc_info=True)
        return None


def latest_deterioration_signal(mint, home=None, journal=None):
    """Latest exit-side deterioration signal for ``mint``.

    Reads the DecisionJournal for exit-side records (those with
    an "exit_shadow" block) that count as deterioration, and
    returns {"kind": "fusion_exit", "signal_ts": created_at,
    "decision": ..., "decision_id": ...,
    "trigger_event_type": ...} for the newest, or None when there
    is none. Read-only: an absent journal file is NOT created
    (a missing journal means no signal, never an empty write).
    Never raises."""
    try:
        own_journal = journal is None
        if own_journal:
            home = home or agent_home()
            if not home:
                return None
            from daemon.intelligence.signals.decision_journal import (
                DecisionJournal)
            path = os.path.join(home, "intelligence", JOURNAL_NAME)
            if not os.path.exists(path):
                return None
            journal = DecisionJournal(path).open()
        try:
            rows = journal.list_by_mint(str(mint or ""), limit=100)
        finally:
            if own_journal:
                journal.close()
        best = None
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            if not isinstance(row.get("exit_shadow"), dict):
                continue
            if not is_deterioration(row):
                continue
            ts = row.get("created_at")
            try:
                ts = float(ts)
            except (TypeError, ValueError):
                continue
            if best is None or ts > best["signal_ts"]:
                best = {"kind": "fusion_exit", "signal_ts": ts,
                        "decision": row.get("decision"),
                        "decision_id": row.get("decision_id"),
                        "trigger_event_type": (
                            row.get("exit_shadow") or {}).get(
                                "trigger_event_type")}
        return best
    except Exception:
        logger.warning("exit deterioration lookup failed (ignored)",
                       exc_info=True)
        return None
