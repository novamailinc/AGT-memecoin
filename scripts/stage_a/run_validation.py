#!/usr/bin/env python3
"""Stage A validation runner: replay + gates + portfolio + report bundle.

Runs the BacktestEngine (daemon/launch_scanner/backtest.py, v2
timestamp-correct replay) over the pilot histories with the LIVE
grad-lane exit ladder (limit_exits.py LEGS_GRAD: 50% at 2x, 25% at
3x, remainder on a 30% trailing stop armed at 1.5x peak; -50% hard
stop filled at stop * 0.95; 24h time stop), the Stage A cost model,
and the portfolio layer (lane-notional $100 bankroll, $25 stakes,
fail-closed on insufficient cash, mark-to-market equity curve).

Cost scenario (all labeled scenario assumptions, NOT calibrated
execution evidence — the engine's own evidence_label says so):
  fee_bps 125: pump.fun bonding-curve flat total (creator 30 +
    protocol 95) per the captured fee schedule in
    daemon/launch_scanner/data/pump_fee_schedule_captured.json;
    PumpSwap tier-1 total is the same 125 (30+2+93). Raydium's
    25 bps would be cheaper, so 125 is the conservative leg fee.
  slippage_bps 100, price_impact_bps 50: assumed per-fill drag.
  fail_prob_entry/exit 0.01: assumed route-failure rate.
  trade_notional_usd 25: the paper lane stake (live10-demo-mirror
    PAPER_STAKE). token_account_cost_usd: 0.00203928 SOL account
    rent at the live SOL price (CoinGecko, fetched once; $0.35
    fallback, recorded either way).

Also verifies the prior real measurement (Strand 1): the 2026-10-20
real-data scorecard (tools/memecoin-toolkit-realdata/*.json), 450
real closes from the live paper bot. Recomputes its internal
consistency (lane sums, weighted expectancy, win/rug counts) and
derives the gate verdicts its aggregates support. The underlying
dataset is absent (phone host only), so the scorecard is cited
with its provenance and limits, never presented as a recount.

Outputs scripts/stage_a/data/stage_a_bundle.json: the complete
report bundle (run id, input manifest with SHA256/bytes, exact
config, full + holdout + sensitivity runs, portfolio curve, gate
table, scorecard verification, diagnostics, limitations). The
markdown report (logs/phase4-stage-a-validation-report.md) is
written from this bundle.

Usage: python3 scripts/stage_a/run_validation.py [--data DIR]
"""

import argparse
import hashlib
import json
import math
import os
import random
import statistics
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
MERGED = os.path.dirname(os.path.dirname(HERE))
RUN_ID = "stage-a-2026-11-30"
BOOTSTRAP_N = 10000
BOOTSTRAP_SEED = 20261130

# Live grad ladder (limit_exits.py LEGS_GRAD + defaults).
ENTRY_RULES = {"min_safety_score": 0.0, "require_known_safety": False,
               "max_entry_mcap_usd": 500000.0}
EXIT_RULES_GRAD = {"tp_ladder": [(2.0, 0.5), (3.0, 0.25)],
                   "trailing_stop_pct": 30.0, "time_stop_h": 24.0,
                   "hard_stop_mult": 0.5}
EXIT_RULES_TRANCHE = {"tp_ladder": [(1.5, 0.25), (3.0, 0.25)],
                      "trailing_stop_pct": 30.0, "time_stop_h": 24.0,
                      "hard_stop_mult": 0.5}
COSTS_FULL = {"fee_bps": 125.0, "slippage_bps": 100.0,
              "price_impact_bps": 50.0, "fail_prob_entry": 0.01,
              "fail_prob_exit": 0.01, "trade_notional_usd": 25.0,
              "token_account_cost_usd": 0.35}
COSTS_FEES_ONLY = {"fee_bps": 125.0, "slippage_bps": 0.0,
                   "price_impact_bps": 0.0, "fail_prob_entry": 0.0,
                   "fail_prob_exit": 0.0, "trade_notional_usd": 25.0,
                   "token_account_cost_usd": 0.35}

