"""Portfolio view (Phase 3 Wave 2 Batch 9, item 1, section 15).

One read model of the portfolio, computed from the existing
shared paper account ledger plus marks. Served by the Telegram
/positions command and the status dashboard. Read only by
construction: this module never trades, never gates, never
reorders anything, and never writes the ledger. The only write
it can cause is the one paper_account.snapshot() itself performs
(day start and peak equity baselines, captured only from
trustworthy marks); the view never invents a mark, a price, or
a position.

Contents per view:

  * exposure by lane, by mint, and by deployer, where the
    deployer is knowable from existing durable records. The
    paper account ledger itself records no deployer, so a
    position carries one only when the caller supplies lane
    position detail (the grad lane ledger records it). Positions
    without a deployer are totalled under an explicit unknown
    bucket, never silently assigned.
  * reserved capital: open holds on the shared account (cash
    reserved at seal time, still ours but unspendable until the
    execution resolves), plus retained pending SOL settlement
    basis reported separately as not spendable.
  * marked equity, conservative marked equity, and unrealized
    P and L, exactly as the snapshot reports them: present only
    when every open position has a valid fresh mark, else None
    with the snapshot marks_status naming the failure. A stale
    or missing mark is reported unavailable, never replaced
    with book value.
  * per position exit urgency, from the Batch 8 urgency signals:
    a deterioration signal stamped on the lane position
    (exit_signal kinds ``limit`` / ``liquidity_quote`` /
    ``fusion_exit``) and the latest exit side fusion
    deterioration verdict for the mint from the fusion journal.
    Urgency is a reported level only. It does not order exits:
    exit priority ordering of poll_exits is a later batch.

Urgency levels:

  * ``critical``: a liquidity quote signal (the exit path itself
    cannot price the position) or a fusion BLOCK verdict.
  * ``elevated``: a limit model or fusion exit signal, or any
    other fusion deterioration verdict.
  * ``none``: the sources were consulted and no signal exists.
  * ``unknown``: no source could be consulted at all (no lane
    detail and no readable fusion journal home).

Marks are supplied by the caller (account_marks.collect_marks
in the Telegram handler; the status dashboard passes none and
therefore reports marked fields unavailable). This module never
calls a price source itself, so it stays usable offline and in
tests.
"""

from __future__ import annotations

import json
import os
import sys
import time

UNKNOWN_DEPLOYER = "unknown (no deployer recorded)"

URGENCY_CRITICAL = "critical"
URGENCY_ELEVATED = "elevated"
URGENCY_NONE = "none"
URGENCY_UNKNOWN = "unknown"


def _detail_for(details, lane, mint, pos_id):
    """Lane position detail for one snapshot position, or None.

    ``details`` is keyed by pos_id, by (lane, mint), or by mint,
    in that order. Any key shape may be absent; a miss is None,
    never a guess.
    """
    if not isinstance(details, dict):
        return None
    for key in (pos_id, (lane, mint), mint):
        try:
            hit = details.get(key)
        except Exception:
            hit = None
        if isinstance(hit, dict):
            return hit
    return None


def _deployer_of(detail):
    if not isinstance(detail, dict):
        return None
    dep = detail.get("deployer")
    if isinstance(dep, str) and dep:
        return dep
    return None


def _fusion_signal(mint, home, fusion_signal_fn):
    """Latest exit side fusion deterioration signal for a mint.

    ``fusion_signal_fn(mint, home)`` is injectable for tests; the
    default is the Batch 8 journal reader, which is read only and
    never creates a journal file. Any failure yields None.
    """
    try:
        if fusion_signal_fn is not None:
            return fusion_signal_fn(mint, home)
        fxs = sys.modules.get(
            "daemon.launch_scanner.fusion_exit_shadow") \
            or sys.modules.get("fusion_exit_shadow")
        if fxs is None:
            try:
                from daemon.launch_scanner import fusion_exit_shadow \
                    as fxs
            except Exception:
                import fusion_exit_shadow as fxs  # type: ignore
        return fxs.latest_deterioration_signal(mint, home=home)
    except Exception:
        return None


