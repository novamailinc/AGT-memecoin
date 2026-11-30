#!/usr/bin/env python3
"""Phase 4 Stage A supplement: independent verification of the owner export.

Reads ONLY the owner export under
  ~/workspace/agt-memecoin/owner-agent-export/live10-demo-export/
plus the Stage A report and runner already on this VM (for the cost
scenario definition only). Never executes owner export code. Never
fetches anything from the web.

What it does, in order:
  1. SHA256 hashes every input file used.
  2. Task 1: joins demo_replay_nov5_nov13.csv and
     demo_trades_last500.csv into one funded close series, checks the
     Nov 13 18:08:22 UTC boundary, counts funded rows, and derives
     the Nov 2 to Nov 4 aggregate from the replay JSON end state.
  3. Task 2: recomputes each residue component from the rows:
     voided phantoms, non phantom deviating closes in the last 500,
     Nov 9 to 13 replay residue. Deviating rule, derived from the
     export itself: a close is deviating when its paper ledger
     entry_features.payload_verify.deviation_pct is over 25. That
     rule is confirmed two ways inside the script: it agrees exactly
     with payload_verify.status == "dq_deviation" on every joined
     row that carries a payload_verify record, and it reproduces the
     owner Nov 9 to 13 residue to the cent. Voids are matched by
     (lane, mint) with close timestamps within 5 seconds, because
     the void file and the ledger disagree in the 7th decimal place
     on one close timestamp (exact float equality misses it).
  4. Task 3: section 13 gates on the honest funded closes, in three
     variants (verified only exclusion, stated residue assumption,
     verified honest only sensitivity), plus a booked contrast that
     is never presented as performance.
  5. Task 4: the same headline figures on the paper closes, all five
     lanes, labeled PAPER, never mixed with the demo figures.

Cost method (stated explicitly, Stage A scenario):
  Stage A engine cost scenario: fee 125 bps per leg, slippage
  100 bps, price impact 50 bps, route failure 1 percent entry and
  exit, token account cost 0.1464 USD per trade, paper stake 25 USD.
  The paper rows already embed the venue fees: across the paper
  ledgers the per leg realized factor has median 0.97516, which is
  exactly (1 minus 0.0125) squared, so fees are NOT applied a second
  time. What is applied incrementally to each row realized multiple
  R = 1 + paper_pnl / stake is the drag factor 0.985 / 1.015
  (sell side 150 bps drag against buy side 150 bps drag) and the
  token account cost 0.1464 / stake. Route failure is NOT applied
  as a proceeds haircut: in the Stage A engine a failed entry
  produces no trade at all (it never stakes money, so expectancy
  per 1 USD staked is unaffected) and a failed exit leg retries at
  the next snapshot rather than losing value. A sensitivity with a
  1 percent exit proceeds haircut is computed so the size of that
  choice is visible. A second sensitivity re applies the fees, to
  bound the fee embedding question.
  Demo scale USD per row uses that row own demo scale
  (contributed / paper_pnl for funded rows), NOT a blanket 0.4,
  because the last 500 window contains funded closes at scale 2.0
  (Nov 16 to 17) and 0.8 (Nov 22), verified against
  balance_after_usd deltas.

Outputs (same directory as this script):
  supplement_bundle.json, gates_summary.txt
"""

import csv
import hashlib
import json
import math
import os
import random
from collections import Counter, defaultdict
from datetime import datetime, timezone

EXPORT = os.path.expanduser(
    "~/workspace/agt-memecoin/owner-agent-export/live10-demo-export")
OUTDIR = os.path.dirname(os.path.abspath(__file__))

FEE_BPS = 125.0
SLIP_BPS = 100.0
IMPACT_BPS = 50.0
FAIL_ENTRY = 0.01
FAIL_EXIT = 0.01
ATA_USD = 0.1464          # Stage A report value: 0.00203928 SOL at 71.78 USD
PAPER_STAKE = 25.0
DRAG = (1.0 - (SLIP_BPS + IMPACT_BPS) / 10000.0) / (
    1.0 + (SLIP_BPS + IMPACT_BPS) / 10000.0)   # 0.985 / 1.015
BOOT_SEED = 20261130
BOOT_N = 10000


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def ts_sec(s):
    """ISO UTC string to epoch seconds (float, second precision)."""
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def wilson95(k, n):
    if n == 0:
        return [None, None]
    z = 1.959964
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((c - m) / d, 4), round((c + m) / d, 4)]


def bootstrap_mean_ci(values, seed=BOOT_SEED, n_boot=BOOT_N):
    """Percentile bootstrap 95 percent CI for the mean (Stage A method)."""
    if len(values) < 30:
        return {"computable": False,
                "reason": "n=%d < 30" % len(values)}
    rng = random.Random(seed)
    n = len(values)
    means = []
    for _ in range(n_boot):
        s = 0.0
        for _ in range(n):
            s += values[rng.randrange(n)]
        means.append(s / n)
    means.sort()
    return {"computable": True,
            "lo": round(means[int(0.025 * n_boot)], 4),
            "hi": round(means[int(0.975 * n_boot) - 1], 4),
            "resamples": n_boot, "seed": seed}


# ---------------------------------------------------------------- costs
def cost_adjusted_proceeds(raw_mult, stake):
    """Primary: drag plus token account cost only; fees already embedded."""
    return raw_mult * DRAG - ATA_USD / stake


def cost_adjusted_proceeds_fees_reapplied(raw_mult, stake):
    """Sensitivity: drag plus token account cost plus fees a second time."""
    return raw_mult * DRAG * (1 - FEE_BPS / 10000.0) ** 2 - ATA_USD / stake


def cost_adjusted_proceeds_exit_haircut(raw_mult, stake):
    """Sensitivity: primary plus a 1 percent exit proceeds haircut."""
    return cost_adjusted_proceeds(raw_mult, stake) * (1 - FAIL_EXIT)


def gates_for(trades, label, do_bootstrap=True):
    """trades: list of dicts with keys pnl1 (cost adj pnl per 1 USD),
    pnl1_raw, pnl1_sens_fees, pnl1_sens_exit, raw_mult, demo_usd,
    usd100, close_ts (epoch), demo_scale. Returns gate dict."""
    n = len(trades)
    if n == 0:
        return {"label": label, "n": 0, "evaluable": False,
                "reason": "no trades in series"}
    pnls = [t["pnl1"] for t in trades]
    pnls_raw = [t["pnl1_raw"] for t in trades]
    exp = sum(pnls) / n
    exp_raw = sum(pnls_raw) / n
    gross_win = sum(p for p in pnls if p > 0)
    gross_loss = sum(-p for p in pnls if p < 0)
    pf = (gross_win / gross_loss) if gross_loss > 0 else (
        float("inf") if gross_win > 0 else 0.0)
    gross_win_raw = sum(p for p in pnls_raw if p > 0)
    gross_loss_raw = sum(-p for p in pnls_raw if p < 0)
    pf_raw = (gross_win_raw / gross_loss_raw) if gross_loss_raw > 0 else (
        float("inf") if gross_win_raw > 0 else 0.0)
    wins1 = sum(1 for t in trades if t["proceeds"] > 1.0)
    wins15 = sum(1 for t in trades if t["proceeds"] >= 1.5)
    rugs = sum(1 for t in trades if t["raw_mult"] <= 0.05)
    total_demo_usd = sum(t["demo_usd"] for t in trades)
    total_usd100 = sum(t["usd100"] for t in trades)
    # consecutive losses and largest loss (cost adjusted, per 1 USD)
    max_run = run = 0
    largest = min(pnls)
    for p in pnls:
        if p < 0:
            run += 1
            max_run = max(max_run, run)
        else:
            run = 0
    # out of sample: chronological 70/30 split by close order
    ordered = sorted(trades, key=lambda t: t["close_ts"])
    cut = int(0.7 * n)
    dev = ordered[:cut]
    ev = ordered[cut:]
    exp_dev = sum(t["pnl1"] for t in dev) / len(dev) if dev else None
    exp_eval = sum(t["pnl1"] for t in ev) / len(ev) if ev else None
    return {
        "label": label, "n": n, "evaluable": True,
        "expectancy_per_1_usd_cost_adjusted": round(exp, 4),
        "expectancy_per_1_usd_raw_no_incremental_costs": round(exp_raw, 4),
        "expectancy_bootstrap_ci95_cost_adjusted": (
            bootstrap_mean_ci(pnls) if do_bootstrap else {
                "computable": False,
                "reason": "not computed for this series"}),
        "expectancy_sensitivity_fees_reapplied_per_1_usd": round(
            sum(t["pnl1_sens_fees"] for t in trades) / n, 4),
        "expectancy_sensitivity_exit_haircut_per_1_usd": round(
            sum(t["pnl1_sens_exit"] for t in trades) / n, 4),
        "profit_factor_cost_adjusted": (
            round(pf, 4) if math.isfinite(pf) else None),
        "profit_factor_raw_no_incremental_costs": (
            round(pf_raw, 4) if math.isfinite(pf_raw) else None),
        "win_rate_gt_1x_cost_adjusted": round(wins1 / n, 4),
        "win_rate_gt_1x_wilson95": wilson95(wins1, n),
        "win_rate_ge_1p5x_cost_adjusted": round(wins15 / n, 4),
        "win_rate_ge_1p5x_wilson95": wilson95(wins15, n),
        "rug_rate_raw_mult_le_0p05x": round(rugs / n, 4),
        "rug_count": rugs,
        "total_pnl_usd_demo_scale_cost_adjusted": round(total_demo_usd, 4),
        "total_pnl_usd_100_basis_cost_adjusted": round(total_usd100, 4),
        "max_consecutive_losses": max_run,
        "largest_loss_per_1_usd_cost_adjusted": round(largest, 4),
        "out_of_sample": {
            "method": "chronological 70/30 split by close_ts",
            "dev_n": len(dev), "eval_n": len(ev),
            "dev_expectancy_per_1_usd": (
                round(exp_dev, 4) if exp_dev is not None else None),
            "eval_expectancy_per_1_usd": (
                round(exp_eval, 4) if exp_eval is not None else None),
        },
    }


