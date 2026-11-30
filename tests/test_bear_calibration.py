#!/usr/bin/env python3
"""Bear calibration measurement tests (Phase 3 Wave 2 Batch 11,
item 5).

Covers daemon/launch_scanner/bear_calibration.py and
scripts/bear-calibration-measure:
  * measurement honesty: a perfectly calibrated toy set
    measures calibrated; a deliberately miscalibrated set
    measures miscalibrated; too few evaluations is
    insufficient_data
  * predicted-vs-observed: per-band observed win rate against
    the score's implied win probability (1 - score/100), and
    the Brier score is lower for the calibrated set
  * durable journal: record_from_closes scores stored closes
    (eval-only), journals them with outcomes, and re-recording
    skips duplicates; forward-window closes are excluded
  * the gate stays off: BEAR_GATE_THRESHOLD is None, and the
    measurement script reports the gate off
No network. Plain script — run directly, not via pytest.
"""
import os
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import importlib.util
import json
import os
import sys
import tempfile

REPO = _REPO_ROOT
sys.path.insert(0, os.path.join(REPO, "daemon", "launch_scanner"))
sys.path.insert(0, REPO)

from daemon.launch_scanner import bear_calibration as BC
from daemon.launch_scanner import grad_select as GS
from tests.fixture_guarantee import admit_in_script_process
admit_in_script_process(GS)

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        fails.append(name)


def _evals(band_scores_wins):
    """Toy evaluations: [(score, wins, n), ...] per band."""
    out = []
    for score, wins, n in band_scores_wins:
        for i in range(n):
            out.append({"bear_score": score, "win": i < wins})
    return out


# A perfectly calibrated toy set: 10 evals per band at the band
# midpoint, wins exactly matching the implied win probability
# (1 - score/100): 0-19 -> 9/10, 20-39 -> 7/10, 40-59 -> 5/10,
# 60-79 -> 3/10, 80-100 -> 1/10. Band predictions use the band
# midpoint, so bands with a .5 midpoint (0-19 -> 9.5) predict
# 0.905, not 0.900: the residual error there is 0.005, not 0.
CALIBRATED = _evals([(10, 9, 10), (30, 7, 10), (50, 5, 10),
                     (70, 3, 10), (90, 1, 10)])
res = BC.measure_evaluations(CALIBRATED)
check("measure: calibrated toy set verdict is calibrated",
      res["verdict"] == "calibrated")
check("measure: calibrated set has 50 evaluations, 25 wins",
      res["evaluations"] == 50 and res["wins"] == 25)
check("measure: calibrated band errors are at most 0.005",
      all(b["abs_error"] is not None
          and b["abs_error"] <= 0.005
          for b in res["bands"].values()))
check("measure: calibrated band 0-19 observed 0.9, predicted "
      "0.905",
      res["bands"]["0-19"]["win_rate"] == 0.9
      and res["bands"]["0-19"]["predicted_win_rate"] == 0.905)
check("measure: calibrated band 80-100 observed 0.1, "
      "predicted 0.1",
      res["bands"]["80-100"]["win_rate"] == 0.1
      and res["bands"]["80-100"]["predicted_win_rate"] == 0.1)
check("measure: Brier is a number in [0, 1]",
      isinstance(res["brier"], float)
      and 0.0 <= res["brier"] <= 1.0)

# A deliberately miscalibrated toy set: the low-bear band loses
# almost always and the high-bear band wins almost always — the
# score's implied probabilities are backwards.
MISCALIBRATED = _evals([(10, 1, 10), (30, 3, 10), (50, 5, 10),
                        (70, 7, 10), (90, 9, 10)])
res_bad = BC.measure_evaluations(MISCALIBRATED)
check("measure: miscalibrated toy set verdict is miscalibrated",
      res_bad["verdict"] == "miscalibrated")
check("measure: miscalibrated band 0-19 error is 0.805",
      res_bad["bands"]["0-19"]["abs_error"] == 0.805)
check("measure: Brier is worse (higher) for the miscalibrated "
      "set",
      res_bad["brier"] > res["brier"])

# Too few evaluations: no verdict either way.
res_few = BC.measure_evaluations(_evals([(10, 1, 1)]))
check("measure: 1 evaluation is insufficient_data",
      res_few["verdict"] == "insufficient_data")
res_empty = BC.measure_evaluations([])
check("measure: empty set is insufficient_data",
      res_empty["verdict"] == "insufficient_data")
check("measure: empty set never raises, bands are present",
      len(res_empty["bands"]) == 5)

# Predicted win rate: the score's own scale semantics.
check("predicted: score 0 implies win prob 1.0",
      BC.predicted_win_rate(0) == 1.0)
check("predicted: score 100 implies win prob 0.0",
      BC.predicted_win_rate(100) == 0.0)
