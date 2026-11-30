#!/usr/bin/env python3
"""Stage B demo status (read-only).

Prints the paper-account snapshot, lane ledger counts, killswitch
state, supervisor heartbeat age, last provider health-check line,
and the section 13 gate numbers so far (expectancy, profit factor,
win rate, max drawdown, worst day, trade count, days running).
Prints JSON plus one human-readable summary. Never writes, never
starts or stops anything.

Drawdown / worst-day here are computed from the realized close
series only (cumulative realized pnl from the $100 start, sampled
at each close); open positions are marked to market separately
when DexScreener answers, and the open-position MTM is reported
as its own line so the two are never mixed.
"""
import json
import math
import os
import sys
import time
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
HOME = os.environ.get("FOREX_AGENT_HOME") or \
    "/home/hatch/.forex-agent-stage-b"
RUN_DIR = os.environ.get(
    "STAGE_B_RUN_DIR") or os.path.join(REPO_ROOT, "run", "stage-b")
CONFIG_PATH = os.path.join(REPO_ROOT, "scripts", "stage_b",
                           "stage_b_config.json")
LANE_LEDGER = os.path.join(HOME, "grad_select_ledger.json")
PAPER_LEDGER = os.path.join(HOME, "paper_account", "ledger.json")
KILLSWITCH_STATE = os.path.join(HOME, "killswitch", "state.json")
HEARTBEAT = os.path.join(RUN_DIR, "heartbeat.json")
GATE_BREACH = os.path.join(RUN_DIR, "gate_breach.json")
RPC_HEALTH_LOG = "/home/hatch/workspace/agt-memecoin/logs/rpc-health.jsonl"
DEXSCREENER_URL = "https://api.dexscreener.com/tokens/v1/solana/%s"
START_BANKROLL = 100.0


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _last_line(path):
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [ln for ln in fh if ln.strip()]
        return lines[-1].strip() if lines else None
    except OSError:
        return None