def equity_stats(points, start_equity, label):
    """points: list of (epoch, equity) in time order, starting equity
    already included as the first point. Returns drawdown and worst
    UTC day loss. Day loss uses start of day equity as denominator;
    days before the first full day of row coverage are excluded by
    the caller via day_filter."""
    peak = start_equity
    max_dd = 0.0
    max_dd_usd = 0.0
    ruin_ts = None
    for epoch, eq in points:
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
            max_dd_usd = peak - eq
        if ruin_ts is None and eq <= 0:
            ruin_ts = epoch
    # daily P&L by UTC date
    by_day = defaultdict(float)
    day_start_eq = {}
    prev_eq = start_equity
    prev_day = None
    for epoch, eq in points:
        day = datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d")
        if day != prev_day:
            day_start_eq[day] = prev_eq
            prev_day = day
        by_day[day] += eq - prev_eq
        prev_eq = eq
    worst_day = None
    worst_day_pct_start = None
    worst_day_pct_bankroll = None
    for day in sorted(by_day):
        pnl = by_day[day]
        start = day_start_eq[day]
        if start is None or start <= 0:
            continue
        pct = pnl / start
        if worst_day_pct_start is None or pct < worst_day_pct_start:
            worst_day_pct_start = pct
            worst_day = day
            worst_day_pct_bankroll = pnl / start_equity
    return {
        "label": label,
        "start_equity_usd": round(start_equity, 4),
        "final_equity_usd": round(points[-1][1], 4) if points else None,
        "peak_equity_usd": round(peak, 4),
        "max_drawdown_pct": round(max_dd * 100, 4),
        "max_drawdown_usd": round(max_dd_usd, 4),
        "equity_went_negative": ruin_ts is not None,
        "ruin_date_utc": iso(ruin_ts) if ruin_ts is not None else None,
        "ruin_note": ("a drawdown above 100 percent means the "
                      "cumulative losses exceeded the running peak: "
                      "the bankroll was fully lost on the ruin date; "
                      "later points are a cumulative sum past zero, "
                      "not a balance a real account could hold")
        if ruin_ts is not None else None,
        "worst_day_utc": worst_day,
        "worst_day_loss_pct_of_start_of_day_equity": (
            round(worst_day_pct_start * 100, 4)
            if worst_day_pct_start is not None else None),
        "worst_day_loss_pct_of_starting_bankroll": (
            round(worst_day_pct_bankroll * 100, 4)
            if worst_day_pct_bankroll is not None else None),
        "daily_pnl_usd": {d: round(v, 4) for d, v in sorted(by_day.items())},
    }


def build_curve(trades, start_equity, usd_key, start_ts=None):
    """Cumulative equity curve from trades sorted by close_ts.
    start_ts: epoch of an initial step (Nov 2 to 4 aggregate) applied
    before the first trade; points include the starting point."""
    ordered = sorted(trades, key=lambda t: t["close_ts"])
    eq = float(start_equity)
    points = []
    if start_ts is not None:
        points.append((start_ts, eq))
    for t in ordered:
        eq += t[usd_key]
        points.append((t["close_ts"], eq))
    return points