def _urgency(detail, fusion_sig, consulted):
    """(level, info dict) for one position.

    Stamped lane signals and fusion deterioration are combined by
    worst level. ``consulted`` names the sources actually read, so
    a reader can tell ``none`` (checked, nothing found) from
    ``unknown`` (nothing could be checked).
    """
    stamped = None
    if isinstance(detail, dict):
        raw = detail.get("exit_signal")
        if isinstance(raw, dict):
            stamped = raw
    level = URGENCY_NONE
    kind = None
    signal_ts = None
    fusion_decision = None
    if isinstance(stamped, dict):
        kind = str(stamped.get("kind") or "unknown")
        try:
            signal_ts = float(stamped["signal_ts"]) \
                if stamped.get("signal_ts") is not None else None
        except (TypeError, ValueError):
            signal_ts = None
        if kind == "liquidity_quote":
            level = URGENCY_CRITICAL
        elif kind in ("limit", "fusion_exit"):
            level = URGENCY_ELEVATED
        else:
            level = URGENCY_ELEVATED
    if isinstance(fusion_sig, dict):
        fusion_decision = fusion_sig.get("decision")
        if fusion_decision == "BLOCK":
            level = URGENCY_CRITICAL
        elif level != URGENCY_CRITICAL:
            level = URGENCY_ELEVATED
        if signal_ts is None:
            try:
                signal_ts = float(fusion_sig["signal_ts"]) \
                    if fusion_sig.get("signal_ts") is not None \
                    else None
            except (TypeError, ValueError):
                signal_ts = None
        if kind is None:
            kind = "fusion_exit"
    if not consulted and level == URGENCY_NONE:
        level = URGENCY_UNKNOWN
    return level, {
        "level": level,
        "signal_kind": kind,
        "signal_ts": signal_ts,
        "fusion_decision": fusion_decision,
        "sources": list(consulted),
    }


def lane_details_from_home(home, lanes):
    """Lane position detail from lane ledger files, read only.

    For each lane name, reads ``<home>/<lane>_ledger.json`` and
    returns ``{(lane, mint): position dict}`` for its open
    positions. A lane position dict is where the deployer and the
    stamped exit signal live (the shared paper account ledger
    records neither). Missing, corrupt, or torn files simply
    contribute nothing: this is a reporting read, taken without
    the lane lock, so a concurrent lane write can only cost a
    detail, never corrupt a report. Never raises.
    """
    out = {}
    if not home:
        return out
    for lane in lanes or []:
        if not isinstance(lane, str) or not lane:
            continue
        path = os.path.join(home, "%s_ledger.json" % lane)
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        positions = data.get("positions") \
            if isinstance(data, dict) else None
        if not isinstance(positions, dict):
            continue
        for mint, pos in positions.items():
            if isinstance(mint, str) and mint \
                    and isinstance(pos, dict):
                out[(lane, mint)] = pos
    return out


def _snapshot(marks):
    """The shared account snapshot, or None when unreadable."""
    try:
        pa = sys.modules.get("paper_account") \
            or sys.modules.get("daemon.launch_scanner.paper_account")
        if pa is None:
            try:
                from daemon.launch_scanner import paper_account as pa
            except Exception:
                import paper_account as pa  # type: ignore
        return pa.snapshot(marks=marks)
    except Exception:
        return None