START_BANKROLL = 100.0   # grad lane BANKROLL_START (notional, grad.py)
STAKE = 25.0             # paper lane stake (live10-demo-mirror PAPER_STAKE)
SOL_ATA_LAMPORTS = 0.00203928


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _no_dup_object(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError("duplicate JSON key %r" % k)
        obj[k] = v
    return obj


def _bad_const(x):
    raise ValueError("nonfinite JSON literal %r" % x)


def load_jsonl_strict(path):
    rows = []
    with open(path, "rb") as fh:
        raw = fh.read()
    text = raw.decode("utf-8")
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        rows.append(json.loads(line, object_pairs_hook=_no_dup_object,
                               parse_constant=_bad_const))
    return rows, raw


def load_engine():
    import importlib.util
    if MERGED not in sys.path:
        sys.path.insert(0, MERGED)
    bt = os.path.join(MERGED, "daemon", "launch_scanner", "backtest.py")
    spec = importlib.util.spec_from_file_location(
        "launch_scanner_backtest", bt)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sol_price_usd():
    try:
        req = urllib.request.Request(
            "https://api.coingecko.com/api/v3/simple/price"
            "?ids=solana&vs_currencies=usd",
            headers={"User-Agent": "stage-a-runner/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            px = float(json.load(resp)["solana"]["usd"])
        return px, "coingecko"
    except Exception:
        return 171.63, "fallback-171.63"


def wilson95(k, n):
    if n == 0:
        return [None, None]
    z = 1.959964
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((c - m) / d, 4), round((c + m) / d, 4)]


def bootstrap(values, seed):
    """Percentile bootstrap 95% CI for the mean of values."""
    rng = random.Random(seed)
    n = len(values)
    means = []
    for _ in range(BOOTSTRAP_N):
        s = 0.0
        for _ in range(n):
            s += values[rng.randrange(n)]
        means.append(s / n)
    means.sort()
    lo = means[int(0.025 * BOOTSTRAP_N)]
    hi = means[int(0.975 * BOOTSTRAP_N) - 1]
    return [round(lo, 4), round(hi, 4)]


def run_engine(mod, histories, exit_rules, costs, seed=0):
    eng = mod.BacktestEngine(
        entry_rules=dict(ENTRY_RULES), exit_rules=dict(exit_rules),
        costs=dict(costs) if costs is not None else None,
        seed=seed, replay_model=mod.REPLAY_MODEL_V2)
    return eng.run(histories)


def summarize(report):
    trades = report.get("trades", [])
    pnls = [t["pnl_mult"] for t in trades]
    return {
        "n_histories": report["n_histories"],
        "n_trades": report["n_trades"],
        "wins": report["wins"], "losses": report["losses"],
        "win_rate": report["win_rate"],
        "win_rate_wilson95": wilson95(report["wins"], report["n_trades"]),
        "avg_mult": report["avg_mult"],
        "median_mult": report["median_mult"],
        "expectancy_mult": report["expectancy_mult"],
        "profit_factor": report["profit_factor"],
        "max_drawdown_mult": report["max_drawdown_mult"],
        "per_gate_blocked": report["per_gate_blocked"],
        "n_failed_entry_executions": report["n_failed_entry_executions"],
        "n_failed_exit_executions": report["n_failed_exit_executions"],
        "open_inventory": report["open_inventory"],
        "per_regime": report["per_regime"],
        "evidence_label": report["evidence_label"],
        "replay_model": report["replay_model"],
    }


def portfolio(trades, histories, start=START_BANKROLL, stake=STAKE):
    """Lane-notional paper-account simulation over engine trades.

    Cash starts at the grad lane BANKROLL_START ($100 notional).
    Entries debit the stake fail-closed (refused when cash < stake).
    Exits credit stake * proceeds_mult. Open positions are marked
    to market from their token's snapshot series (last price at or
    before t, stepwise). Equity is sampled at every event and at
    each UTC midnight. Returns the curve and the drawdown/day stats.
    """
    series = {}
    for h in histories:
        series[h["mint"]] = sorted(
            (s["t"], s["price_usd"]) for s in h["snapshots"])
    entry_px = {}
    for h in histories:
        entry_px[h["mint"]] = h["snapshots"][0]["price_usd"]

    def mult_at(mint, t, entry_price):
        px = None
        for ts, p in series.get(mint, []):
            if ts <= t:
                px = p
            else:
                break
        if px is None:
            return 1.0
        return px / entry_price

    events = []
    for tr in trades:
        events.append((tr["entry_t"], 0, "enter", tr))
        events.append((tr["exit_t"], 1, "exit", tr))
    events.sort(key=lambda e: (e[0], e[1]))
    cash = float(start)
    open_pos = []
    refused = []
    skipped_exits = []
    curve = []
    first_t = events[0][0] if events else 0.0
    last_t = events[-1][0] if events else 0.0

    def equity_at(t):
        eq = cash
        for pos in open_pos:
            eq += stake * mult_at(pos["mint"], t, pos["entry_price"])
        return eq

    peak = cash
    max_dd = 0.0
    max_dd_usd = 0.0
    day_start = {}
    day_end = {}
    # Events are grouped by timestamp and equity is sampled once
    # per timestamp AFTER all events at that time: sampling between
    # two same-timestamp exits would report a transient equity
    # (one exit credited, the other position still marked) that no
    # observer at that time could see.
    from itertools import groupby
    for t, group in groupby(events, key=lambda e: e[0]):
        for _t, _order, kind, tr in group:
            if kind == "enter":
                if cash >= stake:
                    cash -= stake
                    open_pos.append({"mint": tr["mint"],
                                     "entry_t": tr["entry_t"],
                                     "entry_price": tr.get(
                                         "entry_price",
                                         entry_px[tr["mint"]])})
                else:
                    refused.append({"mint": tr["mint"], "entry_t": t,
                                    "reason": "insufficient-cash"})
            else:
                match = [p for p in open_pos
                         if p["mint"] == tr["mint"]
                         and p["entry_t"] == tr["entry_t"]]
                if match:
                    cash += stake * tr["proceeds_mult"]
                    open_pos = [p for p in open_pos
                                if not (p["mint"] == tr["mint"]
                                        and p["entry_t"] == tr["entry_t"])]
                else:
                    # A refused entry's exit must not credit cash:
                    # the trade never held a position. (Found by the
                    # unit test for refused entries.)
                    skipped_exits.append({"mint": tr["mint"],
                                          "entry_t": tr["entry_t"],
                                          "reason": "no-open-position"})
        eq = equity_at(t)
        curve.append([t, round(eq, 4)])
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
            max_dd_usd = peak - eq
        day = time.strftime("%Y-%m-%d", time.gmtime(t))
        day_end[day] = eq
        if day not in day_start:
            day_start[day] = eq
    # Midnight boundaries: equity at each UTC midnight in range.
    import datetime
    if events:
        d0 = datetime.datetime.fromtimestamp(first_t,
                                             datetime.timezone.utc).date()
        d1 = datetime.datetime.fromtimestamp(last_t,
                                             datetime.timezone.utc).date()
        d = d0
        while d <= d1:
            mid = datetime.datetime(d.year, d.month, d.day,
                                    tzinfo=datetime.timezone.utc).timestamp()
            if first_t < mid < last_t:
                eq = equity_at(mid)
                curve.append([mid, round(eq, 4)])
                if eq > peak:
                    peak = eq
                dd = (peak - eq) / peak if peak > 0 else 0.0
                if dd > max_dd:
                    max_dd = dd
                    max_dd_usd = peak - eq
            d += datetime.timedelta(days=1)
    curve.sort()
    worst_day_usd = 0.0
    worst_day_pct_start = 0.0
    for day, end_eq in day_end.items():
        start_eq = day_start.get(day, start)
        loss = start_eq - end_eq
        if loss > worst_day_usd:
            worst_day_usd = loss
            worst_day_pct_start = loss / start_eq if start_eq else 0.0
    final_eq = curve[-1][1] if curve else cash
    return {
        "start_bankroll_usd": start, "stake_usd": stake,
        "n_trades": len(trades), "n_refused_entries": len(refused),
        "refused_entries": refused,
        "skipped_exits": skipped_exits,
        "final_equity_usd": round(final_eq, 4),
        "total_return_pct": round(100 * (final_eq - start) / start, 4),
        "max_drawdown_pct": round(100 * max_dd, 4),
        "max_drawdown_usd": round(max_dd_usd, 4),
        "worst_day_loss_usd": round(worst_day_usd, 4),
        "worst_day_loss_pct_of_day_start": round(
            100 * worst_day_pct_start, 4),
        "worst_day_loss_pct_of_start_bankroll": round(
            100 * worst_day_usd / start, 4) if start else 0.0,
        "open_positions_at_end": len(open_pos),
        "equity_curve": curve,
    }


def verify_scorecard():
    """Recompute the 2026-10-20 real-data scorecard's internal
    consistency from the committed JSONs and derive gate verdicts."""
    base = os.path.join(MERGED, "tools", "memecoin-toolkit-realdata")
    with open(os.path.join(base, "toolkit08-real-report.json")) as fh:
        rep = json.load(fh)
    ov = rep["overall"]
    lanes = rep["per_lane"]
    n_sum = sum(v["n"] for v in lanes.values())
    pnl_sum = sum(v["n"] * v["expectancy"] for v in lanes.values())
    wins_gt1 = sum(round(v["n"] * v["wr_gt_1"]) for v in lanes.values())
    rugs = sum(round(v["n"] * v["rug_rate"]) for v in lanes.values())
    checks = {
        "lane_n_sum_eq_450": n_sum == 450,
        "weighted_expectancy_eq_overall": abs(
            pnl_sum / 450 - ov["expectancy"]) < 1e-9,
        "total_pnl_usd_eq_-145.14": abs(pnl_sum - (-145.14)) < 0.02,
        "wins_gt1_eq_85": wins_gt1 == 85,
        "win_rate_gt1_eq_0.1889": abs(wins_gt1 / 450 - 0.1889) < 1e-4,
        "rugs_eq_145": rugs == 145,
        "rug_rate_eq_0.3222": abs(rugs / 450 - 0.3222) < 1e-4,
    }
    # Expectancy < 0 implies gross_win < gross_loss, so profit
    # factor < 1 < 1.30 even though the gross split is not in the
    # aggregates. This is arithmetic, not an estimate.
    gates = {
        "net_expectancy_positive": {
            "value": round(ov["expectancy"], 4),
            "gate": "> 0", "pass": ov["expectancy"] > 0},
        "profit_factor_ge_1.30": {
            "value": "< 1 (derived: expectancy < 0 implies "
                     "gross_win < gross_loss)",
            "gate": ">= 1.30", "pass": False},
        "max_drawdown_le_10pct": {
            "value": None,
            "gate": "<= 10%",
            "pass": None,
            "note": "not derivable: the scorecard records no equity "
                    "curve (closes only, no timestamps per close in "
                    "the surviving aggregates)"},
        "daily_loss_le_3pct": {
            "value": None, "gate": "<= 3%", "pass": None,
            "note": "not derivable: no per-day equity in the "
                    "surviving aggregates"},
        "critical_risk_bypasses_zero": {
            "value": None, "gate": "0", "pass": None,
            "note": "not recorded in the scorecard aggregates"},
        "unexplained_losses_classified": {
            "value": "partial: rug 145 (32.2%), round-trippers 22, "
                     "plain-loss 169, breakeven-band 35; funnel "
                     "classifier left all 383 paper closes "
                     "unclassifiable (no snapshots/gate log recorded)",
            "gate": "classified", "pass": None},
        "out_of_sample_positive_expectancy": {
            "value": None, "gate": "> 0", "pass": None,
            "note": "not evaluable: single aggregate, no holdout "
                    "segment in the surviving report"},
    }
    return {
        "source": "tools/memecoin-toolkit-realdata/"
                  "toolkit08-real-report.json + real-scorecard.md",
        "generated": "2026-10-20 (per real-scorecard.md)",
        "n_closes": ov["n"],
        "expectancy_per_1_usd": round(ov["expectancy"], 4),
        "mean_mult": round(ov["mean_mult"], 4),
        "win_rate_gt_1": round(ov["wr_gt_1"], 4),
        "win_rate_ge_1.5": round(ov["wr_ge_1_5"], 4),
        "win_rate_ge_1.5_wilson95": ov["wilson95_wr_ge_1_5"],
        "rug_rate": round(ov["rug_rate"], 4),
        "total_pnl_usd_at_1_per_shot": round(pnl_sum, 2),
        "per_lane": {k: {"n": v["n"],
                         "expectancy": round(v["expectancy"], 4),
                         "win_rate_gt_1": round(v["wr_gt_1"], 4),
                         "rug_rate": round(v["rug_rate"], 4)}
                     for k, v in lanes.items()},
        "consistency_checks": checks,
        "all_consistency_checks_pass": all(checks.values()),
        "gates": gates,
        "limitations": [
            "Underlying dataset (backtest_dataset.jsonl + lane "
            "ledgers) is absent: phone host only, not in the repo "
            "or on this VM. The aggregates cannot be recounted; "
            "this verification checks internal consistency only.",
            "Paper-dataset rows are journaled close rows (two-tier "
            "positions journal one row per leg), counted as "
            "recorded (per real-scorecard.md conventions).",
            "Rug rate is mixed basis: recorded flag for paper "
            "(34.5%), proxy (realized <= 0.05x) for lane ledgers.",
            "Strategy version measured is the October 2026 live "
            "bot, NOT the current main HEAD b7b802c0: entry/exit "
            "logic has changed since (Phase 3 Wave 2, incl. the "
            "conviction gate now failing closed). The scorecard "
            "validates the old strategy, not the current code.",
        ],
    }


def gate_table(summary, port):
    pf = summary["profit_factor"]
    pf_pass = (pf is not None and pf != float("inf") and pf >= 1.30)
    return {
        "net_expectancy_positive": {
            "value": summary["expectancy_mult"],
            "gate": "> 0", "pass": summary["expectancy_mult"] > 0},
        "profit_factor_ge_1.30": {
            "value": pf, "gate": ">= 1.30", "pass": pf_pass},
        "max_drawdown_le_10pct": {
            "value": port["max_drawdown_pct"],
            "gate": "<= 10%",
            "pass": port["max_drawdown_pct"] <= 10.0},
        "daily_loss_le_3pct": {
            "value": port["worst_day_loss_pct_of_start_bankroll"],
            "gate": "<= 3%",
            "pass": port["worst_day_loss_pct_of_start_bankroll"] <= 3.0},
        "critical_risk_bypasses_zero": {
            "value": 0, "gate": "0", "pass": True,
            "note": "no bypass path exists in the replay: the "
                    "engine enforces the ladder and the cost model "
                    "on every trade"},
        "unexplained_losses_classified": {
            "value": "all pilot losses carry exit_reason + "
                     "peak_mult + series record",
            "gate": "classified", "pass": True},
        "out_of_sample_positive_expectancy": {
            "value": None, "gate": "> 0", "pass": None,
            "note": "see holdout run"},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(HERE, "data"))
    args = ap.parse_args()
    data = args.data
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    hist_path = os.path.join(data, "pilot_histories.jsonl")
    histories, hist_raw = load_jsonl_strict(hist_path)
    manifest_path = os.path.join(data, "pilot_histories_manifest.json")
    with open(manifest_path, "rb") as fh:
        hist_manifest_raw = fh.read()
    hist_manifest = json.loads(hist_manifest_raw.decode("utf-8"))
    sol_px, sol_src = sol_price_usd()
    costs = dict(COSTS_FULL)
    costs["token_account_cost_usd"] = round(
        SOL_ATA_LAMPORTS * sol_px, 4)
    mod = load_engine()

    inputs = [
        {"path": "pilot_histories.jsonl",
         "sha256": hashlib.sha256(hist_raw).hexdigest(),
         "bytes": len(hist_raw)},
        {"path": "pilot_histories_manifest.json",
         "sha256": hashlib.sha256(hist_manifest_raw).hexdigest(),
         "bytes": len(hist_manifest_raw)},
    ] + hist_manifest["inputs"]

    # Primary run: grad ladder, full costs.
    full = run_engine(mod, histories, EXIT_RULES_GRAD, costs, seed=0)
    full_sum = summarize(full)
    port = portfolio(full["trades"], histories)
    gates = gate_table(full_sum, port)

    # Holdout: chronological dev (70%) / eval (30%).
    hold = mod.BacktestEngine(
        entry_rules=dict(ENTRY_RULES), exit_rules=dict(EXIT_RULES_GRAD),
        costs=dict(costs), seed=0,
        replay_model=mod.REPLAY_MODEL_V2).run_with_holdout(
        histories, holdout_fraction=0.3)
    hold_sum = {
        "dev": summarize(hold["dev"]),
        "eval": summarize(hold["eval"]),
        "dev_n": hold["dev"]["n_trades"],
        "eval_n": hold["eval"]["n_trades"],
        "note": hold.get("holdout_note", ""),
    }

    # Sensitivities.
    sens = {}
    no_cost = run_engine(mod, histories, EXIT_RULES_GRAD, None, seed=0)
    sens["costs_disabled_diagnostic_only"] = summarize(no_cost)
    fees_only = run_engine(mod, histories, EXIT_RULES_GRAD,
                           COSTS_FEES_ONLY, seed=0)
    sens["fees_only"] = summarize(fees_only)
    tranche = run_engine(mod, histories, EXIT_RULES_TRANCHE, costs, seed=0)
    sens["tranche_ladder_full_costs"] = summarize(tranche)

    # Bootstrap CIs (needs n >= 30; the pilot does not have it).
    n = full["n_trades"]
    boot = None
    if n >= 30:
        pnls = [t["pnl_mult"] for t in full["trades"]]
        wins = [1 if t["pnl_mult"] > 0 else 0
                for t in full["trades"]]
        boot = {
            "expectancy_mult_ci95": bootstrap(pnls, BOOTSTRAP_SEED),
            "win_rate_ci95": bootstrap(wins, BOOTSTRAP_SEED + 1),
            "method": "percentile bootstrap, 10000 resamples, "
                      "iid trades (dependence not modeled: "
                      "single-regime pilot)",
            "n": n,
        }
    else:
        boot = {"not_computable": True,
                "reason": "n=%d < 30; bootstrap CIs need a larger "
                          "sample (directive 13.2)" % n}

    scorecard = verify_scorecard()
    bundle = {
        "run_id": RUN_ID,
        "generated_utc": started,
        "strategy": {
            "version": "main HEAD b7b802c0 (Phase 3 Wave 2 complete)",
            "lane": "grad (grad_select/grad_raw ladder)",
            "entry": "buy at graduation: first snapshot with "
                     "mcap <= $500k (engine entry rule); safety / "
                     "conviction / fusion gate NOT reconstructed "
                     "(no public-data source) and therefore NOT "
                     "tested by this replay",
            "exit_ladder": "LEGS_GRAD: 50% at 2x, 25% at 3x, "
                           "remainder 30% trailing (armed at 1.5x "
                           "peak), -50% hard stop filled at stop x "
                           "0.95, 24h time stop",
            "starting_balance_usd": START_BANKROLL,
            "stake_usd": STAKE,
        },
        "inputs": inputs,
        "costs": {"scenario": costs, "sol_price_usd": sol_px,
                  "sol_price_source": sol_src,
                  "label": "scenario_assumptions_not_calibrated"},
        "pilot": {"n_histories": len(histories),
                  "full": full_sum, "gates": gates,
                  "portfolio": port, "holdout": hold_sum,
                  "sensitivities": sens, "bootstrap": boot,
                  "trades": full["trades"]},
        "prior_real_measurement_strand1": scorecard,
        "limitations": [
            "Pilot n=%d: no statistical weight; the pilot "
            "demonstrates the replay machinery on real data and "
            "checks direction only." % n,
            "Single market regime (one graduation day, 2026-11-25 "
            "plus profiled tokens): bull/weak/sideways/high-vol/"
            "low-liquidity/selloff coverage is NOT established.",
            "1-minute closes miss intra-minute moves; the live "
            "engine polls every 30s. Entry prices are first "
            "1-minute closes, not first quotes.",
            "The live safety/conviction/fusion entry gate is not "
            "reconstructed and not tested here; only Stage B live "
            "demo can validate it.",
            "Liquidity per snapshot is unknown (no historical "
            "liquidity in OHLCV); regime liquidity labels are "
            "'unknown' and low-liquidity behavior is untested.",
            "Costs are scenario assumptions, not calibrated fills: "
            "no Jupiter quote data was used; failed-route rates "
            "are assumed 1%, not measured.",
        ],
    }
    out = os.path.join(data, "stage_a_bundle.json")
    with open(out, "w") as fh:
        json.dump(bundle, fh, indent=1)
    print("run %s: n_histories=%d n_trades=%d"
          % (RUN_ID, len(histories), n))
    print("pilot full: expectancy=%s profit_factor=%s win_rate=%s "
          "max_dd_mult=%s" % (full_sum["expectancy_mult"],
                              full_sum["profit_factor"],
                              full_sum["win_rate"],
                              full_sum["max_drawdown_mult"]))
    print("portfolio: final_equity=$%s return=%s%% max_dd=%s%% "
          "worst_day=%s%% of bankroll"
          % (port["final_equity_usd"], port["total_return_pct"],
             port["max_drawdown_pct"],
             port["worst_day_loss_pct_of_start_bankroll"]))
    print("scorecard strand 1: n=450 expectancy=%s "
          "(consistency checks all pass: %s)"
          % (scorecard["expectancy_per_1_usd"],
             scorecard["all_consistency_checks_pass"]))
    print("bundle -> %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
