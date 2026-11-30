"""Tests for the hard-stop exit rule and exit_t in daemon/launch_scanner/backtest.py.

The hard stop is the live grad ladder's -50% stop (limit_exits.py
DEFAULT_HARD_STOP_MULT = 0.50, filled at stop * 0.95 per the
exit-study stop-fill haircut). Before this change the replay engine
had no hard stop: a token that fell straight to zero rode to the
time stop instead of stopping out at 0.5x, which misstates the live
ladder's loss profile. exit_t records when each trade's exit
completed, which the Stage A portfolio layer needs for its equity
curve; it must be present on every trade record.
"""

import importlib.util
import unittest
from pathlib import Path

_BT = (Path(__file__).resolve().parents[1]
       / "daemon" / "launch_scanner" / "backtest.py")


def _load():
    spec = importlib.util.spec_from_file_location(
        "launch_scanner_backtest", str(_BT))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


backtest = _load()


def _hist(prices, t_step=60.0):
    snaps = []
    for i, p in enumerate(prices):
        snaps.append({"t": i * t_step, "price_usd": p,
                      "mcap_usd": 10000.0, "liq_usd": 20000.0})
    return {
        "mint": "MINT%d" % len(prices), "symbol": "T", "chain": "solana",
        "source": "pumpfun", "t0": 0.0, "snapshots": snaps,
        "safety_eval_t": 0.0,
        "safety": {"score": 80.0, "passed": True, "fails": [],
                   "unknown": False},
        "sentiment": None, "narratives": [],
        "outcome": {"peak_mult": max(prices), "peak_t": 0.0,
                    "rug": False, "end_t": len(prices) * t_step,
                    "recorded_t": 0.0},
    }


def _engine(exit_rules=None):
    entry = {"min_safety_score": 50.0, "require_known_safety": True,
             "max_entry_mcap_usd": 500000.0}
    exitr = {"tp_ladder": [], "trailing_stop_pct": 30.0,
             "time_stop_h": 24.0, "hard_stop_mult": 0.5}
    if exit_rules is not None:
        exitr.update(exit_rules)
    return backtest.BacktestEngine(entry_rules=entry, exit_rules=exitr)


class HardStopTest(unittest.TestCase):
    def test_hard_stop_fires_on_straight_fall(self):
        # 1.0 -> 0.4: below the 0.5 stop; remainder fills at
        # 0.5 * 0.95 = 0.475 (exit-study stop-fill haircut).
        r = _engine().run([_hist([1.0, 0.4])])
        trade = r["trades"][0]
        self.assertEqual(trade["exit_reason"], "hard-stop")
        self.assertAlmostEqual(trade["proceeds_mult"], 0.475, places=6)
        self.assertEqual(trade["exit_t"], 60.0)

    def test_hard_stop_checked_before_trailing(self):
        # Peak 2.0 arms the trailing stop; the next quote gaps to
        # 0.4, below both the trail trigger (1.4) and the hard stop
        # (0.5). The hard stop wins: no trail fill is credited for
        # a price the market never traded near.
        r = _engine().run([_hist([1.0, 2.0, 0.4])])
        trade = r["trades"][0]
        self.assertEqual(trade["exit_reason"], "hard-stop")
        self.assertAlmostEqual(trade["proceeds_mult"], 0.475, places=6)

    def test_trailing_still_wins_on_gradual_fall(self):
        # Peak 2.0, gradual fall to 1.3: below the trail trigger
        # (1.4) but above the hard stop (0.5) -> trailing exit.
        r = _engine().run([_hist([1.0, 2.0, 1.8, 1.3])])
        trade = r["trades"][0]
        self.assertEqual(trade["exit_reason"], "trailing")
        self.assertAlmostEqual(trade["proceeds_mult"], 1.3, places=6)

    def test_hard_stop_disabled_by_default(self):
        # Without hard_stop_mult the engine keeps its old behavior:
        # a straight fall rides to the final snapshot.
        eng = _engine(exit_rules={"hard_stop_mult": None})
        r = eng.run([_hist([1.0, 0.4])])
        trade = r["trades"][0]
        self.assertEqual(trade["exit_reason"], "final")
        self.assertAlmostEqual(trade["proceeds_mult"], 0.4, places=6)

    def test_grad_ladder_with_hard_stop(self):
        # Live grad ladder: 50% at 2x, 25% at 3x, remainder trails;
        # hard stop 0.5x. 1.0 -> 2.0 -> 3.0 -> 0.4:
        # 0.5*2.0 + 0.25*3.0 + 0.25*0.475 = 1.86875.
        eng = _engine(exit_rules={
            "tp_ladder": [(2.0, 0.5), (3.0, 0.25)],
            "trailing_stop_pct": 30.0, "time_stop_h": 24.0,
            "hard_stop_mult": 0.5})
        r = eng.run([_hist([1.0, 2.0, 3.0, 0.4])])
        trade = r["trades"][0]
        self.assertEqual(trade["exit_reason"], "hard-stop")
        # Trade records round proceeds to 4 places: 1.86875 -> 1.8687.
        self.assertAlmostEqual(trade["proceeds_mult"], 1.8687, places=4)
        self.assertEqual(trade["exit_t"], 180.0)

    def test_exit_t_on_time_stop(self):
        eng = _engine(exit_rules={"tp_ladder": [], "time_stop_h": 0.0})
        r = eng.run([_hist([1.0, 1.5, 3.0])])
        trade = r["trades"][0]
        self.assertEqual(trade["exit_reason"], "time-stop")
        self.assertEqual(trade["exit_t"], 60.0)

    def test_exit_t_on_tp_all(self):
        eng = _engine(exit_rules={
            "tp_ladder": [(2.0, 0.5), (5.0, 0.5)],
            "hard_stop_mult": None})
        r = eng.run([_hist([1.0, 2.0, 5.0])])
        trade = r["trades"][0]
        self.assertEqual(trade["exit_reason"], "tp-all")
        self.assertAlmostEqual(trade["proceeds_mult"], 3.5, places=6)
        self.assertEqual(trade["exit_t"], 120.0)

    def test_exit_t_present_on_every_trade(self):
        r = _engine().run([_hist([1.0, 1.2, 0.9]),
                           _hist([1.0, 2.0, 5.0, 1.0])])
        for trade in r["trades"]:
            self.assertIn("exit_t", trade)
            self.assertGreaterEqual(trade["exit_t"], trade["entry_t"])


if __name__ == "__main__":
    unittest.main()