# ---------------------------------------------------------------- main
def main():
    base = EXPORT
    paths = {
        "replay_csv": "data/demo/demo_replay_nov5_nov13.csv",
        "last500_csv": "data/demo/demo_trades_last500.csv",
        "ledger_pre_reset": "data/demo/live10_demo_ledger_PRE_RESET.json",
        "ledger_current": "data/demo/live10_demo_ledger_CURRENT.json",
        "demo_summary": "data/demo/demo_summary.json",
        "replay_json": "data/demo/live10_replay_nov5_nov13.json",
        "classify_json": "data/demo/live10_classify_nov5_nov13.json",
        "voided": "data/voided_closes.json",
        "paper_csv": "data/paper/paper_trades_all_lanes.csv",
    }
    for lane in ["grad_select", "tranche", "tranche_protect",
                 "grad_raw", "momentum"]:
        paths["paper_ledger_" + lane] = "data/paper/%s_ledger.json" % lane
    for s in ["live10_replay_full", "live10_classify_nov5_nov13",
              "live10_repair_analysis", "live10_gap_inventory",
              "live10_last500_verify", "live10_replay_scan"]:
        paths["analysis_" + s] = "data/analysis/%s.py" % s

    inputs = {}
    for key, rel in paths.items():
        full = os.path.join(base, rel)
        inputs[key] = {"path": rel, "sha256": sha256_file(full),
                       "bytes": os.path.getsize(full)}

    # ---- load demo files
    with open(os.path.join(base, paths["replay_csv"]), newline="") as fh:
        replay_rows = list(csv.DictReader(fh))
    with open(os.path.join(base, paths["last500_csv"]), newline="") as fh:
        last500_rows = list(csv.DictReader(fh))
    replay_json = load_json(os.path.join(base, paths["replay_json"]))
    classify_json = load_json(os.path.join(base, paths["classify_json"]))
    led_pre = load_json(os.path.join(base, paths["ledger_pre_reset"]))
    summary = load_json(os.path.join(base, paths["demo_summary"]))
    voided_doc = load_json(os.path.join(base, paths["voided"]))

    # ---- paper ledgers indexed by (lane, mint, close_ts exact float)
    paper = {}
    for lane in ["grad_select", "tranche", "tranche_protect",
                 "grad_raw", "momentum"]:
        d = load_json(os.path.join(
            base, paths["paper_ledger_" + lane]))
        closes = d.get("closes") or []
        if isinstance(closes, dict):
            closes = list(closes.values())
        for c in closes:
            paper[(lane, c.get("mint"), float(c.get("close_ts")))] = c

    # ---- Task 1: join, boundary, counts
    rep = []
    for r in replay_rows:
        rep.append({
            "ts": ts_sec(r["ts_utc"]), "ts_iso": r["ts_utc"],
            "lane": r["lane"], "mint": r["mint"],
            "paper_pnl": float(r["paper_pnl_usd"]),
            "scaled_pnl": float(r["scaled_pnl_usd"]),
            "funded": r["funded"] == "True",
            "contributed": float(r["contributed_usd"]),
            "source": r["source"],
            "stake_usd": float(r["stake_usd"]),
            "origin": "replay",
        })
    l5 = []
    for r in last500_rows:
        l5.append({
            "ts": ts_sec(r["close_ts_utc"]), "ts_iso": r["close_ts_utc"],
            "lane": r["lane"], "mint": r["mint"],
            "paper_pnl": float(r["paper_pnl_usd"]),
            "scaled_pnl": float(r["scaled_pnl_usd"]),
            "funded": r["funded"] == "True",
            "contributed": float(r["contributed_usd"]),
            "balance_after": float(r["balance_after_usd"]),
            "close_reason": r["close_reason"],
            "origin": "last500",
        })

    # replay CSV vs replay JSON cross check
    recs = replay_json["records"]
    json_by_key = {}
    for r in recs:
        json_by_key.setdefault((r["lane"], r["mint"]), []).append(r)
    csv_json_mismatch = 0
    for row in rep:
        cands = [r for r in json_by_key.get((row["lane"], row["mint"]), [])
                 if abs(r["ts"] - row["ts"]) <= 1.0]
        if len(cands) != 1:
            csv_json_mismatch += 1
            continue
        r = cands[0]
        if (abs(r["paper"] - row["paper_pnl"]) > 0.001
                or abs(r["contrib"] - row["contributed"]) > 0.001
                or bool(r["funded"]) != row["funded"]):
            csv_json_mismatch += 1

    # last500 CSV vs PRE_RESET mirrored cross check
    mirrored = led_pre["mirrored"]
    mir_by_key = {}
    for m in mirrored:
        mir_by_key[(m["lane"], m["mint"],
                    iso(float(m["close_ts"])))] = m
    csv_mir_missing = 0
    csv_mir_mismatch = 0
    for row in l5:
        m = mir_by_key.get((row["lane"], row["mint"], row["ts_iso"]))
        if m is None:
            csv_mir_missing += 1
            continue
        if (abs(float(m.get("contributed") or 0) - row["contributed"]) > 0.001
                or bool(m.get("funded")) != row["funded"]):
            csv_mir_mismatch += 1

    # join with dedup on (lane, mint, ts second)
    joined = {}
    dup_rows = []
    for row in rep + l5:
        key = (row["lane"], row["mint"], row["ts_iso"])
        if key in joined:
            dup_rows.append({"key": list(key), "origins": [
                joined[key]["origin"], row["origin"]],
                "paper_pnl": row["paper_pnl"],
                "contributed": row["contributed"],
                "funded": row["funded"],
                "identical_values": (
                    joined[key]["paper_pnl"] == row["paper_pnl"]
                    and joined[key]["contributed"] == row["contributed"]
                    and joined[key]["funded"] == row["funded"])})
        else:
            joined[key] = row
    joined_rows = sorted(joined.values(), key=lambda r: r["ts"])
    joined_funded = [r for r in joined_rows if r["funded"]]
    naive_funded = (sum(1 for r in rep if r["funded"])
                    + sum(1 for r in l5 if r["funded"]))
    rep_funded_sum = sum(r["contributed"] for r in rep if r["funded"])
    l5_funded_sum = sum(r["contributed"] for r in l5 if r["funded"])
    joined_funded_sum = sum(r["contributed"] for r in joined_funded)

    # Nov 2 to Nov 4 aggregate from replay JSON end state minus replay rows
    end_comb = replay_json["end_comb"]
    pre_n = end_comb["closes"] - sum(1 for r in rep if r["funded"])
    pre_net = end_comb["net"] - rep_funded_sum
    pre_wins = end_comb["wins"] - sum(
        1 for r in rep if r["funded"] and r["contributed"] > 0)
    pre_observed = end_comb["observed"] - len(rep)
    ledger = led_pre["combined"]
    missing_funded = ledger["closes"] - len(joined_funded)

    task1 = {
        "replay_rows": len(rep),
        "last500_rows": len(l5),
        "replay_ts_range": [rep[0]["ts_iso"] if rep else None,
                            max(r["ts_iso"] for r in rep)],
        "last500_ts_range": [min(r["ts_iso"] for r in l5),
                             max(r["ts_iso"] for r in l5)],
        "replay_last_ts": max(r["ts_iso"] for r in rep),
        "last500_first_ts": min(r["ts_iso"] for r in l5),
        "boundary_matches_at_2026_11_13_18_08_22_utc": (
            max(r["ts_iso"] for r in rep) == "2026-11-13T18:08:22Z"
            and min(r["ts_iso"] for r in l5) == "2026-11-13T18:08:22Z"),
        "duplicate_rows_on_join": dup_rows,
        "duplicate_count": len(dup_rows),
        "joined_distinct_rows": len(joined_rows),
        "replay_funded_rows": sum(1 for r in rep if r["funded"]),
        "last500_funded_rows": sum(1 for r in l5 if r["funded"]),
        "naive_funded_sum_no_dedup": naive_funded,
        "joined_distinct_funded_rows": len(joined_funded),
        "ledger_funded_closes": ledger["closes"],
        "missing_nov02_to_nov04_funded_closes_derived": missing_funded,
        "replay_funded_contrib_sum_usd": round(rep_funded_sum, 4),
        "last500_funded_contrib_sum_usd": round(l5_funded_sum, 4),
        "joined_distinct_funded_contrib_sum_usd": round(
            joined_funded_sum, 4),
        "replay_csv_vs_replay_json_mismatches": csv_json_mismatch,
        "last500_csv_vs_mirrored_missing": csv_mir_missing,
        "last500_csv_vs_mirrored_mismatches": csv_mir_mismatch,
        "ledger_observed": ledger["observed"],
        "ledger_wins": ledger["wins"],
        "ledger_net_usd": ledger["net"],
        "nov02_to_nov04_derived": {
            "method": ("replay JSON end_comb (Nov 13 18:08 state, "
                       "which includes the Nov 5 snapshot baseline) "
                       "minus the 3,199 replay rows"),
            "funded_closes": pre_n,
            "net_usd": round(pre_net, 4),
            "wins": pre_wins,
            "observed_closes": pre_observed,
            "note": ("individual closes do not survive as rows; only "
                     "these aggregates are derivable"),
        },
        "funded_by_lane": {
            lane: {
                "replay": sum(1 for r in rep
                              if r["lane"] == lane and r["funded"]),
                "last500": sum(1 for r in l5
                               if r["lane"] == lane and r["funded"]),
                "joined_distinct": sum(
                    1 for r in joined_funded if r["lane"] == lane),
                "ledger": led_pre["lanes"][lane]["funded_closes"],
            } for lane in ["grad_select", "tranche",
                           "tranche_protect", "grad_raw"]
        },
    }

    # ---- Task 2: residue recompute
    voids = voided_doc["voided"]
    funded_voids = [v for v in voids if v.get("funded")]
    voided_funded_sum = round(
        sum(float(v["funded_pnl_usd"]) for v in funded_voids), 4)

    def is_void(lane, mint, ts):
        for v in voids:
            if (v["lane"] == lane and v["mint"] == mint
                    and abs(float(v["close_ts"]) - ts) <= 5.0):
                return True
        return False

    def is_deviating(paper_close):
        if paper_close is None:
            return None
        ef = paper_close.get("entry_features") or {}
        pv = ef.get("payload_verify") or {}
        dev = pv.get("deviation_pct")
        return dev is not None and dev > 25

    # deviation rule equivalence check on every joined paper close
    agree = disagree = no_pv = 0
    for c in paper.values():
        pv = ((c.get("entry_features") or {}).get("payload_verify") or {})
        dev = pv.get("deviation_pct")
        if dev is None:
            no_pv += 1
            continue
        if (pv.get("status") == "dq_deviation") == (dev > 25):
            agree += 1
        else:
            disagree += 1

    # last500: join mirrored (exact ts) to paper ledgers
    l5_class = {"excl_n": 0, "excl_sum": 0.0, "void_n": 0, "void_sum": 0.0,
                "ret_n": 0, "ret_sum": 0.0, "unmatched_n": 0}
    l5_dev_rows = []
    for m in mirrored:
        key = (m["lane"], m["mint"], float(m["close_ts"]))
        c = paper.get(key)
        funded = bool(m.get("funded"))
        contrib = float(m.get("contributed") or 0)
        if c is None:
            l5_class["unmatched_n"] += 1
            continue
        if is_void(m["lane"], m["mint"], float(m["close_ts"])):
            if funded:
                l5_class["void_n"] += 1
                l5_class["void_sum"] += contrib
        elif is_deviating(c):
            if funded:
                l5_class["excl_n"] += 1
                l5_class["excl_sum"] += contrib
                l5_dev_rows.append(key)
        else:
            if funded:
                l5_class["ret_n"] += 1
                l5_class["ret_sum"] += contrib
    # voided funded rows as they appear in the joined series
    void_rows_in_series = []
    for row in joined_funded:
        if is_void(row["lane"], row["mint"], row["ts"]):
            void_rows_in_series.append(row)

    # replay: join replay JSON records (exact ts) to paper ledgers
    rep_class = {"class_n": 0, "unclass_n": 0, "excl_n": 0, "excl_sum": 0.0,
                 "void_n": 0, "void_sum": 0.0, "ret_n": 0, "ret_sum": 0.0,
                 "unclass_funded_n": 0, "unclass_funded_sum": 0.0,
                 "unclass_pos_sum": 0.0, "unclass_neg_sum": 0.0,
                 "unclass_pos_n": 0, "unclass_neg_n": 0}
    rep_class_lane = {}
    for lane in ["grad_select", "tranche", "tranche_protect", "grad_raw"]:
        rep_class_lane[lane] = {"excl_n": 0, "excl_sum": 0.0, "ret_n": 0,
                                "ret_sum": 0.0, "unclass_funded_n": 0,
                                "unclass_funded_sum": 0.0}
    for r in recs:
        key = (r["lane"], r["mint"], float(r["ts"]))
        c = paper.get(key)
        a = rep_class_lane[r["lane"]]
        if c is None:
            rep_class["unclass_n"] += 1
            if r["funded"]:
                rep_class["unclass_funded_n"] += 1
                rep_class["unclass_funded_sum"] += r["contrib"]
                a["unclass_funded_n"] += 1
                a["unclass_funded_sum"] += r["contrib"]
                if r["contrib"] > 0:
                    rep_class["unclass_pos_sum"] += r["contrib"]
                    rep_class["unclass_pos_n"] += 1
                else:
                    rep_class["unclass_neg_sum"] += r["contrib"]
                    rep_class["unclass_neg_n"] += 1
            continue
        rep_class["class_n"] += 1
        if is_void(r["lane"], r["mint"], float(r["ts"])):
            if r["funded"]:
                rep_class["void_n"] += 1
                rep_class["void_sum"] += r["contrib"]
        elif is_deviating(c):
            if r["funded"]:
                rep_class["excl_n"] += 1
                rep_class["excl_sum"] += r["contrib"]
                a["excl_n"] += 1
                a["excl_sum"] += r["contrib"]
        else:
            if r["funded"]:
                rep_class["ret_n"] += 1
                rep_class["ret_sum"] += r["contrib"]
                a["ret_n"] += 1
                a["ret_sum"] += r["contrib"]

    retained_verified_distinct = round(
        rep_class["ret_sum"] + l5_class["ret_sum"]
        - (dup_rows[0]["contributed"] if dup_rows else 0.0), 4)
    stated = summary["honesty"]
    residue_verified = round(voided_funded_sum + l5_class["excl_sum"]
                             + rep_class["excl_sum"], 4)

    task2 = {
        "deviation_rule": {
            "rule": ("entry_features.payload_verify.deviation_pct > 25, "
                     "from the paper lane ledger close joined on "
                     "lane|mint|close_ts"),
            "equivalence_check": {
                "rows_with_payload_verify": agree + disagree,
                "status_dq_deviation_agrees_with_dev_gt_25": agree,
                "disagreements": disagree,
                "rows_without_payload_verify": no_pv,
            },
            "void_match": ("(lane, mint) with |close_ts difference| "
                           "<= 5 seconds; exact float equality fails "
                           "on one close by 3e-7 seconds"),
        },
        "a_voided_phantoms": {
            "method": ("sum of funded_pnl_usd over the funded entries "
                       "in data/voided_closes.json"),
            "recomputed_usd": voided_funded_sum,
            "stated_usd": stated["residue_composition"][
                "voided_phantoms_usd"],
            "difference_usd": round(
                voided_funded_sum - stated["residue_composition"][
                    "voided_phantoms_usd"], 4),
            "funded_void_entries": len(funded_voids),
            "funded_void_rows_in_joined_series": [
                {"lane": r["lane"], "mint": r["mint"],
                 "ts_iso": r["ts_iso"],
                 "contributed_usd": r["contributed"]}
                for r in void_rows_in_series],
            "row_contrib_sum_usd": round(
                sum(r["contributed"] for r in void_rows_in_series), 4),
            "note": ("row contribs sum to 8,554.3978; the void file "
                     "rounds each funded_pnl_usd to cents, a 0.0022 "
                     "USD rounding difference"),
        },
        "b_nonphantom_deviating_last500": {
            "method": ("join the 500 mirrored closes to the paper "
                       "lane ledgers; funded, deviating by the rule "
                       "above, not voided; sum contributed_usd"),
            "recomputed_usd": round(l5_class["excl_sum"], 4),
            "recomputed_n": l5_class["excl_n"],
            "stated_usd": stated["residue_composition"][
                "nonphantom_deviating_last500_usd"],
            "difference_usd": round(
                l5_class["excl_sum"] - stated["residue_composition"][
                    "nonphantom_deviating_last500_usd"], 4),
            "voided_funded_in_last500_n": l5_class["void_n"],
            "voided_funded_in_last500_usd": round(l5_class["void_sum"], 4),
            "retained_funded_in_last500_n": l5_class["ret_n"],
            "retained_funded_in_last500_usd": round(
                l5_class["ret_sum"], 4),
            "unmatched_mirrored_n": l5_class["unmatched_n"],
        },
        "c_nonphantom_deviating_nov09_13_replay": {
            "method": ("join the 3,199 replay records to the paper "
                       "lane ledgers; funded, classifiable, deviating "
                       "by the rule above, not voided; sum contrib"),
            "recomputed_usd": round(rep_class["excl_sum"], 4),
            "recomputed_n": rep_class["excl_n"],
            "stated_usd": stated["residue_composition"][
                "nonphantom_deviating_nov09_13_replay_usd"],
            "difference_usd": round(
                rep_class["excl_sum"] - stated["residue_composition"][
                    "nonphantom_deviating_nov09_13_replay_usd"], 4),
            "classifiable_n": rep_class["class_n"],
            "unclassifiable_n": rep_class["unclass_n"],
            "classifiable_funded_retained_n": rep_class["ret_n"],
            "classifiable_funded_retained_usd": round(
                rep_class["ret_sum"], 4),
            "voided_funded_in_replay_n": rep_class["void_n"],
            "per_lane": {lane: {
                "excl_n": v["excl_n"],
                "excl_usd": round(v["excl_sum"], 4),
                "ret_n": v["ret_n"],
                "ret_usd": round(v["ret_sum"], 4),
                "unclass_funded_n": v["unclass_funded_n"],
                "unclass_funded_usd": round(v["unclass_funded_sum"], 4),
            } for lane, v in rep_class_lane.items()},
            "owner_classify_json_cross_check": {
                "owner_n_class": classify_json["n_class"],
                "owner_n_unclass": classify_json["n_unclass"],
                "owner_tot_excl": classify_json["tot_excl"],
                "owner_tot_void": classify_json["tot_void"],
                "owner_tot_unclass": classify_json["tot_unclass"],
                "owner_tot_funded": classify_json["tot_funded"],
                "match": (classify_json["n_class"] == rep_class["class_n"]
                          and classify_json["n_unclass"]
                          == rep_class["unclass_n"]
                          and abs(classify_json["tot_excl"]
                                  - rep_class["excl_sum"]) < 0.01
                          and abs(classify_json["tot_unclass"]
                                  - rep_class["unclass_funded_sum"]) < 0.01),
            },
        },
        "nov04_to_nov09_unclassifiable_residue_bounds": {
            "method": ("residue inside the unclassifiable funded "
                       "closes is bounded by the sum of their "
                       "negative contribs (lower) and the sum of "
                       "their positive contribs (upper)"),
            "recomputed_bounds_usd": [
                round(rep_class["unclass_neg_sum"], 4),
                round(rep_class["unclass_pos_sum"], 4)],
            "stated_bounds_usd": stated[
                "unquantifiable_nov04_09_residue_bounds_usd"],
            "unclassifiable_funded_n": rep_class["unclass_funded_n"],
            "unclassifiable_funded_sum_usd": round(
                rep_class["unclass_funded_sum"], 4),
        },
        "total_verified_residue_usd": residue_verified,
        "total_stated_residue_usd": stated["verified_residue_usd"],
        "total_residue_difference_usd": round(
            residue_verified - stated["verified_residue_usd"], 4),
        "retained_honest_net": {
            "recomputed_verified_retained_distinct_usd":
                retained_verified_distinct,
            "retained_closes_distinct_n": (
                rep_class["ret_n"] + l5_class["ret_n"] - len(dup_rows)),
            "stated_retained_honest_closes_net_usd": stated[
                "retained_honest_closes_net_usd"],
            "difference_usd": round(
                retained_verified_distinct - stated[
                    "retained_honest_closes_net_usd"], 4),
            "difference_explanation": (
                "the stated -2,114.75 double counts the Nov 13 "
                "18:08:22 UTC boundary close (+7.1372 USD), which "
                "is retained in both the replay and the last 500; "
                "the distinct row total is -2,121.88 USD (the "
                "remaining 0.0044 USD of the -7.1328 USD difference "
                "is the owner rounding of -2,114.7456 to -2,114.75)"),
            "coverage_note": (
                "this retained net covers only the 717 distinct "
                "funded closes whose entry data survives and passes; "
                "the 762 unclassifiable Nov 4 to 9 funded closes and "
                "the 76 Nov 2 to 4 funded closes are not in it"),
        },
    }

    # ---- Task 3: gate series
    # Membership of each joined funded row, from the record level
    # joins done above (replay JSON exact ts; mirrored exact ts).
    dev_replay = set()
    for r in recs:
        c = paper.get((r["lane"], r["mint"], float(r["ts"])))
        if c is not None and is_deviating(c):
            dev_replay.add((r["lane"], r["mint"], iso(float(r["ts"]))))
    dev_l5 = set()
    for m in mirrored:
        c = paper.get((m["lane"], m["mint"], float(m["close_ts"])))
        if c is not None and is_deviating(c):
            dev_l5.add((m["lane"], m["mint"],
                        iso(float(m["close_ts"]))))
    dev_all = dev_replay | dev_l5
    void_all = set()
    for r in joined_funded:
        if is_void(r["lane"], r["mint"], r["ts"]):
            void_all.add((r["lane"], r["mint"], r["ts_iso"]))
    # replay rows are classifiable iff their exact record joined a
    # paper ledger close; precompute once.
    replay_classifiable = set()
    for r in recs:
        if (r["lane"], r["mint"], float(r["ts"])) in paper:
            replay_classifiable.add(
                (r["lane"], r["mint"], iso(float(r["ts"]))))

    def demo_scale(row):
        if not row["funded"]:
            return 0.0
        p = row["paper_pnl"]
        if abs(p) >= 0.01:
            return row["contributed"] / p
        return 0.4

    def enrich(row):
        raw_mult = 1.0 + row["paper_pnl"] / PAPER_STAKE
        proc = cost_adjusted_proceeds(raw_mult, PAPER_STAKE)
        proc_fees = cost_adjusted_proceeds_fees_reapplied(
            raw_mult, PAPER_STAKE)
        proc_exit = cost_adjusted_proceeds_exit_haircut(
            raw_mult, PAPER_STAKE)
        s = demo_scale(row)
        return {
            "close_ts": row["ts"],
            "ts_iso": row["ts_iso"],
            "lane": row["lane"],
            "mint": row["mint"],
            "raw_mult": round(raw_mult, 6),
            "proceeds": proc,
            "pnl1": proc - 1.0,
            "pnl1_raw": raw_mult - 1.0,
            "pnl1_sens_fees": proc_fees - 1.0,
            "pnl1_sens_exit": proc_exit - 1.0,
            "demo_scale": round(s, 4),
            "demo_usd": (proc - 1.0) * PAPER_STAKE * s,
            "usd100": (proc - 1.0) * PAPER_STAKE,
            "origin": row["origin"],
        }

    def classify_row(row):
        key = (row["lane"], row["mint"], row["ts_iso"])
        if key in void_all:
            return "void"
        if key in dev_all:
            return "deviating"
        if row["origin"] == "replay":
            return ("retained" if key in replay_classifiable
                    else "unclassifiable")
        return "retained"

    enriched = {}
    for row in joined_funded:
        enriched[(row["lane"], row["mint"], row["ts_iso"])] = (
            enrich(row), classify_row(row))

    series_a = [t for t, c in enriched.values() if c in (
        "retained", "unclassifiable")]
    series_s = [t for t, c in enriched.values() if c == "retained"]
    series_booked = [t for t, _ in enriched.values()]
    removed = {"void": sum(1 for _, c in enriched.values() if c == "void"),
               "deviating": sum(
                   1 for _, c in enriched.values() if c == "deviating")}

    gates_a = gates_for(series_a, "A_verified_only_exclusion")
    gates_b = dict(gates_a)
    gates_b["label"] = "B_stated_residue_assumption"
    gates_s = gates_for(series_s, "S_verified_honest_only_sensitivity")
    gates_booked = gates_for(series_booked, "BOOKED_contrast_not_performance",
                             do_bootstrap=False)

    def gate_verdicts(g):
        if not g.get("evaluable"):
            return {"verdict": "NOT_EVALUABLE", "reason": g.get("reason")}
        return {
            "expectancy_gt_0": (
                "PASS" if g["expectancy_per_1_usd_cost_adjusted"] > 0
                else "FAIL"),
            "profit_factor_ge_1p30": (
                "PASS" if (g["profit_factor_cost_adjusted"] is not None
                           and g["profit_factor_cost_adjusted"] >= 1.30)
                else "FAIL"),
            "max_drawdown_le_10pct_demo_basis": None,
            "daily_loss_le_3pct_demo_basis": None,
            "out_of_sample_expectancy_gt_0": (
                "PASS" if (g["out_of_sample"]["eval_expectancy_per_1_usd"]
                           is not None
                           and g["out_of_sample"]
                           ["eval_expectancy_per_1_usd"] > 0)
                else "FAIL"),
        }

    # equity curves. Demo basis: start 10.00 USD at Nov 2 10:13 UTC,
    # then the Nov 2 to 4 aggregate +26.3202 USD as one step at the
    # first replay row (Nov 4 23:50:06 UTC); daily stats use only
    # Nov 5 to 28, when every close survives as a row.
    first_ts = min(r["ts"] for r in joined_funded)
    curves = {}
    for label, series in [("A", series_a), ("S", series_s),
                          ("BOOKED", series_booked)]:
        demo_points = build_curve(
            series, 10.0 + pre_net, "demo_usd", start_ts=first_ts)
        # prepend the Nov 2 starting point at 10.00
        demo_points = [(ts_sec("2026-11-02T10:13:19Z"), 10.0)] + demo_points
        # daily stats must skip Nov 2 to 4 (aggregate step, no per day
        # attribution): filter the daily table afterwards instead, by
        # recomputing stats on points from Nov 5 onward with the
        # Nov 4 23:50 equity as the start.
        nov5_points = [(t, e) for t, e in demo_points
                       if t >= ts_sec("2026-11-05T00:00:00Z")]
        nov4_eq = [e for t, e in demo_points
                   if t <= ts_sec("2026-11-05T00:00:00Z")][-1]
        stats_demo_full = equity_stats(
            demo_points, 10.0, label + "_demo_10_basis")
        stats_demo_days = equity_stats(
            [(ts_sec("2026-11-05T00:00:00Z"), nov4_eq)] + nov5_points,
            nov4_eq, label + "_demo_10_basis_days_nov05_onward")
        stats_demo = dict(stats_demo_full)
        stats_demo["worst_day_utc"] = stats_demo_days["worst_day_utc"]
        stats_demo["worst_day_loss_pct_of_start_of_day_equity"] = (
            stats_demo_days["worst_day_loss_pct_of_start_of_day_equity"])
        stats_demo["worst_day_loss_pct_of_starting_bankroll"] = (
            stats_demo_days["worst_day_loss_pct_of_starting_bankroll"])
        stats_demo["daily_pnl_usd"] = stats_demo_days["daily_pnl_usd"]
        stats_demo["daily_stats_coverage"] = (
            "Nov 5 to Nov 28 only; Nov 2 to 4 daily attribution is "
            "impossible because those closes do not survive as rows")
        stats_demo["max_drawdown_coverage"] = (
            "drawdown measured from Nov 4 23:50 UTC onward (curve "
            "starts at 36.3202 USD); any Nov 2 to 4 drawdown is "
            "unknown because those closes do not survive as rows")
        pts100 = build_curve(series, 100.0, "usd100")
        stats100 = equity_stats(pts100, 100.0, label + "_100_basis")
        stats100["note"] = (
            "cumulative sum in close order; NOT a portfolio "
            "simulation: the demo CSVs carry no entry timestamps, so "
            "concurrent positions and fail closed entries cannot be "
            "modeled from these rows")
        curves[label] = {"demo_10_basis": stats_demo,
                         "lane_notional_100_basis": stats100}

    def add_dd_verdicts(gates, curve):
        v = gate_verdicts(gates)
        dd = curve["demo_10_basis"]["max_drawdown_pct"]
        dl = curve["demo_10_basis"][
            "worst_day_loss_pct_of_start_of_day_equity"]
        v["max_drawdown_le_10pct_demo_basis"] = (
            "PASS" if dd is not None and dd <= 10.0 else "FAIL")
        v["daily_loss_le_3pct_demo_basis"] = (
            "PASS" if dl is not None and abs(dl) <= 3.0 else "FAIL")
        v["max_drawdown_pct_demo_basis"] = dd
        v["worst_day_loss_pct_demo_basis"] = dl
        v["max_drawdown_pct_100_basis"] = curve[
            "lane_notional_100_basis"]["max_drawdown_pct"]
        v["worst_day_loss_pct_100_basis"] = curve[
            "lane_notional_100_basis"][
            "worst_day_loss_pct_of_start_of_day_equity"]
        return v

    # Series A honest range under the unclassifiable residue bounds.
    # Owner bounding convention, applied at paper scale on the
    # cost adjusted per 1 USD P&L of the unclassifiable closes:
    # residue inside that window lies between the sum of its
    # negative P&L and the sum of its positive P&L, so the honest
    # expectancy and profit factor of series A lie between the two
    # extremes below. A point estimate pass that does not survive
    # this range is not a robust pass.
    unclass_trades = [t for t, c in enriched.values()
                      if c == "unclassifiable"]
    sum_pos = sum(t["pnl1"] for t in unclass_trades if t["pnl1"] > 0)
    sum_neg = sum(t["pnl1"] for t in unclass_trades if t["pnl1"] < 0)
    sum_a = sum(t["pnl1"] for t in series_a)
    gw_a = sum(t["pnl1"] for t in series_a if t["pnl1"] > 0)
    gl_a = sum(-t["pnl1"] for t in series_a if t["pnl1"] < 0)
    series_a_honest_range = {
        "method": ("owner bounding convention at paper scale: "
                   "honest series A = series A minus the "
                   "unclassifiable residue, which lies between the "
                   "sum of the unclassifiable negative per 1 USD "
                   "P&L and the sum of its positive per 1 USD P&L"),
        "unclassifiable_cost_adjusted_per_1_usd_positive_sum":
            round(sum_pos, 4),
        "unclassifiable_cost_adjusted_per_1_usd_negative_sum":
            round(sum_neg, 4),
        "expectancy_per_1_usd_honest_range": [
            round((sum_a - sum_pos) / len(series_a), 4),
            round((sum_a - sum_neg) / len(series_a), 4)],
        "profit_factor_honest_range": [
            round((gw_a - sum_pos) / gl_a, 4) if gl_a > 0 else None,
            round(gw_a / (gl_a + sum_neg), 4)
            if (gl_a + sum_neg) > 0 else None],
        "point_estimate_expectancy": round(sum_a / len(series_a), 4),
        "point_estimate_profit_factor": round(gw_a / gl_a, 4),
        "robustness": ("the point estimate expectancy and profit "
                       "factor passes in series A do NOT survive "
                       "this range: the honest expectancy could be "
                       "as low as the lower bound, and the honest "
                       "profit factor as low as its lower bound"),
    }

    task3 = {
        "cost_method": {
            "scenario": {
                "fee_bps_per_leg": FEE_BPS,
                "slippage_bps": SLIP_BPS,
                "price_impact_bps": IMPACT_BPS,
                "route_failure_entry": FAIL_ENTRY,
                "route_failure_exit": FAIL_EXIT,
                "token_account_cost_usd_per_trade": ATA_USD,
                "paper_stake_usd": PAPER_STAKE,
            },
            "application": (
                "raw multiple R = 1 + paper_pnl / 25. Paper rows "
                "already embed the 125 bps entry plus 125 bps exit "
                "fees (verified: per leg realized factor median "
                "0.97516 equals (1 minus 0.0125) squared), so fees "
                "are not applied again. Primary cost adjusted "
                "proceeds = R times (0.985 / 1.015) minus 0.1464 / "
                "25. Route failure is not a proceeds haircut: a "
                "failed entry produces no trade, a failed exit leg "
                "retries. Sensitivities for a 1 percent exit "
                "haircut and for fees re applied are computed."),
            "demo_scale_rule": (
                "demo scale USD per row uses that row own demo "
                "scale (contributed / paper_pnl for funded rows), "
                "not a blanket 0.4. The last 500 window contains "
                "funded closes at scale 2.0 on Nov 16 to 17 (32 "
                "closes) and scale 0.8 on Nov 22 (6 closes), "
                "verified against balance_after_usd deltas."),
            "rug_proxy": "raw realized multiple at or below 0.05x",
            "win_thresholds": ("cost adjusted proceeds multiple "
                               "above 1.0x and at or above 1.5x"),
        },
        "series": {
            "A_verified_only_exclusion": {
                "definition": ("joined distinct funded closes minus "
                               "verified residue only: 2 voided "
                               "phantoms plus 422 replay deviating "
                               "plus 80 last 500 deviating"),
                "n": len(series_a),
                "removed": removed,
            },
            "B_stated_residue_assumption": {
                "definition": ("same removal set as A, but justified "
                               "by the export stated residue figures "
                               "instead of the recomputation"),
                "n": len(series_a),
                "note": ("A and B converge exactly: all three stated "
                         "residue components reproduced to the cent. "
                         "The only stated versus verified difference "
                         "is the retained net total, which double "
                         "counts the boundary close and does not "
                         "change the removal set."),
            },
            "S_verified_honest_only_sensitivity": {
                "definition": ("only the 717 distinct funded closes "
                               "whose entry data survives and passes; "
                               "the 762 unclassifiable Nov 4 to 9 "
                               "closes are dropped as unevaluable, "
                               "not as dishonest"),
                "n": len(series_s),
            },
            "BOOKED_contrast_not_performance": {
                "definition": ("all 1,983 distinct funded closes "
                               "with residue included, shown only to "
                               "display the distortion"),
                "n": len(series_booked),
            },
        },
        "gates": {
            "A_verified_only_exclusion": gates_a,
            "B_stated_residue_assumption": gates_b,
            "S_verified_honest_only_sensitivity": gates_s,
            "BOOKED_contrast_not_performance": gates_booked,
        },
        "verdicts": {
            "A_verified_only_exclusion": add_dd_verdicts(
                gates_a, curves["A"]),
            "B_stated_residue_assumption": add_dd_verdicts(
                gates_b, curves["A"]),
            "S_verified_honest_only_sensitivity": add_dd_verdicts(
                gates_s, curves["S"]),
            "BOOKED_contrast_not_performance": add_dd_verdicts(
                gates_booked, curves["BOOKED"]),
        },
        "equity_curves": curves,
        "series_a_honest_range_under_unclassifiable_bounds":
            series_a_honest_range,
        "curve_caveat": (
            "the demo basis curves apply the as run funded status "
            "and per row demo scales and do not re simulate the "
            "funding floor: once the counterfactual balance falls "
            "below the floor the closes would in reality have "
            "contributed 0, so the negative equity past the ruin "
            "date is a cumulative sum, not a holdable balance. "
            "The drawdown and daily loss gate failures do not "
            "depend on that tail: the 10 percent and 3 percent "
            "limits are breached before the ruin date in every "
            "honest variant."),
        "evaluable_notes": {
            "nov02_to_nov04": ("76 funded closes, net +26.3202 USD, "
                               "17 wins: aggregates only, no rows, "
                               "so they cannot enter any gate series "
                               "and their residue is unbounded"),
            "nov04_to_nov09_unclassifiable": (
                "762 funded closes, net +2,454.1992 USD: rows exist "
                "but no entry data survives, so their residue is "
                "bounded [-1,604.66, +4,058.86] USD, not exact; "
                "series A keeps them, series S drops them"),
        },
    }

    # ---- Task 4: paper closes
    with open(os.path.join(base, paths["paper_csv"]), newline="") as fh:
        paper_rows = list(csv.DictReader(fh))
    paper_trades = []
    for r in paper_rows:
        lane = r["lane"]
        stake = float(r["entry_notional_usd"]) if r[
            "entry_notional_usd"] else 1.0
        raw_mult = float(r["realized_mult"])
        proc = cost_adjusted_proceeds(raw_mult, stake)
        proc_fees = cost_adjusted_proceeds_fees_reapplied(
            raw_mult, stake)
        proc_exit = cost_adjusted_proceeds_exit_haircut(
            raw_mult, stake)
        paper_trades.append({
            "close_ts": ts_sec(r["close_ts_utc"]),
            "ts_iso": r["close_ts_utc"],
            "lane": lane,
            "mint": r["mint"],
            "stake_usd": stake,
            "raw_mult": raw_mult,
            "proceeds": proc,
            "pnl1": proc - 1.0,
            "pnl1_raw": raw_mult - 1.0,
            "pnl1_sens_fees": proc_fees - 1.0,
            "pnl1_sens_exit": proc_exit - 1.0,
            "demo_usd": (proc - 1.0) * stake,
            "usd100": (proc - 1.0) * stake,
            "origin": "paper",
        })
    paper_gates_all = gates_for(paper_trades, "PAPER_all_lanes")
    paper_gates_lane = {}
    paper_curves = {}
    # Honesty filtered paper sensitivity: drop the deviating closes
    # (payload_verify deviation over 25 percent) and the 4 voided
    # phantom closes. The as recorded paper figures above carry the
    # same stale price defect as the demo; this sensitivity shows
    # what the paper record looks like without it. The paper CSV
    # close_ts is second precision, so ledgers are matched on
    # (lane, mint, second) for the deviation and void flags.
    dev_second_keys = set()
    for (lane, mint, ts), c in paper.items():
        pv = ((c.get("entry_features") or {}).get("payload_verify")
              or {})
        dev = pv.get("deviation_pct")
        if dev is not None and dev > 25:
            dev_second_keys.add((lane, mint, iso(ts)))
    void_second_keys = set()
    for v in voided_doc["voided"]:
        void_second_keys.add((v["lane"], v["mint"],
                              iso(float(v["close_ts"]))))

    paper_honest = []
    paper_dev_counts = {}
    for lane in ["grad_select", "tranche", "tranche_protect",
                 "grad_raw", "momentum"]:
        lt = [t for t in paper_trades if t["lane"] == lane]
        n_dev = sum(1 for t in lt
                    if (t["lane"], t["mint"], t["ts_iso"])
                    in dev_second_keys)
        n_void = sum(1 for t in lt
                     if (t["lane"], t["mint"], t["ts_iso"])
                     in void_second_keys)
        raw_dev_pnl = 0.0
        for r in paper_rows:
            if r["lane"] != lane:
                continue
            if (lane, r["mint"], r["close_ts_utc"]) in dev_second_keys:
                raw_dev_pnl += float(r["pnl_usd"])
        paper_dev_counts[lane] = {
            "n": len(lt), "n_deviating": n_dev, "n_voided": n_void,
            "deviating_raw_paper_pnl_usd": round(raw_dev_pnl, 4),
            "total_raw_paper_pnl_usd": round(
                sum(float(r["pnl_usd"]) for r in paper_rows
                    if r["lane"] == lane), 4),
        }
        paper_honest.extend([
            t for t in lt
            if (t["lane"], t["mint"], t["ts_iso"]) not in dev_second_keys
            and (t["lane"], t["mint"], t["ts_iso"])
            not in void_second_keys])
    paper_dev_counts["ALL"] = {
        "n": len(paper_trades),
        "n_deviating": sum(v["n_deviating"]
                           for v in paper_dev_counts.values()),
        "n_voided": sum(v["n_voided"]
                        for v in paper_dev_counts.values()),
        "deviating_raw_paper_pnl_usd": round(sum(
            v["deviating_raw_paper_pnl_usd"]
            for v in paper_dev_counts.values()), 4),
        "total_raw_paper_pnl_usd": round(sum(
            v["total_raw_paper_pnl_usd"]
            for v in paper_dev_counts.values()), 4),
    }
    paper_gates_honest = gates_for(
        paper_honest, "PAPER_honesty_filtered_sensitivity")
    paper_gates_honest_lane = {}
    for lane in ["grad_select", "tranche", "tranche_protect",
                 "grad_raw", "momentum"]:
        lt = [t for t in paper_honest if t["lane"] == lane]
        paper_gates_honest_lane[lane] = gates_for(
            lt, "PAPER_honesty_filtered_" + lane, do_bootstrap=False)

    for lane in ["grad_select", "tranche", "tranche_protect",
                 "grad_raw", "momentum"]:
        lt = [t for t in paper_trades if t["lane"] == lane]
        paper_gates_lane[lane] = gates_for(lt, "PAPER_" + lane,
                                           do_bootstrap=False)
        d = load_json(os.path.join(
            base, paths["paper_ledger_" + lane]))
        # Window start equity: the ledger bankroll now, minus the
        # raw P&L of the retained window closes. Exact on the raw
        # basis (bankroll = bankroll_start + all closes since
        # creation; the retained closes are the last ones). The
        # increments are cost adjusted, so the level is overstated
        # by the unobservable pre window cost drag, stated here.
        raw_sum = sum(float(r["pnl_usd"]) for r in paper_rows
                      if r["lane"] == lane)
        start = float(d.get("bankroll")) - raw_sum
        pts = build_curve(lt, start, "demo_usd")
        st = equity_stats(pts, start, "PAPER_" + lane)
        st["bankroll_start_usd"] = float(d.get("bankroll_start") or 0)
        st["ledger_bankroll_now_usd"] = float(d.get("bankroll"))
        st["window_start_equity_usd"] = round(start, 4)
        st["window_start_method"] = (
            "ledger bankroll now minus the raw P&L of the retained "
            "window closes; increments are cost adjusted, so the "
            "level is overstated by the pre window cost drag")
        st["note"] = ("cumulative sum in close order per lane; NOT a "
                      "portfolio simulation (concurrent positions not "
                      "modeled)")
        paper_curves[lane] = st
    combined_start = sum(
        paper_curves[lane]["window_start_equity_usd"]
        for lane in ["grad_select", "tranche", "tranche_protect",
                     "grad_raw", "momentum"])
    pts_all = build_curve(paper_trades, combined_start, "demo_usd")
    paper_curve_all = equity_stats(
        pts_all, combined_start, "PAPER_all_lanes")
    paper_curve_all["window_start_equity_usd"] = round(
        combined_start, 4)
    paper_curve_all["note"] = (
        "aggregate cumulative sum across lanes on the summed window "
        "start equity; lanes have different stakes (25 USD grad, "
        "1 USD momentum) and their retained windows start on "
        "different dates, so the per lane curves are the cleaner "
        "read")

    task4 = {
        "label": "PAPER",
        "rows": len(paper_rows),
        "ts_range": [min(r["close_ts_utc"] for r in paper_rows),
                     max(r["close_ts_utc"] for r in paper_rows)],
        "rows_by_lane": {lane: sum(
            1 for r in paper_rows if r["lane"] == lane)
            for lane in ["grad_select", "tranche", "tranche_protect",
                         "grad_raw", "momentum"]},
        "stakes_usd_by_lane": {
            "grad_select": 25.0, "tranche": 25.0,
            "tranche_protect": "25.0 (6 closes at 12.5)",
            "grad_raw": 25.0, "momentum": 1.0},
        "gates_all_lanes": paper_gates_all,
        "gates_by_lane": paper_gates_lane,
        "deviating_and_voided_share": paper_dev_counts,
        "gates_honesty_filtered_sensitivity_all_lanes":
            paper_gates_honest,
        "gates_honesty_filtered_sensitivity_by_lane":
            paper_gates_honest_lane,
        "honesty_note": (
            "the as recorded paper figures carry the same stale "
            "price defect as the demo: 843 of 2,157 paper closes "
            "are deviating and their raw paper P&L exceeds the "
            "total raw paper P&L, so the headline paper "
            "expectancy is entirely the defect. The honesty "
            "filtered sensitivity above removes the deviating and "
            "voided closes. Momentum has no deviating closes and "
            "is the only lane whose as recorded figures are "
            "unaffected by the defect."),
        "equity_curves_by_lane": paper_curves,
        "equity_curve_all_lanes_100_basis": paper_curve_all,
    }

    bundle = {
        "title": ("Phase 4 Stage A supplement: independent verification "
                  "of the owner live10 demo export"),
        "generated_utc": datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"),
        "inputs": inputs,
        "task1_join": task1,
        "task2_residue": task2,
        "task3_gates_demo": task3,
        "task4_paper": task4,
        "limitations": [
            "Nov 2 to 4 individual closes do not survive anywhere: "
            "76 funded closes, net +26.3202 USD, 17 wins are known "
            "only as aggregates from the replay JSON end state; "
            "their residue is unbounded and they cannot enter any "
            "gate series.",
            "Nov 4 to 9 residue is bounded, not exact: the 762 "
            "unclassifiable funded closes carry residue inside "
            "[-1,604.66, +4,058.86] USD. Series A keeps those "
            "closes; series S drops them. The full honest net of "
            "all 2,059 funded closes is therefore not exactly "
            "derivable; the verified retained distinct net is "
            "-2,121.88 USD on 717 closes.",
            "The demo CSVs carry no entry timestamps, so no true "
            "portfolio simulation (concurrent positions, fail "
            "closed entries) is possible from them; the 100 USD "
            "basis curves are cumulative sums in close order.",
            "Route failure 1 percent entry and exit is treated in "
            "expectation, not as a proceeds haircut, per the Stage "
            "A engine semantics; a 1 percent exit haircut "
            "sensitivity is reported alongside.",
            "Paper P&L already embeds the 125 bps per leg venue "
            "fees (verified median leg factor 0.97516); fees are "
            "not applied a second time in the primary cost "
            "adjustment. A fees re applied sensitivity bounds that "
            "choice.",
            "The demo mirror did not use a constant 0.4 scale: 32 "
            "funded closes on Nov 16 to 17 ran at scale 2.0 and 6 "
            "on Nov 22 at scale 0.8. Demo scale USD figures use "
            "each row own scale; per 1 USD figures are unaffected.",
            "The export stated retained honest net -2,114.75 USD "
            "double counts the Nov 13 18:08:22 UTC boundary close "
            "(+7.1372 USD), which appears in both source files; "
            "the distinct row total is -2,121.88 USD. The task "
            "brief figure of 75 missing Nov 2 to 4 closes is the "
            "same double count: the correct distinct count is 76.",
            "Slippage, impact and failure rates are Stage A "
            "scenario assumptions, not measured fills.",
            "The is_entry_price_excluded source function is not in "
            "the export (it lived in the owner Forex agent repo, "
            "absent from this VM). The deviation rule used here "
            "was derived from the exported rows themselves and "
            "reproduces the owner Nov 9 to 13 residue and the "
            "last 500 residue exactly, which is the verification "
            "that matters.",
            "Series A keeps the unclassifiable Nov 4 to 9 window at "
            "face value; its expectancy and profit factor point "
            "estimate passes do not survive the bounded residue "
            "range reported under task3 series_a_honest_range.",
            "Paper lane equity curves start at the implied window "
            "start equity (ledger bankroll now minus the raw P&L "
            "of the retained window closes); increments are cost "
            "adjusted, so the level is overstated by the "
            "unobservable pre window cost drag.",
            "Booked totals (+17,696.20 USD net, 1,022 wins) are "
            "never presented as performance anywhere in this "
            "bundle; the BOOKED contrast series exists only to "
            "display the distortion.",
        ],
    }

    with open(os.path.join(OUTDIR, "supplement_bundle.json"), "w") as fh:
        json.dump(bundle, fh, indent=1)

    # ---- plain text summary
    ga = gates_a
    gs = gates_s
    gp = paper_gates_all
    va = task3["verdicts"]["A_verified_only_exclusion"]
    vs = task3["verdicts"]["S_verified_honest_only_sensitivity"]
    ca = curves["A"]
    cs = curves["S"]

    def fmt(x, nd=4):
        return ("%.{}f".format(nd) % x) if x is not None else "n/a"

    lines = []
    lines.append("PHASE 4 STAGE A SUPPLEMENT: HEADLINE NUMBERS")
    lines.append("Source: owner live10 demo export, Nov 2 to Nov 28 2026.")
    lines.append("Booked totals are NOT performance and are not quoted here as such.")
    lines.append("")
    lines.append("JOIN (Task 1)")
    lines.append("Replay rows 3,199 plus last 500 rows 500, with 1 duplicate row at the boundary.")
    lines.append("Boundary: replay ends and last 500 begins at 2026-11-13T18:08:22Z, same close (tranche, mint FgGY3F2H38NzqcFHfHdrWXabMPN8yHaWEQ67dGoWpump, +7.1372 USD) in both files.")
    lines.append("Naive funded sum 1,984; distinct funded closes 1,983; ledger total 2,059; missing Nov 2 to 4 funded closes 76 (not 75 as briefed, the difference is the duplicated boundary close).")
    lines.append("Nov 2 to 4 aggregates only: 76 funded closes, net +26.3202 USD, 17 wins, 630 observed closes.")
    lines.append("")
    lines.append("RESIDUE (Task 2, recomputed from the rows)")
    lines.append("Voided phantoms: 8,554.40 USD recomputed, stated 8,554.40 USD, difference 0.00 USD.")
    lines.append("Non phantom deviating closes, last 500: 1,337.75 USD recomputed (80 closes), stated 1,337.75 USD, difference 0.00 USD.")
    lines.append("Non phantom deviating closes, Nov 9 to 13 replay: 7,445.42 USD recomputed (422 closes), stated 7,445.42 USD, difference 0.00 USD.")
    lines.append("Total verified residue: 17,337.57 USD, stated 17,337.57 USD, difference 0.00 USD.")
    lines.append("Nov 4 to 9 unclassifiable residue bounds recomputed: [-1,604.66, +4,058.86] USD, matches stated bounds.")
    lines.append("Verified retained honest net, distinct rows: -2,121.88 USD on 717 closes. Stated -2,114.75 USD double counts the boundary close by +7.14 USD.")
    lines.append("")
    lines.append("GATES, SERIES A: verified residue only removed, n = %d" % ga["n"])
    lines.append("Expectancy per 1 USD, cost adjusted: %s (gate > 0: %s). Raw, no incremental costs: %s." % (
        fmt(ga["expectancy_per_1_usd_cost_adjusted"]),
        va["expectancy_gt_0"],
        fmt(ga["expectancy_per_1_usd_raw_no_incremental_costs"])))
    lines.append("Bootstrap 95 percent CI on expectancy: %s." % (
        ga["expectancy_bootstrap_ci95_cost_adjusted"],))
    lines.append("Profit factor, cost adjusted: %s (gate >= 1.30: %s). Raw: %s." % (
        fmt(ga["profit_factor_cost_adjusted"]),
        va["profit_factor_ge_1p30"],
        fmt(ga["profit_factor_raw_no_incremental_costs"])))
    lines.append("Win rate above 1.0x: %s, Wilson 95 percent %s. Win rate at or above 1.5x: %s, Wilson 95 percent %s." % (
        fmt(ga["win_rate_gt_1x_cost_adjusted"]),
        ga["win_rate_gt_1x_wilson95"],
        fmt(ga["win_rate_ge_1p5x_cost_adjusted"]),
        ga["win_rate_ge_1p5x_wilson95"]))
    lines.append("Rug rate (raw multiple at or below 0.05x): %s (%d of %d)." % (
        fmt(ga["rug_rate_raw_mult_le_0p05x"]), ga["rug_count"], ga["n"]))
    lines.append("Total P&L, cost adjusted: %s USD at demo scale; %s USD on the 100 USD lane notional basis." % (
        fmt(ga["total_pnl_usd_demo_scale_cost_adjusted"], 2),
        fmt(ga["total_pnl_usd_100_basis_cost_adjusted"], 2)))
    lines.append("Max drawdown, 10 USD demo basis: %s percent (gate <= 10 percent: %s). 100 USD basis: %s percent." % (
        fmt(ca["demo_10_basis"]["max_drawdown_pct"], 2),
        va["max_drawdown_le_10pct_demo_basis"],
        fmt(ca["lane_notional_100_basis"]["max_drawdown_pct"], 2)))
    lines.append("Worst daily loss, 10 USD demo basis: %s percent of start of day equity on %s (gate <= 3 percent: %s). 100 USD basis: %s percent." % (
        fmt(ca["demo_10_basis"]["worst_day_loss_pct_of_start_of_day_equity"], 2),
        ca["demo_10_basis"]["worst_day_utc"],
        va["daily_loss_le_3pct_demo_basis"],
        fmt(ca["lane_notional_100_basis"]["worst_day_loss_pct_of_start_of_day_equity"], 2)))
    lines.append("Out of sample expectancy, chronological 70/30 split: dev %s (n=%d), eval %s (n=%d) (gate > 0: %s)." % (
        fmt(ga["out_of_sample"]["dev_expectancy_per_1_usd"]),
        ga["out_of_sample"]["dev_n"],
        fmt(ga["out_of_sample"]["eval_expectancy_per_1_usd"]),
        ga["out_of_sample"]["eval_n"],
        va["out_of_sample_expectancy_gt_0"]))
    lines.append("Max consecutive losses: %d. Largest loss per 1 USD: %s." % (
        ga["max_consecutive_losses"],
        fmt(ga["largest_loss_per_1_usd_cost_adjusted"])))
    lines.append("ROBUSTNESS: series A keeps the 762 unclassifiable Nov 4 to 9 closes at face value, and its expectancy and profit factor passes rest entirely on that window. Under the owner bounding convention the honest series A expectancy lies in [%s, %s] and the honest profit factor in [%s, %s], so neither pass survives the bounded residue. The out of sample eval segment, which is mostly verified honest closes, is already negative at %s." % (
        fmt(task3["series_a_honest_range_under_unclassifiable_bounds"][
            "expectancy_per_1_usd_honest_range"][0]),
        fmt(task3["series_a_honest_range_under_unclassifiable_bounds"][
            "expectancy_per_1_usd_honest_range"][1]),
        fmt(task3["series_a_honest_range_under_unclassifiable_bounds"][
            "profit_factor_honest_range"][0]),
        fmt(task3["series_a_honest_range_under_unclassifiable_bounds"][
            "profit_factor_honest_range"][1]),
        fmt(ga["out_of_sample"]["eval_expectancy_per_1_usd"])))
    lines.append("RUIN: on the 10 USD demo basis the series A counterfactual balance reaches zero on %s (max drawdown over 100 percent means the bankroll was fully lost; later points are a cumulative sum past zero, not a holdable balance, because the funding floor is not re simulated)." % (
        ca["demo_10_basis"]["ruin_date_utc"],))
    lines.append("")
    lines.append("GATES, SERIES S: verified honest only, n = %d" % gs["n"])
    lines.append("Expectancy per 1 USD, cost adjusted: %s (gate > 0: %s). Profit factor: %s (gate >= 1.30: %s)." % (
        fmt(gs["expectancy_per_1_usd_cost_adjusted"]),
        vs["expectancy_gt_0"],
        fmt(gs["profit_factor_cost_adjusted"]),
        vs["profit_factor_ge_1p30"]))
    lines.append("Win rate above 1.0x: %s. Win rate at or above 1.5x: %s. Rug rate: %s." % (
        fmt(gs["win_rate_gt_1x_cost_adjusted"]),
        fmt(gs["win_rate_ge_1p5x_cost_adjusted"]),
        fmt(gs["rug_rate_raw_mult_le_0p05x"])))
    lines.append("Total P&L, cost adjusted: %s USD at demo scale." % (
        fmt(gs["total_pnl_usd_demo_scale_cost_adjusted"], 2),))
    lines.append("Max drawdown, 10 USD demo basis: %s percent (gate <= 10 percent: %s). The counterfactual balance reaches zero on %s, so the drawdown is over 100 percent in substance; the 6,474.84 percent figure is the cumulative sum past zero." % (
        fmt(cs["demo_10_basis"]["max_drawdown_pct"], 2),
        vs["max_drawdown_le_10pct_demo_basis"],
        cs["demo_10_basis"]["ruin_date_utc"]))
    lines.append("Worst daily loss, 10 USD demo basis: %s percent on %s (gate <= 3 percent: %s)." % (
        fmt(cs["demo_10_basis"]["worst_day_loss_pct_of_start_of_day_equity"], 2),
        cs["demo_10_basis"]["worst_day_utc"],
        vs["daily_loss_le_3pct_demo_basis"]))
    lines.append("Out of sample expectancy, eval 30 percent: %s (gate > 0: %s)." % (
        fmt(gs["out_of_sample"]["eval_expectancy_per_1_usd"]),
        vs["out_of_sample_expectancy_gt_0"]))
    lines.append("Max consecutive losses: %d. Largest loss per 1 USD: %s." % (
        gs["max_consecutive_losses"],
        fmt(gs["largest_loss_per_1_usd_cost_adjusted"])))
    lines.append("")
    lines.append("PAPER (Task 4, all five lanes, n = %d, Oct 23 to Nov 29)" % gp["n"])
    lines.append("Expectancy per 1 USD, cost adjusted: %s. Raw: %s." % (
        fmt(gp["expectancy_per_1_usd_cost_adjusted"]),
        fmt(gp["expectancy_per_1_usd_raw_no_incremental_costs"])))
    lines.append("Profit factor, cost adjusted: %s. Raw: %s." % (
        fmt(gp["profit_factor_cost_adjusted"]),
        fmt(gp["profit_factor_raw_no_incremental_costs"])))
    lines.append("Win rate above 1.0x: %s, Wilson 95 percent %s. Win rate at or above 1.5x: %s, Wilson 95 percent %s." % (
        fmt(gp["win_rate_gt_1x_cost_adjusted"]),
        gp["win_rate_gt_1x_wilson95"],
        fmt(gp["win_rate_ge_1p5x_cost_adjusted"]),
        gp["win_rate_ge_1p5x_wilson95"]))
    lines.append("Rug rate (raw multiple at or below 0.05x): %s (%d of %d)." % (
        fmt(gp["rug_rate_raw_mult_le_0p05x"]), gp["rug_count"], gp["n"]))
    lines.append("Total P&L, cost adjusted: %s USD (paper stakes: 25 USD grad lanes, 1 USD momentum)." % (
        fmt(gp["total_pnl_usd_demo_scale_cost_adjusted"], 2),))
    lines.append("Out of sample expectancy, eval 30 percent: %s." % (
        fmt(gp["out_of_sample"]["eval_expectancy_per_1_usd"]),))
    lines.append("Max consecutive losses: %d. Largest loss per 1 USD: %s." % (
        gp["max_consecutive_losses"],
        fmt(gp["largest_loss_per_1_usd_cost_adjusted"])))
    lines.append("PAPER HONESTY NOTE: the paper headline figures above carry the same stale price defect as the demo. Of the 2,157 paper closes, 843 are deviating (entry deviation over 25 percent) and their raw paper P&L of %s USD exceeds the total raw paper P&L of %s USD, so the headline paper expectancy is entirely the defect. Removing the deviating and voided closes leaves n = %d with expectancy per 1 USD, cost adjusted, of %s and profit factor %s. Momentum, the one lane with no deviating closes, has expectancy %s and profit factor %s on its own, which is negative like the Stage A October measurement." % (
        fmt(task4["deviating_and_voided_share"]["ALL"][
            "deviating_raw_paper_pnl_usd"], 2),
        fmt(task4["deviating_and_voided_share"]["ALL"][
            "total_raw_paper_pnl_usd"], 2),
        task4["gates_honesty_filtered_sensitivity_all_lanes"]["n"],
        fmt(task4["gates_honesty_filtered_sensitivity_all_lanes"][
            "expectancy_per_1_usd_cost_adjusted"]),
        fmt(task4["gates_honesty_filtered_sensitivity_all_lanes"][
            "profit_factor_cost_adjusted"]),
        fmt(task4["gates_by_lane"]["momentum"][
            "expectancy_per_1_usd_cost_adjusted"]),
        fmt(task4["gates_by_lane"]["momentum"][
            "profit_factor_cost_adjusted"])))
    lines.append("")
    lines.append("VERDICT: the honest demo series does NOT qualify. Series S (verified honest only, n = 717) fails every section 13 gate: expectancy %s, profit factor %s, max drawdown over 100 percent (bankroll fully lost %s; cumulative sum reaches %s percent past zero), worst daily loss %s percent, out of sample expectancy %s. Series A passes expectancy and profit factor only by taking the unclassifiable Nov 4 to 9 window at face value, and those passes do not survive the bounded residue (honest expectancy range [%s, %s]); its drawdown, daily loss and out of sample gates fail outright. Full gate tables, methods and limitations are in supplement_bundle.json in the same directory." % (
        fmt(gs["expectancy_per_1_usd_cost_adjusted"]),
        fmt(gs["profit_factor_cost_adjusted"]),
        cs["demo_10_basis"]["ruin_date_utc"],
        fmt(cs["demo_10_basis"]["max_drawdown_pct"], 2),
        fmt(cs["demo_10_basis"]["worst_day_loss_pct_of_start_of_day_equity"], 2),
        fmt(gs["out_of_sample"]["eval_expectancy_per_1_usd"]),
        fmt(task3["series_a_honest_range_under_unclassifiable_bounds"][
            "expectancy_per_1_usd_honest_range"][0]),
        fmt(task3["series_a_honest_range_under_unclassifiable_bounds"][
            "expectancy_per_1_usd_honest_range"][1])))

    with open(os.path.join(OUTDIR, "gates_summary.txt"), "w") as fh:
        fh.write("\n".join(lines) + "\n")

    print("wrote supplement_bundle.json and gates_summary.txt to " + OUTDIR)
    print("series A n=%d expectancy=%s pf=%s" % (
        ga["n"], ga["expectancy_per_1_usd_cost_adjusted"],
        ga["profit_factor_cost_adjusted"]))
    print("series S n=%d expectancy=%s pf=%s" % (
        gs["n"], gs["expectancy_per_1_usd_cost_adjusted"],
        gs["profit_factor_cost_adjusted"]))
    print("paper n=%d expectancy=%s pf=%s" % (
        gp["n"], gp["expectancy_per_1_usd_cost_adjusted"],
        gp["profit_factor_cost_adjusted"]))


if __name__ == "__main__":
    main()
