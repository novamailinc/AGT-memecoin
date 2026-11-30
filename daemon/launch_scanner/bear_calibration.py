#!/usr/bin/env python3
"""Bear-score calibration measurement (Phase 3 Wave 2 Batch 11,
item 5).

The bear score's own docstring (bear_score.py) and the grad
evaluation path (grad_select.py) share one precondition: a gate
needs a calibration win demonstrated on recorded evaluations.
No such win exists anywhere in this tree: scripts/bear-calibrate
only prints in-sample band tables, it persists nothing, and no
calibration output was ever recorded. This module is the
measurement harness that makes the precondition checkable — it
does NOT enable a gate. BEAR_GATE_THRESHOLD stays None; a
"calibrated" verdict here is a measurement result, not a gate
authorization (and the gate additionally needs a forward test
on new closes, per the bear-calibrate point-in-time rule).

What it does:

  * record: score stored closes with bear_score.score_close
    (eval-only: exactly the features available at
    evaluate_candidate time, the score a gate would be decided
    on) and append one JSONL line per close to
    <home>/bear_calibration.jsonl — a durable journal of bear
    score evaluations with their outcomes. Re-recording the
    same (lane, mint, close_ts) is skipped, so backfills are
    idempotent.
  * measure: read the journal and report, per bear-score band,
    the OBSERVED win rate against the PREDICTED win rate, plus
    an overall Brier score. The prediction mapping is the
    score's own scale semantics, stated explicitly: bear_score
    is a 0-100 bearishness index, so the implied win
    probability of a score s is 1 - s/100 (band prediction uses
    the band midpoint). Measuring whether that implied
    probability matches reality IS the calibration test — a
    score whose implied probabilities do not match is measured
    miscalibrated, whatever its bands looked like in-sample.

Verdict (measure_evaluations / measure): "insufficient_data"
when fewer than min_n evaluations are recorded;
"calibrated" when every band with at least min_n evaluations
has |observed - predicted| win rate within max_band_error;
otherwise "miscalibrated". The thresholds are measurement
parameters the caller states (defaults min_n=10,
max_band_error=0.15); they authorize no gate.

Point-in-time: record_from_closes() takes forward_start_ts and
excludes closes at or after it (the bear-calibrate rule):
tuning must never learn from forward-test outcomes.

Pure Python, stdlib only. No network. The journal write is
one append per evaluation; reads never raise.
"""

import json
import os
import time

try:
    import bear_score as _bear
except Exception:  # pragma: no cover
    try:
        from daemon.launch_scanner import bear_score as _bear
    except Exception:
        _bear = None  # type: ignore

try:
    import point_in_time as _pit
except Exception:  # pragma: no cover
    try:
        from daemon.launch_scanner import point_in_time as _pit
    except Exception:
        _pit = None  # type: ignore

VERSION = 1
JOURNAL_FILENAME = "bear_calibration.jsonl"
BANDS = ((0, 19), (20, 39), (40, 59), (60, 79), (80, 100))
DEFAULT_MIN_N = 10
DEFAULT_MAX_BAND_ERROR = 0.15


def band_label(score):
    """Band label for a bear score, e.g. "20-39". Never raises."""
    try:
        s = float(score)
    except (TypeError, ValueError):
        return "?"
    for lo, hi in BANDS:
        if lo <= s <= hi:
            return "%d-%d" % (lo, hi)
    return "?"


def predicted_win_rate(score):
    """Implied win probability of a bear score: 1 - score/100.

    The score's own scale semantics (0-100 bearishness index).
    Clamped to 0..1. Never raises."""
    try:
        s = float(score)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, 1.0 - s / 100.0))


def _band_midpoint(label):
    try:
        lo, hi = label.split("-")
        return (float(lo) + float(hi)) / 2.0
    except (TypeError, ValueError):
        return 50.0


def _win_of(evaluation):
    """True/False outcome of one evaluation dict, or None when
    the record carries no usable outcome."""
    try:
        ev = evaluation if isinstance(evaluation, dict) else {}
        if "win" in ev and ev.get("win") is not None:
            return bool(ev.get("win"))
        pnl = ev.get("pnl_usd")
        if pnl is None:
            return None
        return float(pnl) > 0
    except (TypeError, ValueError):
        return None


