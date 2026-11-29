"""Exit timing measurement (Phase 3 Wave 2 Batch 8, item 5,
section 8).

Every exit decision must be recorded with its evidence and
reason, and the bot must measure how long it takes to recognize
a deteriorating position and how long the exit takes to execute.
This module is the pure measurement half: it stamps deterioration
signals and exit decisions onto the position dict, and builds the
``exit_timing`` block a close record carries.

Definitions (all timestamps are epoch seconds):
  * signal_ts: when the deterioration was first observed -- a
    fusion exit verdict (item 1, read back from the fusion
    journal at close time), a limit-model trigger or cover
    CUT_COVER (item 2, stamped when the trigger fires), or a
    liquidity quote failure (item 3, stamped when the DemoSkip
    lands). First signal wins: a later signal never overwrites
    the first, so time-to-recognize runs from the earliest
    evidence, not the latest.
  * decision_ts: when the ladder decided to sell -- stamped by
    _close_leg / _close_remaining at the commit point (after the
    guards pass, before the sale is attempted), overwritten by
    each later leg/remainder decision, so the close carries the
    LAST decision that produced it.
  * executed_ts: when the exit executed -- the close record's
    close_ts, supplied by the caller.
  * time_to_recognize_s: decision_ts - signal_ts (None when
    either is unknown: a plain ladder exit has no deterioration
    signal, and a signal with no recorded decision is not a
    measured recognition).
  * time_to_exit_s: executed_ts - decision_ts (None when the
    decision was never stamped, e.g. a settlement retry that
    finalizes without a new sale).

A close with neither a signal nor a decision stamp yields None
(nothing measurable -- no field is invented). The fusion lookup
is best-effort and read-only: an absent journal file is never
created, and any failure yields no signal rather than an error.

Pure + stdlib-only except for the (lazy, fail-soft) journal read.
No I/O of its own, no trading calls.
"""
import os
import time


def stamp_signal(pos, kind, ts, detail=None):
    """Record the FIRST deterioration signal for this position.

    ``kind`` is "fusion_exit" | "limit" | "liquidity_quote".
    A later signal never overwrites the first. Never raises."""
    try:
        if not isinstance(pos, dict):
            return
        if isinstance(pos.get("exit_signal"), dict):
            return
        pos["exit_signal"] = {
            "kind": str(kind),
            "signal_ts": float(ts),
            "detail": dict(detail or {}),
        }
    except Exception:
        pass


def stamp_decision(pos, ts=None):
    """Stamp the exit-decision time on this position.

    Overwrites on every call: each later leg/remainder decision
    replaces the earlier one, so the close carries the LAST
    decision. Never raises."""
    try:
        if not isinstance(pos, dict):
            return
        pos["exit_decision_ts"] = float(
            time.time() if ts is None else ts)
    except Exception:
        pass


def _fusion_signal(mint, home=None, journal=None):
    """Latest exit-side fusion deterioration signal for ``mint``.

    Delegates to fusion_exit_shadow.latest_deterioration_signal
    (the canonical reader); any failure yields None. Never
    raises."""
    try:
        try:
            from daemon.launch_scanner import fusion_exit_shadow \
                as _fxs
        except Exception:
            import fusion_exit_shadow as _fxs  # type: ignore
        return _fxs.latest_deterioration_signal(
            mint, home=home, journal=journal)
    except Exception:
        return None


def timing_for_close(pos, close_ts, home=None, journal=None):
    """Build the exit_timing dict for one close, or None.

    ``pos`` is the closing position dict (read, never mutated
    except for nothing here), ``close_ts`` the close record's
    close_ts (executed time). The deterioration signal is the
    position's stamped exit_signal when present, else the latest
    exit-side fusion deterioration verdict for the mint from the
    journal (only signals at or before close_ts count -- a
    verdict journaled after the exit cannot have caused it).
    Never raises."""
    try:
        pos = pos if isinstance(pos, dict) else {}
        executed_ts = float(close_ts)
        signal = None
        raw = pos.get("exit_signal")
        if isinstance(raw, dict) and raw.get("signal_ts") is not None:
            try:
                signal = {"kind": str(raw.get("kind") or "unknown"),
                          "signal_ts": float(raw["signal_ts"])}
            except (TypeError, ValueError):
                signal = None
        if signal is None:
            mint = pos.get("mint")
            if mint:
                if home is None:
                    home = os.environ.get("FOREX_AGENT_HOME") or None
                found = _fusion_signal(mint, home=home,
                                       journal=journal)
                if found is not None:
                    try:
                        sts = float(found["signal_ts"])
                    except (TypeError, ValueError):
                        sts = None
                    if sts is not None and sts <= executed_ts:
                        signal = {"kind": str(found.get("kind")
                                              or "fusion_exit"),
                                  "signal_ts": sts}
        decision_ts = None
        raw_dec = pos.get("exit_decision_ts")
        if raw_dec is not None:
            try:
                decision_ts = float(raw_dec)
            except (TypeError, ValueError):
                decision_ts = None
        if signal is None and decision_ts is None:
            return None
        recognize = None
        if signal is not None and decision_ts is not None:
            recognize = round(
                max(0.0, decision_ts - signal["signal_ts"]), 3)
        to_exit = None
        if decision_ts is not None:
            to_exit = round(max(0.0, executed_ts - decision_ts), 3)
        return {
            "signal_kind": (signal or {}).get("kind"),
            "signal_ts": (signal or {}).get("signal_ts"),
            "decision_ts": decision_ts,
            "executed_ts": executed_ts,
            "time_to_recognize_s": recognize,
            "time_to_exit_s": to_exit,
        }
    except Exception:
        return None
