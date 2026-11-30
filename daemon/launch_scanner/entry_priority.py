"""Entry prioritization (Phase 3 Wave 2 Batch 9, item 5,
section 15).

Section 15 requires the bot to prioritize when several tokens
produce attractive signals at the same time, by evidence
quality, risk, execution feasibility, and available capital.
Until now the account gate is first to debit: lanes race for
the account under a lock and the first debit wins, with no
prioritization by evidence quality at all (gap report section
15(c)).

This module is the ranking half only. ``rank_entry_candidates``
orders a set of simultaneously qualifying candidates by:

  1. fusion verdict strength (QUALIFIED strongest, then WATCH,
     REVIEW, SKIP, BLOCK weakest),
  2. conviction (the conviction score, or its tier when no score
     is carried),
  3. execution feasibility (a 0 to 1 score, higher is more
     feasible).

It is NOT wired into the account gate in this batch, so nothing
changes for the common case: the gate still debits first to
debit, and this ranking is available for the later batch that
calls it at the admission point. That later wiring must keep
the fallback below.

First to debit is the interim rule, and it stays the behavior
when the ranking inputs are absent or tied. The comparator
implements that exactly: an axis where either candidate lacks a
value is a tie on that axis (a missing input never demotes or
promotes a candidate), and candidates tied on every axis keep
their arrival order, which IS first to debit. A candidate list
with no ranking inputs at all therefore comes back in exactly
its input order.

Candidate shape (all ranking inputs optional; only ``mint`` is
expected for identification):

  * ``fusion_decision``: a fusion decision string, or a
    ``fusion`` / ``fusion_record`` dict carrying ``decision``.
  * ``conviction``: a number (conviction score), or a dict with
    ``score`` (number) or ``tier`` (STRONG / STANDARD / WEAK /
    SKIP / BLOCK).
  * ``feasibility``: a 0 to 1 number, or an ``execution`` dict
    with ``feasibility`` / ``score`` (number) or ``feasible``
    (bool).

Pure and stdlib only. Never raises on well formed input; a
candidate that is not a dict raises ValueError, fail closed at
the call site rather than silently ranked.
"""

from __future__ import annotations

from functools import cmp_to_key

# Fusion entry strength: QUALIFIED is the strongest entry
# verdict. This is the inverse of the fusion cap severity order
# (BLOCK strongest cap), because here strength means evidence
# FOR entry, not restriction against it.
FUSION_ENTRY_STRENGTH = {
    "QUALIFIED": 4,
    "WATCH": 3,
    "REVIEW": 2,
    "SKIP": 1,
    "BLOCK": 0,
}

CONVICTION_TIER_RANK = {
    "STRONG": 3,
    "STANDARD": 2,
    "WEAK": 1,
    "SKIP": 0,
    "BLOCK": -1,
}


def _num(value):
    try:
        if isinstance(value, bool):
            return None
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out or out in (float("inf"), float("-inf")):
        return None
    return out


def fusion_strength(candidate):
    """Entry strength of the candidate fusion verdict, or None.

    Unknown verdict strings are None (absent), never a guessed
    rank. A missing verdict is None too.
    """
    if not isinstance(candidate, dict):
        return None
    decision = candidate.get("fusion_decision")
    if decision is None:
        for key in ("fusion", "fusion_record"):
            rec = candidate.get(key)
            if isinstance(rec, dict):
                decision = rec.get("decision")
                break
    if not isinstance(decision, str):
        return None
    return FUSION_ENTRY_STRENGTH.get(decision.strip().upper())


def conviction_value(candidate):
    """Conviction as a number, or None.

    Prefers the conviction score; falls back to the tier rank
    when only a tier is carried. A BLOCK tier scores below SKIP:
    it is evidence against entry, not a neutral absence.
    """
    if not isinstance(candidate, dict):
        return None
    raw = candidate.get("conviction")
    if isinstance(raw, dict):
        score = _num(raw.get("score"))
        if score is not None:
            return score
        tier = raw.get("tier")
        if isinstance(tier, str):
            return CONVICTION_TIER_RANK.get(tier.strip().upper())
        return None
    score = _num(raw)
    if score is not None:
        return score
    if isinstance(raw, str):
        return CONVICTION_TIER_RANK.get(raw.strip().upper())
    return None


def feasibility_value(candidate):
    """Execution feasibility as a 0 to 1 number, or None.

    Accepts a bare number, an execution dict with a feasibility
    or score number, or a feasible boolean (True is 1, False is
    0). Values outside 0 to 1 are clamped, never rejected: a
    feasibility estimate that overshoots its range is still an
    ordering, and clamping keeps the axis total.
    """
    if not isinstance(candidate, dict):
        return None
    raw = candidate.get("feasibility")
    if raw is None:
        execd = candidate.get("execution")
        if isinstance(execd, dict):
            raw = execd.get("feasibility")
            if raw is None:
                raw = execd.get("score")
            if raw is None and isinstance(
                    execd.get("feasible"), bool):
                return 1.0 if execd["feasible"] else 0.0
    value = _num(raw)
    if value is None:
        return None
    return max(0.0, min(1.0, value))


def ranking_key(candidate):
    """(fusion strength, conviction, feasibility) with None for
    any absent input. For display and logging; the ordering
    itself lives in ``_compare`` so absent inputs tie instead
    of sorting as a value.
    """
    return (fusion_strength(candidate),
            conviction_value(candidate),
            feasibility_value(candidate))


def _compare(left, right):
    """Pairwise order: fusion, then conviction, then feasibility,
    then arrival order. An axis where either side lacks a value
    is a tie on that axis. ``left`` / ``right`` are (index,
    candidate) pairs; the index is the arrival order.
    """
    lkey = ranking_key(left[1])
    rkey = ranking_key(right[1])
    for lv, rv in zip(lkey, rkey):
        if lv is None or rv is None:
            continue
        if lv != rv:
            return -1 if lv > rv else 1
    if left[0] != right[0]:
        return -1 if left[0] < right[0] else 1
    return 0


def rank_entry_candidates(candidates):
    """Order simultaneously qualifying candidates, best first.

    Returns a new list of the same candidate dicts, sorted by
    fusion verdict strength, then conviction, then execution
    feasibility, with arrival order breaking every tie (first to
    debit). The input list is never mutated. Raises ValueError
    when ``candidates`` is not a list/tuple of dicts.
    """
    if not isinstance(candidates, (list, tuple)):
        raise ValueError("candidates must be a list of dicts")
    indexed = []
    for idx, cand in enumerate(candidates):
        if not isinstance(cand, dict):
            raise ValueError(
                "candidate at index %d is not a dict" % idx)
        indexed.append((idx, cand))
    indexed.sort(key=cmp_to_key(_compare))
    return [cand for _idx, cand in indexed]