def measure_evaluations(evaluations, min_n=None,
                        max_band_error=None):
    """Measure calibration over recorded evaluations.

    ``evaluations`` is a list of {"bear_score": number,
    "win": bool} (or {"pnl_usd": number}) dicts. Returns the
    per-band observed-vs-predicted table, the overall Brier
    score (mean squared error of the implied win probability
    against the 0/1 outcome), and a verdict: "insufficient_data"
    / "calibrated" / "miscalibrated". Never raises."""
    try:
        min_n = DEFAULT_MIN_N if min_n is None else int(min_n)
        max_band_error = DEFAULT_MAX_BAND_ERROR \
            if max_band_error is None else float(max_band_error)
    except (TypeError, ValueError):
        min_n, max_band_error = DEFAULT_MIN_N, \
            DEFAULT_MAX_BAND_ERROR
    rows = []
    try:
        for ev in evaluations or []:
            if not isinstance(ev, dict):
                continue
            win = _win_of(ev)
            if win is None:
                continue
            try:
                score = float(ev.get("bear_score"))
            except (TypeError, ValueError):
                continue
            rows.append((score, win))
    except Exception:
        rows = []
    bands = {}
    for lo, hi in BANDS:
        label = "%d-%d" % (lo, hi)
        members = [(s, w) for s, w in rows if lo <= s <= hi]
        n = len(members)
        wins = sum(1 for _, w in members if w)
        win_rate = (wins / n) if n else None
        predicted = predicted_win_rate(_band_midpoint(label))
        abs_error = (abs(win_rate - predicted)
                     if win_rate is not None else None)
        bands[label] = {"n": n, "wins": wins,
                        "win_rate": win_rate,
                        "predicted_win_rate": round(predicted, 4),
                        "abs_error": (round(abs_error, 4)
                                      if abs_error is not None
                                      else None)}
    total = len(rows)
    wins = sum(1 for _, w in rows if w)
    if rows:
        brier = sum((predicted_win_rate(s) - (1.0 if w else 0.0))
                    ** 2 for s, w in rows) / len(rows)
    else:
        brier = None
    measured = [b for b in bands.values()
                if b["n"] >= min_n]
    if total < min_n:
        verdict = "insufficient_data"
    elif measured and all(
            b["abs_error"] is not None
            and b["abs_error"] <= max_band_error
            for b in measured):
        verdict = "calibrated"
    elif not measured:
        verdict = "insufficient_data"
    else:
        verdict = "miscalibrated"
    errors = [b["abs_error"] for b in bands.values()
              if b["abs_error"] is not None]
    return {"version": VERSION,
            "evaluations": total,
            "wins": wins,
            "win_rate": (round(wins / total, 4)
                         if total else None),
            "brier": (round(brier, 4)
                      if brier is not None else None),
            "bands": bands,
            "mean_abs_band_error": (
                round(sum(errors) / len(errors), 4)
                if errors else None),
            "verdict": verdict,
            "min_n": min_n,
            "max_band_error": max_band_error}


def journal_path(home):
    """Path of the durable calibration journal. Never raises."""
    try:
        base = home or os.environ.get("FOREX_AGENT_HOME") \
            or os.path.expanduser("~/.forex-agent")
        return os.path.join(str(base), JOURNAL_FILENAME)
    except Exception:
        return JOURNAL_FILENAME


def _journal_keys(home, lane=None):
    """Set of (lane, mint, close_ts) keys already journaled."""
    keys = set()
    try:
        with open(journal_path(home)) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                if lane is not None and rec.get("lane") != lane:
                    continue
                keys.add((rec.get("lane"), rec.get("mint"),
                          rec.get("close_ts")))
    except Exception:
        pass
    return keys