def build_portfolio_view(snapshot=None, marks=None, home=None,
                         details=None, now=None,
                         fusion_signal_fn=None, check_fusion=True):
    """Build the portfolio view dict.

    ``snapshot`` is a paper_account.snapshot() dict; when omitted
    one is read with ``marks``. ``details`` is optional lane
    position detail keyed by pos_id, (lane, mint), or mint, used
    only for deployer and stamped exit signals. ``home`` is the
    operator home for the fusion journal read; when omitted the
    environment home is used, and when no home is known the fusion
    source is simply not consulted. ``check_fusion`` False skips
    the fusion journal entirely (the stdlib-only status dashboard
    cannot import the fusion reader); the view then records
    ``fusion_checked`` False and urgency reflects lane stamped
    signals only, stated in the per-position sources. Never
    raises: an unreadable ledger yields
    ``{"available": False, "reason": ...}``.
    """
    now = time.time() if now is None else now
    try:
        snap = snapshot if snapshot is not None else _snapshot(marks)
    except Exception:
        snap = None
    if not isinstance(snap, dict):
        return {"available": False, "asof_ts": now,
                "reason": "shared paper account ledger unreadable"}
    home = home or os.environ.get("FOREX_AGENT_HOME") or None
    fusion_checked = bool(check_fusion and home is not None)
    consulted = []
    if details is not None:
        consulted.append("lane_positions")
    if fusion_checked:
        consulted.append("fusion_journal")

    exposure_by_lane = {}
    exposure_by_mint = {}
    exposure_by_deployer = {}
    positions = []
    open_count = 0
    for lane, st in sorted((snap.get("lanes") or {}).items()):
        if not isinstance(st, dict):
            continue
        lane_basis = 0.0
        for p in st.get("positions") or []:
            if not isinstance(p, dict):
                continue
            open_count += 1
            mint = p.get("mint")
            basis = p.get("basis")
            try:
                basis = float(basis) if basis is not None else 0.0
            except (TypeError, ValueError):
                basis = 0.0
            pos_id = p.get("pos_id")
            lane_basis += basis
            if isinstance(mint, str) and mint:
                exposure_by_mint[mint] = round(
                    exposure_by_mint.get(mint, 0.0) + basis, 6)
            detail = _detail_for(details, lane, mint, pos_id)
            dep = _deployer_of(detail)
            dep_key = dep if dep else UNKNOWN_DEPLOYER
            exposure_by_deployer[dep_key] = round(
                exposure_by_deployer.get(dep_key, 0.0) + basis, 6)
            mark_value = None
            if isinstance(marks, dict):
                mark_key = p.get("mark_key") or mint
                entry = (marks.get(lane) or {}).get(mark_key)
                if isinstance(entry, dict):
                    try:
                        mark_value = float(entry.get("value"))
                    except (TypeError, ValueError):
                        mark_value = None
            fusion_sig = None
            if fusion_checked and isinstance(mint, str) and mint:
                fusion_sig = _fusion_signal(mint, home,
                                            fusion_signal_fn)
            level, urg = _urgency(detail, fusion_sig, consulted)
            positions.append({
                "lane": lane,
                "mint": mint,
                "pos_id": pos_id,
                "qty": p.get("qty"),
                "basis": round(basis, 6),
                "mark_value": mark_value,
                "deployer": dep,
                "exit_urgency": urg,
            })
        exposure_by_lane[lane] = round(lane_basis, 6)

    holds = snap.get("holds") or {}
    held = []
    if isinstance(holds, dict):
        for op_id, h in sorted(holds.items()):
            if not isinstance(h, dict):
                continue
            try:
                amount = float(h.get("amount") or 0.0)
            except (TypeError, ValueError):
                amount = 0.0
            held.append({"op_id": op_id, "amount": round(amount, 6),
                         "lane": h.get("lane")})
    try:
        held_cash = float(snap.get("held_cash") or 0.0)
    except (TypeError, ValueError):
        held_cash = round(sum(h["amount"] for h in held), 6)

    return {
        "available": True,
        "asof_ts": now,
        "fusion_checked": fusion_checked,
        "open_positions": open_count,
        "exposure_by_lane": exposure_by_lane,
        "exposure_by_mint": exposure_by_mint,
        "exposure_by_deployer": exposure_by_deployer,
        "reserved_capital": {
            "held_cash": round(held_cash, 6),
            "holds": held,
        },
        "pending_sol_basis": snap.get("pending_sol_basis"),
        "pending_sol_count": len(snap.get("pending_sol") or []),
        "cash": snap.get("cash"),
        "cash_spendable": snap.get("cash_spendable"),
        "cash_estimated": snap.get("cash_estimated"),
        "cost_exposure": snap.get("cost_exposure"),
        "book_value": snap.get("book_value"),
        "start_balance": snap.get("start_balance"),
        "realized_pnl": snap.get("realized_pnl"),
        "day_realized_pnl": snap.get("day_realized_pnl"),
        "marks_status": snap.get("marks_status"),
        "marked_equity": snap.get("marked_equity"),
        "marked_equity_conservative":
            snap.get("marked_equity_conservative"),
        "unrealized_pnl": snap.get("unrealized_pnl"),
        "degraded": snap.get("degraded"),
        "positions": positions,
    }