check("predicted: score 45 implies win prob 0.55",
      BC.predicted_win_rate(45) == 0.55)
check("band label: 45 is 40-59, 5 is 0-19, 99 is 80-100",
      BC.band_label(45) == "40-59"
      and BC.band_label(5) == "0-19"
      and BC.band_label(99) == "80-100")

# ---------------- durable journal round trip -------------------
_home = tempfile.mkdtemp(prefix="bear-cal-journal-")


def _close(mint, pnl, sel, close_ts=2000.0):
    return {"mint": mint, "symbol": "T", "pnl_usd": pnl,
            "entry_ts": 1000.0, "close_ts": close_ts,
            "closed_reason": "test",
            "entry_features": {"select": dict(sel)}}


_fixture = [
    _close("A", 20.0,
           {"deployer_launches_24h": 1, "ticker_others_24h": 0,
            "ttg_s": 35.0, "curve_trades": 80, "grad_age_s": 0.2}),
    _close("B", -10.0,
           {"deployer_launches_24h": 0, "ticker_others_24h": 0,
            "ttg_s": 35.0, "curve_trades": 80,
            "grad_age_s": 120.0}),
    _close("C", -15.0,
           {"deployer_launches_24h": 0, "ticker_others_24h": 2,
            "ttg_s": 700.0, "curve_trades": 200,
            "grad_age_s": 120.0}),
    _close("D", 5.0,
           {"deployer_launches_24h": 1, "ticker_others_24h": 1,
            "ttg_s": 300.0, "curve_trades": 150,
            "grad_age_s": 10.0}),
]
rec = BC.record_from_closes(_home, "grad_select", _fixture)
check("journal: 4 fixture closes recorded",
      rec["recorded"] == 4 and rec["skipped_duplicate"] == 0
      and rec["excluded_forward"] == 0)
check("journal: file exists at the canonical path",
      os.path.exists(BC.journal_path(_home)))
rows = BC.load_journal(_home, lane="grad_select")
check("journal: 4 rows load back with scores and outcomes",
      len(rows) == 4
      and all("bear_score" in r and "win" in r for r in rows)
      and sum(1 for r in rows if r["win"]) == 2)
rec2 = BC.record_from_closes(_home, "grad_select", _fixture)
check("journal: re-recording is idempotent (0 new, 4 skipped)",
      rec2["recorded"] == 0 and rec2["skipped_duplicate"] == 4)
measured = BC.measure(_home, lane="grad_select")
check("measure: journal measures 4 evaluations",
      measured["evaluations"] == 4)
check("measure: 4 evaluations is insufficient_data (min_n 10)",
      measured["verdict"] == "insufficient_data")

# Forward-window exclusion: closes at/after the forward start
# never enter the journal (point-in-time rule).
_home2 = tempfile.mkdtemp(prefix="bear-cal-fwd-")
rec3 = BC.record_from_closes(
    _home2, "grad_select", _fixture, forward_start_ts=2000.0)
check("journal: forward-window closes are excluded, none "
      "recorded",
      rec3["recorded"] == 0 and rec3["excluded_forward"] == 4)
check("journal: forward exclusion leaves an empty journal",
      BC.load_journal(_home2) == [])

# ---------------- gate stays off -------------------------------
check("gate: BEAR_GATE_THRESHOLD is still None (journal-only)",
      GS.BEAR_GATE_THRESHOLD is None)

# ---------------- script wrapper -------------------------------
from importlib.machinery import SourceFileLoader
_spec = importlib.util.spec_from_loader(
    "bear_calibration_measure",
    SourceFileLoader("bear_calibration_measure",
                     os.path.join(REPO, "scripts",
                                  "bear-calibration-measure")))
MEAS = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(MEAS)

_home3 = tempfile.mkdtemp(prefix="bear-cal-script-")
with open(os.path.join(_home3, "grad_select_ledger.json"),
          "w") as f:
    json.dump({"closes": _fixture}, f)
import io
import contextlib
_buf = io.StringIO()
with contextlib.redirect_stdout(_buf):
    rc = MEAS.main(["--lane", "grad_select", "--home", _home3])
out = _buf.getvalue()
check("script: main exits 0 on a fixture ledger", rc == 0)
check("script: journal backfilled from the ledger (4 recorded)",
      "4 recorded" in out)
check("script: measurement printed with a verdict",
      "verdict insufficient_data" in out)
check("script: gate reported OFF",
      "gate: OFF" in out)
check("script: journal file created by the run",
      os.path.exists(BC.journal_path(_home3)))

print()
if fails:
    print("FAILURES: %d" % len(fails))
    for f in fails:
        print("  FAIL " + f)
    sys.exit(1)
print("ALL BEAR CALIBRATION TESTS PASSED")
