"""Read-only status dashboard for the AGT deployment.

Phase 13 (AGT packaging skeleton). A small stdlib-only HTTP server
that serves verified live state on the deployment port (AGT publishes
the port over the tunnel; the AGT supervisor health-checks it with a
TCP connect).

Rules:
  * READ-ONLY. GET only; any other method gets 405. No endpoint can
    trade, halt, resume, or change state. No auth of its own — the
    bind is 127.0.0.1 and AGT's tunnel is the access control; do not
    bind 0.0.0.0.
  * Every field is read from a verified live state file on each
    request (no caching, no invented values). Each section reports
    its source file and one of three statuses:
      ok            — read and parsed from live state.
      unavailable   — the source exists by design but is missing or
                      unreadable right now (file absent, corrupt, DB
                      locked); the reason is stated, the field is
                      empty, never estimated.
      unimplemented — no source exists for this field yet (skeleton
                      gap, listed for the finalize pass); the reason
                      is stated, the field is empty, never faked.
  * Paper only. Mainnet is disabled; the dashboard says so.
  * No credential material is ever read or served. State files that
    could contain secrets are never opened (helius/, telegram/,
    secrets.env are not dashboard sources).
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

try:
    import voided_closes as _VOID
except ImportError:  # pragma: no cover - AGT dir is always on the path
    _VOID = None

LAGOS = timezone(timedelta(hours=1))  # Africa/Lagos: UTC+1, no DST
DEFAULT_PORT = int(os.environ.get("AGT_STATUS_PORT", "8765"))
PAPER_STAKE_USD = 25.0  # standing paper stake per position (grad lanes)

# Durable dashboard snapshot (Batch 7, Item 2): the last known good
# collect_status, written atomically under the operator home. The
# server process writes it on a background thread (see
# snapshot_loop); request handlers NEVER write it, so GET stays
# read only. A restart reads the previous snapshot back through
# read_status_history instead of blanking history.
STATUS_SNAPSHOT_FILE = "status_snapshot.json"
STATUS_SNAPSHOT_INTERVAL_S = 60.0
STATUS_SNAPSHOT_STALE_S = 3600.0
# Router health is stale after this age (same default as
# provider_health.read_durable_statuses): the file is last known,
# not current.
ROUTER_HEALTH_STALE_S = 900.0

_PROVIDER_HEALTH_MODULE = None
_PROVIDER_HEALTH_TRIED = False

_PORTFOLIO_VIEW_MODULE = None
_PORTFOLIO_VIEW_TRIED = False
_PAPER_ACCOUNT_MODULES = {}


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))


def _load_portfolio_view_module():
    """Load daemon.launch_scanner.portfolio_view by file path,
    without importing the daemon package (its __init__ chain is
    the scanner monolith and must not be a dashboard dependency).
    The view module itself imports only stdlib at load time; its
    daemon imports are lazy and only run when a snapshot is read
    without one supplied, which read_portfolio never does.
    Returns the module, or None when it cannot be loaded.
    """
    global _PORTFOLIO_VIEW_MODULE, _PORTFOLIO_VIEW_TRIED
    if _PORTFOLIO_VIEW_TRIED:
        return _PORTFOLIO_VIEW_MODULE
    _PORTFOLIO_VIEW_TRIED = True
    path = os.path.join(
        _repo_root(), "daemon", "launch_scanner",
        "portfolio_view.py")
    try:
        spec = importlib.util.spec_from_file_location(
            "_agt_portfolio_view", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _PORTFOLIO_VIEW_MODULE = module
    except Exception:
        _PORTFOLIO_VIEW_MODULE = None
    return _PORTFOLIO_VIEW_MODULE


def _load_paper_account_module(home):
    """Load daemon.launch_scanner.paper_account by file path for
    one operator home (cached per home). The module is stdlib
    only, so a by-file load is safe; its module-level HOME is
    resolved from the environment at exec time, so the env is
    set to ``home`` for the exec and restored after. The account
    lock is an flock on the lock file, so separate per-home
    module instances still exclude each other correctly.
    Returns the module, or None when it cannot be loaded.
    """
    if home in _PAPER_ACCOUNT_MODULES:
        return _PAPER_ACCOUNT_MODULES[home]
    path = os.path.join(
        _repo_root(), "daemon", "launch_scanner",
        "paper_account.py")
    prev = os.environ.get("FOREX_AGENT_HOME")
    try:
        os.environ["FOREX_AGENT_HOME"] = home
        spec = importlib.util.spec_from_file_location(
            "_agt_paper_account_%d" % abs(hash(home)), path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _PAPER_ACCOUNT_MODULES[home] = module
        return module
    except Exception:
        _PAPER_ACCOUNT_MODULES[home] = None
        return None
    finally:
        if prev is None:
            os.environ.pop("FOREX_AGENT_HOME", None)
        else:
            os.environ["FOREX_AGENT_HOME"] = prev


def _load_provider_health_module():
    """Load daemon.intelligence.acquisition.provider_health by file
    path, without importing the daemon package (its __init__ chain
    is not needed here and must not be a dashboard dependency).
    Returns the module, or None when it cannot be loaded; the
    caller reports that as unavailable, never as ok."""
    global _PROVIDER_HEALTH_MODULE, _PROVIDER_HEALTH_TRIED
    if _PROVIDER_HEALTH_TRIED:
        return _PROVIDER_HEALTH_MODULE
    _PROVIDER_HEALTH_TRIED = True
    repo = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    path = os.path.join(
        repo, "daemon", "intelligence", "acquisition",
        "provider_health.py")
    try:
        spec = importlib.util.spec_from_file_location(
            "_agt_provider_health", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _PROVIDER_HEALTH_MODULE = module
    except Exception:
        _PROVIDER_HEALTH_MODULE = None
    return _PROVIDER_HEALTH_MODULE

LANES = ("grad_select", "grad_raw", "tranche", "tranche_protect",
         "momentum")
LIVE10_LANES = ("grad_select", "tranche", "tranche_protect", "grad_raw")
SIGNAL_EVENTS = ("launch.detected", "degen.warning",
                 "launch.early_digest", "launch.lowcap_runner",
                 "momentum.alert", "launch.second_wave",
                 "launch.milestone")


def home_dir():
    return os.environ.get("FOREX_AGENT_HOME") or os.path.join(
        os.path.expanduser("~"), ".forex-agent")


def _read_json(path):
    """(data, error). error None on success."""
    try:
        with open(path) as fh:
            return json.load(fh), None
    except FileNotFoundError:
        return None, "file absent: %s" % path
    except (OSError, ValueError) as exc:
        return None, "unreadable %s: %s" % (path, exc)


def _section(status, source, data=None, reason=None):
    out = {"status": status, "source": source}
    if reason:
        out["reason"] = reason
    if data is not None:
        out["data"] = data
    return out


def _lagos_midnight_epoch(now=None):
    now = now or datetime.now(LAGOS)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.timestamp()


# ---------------------------------------------------------------------------
# State readers — one per dashboard section. Each returns a section dict.
# ---------------------------------------------------------------------------

def read_supervisor(home):
    path = os.path.join(home, "supervisor_state.json")
    data, err = _read_json(path)
    if err:
        return _section("unavailable", path, reason=err)
    daemons = {}
    for name, d in (data.get("daemons") or {}).items():
        daemons[name] = {"state": d.get("state"), "pid": d.get("pid"),
                         "owned": d.get("owned"),
                         "restarts": d.get("restarts"),
                         "uptime_s": d.get("uptime_s")}
    return _section("ok", path, {
        "supervisor_pid": data.get("pid"),
        "state_ts": data.get("ts"),
        "state_age_s": round(time.time() - (data.get("ts") or 0), 1)
        if data.get("ts") else None,
        "daemons": daemons,
        "running": sum(1 for d in daemons.values()
                       if d["state"] in ("running", "adopted")),
        "total": len(daemons)})


def read_heartbeat(home):
    path = os.path.join(home, "run", "heartbeat.json")
    data, err = _read_json(path)
    if err:
        return _section("unavailable", path, reason=err)
    beats = data.get("beats") or {}
    newest = max((b.get("ts") or 0 for b in beats.values()), default=0)
    return _section("ok", path, {
        "checked_at": data.get("checked_at"),
        "actions": data.get("actions"),
        "daemons": data.get("daemons"),
        "beats_tracked": len(beats),
        "newest_beat_age_s": round(time.time() - newest, 1)
        if newest else None})


def _lane_ledger(home, lane):
    path = os.path.join(home, "%s_ledger.json" % lane)
    return path, _read_json(path)


def _void_index():
    """(index, entries, error) for the void list. A load error is
    returned, never swallowed: a silently dropped void list would
    re-inflate the totals."""
    if _VOID is None:
        return {}, [], "voided_closes module unavailable"
    entries, err = _VOID.load_voided()
    return _VOID.void_index(entries), entries, err


def read_balances(home):
    path = os.path.join(home, "live10_demo_ledger.json")
    data, err = _read_json(path)
    if err:
        return _section("unavailable", path, reason=err)
    index, entries, void_err = _void_index()
    # A funded void is subtracted ONLY when the voided close is
    # actually present in that lane's stored closes (see
    # voided_closes.funded_void_for_lane): the void list is global,
    # but a home whose ledgers never held the phantom must not be
    # adjusted for it. Lanes whose ledger cannot be read get no
    # adjustment, and the unmatched voids are listed.
    lane_closes = {}
    for _lane in LIVE10_LANES:
        _lpath = os.path.join(home, "%s_ledger.json" % _lane)
        _ldata, _lerr = _read_json(_lpath)
        lane_closes[_lane] = (
            _ldata.get("closes") or []
            if not _lerr and isinstance(_ldata, dict) else None)
    unmatched = []
    if _VOID is not None:
        for entry in entries:
            closes = lane_closes.get(entry.get("lane"))
            if closes is None:
                unmatched.append({
                    "mint": entry.get("mint"),
                    "lane": entry.get("lane"),
                    "reason": "lane ledger unreadable — no "
                              "adjustment applied"})
            elif not _VOID.entry_has_close(entry, closes):
                unmatched.append({
                    "mint": entry.get("mint"),
                    "lane": entry.get("lane"),
                    "reason": "no matching close in the lane "
                              "ledger — no adjustment applied"})
    lanes = {}
    for lane in LIVE10_LANES:
        entry = (data.get("lanes") or {}).get(lane)
        if entry is None:
            continue
        # The Live10 ledger carries balances, not per-close
        # records, so a funded phantom is removed via the void
        # entry's recorded funded amount (paper pnl x the Live10
        # scale in force at the time; 0.0 when unfunded). The raw
        # ledger value is kept alongside, labelled.
        funded_void, void_count = _VOID.funded_void_for_lane(
            entries, lane, lane_closes.get(lane)) \
            if _VOID is not None else (0.0, 0)
        balance_raw = entry.get("balance")
        net_raw = entry.get("net")
        lanes[lane] = {"start": entry.get("start"),
                       "balance": (round(balance_raw - funded_void, 4)
                                   if balance_raw is not None else None),
                       "balance_raw": balance_raw,
                       "voided_funded_usd": funded_void,
                       "voided_funded_closes": void_count,
                       "closes": (entry.get("closes") - void_count
                                  if entry.get("closes") is not None
                                  else None),
                       "closes_raw": entry.get("closes"),
                       # A funded void was counted as a funded win;
                       # an unfunded void never entered these counts
                       # (void_count is 0 for unfunded lanes).
                       "wins": (entry.get("wins") - void_count
                                if entry.get("wins") is not None
                                else None),
                       "wins_raw": entry.get("wins"),
                       "net": (round(net_raw - funded_void, 4)
                               if net_raw is not None else None),
                       "net_raw": net_raw,
                       "funded_closes": (
                           entry.get("funded_closes") - void_count
                           if entry.get("funded_closes") is not None
                           else None),
                       "funded_closes_raw": entry.get("funded_closes")}
    ceo_path = os.path.join(home, "ceo_ledger.json")
    ceo, ceo_err = _read_json(ceo_path)
    ceo_data = None
    if not ceo_err and isinstance(ceo, dict):
        ceo_data = {"bankroll": ceo.get("bankroll"),
                    "bankroll_start": ceo.get("bankroll_start"),
                    "source": ceo_path}
    raw_total = round(sum(
        (v.get("balance_raw") or 0) for v in lanes.values()), 4)
    total = round(sum(
        (v.get("balance") or 0) for v in lanes.values()), 4)
    return _section("ok", path, {
        # Headline total is void-excluded (the honest number). The
        # raw ledger total is shown alongside, labelled, so the
        # exclusion is auditable — never silently rewritten.
        "live10_total": total,
        "live10_total_raw": raw_total,
        "live10_total_basis": "void-excluded: raw Live10 ledger "
                              "total minus funded voided closes "
                              "(see voided_closes section)",
        "voided_funded_usd_total": round(raw_total - total, 4),
        "void_list_error": void_err,
        "voided_unmatched": unmatched or None,
        "live10_lanes": lanes,
        "ceo_account": ceo_data,
        "ceo_unavailable_reason": ceo_err})


def read_positions(home):
    out = {}
    missing = []
    for lane in LANES:
        path, (data, err) = _lane_ledger(home, lane)
        if err:
            missing.append("%s: %s" % (lane, err))
            continue
        positions = data.get("positions") or {}
        items = []
        for mint, pos in positions.items():
            if isinstance(pos, dict):
                items.append({"mint": mint,
                              "entry_price": pos.get("entry_price"),
                              "stake_usd": pos.get("stake_usd"),
                              "opened_ts": pos.get("opened_ts")
                              or pos.get("entry_ts"),
                              "symbol": pos.get("symbol")})
            else:
                items.append({"mint": mint, "raw": str(pos)[:200]})
        out[lane] = {"open": len(items), "positions": items}
    total_open = sum(v["open"] for v in out.values())
    # Exposure is arithmetic on real state, with its basis stated:
    # open positions x the standing $25 paper stake. Positions that
    # carry their own stake are summed exactly instead when present.
    at_risk = 0.0
    for lane, v in out.items():
        for pos in v["positions"]:
            stake = pos.get("stake_usd")
            at_risk += float(stake) if stake else PAPER_STAKE_USD
    status = "ok" if not missing else "unavailable"
    return _section(status, "per-lane <lane>_ledger.json", {
        "lanes": out,
        "total_open": total_open,
        "capital_at_risk_usd": round(at_risk, 2),
        "capital_at_risk_basis": "open positions x standing $25 paper "
                                 "stake, except positions carrying "
                                 "their own stake_usd",
        "missing_ledgers": missing or None},
        reason="; ".join(missing) if missing else None)


def read_portfolio(home):
    """Portfolio read model (Batch 9, item 1, section 15).

    The one portfolio view (exposure by lane/mint/deployer,
    reserved capital, marked equity, unrealized P/L, per-position
    exit urgency) built from the shared paper account ledger.
    Read-only: the view never trades, gates, or reorders. Marks
    are not collected here (the dashboard does no live price
    reads), so marked fields report unavailable when no marks
    were supplied, never a book-value substitute; the fusion
    journal is not consulted either (this server stays stdlib
    only), so exit urgency here reflects lane stamped signals
    only and the view says so (``fusion_checked`` False).
    """
    # Existence first, before any snapshot read: reading the
    # snapshot would CREATE a ledger on first run, and this
    # read-only dashboard must never create state.
    if not os.path.exists(os.path.join(
            home, "paper_account", "ledger.json")):
        return _section(
            "unavailable", "paper_account/ledger.json",
            reason="no demo account ledger found")
    module = _load_portfolio_view_module()
    if module is None:
        return _section(
            "unavailable", "daemon/launch_scanner/portfolio_view.py",
            reason="portfolio view module could not be loaded")
    pa_module = _load_paper_account_module(home)
    if pa_module is None:
        return _section(
            "unavailable", "paper_account/ledger.json",
            reason="paper account module could not be loaded")
    try:
        snap = pa_module.snapshot()
    except Exception as exc:
        return _section(
            "unavailable", "paper_account/ledger.json",
            reason="paper account snapshot failed: %s" % exc)
    if snap is None:
        return _section(
            "unavailable", "paper_account/ledger.json",
            reason="shared paper account ledger unreadable")
    lanes = [ln for ln in (snap.get("lanes") or {})]
    try:
        details = module.lane_details_from_home(home, lanes)
    except Exception:
        details = {}
    try:
        view = module.build_portfolio_view(
            snapshot=snap, home=home, details=details,
            check_fusion=False)
    except Exception as exc:
        return _section(
            "unavailable", "paper_account/ledger.json",
            reason="portfolio build failed: %s" % exc)
    if not view.get("available"):
        return _section(
            "unavailable", "paper_account/ledger.json",
            reason=view.get("reason") or "portfolio unavailable")
    return _section(
        "ok", "paper_account/ledger.json + <lane>_ledger.json",
        view)


def read_recent_trades(home, limit=10):
    closes = []
    voided = []
    missing = []
    index, _entries, void_err = _void_index()
    for lane in LANES:
        path, (data, err) = _lane_ledger(home, lane)
        if err:
            missing.append("%s: %s" % (lane, err))
            continue
        for c in (data.get("closes") or []):
            item = {
                "lane": lane,
                "mint": c.get("mint"), "symbol": c.get("symbol"),
                "close_ts": c.get("close_ts"),
                "pnl_usd": c.get("pnl_usd"),
                "realized_mult": c.get("realized_mult"),
                "closed_reason": c.get("closed_reason")}
            entry = _VOID.find_void(index, lane, c.get("mint"),
                                    c.get("close_ts")) \
                if _VOID is not None else None
            if entry is not None:
                item["voided"] = True
                item["void_reason"] = entry.get("reason")
                voided.append(item)
            else:
                closes.append(item)
    closes.sort(key=lambda c: c.get("close_ts") or 0, reverse=True)
    voided.sort(key=lambda c: c.get("close_ts") or 0, reverse=True)
    return _section("ok" if not missing else "unavailable",
                    "per-lane <lane>_ledger.json", {
                        "trades": closes[:limit],
                        "voided_closes": voided,
                        "void_list_error": void_err,
                        "missing_ledgers": missing or None},
                    reason="; ".join(missing) if missing else None)


def read_pnl(home):
    today_start = _lagos_midnight_epoch()
    per_lane = {}
    missing = []
    index, _entries, void_err = _void_index()
    for lane in LANES:
        path, (data, err) = _lane_ledger(home, lane)
        if err:
            missing.append("%s: %s" % (lane, err))
            continue
        closes = data.get("closes") or []
        # Voided closes are excluded from every sum/count below;
        # their PnL is reported separately, labelled, never silently
        # dropped.
        kept, voided = _VOID.filter_closes(index, lane, closes) \
            if _VOID is not None else (closes, [])
        realized = sum((c.get("pnl_usd") or 0) for c in kept)
        realized_raw = sum((c.get("pnl_usd") or 0) for c in closes)
        wins = sum(1 for c in kept if (c.get("pnl_usd") or 0) > 0)
        today = [c for c in kept
                 if (c.get("close_ts") or 0) >= today_start]
        per_lane[lane] = {
            "realized_usd_all_time": round(realized, 2),
            "realized_usd_all_time_raw": round(realized_raw, 2),
            "voided_usd": round(realized_raw - realized, 2),
            "voided_closes": len(voided),
            "closes_all_time": len(kept),
            "closes_all_time_raw": len(closes),
            "wins_all_time": wins,
            "realized_usd_today_lagos": round(
                sum((c.get("pnl_usd") or 0) for c in today), 2),
            "closes_today_lagos": len(today),
            "bankroll": data.get("bankroll"),
            "bankroll_start": data.get("bankroll_start")}
    total = round(sum(v["realized_usd_all_time"]
                      for v in per_lane.values()), 2)
    total_raw = round(sum(v["realized_usd_all_time_raw"]
                          for v in per_lane.values()), 2)
    return _section("ok" if not missing else "unavailable",
                    "per-lane <lane>_ledger.json", {
                        "per_lane": per_lane,
                        "total_realized_usd_all_time": total,
                        "total_realized_usd_all_time_raw": total_raw,
                        "voided_usd_total": round(total_raw - total, 2),
                        "void_list_error": void_err,
                        "unrealized_usd": None,
                        "missing_ledgers": missing or None},
                    reason=("unrealized PnL is unimplemented: no live "
                            "mark source exists for open paper "
                            "positions; it is reported as null, never "
                            "estimated." +
                            (" Missing ledgers: " + "; ".join(missing)
                             if missing else "")))


def read_global_halt():
    """The global human halt latch (Telegram /halt), read EXACTLY
    where the production writer and the lane enforcement read it:
    storage.store's DEFAULT_DB_PATH ($FOREX_AGENT_STORAGE else
    <repo>/storage/local.db, resolved at import time). The per-lane
    killswitch state.json alone never shows this latch, which let
    the dashboard report ok while every lane was halted
    (2026-11-23, independent validator). Mirrors the lane-side
    fail-closed rule: an unreadable existing latch counts as
    ENGAGED (a stop command we cannot read is treated as given).
    The DB is opened only when the file already exists; this
    reader never creates the production database as a side
    effect."""
    try:
        from storage.store import Store, DEFAULT_DB_PATH
    except ImportError:
        # deploy/agt/status_server.py -> repo root is THREE levels up.
        _repo = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))))
        if _repo not in sys.path:
            sys.path.insert(0, _repo)
        from storage.store import Store, DEFAULT_DB_PATH
    path = str(DEFAULT_DB_PATH)
    if not os.path.exists(path):
        return {"engaged": False, "source": None, "ts": None,
                "path": path,
                "note": "no latch database yet - no /halt ever "
                        "written"}, None
    try:
        st = Store(path)
        try:
            rec = st.get_kill_switch()
        finally:
            close = getattr(st, "close", None)
            if callable(close):
                close()
        rec["path"] = path
        return rec, None
    except Exception as exc:
        return {"engaged": True, "path": path,
                "unreadable": str(exc)[:200]}, (
            "fail-closed: latch DB exists but is unreadable; lane "
            "enforcement treats every lane as halted")


def read_killswitch(home):
    # The global /halt latch is read FIRST and reported regardless of
    # the per-lane file: a missing state.json must never hide an
    # engaged global halt (2026-11-23 fleet verification).
    gh, gh_err = read_global_halt()
    path = os.path.join(home, "killswitch", "state.json")
    data, err = _read_json(path)
    if err:
        payload = {
            "lanes": {},
            "halted_lanes": [],
            "global_halt": gh,
            "effective_halt": (
                "ALL lanes: global human halt (/halt) engaged - new "
                "entries refused everywhere, exits still settle"
                if gh.get("engaged") else None)}
        return _section("unavailable", path, payload,
                        reason="; ".join(x for x in (err, gh_err) if x))
    _index, entries, void_err = _void_index()
    lanes = {}
    for lane, v in (data.get("lanes") or {}).items():
        trades = v.get("trades") or []
        # Voided closes are excluded from the rolling window, read
        # at read time: window trades carry no mint, only (ts,
        # pnl), so the match is (lane, pnl to the cent, ts within
        # 5s of the voided close_ts) — see
        # voided_closes.find_void_by_pnl_ts. The raw window is
        # kept alongside, labelled. A phantom in the window
        # inflates the rolling net by ~$13k and would mask a
        # bleeding lane, so excluding it is a safety matter, not
        # cosmetics.
        kept = []
        voided_count = 0
        for t in trades:
            match = _VOID.find_void_by_pnl_ts(
                entries, lane, t.get("pnl"), t.get("ts")) \
                if _VOID is not None else None
            if match is None:
                kept.append(t)
            else:
                voided_count += 1
        net = sum((t.get("pnl") or 0) for t in kept)
        net_raw = sum((t.get("pnl") or 0) for t in trades)
        lanes[lane] = {
            "halted": bool(v.get("halted")),
            "halt_reason": v.get("halt_reason") or "",
            "halt_ts": v.get("halt_ts"),
            "window_trades": len(kept),
            "window_trades_raw": len(trades),
            "window_net_usd": round(net, 2),
            "window_net_usd_raw": round(net_raw, 2),
            "voided_trades": voided_count,
            "window_wins": sum(1 for t in kept
                               if (t.get("pnl") or 0) > 0)}
    events = (data.get("events") or [])[-10:]
    payload = {
        "lanes": lanes,
        "halted_lanes": [k for k, v in lanes.items()
                         if v["halted"]],
        "global_halt": gh,
        "effective_halt": (
            "ALL lanes: global human halt (/halt) engaged - new "
            "entries refused everywhere, exits still settle"
            if gh.get("engaged") else None),
        "void_list_error": void_err,
        "recent_events": events}
    if gh_err:
        return _section("unavailable", path, payload, reason=gh_err)
    return _section("ok", path, payload)


def read_risk(home):
    path = os.path.join(home, "helius_429_alert.json")
    alert, alert_err = _read_json(path)
    review = {}
    review_dir = os.path.join(home, "review_queue")
    try:
        for name in sorted(os.listdir(review_dir)):
            if not name.endswith(".jsonl"):
                continue
            lane = name.replace("_review.jsonl", "")
            with open(os.path.join(review_dir, name),
                      errors="replace") as fh:
                review[lane] = sum(1 for _ in fh)
    except OSError as exc:
        review = {"error": "review_queue unreadable: %s" % exc}
    return _section("ok", path, {
        "helius_429_alert": alert if not alert_err else None,
        "helius_429_alert_error": alert_err,
        "review_queue_counts": review})


def read_discovery(home):
    db = os.path.join(home, "storage", "local.db")
    if not os.path.exists(db):
        return _section("unavailable", db,
                        reason="database file absent: %s" % db)
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % db, uri=True,
                               timeout=5)
        try:
            since = (datetime.now(timezone.utc)
                     - timedelta(hours=24)).isoformat()
            counts = {}
            for event in SIGNAL_EVENTS:
                row = conn.execute(
                    "SELECT COUNT(*) FROM event_journal "
                    "WHERE event = ? AND ts >= ?",
                    (event, since)).fetchone()
                counts[event] = row[0] if row else 0
            latest = conn.execute(
                "SELECT event, ts FROM event_journal "
                "ORDER BY id DESC LIMIT 1").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return _section("unavailable", db,
                        reason="event_journal unreadable: %s" % exc)
    return _section("ok", db, {
        "signal_counts_last_24h": counts,
        "latest_event": {"event": latest[0], "ts": latest[1]}
        if latest else None,
        "pumpportal_stream": None},
        reason="PumpPortal stream connectivity is unimplemented: no "
               "state file records stream state (finalize pass).")


def read_provider_health(home):
    """Provider + router health from durable state (Batch 7, Item 2).

    The acquisition router writes its health counters to the
    durable file ``acquisition_provider_health.json`` under the
    operator home (provider_health.HealthMonitor.persist, called
    when a breaker trips open, a monthly quota 429 lands, or a
    WebSocket handshake outcome is recorded; the execution path
    merges its ``execution_*`` providers into the same file), and
    restores them on startup, so the counters survive a restart.
    This reader reports that file as the router section, with its
    write timestamp and age, plus a stale flag once the file is
    older than ROUTER_HEALTH_STALE_S: stale health is last known,
    never current. A missing or corrupt file reports unavailable
    with the reason, never a guessed ok. The helius pacer/guard/
    429 files are reported alongside as before, and the
    fail closed stream accounting pending markers
    (``helius_accounting_pending/``) are counted: any marker
    means a failed outcome/credit write is still unreconciled.
    """
    data = {}
    missing = []
    for name in ("helius_pacer.json", "helius_guard.json",
                 "helius_429_alert.json"):
        path = os.path.join(home, name)
        content, err = _read_json(path)
        if err:
            missing.append("%s: %s" % (name, err))
        else:
            data[name] = content
    router = None
    execution = None
    router_reason = None
    module = _load_provider_health_module()
    if module is None:
        router_reason = ("provider health module unavailable: "
                         "daemon/intelligence/acquisition/"
                         "provider_health.py could not be loaded, so "
                         "router health cannot be read")
    else:
        try:
            durable = module.read_durable_statuses(
                home, max_age_s=ROUTER_HEALTH_STALE_S)
        except Exception as exc:  # never fail the dashboard
            durable = None
            router_reason = ("durable router health unreadable: %s"
                             % exc)
        if durable is None:
            router_reason = (
                "no durable router health file yet: "
                "acquisition_provider_health.json under the operator "
                "home is written by the acquisition router "
                "(HealthMonitor.persist) when a breaker trips, a "
                "monthly quota 429 lands, or a WebSocket handshake "
                "outcome is recorded; until then router health is "
                "unknown, never assumed ok")
        else:
            providers = durable.get("providers") or {}
            router = {"providers": providers,
                      "written_ts": durable.get("ts"),
                      "age_s": durable.get("age_s"),
                      "stale": durable.get("stale")}
            execution = {name: status for name, status in
                         providers.items()
                         if name.startswith("execution_")} or None
            if durable.get("stale"):
                router_reason = (
                    "router health is stale (file age %ss, older than "
                    "%ss): last known health, not current"
                    % (durable.get("age_s"), ROUTER_HEALTH_STALE_S))
    alert = None
    alert_path = os.path.join(home, "acquisition_public_fallback_alert.json")
    alert_data, alert_err = _read_json(alert_path)
    if not alert_err:
        alert = alert_data
    pending = 0
    pending_dir = os.path.join(home, "helius_accounting_pending")
    try:
        pending = sum(1 for name in os.listdir(pending_dir)
                      if name.endswith(".pending"))
    except OSError:
        pending = 0
    payload = {"helius": data,
               "router": router,
               "execution": execution,
               "public_fallback_only_alert": alert,
               "accounting_pending_markers": pending,
               "missing_files": missing or None}
    reasons = [r for r in (router_reason,
                           "; ".join(missing) if missing else None)
               if r]
    if pending:
        reasons.append(
            "%d stream accounting pending marker(s): a failed "
            "outcome/credit write is still unreconciled; new stream "
            "workers refuse admission until it is reconciled" % pending)
    status = "ok" if (router is not None or data) else "unavailable"
    return _section(status,
                    "acquisition_provider_health.json, helius_pacer.json, "
                    "helius_guard.json, helius_429_alert.json",
                    payload,
                    reason="; ".join(reasons) if reasons else None)


def _snapshot_path(home):
    return os.path.join(home, STATUS_SNAPSHOT_FILE)


def write_status_snapshot(home, status=None):
    """Write the last known good dashboard snapshot, atomically
    (tmp + fsync + replace). Only a status whose _health is ok is
    stored: a degraded or broken collect must never overwrite the
    last good one. Returns (written, reason). This is the ONLY
    writer of the snapshot file, and it is never called from a
    request handler: the dashboard stays read only on every
    endpoint. Callers are the server background thread
    (snapshot_loop) and the --snapshot-once CLI."""
    status = status if status is not None else collect_status(home)
    if not isinstance(status, dict) or status.get("_health") != "ok":
        return False, "status health is %s, not ok: last known good " \
            "snapshot left unchanged" % (
                status.get("_health") if isinstance(status, dict)
                else "unreadable")
    checks = {name: section.get("status")
              for name, section in status.items()
              if isinstance(section, dict) and "status" in section}
    payload = {"generated_at_utc": status.get("generated_at_utc"),
               "snapshot_ts": time.time(),
               "health": "ok",
               "checks": checks}
    path = _snapshot_path(home)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        with open(tmp, "w") as fh:
            json.dump(payload, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except OSError as exc:
        return False, "snapshot write failed: %s" % exc
    return True, path


def read_status_history(home):
    """The durable last known good snapshot, for the dashboard
    section of the same name. A restart reads the previous
    snapshot back instead of blanking history. Missing or corrupt
    reports unavailable with the reason; a snapshot older than
    STATUS_SNAPSHOT_STALE_S is still reported, flagged stale, so
    the operator sees how old the last good state is."""
    path = _snapshot_path(home)
    data, err = _read_json(path)
    if err:
        return _section("unavailable", path, reason=err)
    snapshot_ts = data.get("snapshot_ts")
    try:
        age = time.time() - float(snapshot_ts)
    except (TypeError, ValueError):
        age = None
    stale = age is None or age > STATUS_SNAPSHOT_STALE_S
    return _section(
        "ok", path, {
            "snapshot_ts": snapshot_ts,
            "generated_at_utc": data.get("generated_at_utc"),
            "health": data.get("health"),
            "checks": data.get("checks"),
            "age_s": round(age, 1) if age is not None else None,
            "stale": stale},
        reason=("last known good snapshot is stale (age %ss, older "
                "than %ss)" % (round(age, 1), STATUS_SNAPSHOT_STALE_S)
                if stale else None))


def snapshot_loop(home, interval_s=STATUS_SNAPSHOT_INTERVAL_S,
                  stop=None):
    """Background snapshot writer for the server process: every
    interval_s, record the last known good status durably. Never
    raises and never touches request handling."""
    while stop is None or not stop.is_set():
        try:
            write_status_snapshot(home)
        except Exception:
            pass
        if stop is not None:
            stop.wait(interval_s)
        else:
            time.sleep(interval_s)


def read_execution_failures(home):
    sup = read_supervisor(home)
    restarts = {}
    if sup["status"] == "ok":
        restarts = {name: d.get("restarts")
                    for name, d in
                    sup["data"]["daemons"].items()
                    if (d.get("restarts") or 0) > 0}
    alert = read_risk(home)
    spike = None
    if alert["status"] == "ok":
        spike = (alert["data"] or {}).get("helius_429_alert")
    return _section("ok", "supervisor_state.json + "
                    "helius_429_alert.json", {
                        "daemon_restarts": restarts,
                        "helius_429_spike": spike,
                        "live_execution_failures": None},
                    reason="Live/mainnet execution failures are "
                           "unimplemented: paper-only, no mainnet "
                           "execution runs on this deployment.")


def read_scheduler(home):
    path = os.path.join(home, "scheduler_state.json")
    data, err = _read_json(path)
    if err:
        return _section("unavailable", path, reason=err)
    return _section("ok", path, {"jobs": data})


def read_versions(home):
    """Deployment version: written by start.sh preflight into
    $FOREX_AGENT_HOME/agt_version.json (git SHA when the checkout
    has one, else null with the reason). Strategy/model versions
    still have no registry, so those fields stay None — the
    deployment commit is the only version this section reports."""
    path = os.path.join(home, "agt_version.json")
    data, err = _read_json(path)
    if err:
        return _section(
            "unimplemented", path,
            {"commit": None, "strategies": None, "models": None},
            reason="No version file yet (start.sh writes "
                   "agt_version.json at preflight; %s). No "
                   "strategy/model version registry exists in the "
                   "repo yet; nothing is reported rather than a "
                   "guessed version." % err)
    return _section("ok", path, {
        "commit": data.get("commit"),
        "commit_source": data.get("commit_source"),
        "branch": data.get("branch"),
        "generated_at_utc": data.get("generated_at_utc"),
        "strategies": None,
        "models": None},
        reason="Strategy/model versions are unimplemented: no "
               "version registry exists in the repo yet; the "
               "deployment commit is the only version reported.")


def read_voided_closes(home=None):
    """The void list itself, as a dashboard section: which closes
    are excluded from the totals, and why. `home` is unused (the
    list is checked in with the deploy, not state) but kept for
    the uniform reader signature."""
    entries, err = _VOID.load_voided() if _VOID is not None \
        else ([], "voided_closes module unavailable")
    if err:
        return _section("unavailable",
                        _VOID.DEFAULT_VOID_FILE if _VOID is not None
                        else "voided_closes.json",
                        reason=err)
    return _section("ok",
                    _VOID.DEFAULT_VOID_FILE, {
                        "count": len(entries),
                        "voided": [{
                            "mint": e.get("mint"),
                            "lane": e.get("lane"),
                            "close_ts": e.get("close_ts"),
                            "paper_pnl_usd": e.get("paper_pnl_usd"),
                            "funded": e.get("funded"),
                            "funded_pnl_usd": e.get("funded_pnl_usd"),
                            "reason": e.get("reason"),
                            "voided_at": e.get("voided_at"),
                        } for e in entries]})


def collect_status(home=None):
    home = home or home_dir()
    sup = read_supervisor(home)
    hb = read_heartbeat(home)
    ok = sup["status"] == "ok" and hb["status"] == "ok"
    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "deployment": {
            "repo": "https://github.com/olamoreA/meme-project",
            "branch": "main",
            "mode": "paper",
            "mainnet_enabled": False,
        },
        "bot_status": sup,
        "heartbeat": hb,
        "balances": read_balances(home),
        "open_positions": read_positions(home),
        "portfolio": read_portfolio(home),
        "recent_trades": read_recent_trades(home),
        "pnl": read_pnl(home),
        "killswitch": read_killswitch(home),
        "risk": read_risk(home),
        "discovery": read_discovery(home),
        "provider_health": read_provider_health(home),
        "status_history": read_status_history(home),
        "execution_failures": read_execution_failures(home),
        "scheduler": read_scheduler(home),
        "versions": read_versions(home),
        "voided_closes": read_voided_closes(home),
        "_health": "ok" if ok else "degraded",
    }


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------

def _html(status):
    def row(name, sec):
        st = sec.get("status", "?")
        extra = ""
        if name == "balances" and sec.get("data"):
            extra = " — Live10 total $%s (raw ledger $%s, void-excluded)" % (
                sec["data"].get("live10_total"),
                sec["data"].get("live10_total_raw"))
        if name == "voided_closes" and sec.get("data"):
            extra = " — %s voided close(s) excluded from totals" % (
                sec["data"].get("count"))
        if name == "killswitch" and sec.get("data"):
            halted = sec["data"].get("halted_lanes") or []
            extra = " — halted: %s" % (", ".join(halted) or "none")
            gh = sec["data"].get("global_halt") or {}
            if gh.get("engaged"):
                extra += (" — GLOBAL HALT (/halt) ENGAGED: every "
                          "lane halted")
            if gh.get("unreadable"):
                extra += " — latch UNREADABLE (fail-closed = halted)"
        if name == "open_positions" and sec.get("data"):
            extra = " — %s open" % sec["data"].get("total_open")
        return ("<tr><td>%s</td><td>%s</td><td>%s%s</td></tr>"
                % (name, st, sec.get("source", ""), extra))
    rows = "".join(row(k, v) for k, v in status.items()
                   if isinstance(v, dict) and "status" in v)
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
            "<title>Paper bot — AGT status</title></head><body>"
            "<h1>Paper bot — AGT status (paper only, mainnet "
            "disabled)</h1>"
            "<p>Generated %s. Full JSON: <a href='/status'>/status</a> "
            "— <a href='/health'>/health</a></p>"
            "<table border='1'><tr><th>section</th><th>status</th>"
            "<th>source</th></tr>%s</table>"
            "<p>Sections marked unimplemented have no live source yet; "
            "they are empty on purpose, never estimated.</p>"
            "</body></html>"
            % (status.get("generated_at_utc", ""), rows))


class Handler(BaseHTTPRequestHandler):
    home = None

    def log_message(self, *args):  # keep stdout clean
        pass

    def _send(self, code, body, ctype):
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        home = self.home or home_dir()
        path = urlparse(self.path).path
        if path == "/":
            self._send(200, _html(collect_status(home)), "text/html")
        elif path == "/health":
            status = collect_status(home)
            checks = {k: v.get("status")
                      for k, v in status.items()
                      if isinstance(v, dict) and "status" in v}
            # Truthful effective state (2026-11-23): under an engaged
            # global /halt the killswitch check must not read "ok".
            ks_data = (status.get("killswitch") or {}).get("data")
            if ks_data and (ks_data.get("global_halt") or {}).get(
                    "engaged"):
                checks["killswitch"] = "halted"
            self._send(200, json.dumps(
                {"status": status["_health"], "checks": checks}),
                "application/json")
        elif path == "/status":
            self._send(200, json.dumps(collect_status(home), indent=2,
                                       default=str),
                       "application/json")
        else:
            self._send(404, json.dumps({"error": "not found"}),
                       "application/json")

    def _method_not_allowed(self):
        self._send(405, json.dumps({"error": "read-only: GET only"}),
                   "application/json")

    do_POST = _method_not_allowed
    do_PUT = _method_not_allowed
    do_DELETE = _method_not_allowed
    do_PATCH = _method_not_allowed


def make_server(home=None, port=DEFAULT_PORT, host="127.0.0.1"):
    handler = type("BoundHandler", (Handler,),
                   {"home": home or home_dir()})
    return ThreadingHTTPServer((host, port), handler)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    port = DEFAULT_PORT
    home = home_dir()
    snapshot_once = False
    i = 0
    while i < len(argv):
        if argv[i] == "--port" and i + 1 < len(argv):
            port = int(argv[i + 1])
            i += 2
        elif argv[i] == "--home" and i + 1 < len(argv):
            home = argv[i + 1]
            i += 2
        elif argv[i] == "--snapshot-once":
            snapshot_once = True
            i += 1
        else:
            print("usage: status_server.py [--port N] [--home DIR] "
                  "[--snapshot-once]")
            return 2
    if snapshot_once:
        # One durable snapshot write, then exit. The ONLY snapshot
        # write outside the server background thread; it never
        # starts the dashboard and never serves a request.
        written, reason = write_status_snapshot(home)
        if written:
            print("status snapshot written: %s" % reason)
            return 0
        print("status snapshot not written: %s" % reason)
        return 1
    server = make_server(home=home, port=port)
    print("agt status dashboard on 127.0.0.1:%d (home %s)"
          % (server.server_address[1], home), flush=True)
    # Background snapshot writer: records the last known good
    # status every 60s so a restart does not blank history. It
    # runs in the server process only; request handlers never
    # write, so every endpoint stays read only.
    stop = threading.Event()
    thread = threading.Thread(target=snapshot_loop, args=(home,),
                              kwargs={"stop": stop}, daemon=True)
    thread.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