def format_lines(view):
    """Human lines for /positions. Never raises."""
    try:
        if not isinstance(view, dict) or not view.get("available"):
            return ["Portfolio view unavailable: %s"
                    % ((view or {}).get("reason")
                       or "no portfolio data")]
        lines = ["Portfolio (SIMULATED, shared paper account):",
                 "Open positions: %d" % view.get("open_positions", 0),
                 "Cash: %s (spendable %s)"
                 % (_money(view.get("cash")),
                    _money(view.get("cash_spendable"))),
                 "Reserved capital (holds): %s"
                 % _money((view.get("reserved_capital") or {}).get(
                     "held_cash")),
                 "Pending SOL settlements: %d, retained basis %s "
                 "(not spendable)"
                 % (view.get("pending_sol_count") or 0,
                    _money(view.get("pending_sol_basis"))),
                 "Cost exposure: %s" % _money(view.get("cost_exposure")),
                 "Book value: %s" % _money(view.get("book_value")),
                 "Realized P/L: %s" % _money(view.get("realized_pnl"))]
        if view.get("marks_status") == "ok":
            lines.append("Marked equity: %s (conservative %s)"
                         % (_money(view.get("marked_equity")),
                            _money(view.get(
                                "marked_equity_conservative"))))
            lines.append("Unrealized P/L: %s"
                         % _money(view.get("unrealized_pnl")))
        else:
            lines.append("Marked equity: unavailable (%s)"
                         % (view.get("marks_status") or "no marks"))
        if view.get("degraded"):
            lines.append("Ledger degraded: %s" % view["degraded"])
        by_lane = view.get("exposure_by_lane") or {}
        if by_lane:
            lines.append("Exposure by lane: %s" % ", ".join(
                "%s %s" % (lane, _money(v))
                for lane, v in sorted(by_lane.items())))
        by_mint = view.get("exposure_by_mint") or {}
        if by_mint:
            lines.append("Exposure by mint: %s" % ", ".join(
                "%s %s" % (str(m)[:12], _money(v))
                for m, v in sorted(by_mint.items())))
        by_dep = view.get("exposure_by_deployer") or {}
        if by_dep:
            lines.append("Exposure by deployer: %s" % ", ".join(
                "%s %s" % (str(d)[:12], _money(v))
                for d, v in sorted(by_dep.items())))
        for p in view.get("positions") or []:
            urg = (p or {}).get("exit_urgency") or {}
            lines.append("  %s %s qty %s basis %s mark %s "
                         "deployer %s exit urgency %s"
                         % (p.get("pos_id") or "?",
                            str(p.get("mint") or "")[:12],
                            p.get("qty"),
                            _money(p.get("basis")),
                            _money(p.get("mark_value"))
                            if p.get("mark_value") is not None
                            else "no mark",
                            (str(p.get("deployer"))[:12]
                             if p.get("deployer") else "unknown"),
                            urg.get("level") or "unknown"))
        return lines
    except Exception:
        return ["Portfolio view unavailable: format failed"]


def _money(value):
    try:
        if value is None:
            return "n/a"
        return "$%.2f" % float(value)
    except (TypeError, ValueError):
        return "n/a"