def _fetch_marks(mints):
    if not mints:
        return {}
    url = DEXSCREENER_URL % ",".join(sorted(mints)[:30])
    req = urllib.request.Request(url, headers={"User-Agent": "NovaWorks/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            pairs = json.load(resp)
    except Exception:
        return None
    best = {}
    for pair in pairs or []:
        mint = (pair.get("baseToken") or {}).get("address")
        if mint not in mints:
            continue
        try:
            price = float(pair.get("priceUsd") or 0)
            liq = float((pair.get("liquidity") or {}).get("usd") or 0)
        except (TypeError, ValueError):
            continue
        if price <= 0:
            continue
        if mint not in best or liq > best[mint][1]:
            best[mint] = (price, liq)
    return {m: v[0] for m, v in best.items()}


def collect():
    now = time.time()
    config = _read_json(CONFIG_PATH) or {}
    paper = _read_json(PAPER_LEDGER)
    ledger = _read_json(LANE_LEDGER)
    ks = _read_json(KILLSWITCH_STATE)
    hb = _read_json(HEARTBEAT)
    breach = _read_json(GATE_BREACH)

    closes = (ledger or {}).get("closes") or []
    positions = (ledger or {}).get("positions") or {}
    verdict = (ledger or {}).get("verdict")
    created_ts = (ledger or {}).get("created_ts")

    pnls = [float(c.get("pnl_usd") or 0) for c in closes
            if isinstance(c, dict)]
    n = len(pnls)
    total = sum(pnls)
    expectancy = total / n if n else None
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_win = sum(wins)
    gross_loss = -sum(losses)
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (
        None if gross_win == 0 else math.inf)
    win_rate = (len(wins) / n) if n else None

    # Realized-only equity curve from the $100 start, sampled at
    # each close in ledger order, plus a UTC-day worst day.
    equity = START_BANKROLL
    peak = START_BANKROLL
    max_dd = 0.0
    worst_day = None
    by_day = {}
    for c in closes:
        if not isinstance(c, dict):
            continue
        equity += float(c.get("pnl_usd") or 0)
        peak = max(peak, equity)
        if peak > 0:
            max_dd = max(max_dd, 100.0 * (peak - equity) / peak)
        day = time.strftime("%Y-%m-%d",
                            time.gmtime(float(c.get("close_ts") or 0)))
        by_day[day] = by_day.get(day, 0.0) + float(c.get("pnl_usd") or 0)
    if by_day:
        worst_day = min(by_day.values())
        worst_day = {"day": min(by_day, key=by_day.get),
                     "realized_pnl_usd": round(worst_day, 2)}

    # Open-position mark to market (separate line, never mixed
    # into the realized curve above).
    open_mtm = None
    marks_ok = None
    open_value = 0.0
    open_cost = 0.0
    if positions:
        mints = set()
        qtys = {}
        for mint, pos in positions.items():
            try:
                qty = float(pos.get("tokens") or 0)
                entry = float(pos.get("entry_price") or 0)
            except (TypeError, ValueError):
                continue
            if qty > 0:
                mints.add(mint)
                qtys[mint] = qty
                open_cost += qty * entry
        marks = _fetch_marks(mints)
        marks_ok = marks is not None and set(marks or {}) >= mints
        if marks_ok:
            open_value = sum(qtys[m] * marks[m] for m in mints)
            open_mtm = {"open_value_usd": round(open_value, 2),
                        "open_cost_usd": round(open_cost, 2),
                        "unrealized_pnl_usd": round(open_value - open_cost, 2)}

    days_running = None
    if created_ts:
        days_running = round((now - float(created_ts)) / 86400.0, 2)

    ks_lane = ((ks or {}).get("lanes") or {}).get("grad_select") or {}
    hb_age = (now - float(hb.get("ts") or 0)) if hb else None

    rpc_last = _last_line(RPC_HEALTH_LOG)
    rpc = None
    if rpc_last:
        try:
            rpc = json.loads(rpc_last)
        except ValueError:
            rpc = {"raw": rpc_last}

    return {
        "ts": now,
        "mode": config.get("mode"),
        "funding": config.get("funding_model"),
        "paper_account": None if paper is None else {
            "cash": paper.get("cash"),
            "cash_spendable": paper.get("cash_spendable"),
            "cash_estimated": paper.get("cash_estimated"),
            "realized_pnl": paper.get("realized_pnl"),
            "day": paper.get("day"),
            "day_realized_pnl": paper.get("day_realized_pnl"),
            "start_balance": paper.get("start_balance"),
            "open_positions": len(positions),
        },
        "lane": {
            "entries": n + len(positions),
            "closes": n,
            "open": len(positions),
            "verdict": verdict,
            "created_ts": created_ts,
            "days_running": days_running,
        },
        "killswitch": {
            "lane": "grad_select",
            "halted": bool(ks_lane.get("halted")),
            "halt_reason": ks_lane.get("halt_reason", ""),
            "checks": ks_lane.get("checks", 0),
        },
        "supervisor": None if hb is None else {
            "heartbeat_age_s": round(hb_age, 1),
            "supervisor_pid": hb.get("supervisor_pid"),
            "trader_pid": hb.get("trader_pid"),
            "trader_state": hb.get("trader_state"),
            "restarts": hb.get("restarts"),
            "uptime_s": hb.get("uptime_s"),
            "gate_status": hb.get("gate_status"),
        },
        "gate_breach": breach,
        "gates_section_13_so_far": {
            "trades": n,
            "days_running": days_running,
            "expectancy_per_close_usd": (
                None if expectancy is None else round(expectancy, 4)),
            "profit_factor": profit_factor,
            "win_rate": (None if win_rate is None else round(win_rate, 4)),
            "max_drawdown_pct_realized_only": round(max_dd, 2),
            "worst_day": worst_day,
            "daily_loss_limit_usd": 3.00,
            "drawdown_limit_pct": 10.0,
            "open_mtm": open_mtm,
            "marks_ok": marks_ok,
        },
        "rpc_health_last": rpc,
    }


def main():
    status = collect()
    print(json.dumps(status, indent=2, default=str))
    g = status["gates_section_13_so_far"]
    pa = status["paper_account"]
    lane = status["lane"]
    sup = status["supervisor"]
    lines = [
        "Stage B demo: %s | trades %d (%d closes, %d open) | "
        "days running %s" % (
            status["mode"], lane["entries"], lane["closes"],
            lane["open"], g["days_running"]),
        "Paper account: %s" % (
            "not created yet" if pa is None else
            "cash $%.2f (spendable $%.2f), realized $%.2f, "
            "day realized $%.2f" % (
                pa["cash"] or 0, pa["cash_spendable"] or 0,
                pa["realized_pnl"] or 0, pa["day_realized_pnl"] or 0)),
        "Gates so far: expectancy %s, profit factor %s, win rate %s, "
        "max drawdown (realized only) %.2f%%, worst day %s" % (
            g["expectancy_per_close_usd"], g["profit_factor"],
            g["win_rate"], g["max_drawdown_pct_realized_only"],
            g["worst_day"]),
        "Supervisor: %s" % (
            "no heartbeat yet" if sup is None else
            "pid %s, trader pid %s, state %s, heartbeat %.0fs old, "
            "gate %s" % (sup["supervisor_pid"], sup["trader_pid"],
                         sup["trader_state"], sup["heartbeat_age_s"],
                         sup["gate_status"])),
        "Killswitch grad_select halted: %s | verdict: %s" % (
            status["killswitch"]["halted"], lane["verdict"]),
    ]
    if status["gate_breach"]:
        lines.append("GATE BREACH: %s" % status["gate_breach"])
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