def record_evaluation(home, lane, mint, bear_score, win,
                      pnl_usd=None, close_ts=None, known=None,
                      max_known=None):
    """Append one evaluation to the durable journal. Returns
    True when written. Never raises."""
    try:
        rec = {"lane": lane, "mint": str(mint or ""),
               "bear_score": float(bear_score),
               "band": band_label(bear_score),
               "win": bool(win),
               "pnl_usd": pnl_usd,
               "close_ts": close_ts,
               "known": known, "max_known": max_known,
               "recorded_at": time.time(),
               "version": VERSION}
        path = journal_path(home)
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        return True
    except Exception:
        return False


def record_from_closes(home, lane, closes, now=None,
                       forward_start_ts=None):
    """Score stored closes and journal the new evaluations.

    Each close is scored with bear_score.score_close()
    (eval-only) and journaled with its outcome (win =
    pnl_usd > 0). Closes already journaled for (lane, mint,
    close_ts) are skipped, so backfills are idempotent. Closes
    at or after ``forward_start_ts`` are excluded (the
    point-in-time rule: tuning never learns from forward-test
    outcomes); when forward_start_ts is None and point_in_time
    is available it is loaded from <home>/ab_forward.json.
    Returns {"recorded", "skipped_duplicate",
    "excluded_forward", "scored"}. Never raises."""
    recorded = skipped = excluded = 0
    try:
        if _bear is None:
            return {"recorded": 0, "skipped_duplicate": 0,
                    "excluded_forward": 0, "scored": 0}
        if forward_start_ts is None and _pit is not None:
            try:
                forward_start_ts = _pit.load_forward_start(
                    _home_for(home))
            except Exception:
                forward_start_ts = None
        seen = _journal_keys(home, lane=lane)
        for close in closes or []:
            if not isinstance(close, dict):
                continue
            try:
                close_ts = close.get("close_ts")
                if forward_start_ts is not None \
                        and close_ts is not None \
                        and float(close_ts) >= \
                        float(forward_start_ts):
                    excluded += 1
                    continue
            except (TypeError, ValueError):
                pass
            key = (lane, close.get("mint"), close.get("close_ts"))
            if key in seen:
                skipped += 1
                continue
            try:
                _full, eval_only = _bear.score_close(close)
                pnl = close.get("pnl_usd")
                win = (float(pnl) > 0) if pnl is not None \
                    else False
                if record_evaluation(
                        home, lane, close.get("mint"),
                        eval_only["bear_score"], win,
                        pnl_usd=pnl, close_ts=close_ts,
                        known=eval_only.get("known"),
                        max_known=eval_only.get("max_known")):
                    recorded += 1
                    seen.add(key)
            except Exception:
                continue
        return {"recorded": recorded,
                "skipped_duplicate": skipped,
                "excluded_forward": excluded,
                "scored": recorded + skipped}
    except Exception:
        return {"recorded": recorded,
                "skipped_duplicate": skipped,
                "excluded_forward": excluded,
                "scored": recorded + skipped}


def _home_for(home):
    return home or os.environ.get("FOREX_AGENT_HOME") \
        or os.path.expanduser("~/.forex-agent")


def load_journal(home, lane=None):
    """All journaled evaluations (list of dicts), optionally
    filtered to one lane. Never raises."""
    rows = []
    try:
        with open(journal_path(home)) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                if lane is not None and rec.get("lane") != lane:
                    continue
                rows.append(rec)
    except Exception:
        pass
    return rows


def measure(home, lane=None, min_n=None, max_band_error=None):
    """Measure calibration over the durable journal (optionally
    one lane). Returns measure_evaluations() plus the journal
    path and row count. Never raises."""
    try:
        rows = load_journal(home, lane=lane)
        result = measure_evaluations(rows, min_n=min_n,
                                     max_band_error=max_band_error)
        result["journal"] = journal_path(home)
        result["lane"] = lane
        return result
    except Exception:
        return {"version": VERSION, "evaluations": 0,
                "wins": 0, "win_rate": None, "brier": None,
                "bands": {}, "mean_abs_band_error": None,
                "verdict": "insufficient_data",
                "min_n": min_n or DEFAULT_MIN_N,
                "max_band_error": max_band_error
                or DEFAULT_MAX_BAND_ERROR,
                "journal": journal_path(home), "lane": lane}
