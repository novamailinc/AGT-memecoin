"""Tests for the Stage A portfolio layer (scripts/stage_a/run_validation.py).

The portfolio simulates the lane-notional paper account over engine
trades: $100 starting bankroll, $25 stakes, fail-closed entries
when cash < stake, exits credit stake * proceeds_mult, open
positions marked to market from their snapshot series, equity
sampled at events and UTC midnights. Rules under test: final
equity and return arithmetic, max drawdown, worst day, refused
entries, and mark-to-market revaluation between events.
"""

import importlib.util
import unittest
from pathlib import Path

_RV = (Path(__file__).resolve().parents[1]
       / "scripts" / "stage_a" / "run_validation.py")


def _load():
    spec = importlib.util.spec_from_file_location(
        "stage_a_run_validation", str(_RV))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rv = _load()


def _hist(mint, snaps):
    # snaps: [(t, price_usd)]
    return {"mint": mint,
            "snapshots": [{"t": t, "price_usd": p} for t, p in snaps]}


def _trade(mint, entry_t, exit_t, proceeds_mult, entry_price=1.0):
    return {"mint": mint, "entry_t": entry_t, "exit_t": exit_t,
            "proceeds_mult": proceeds_mult, "entry_price": entry_price}


class TestPortfolio(unittest.TestCase):
    def test_single_losing_trade(self):
        h = _hist("AAA", [(0, 1.0), (7200, 0.5)])
        tr = _trade("AAA", 0, 7200, 0.5)
        p = rv.portfolio([tr], [h])
        self.assertEqual(p["final_equity_usd"], 87.5)
        self.assertEqual(p["total_return_pct"], -12.5)
        self.assertEqual(p["max_drawdown_pct"], 12.5)
        self.assertEqual(p["worst_day_loss_usd"], 12.5)
        self.assertEqual(p["n_refused_entries"], 0)

    def test_refused_entry_when_cash_insufficient(self):
        # Five $25 entries against $100: the fifth is refused.
        h = _hist("AAA", [(0, 1.0), (100, 1.0)])
        trades = [_trade("AAA", i, 100, 1.0) for i in range(5)]
        p = rv.portfolio(trades, [h])
        self.assertEqual(p["n_refused_entries"], 1)
        self.assertEqual(p["n_trades"], 5)
        self.assertEqual(p["final_equity_usd"], 100.0)
        self.assertEqual(p["refused_entries"][0]["reason"],
                         "insufficient-cash")

    def test_mark_to_market_between_events(self):
        # Position 1 doubles by t=3600; the equity at the second
        # entry must reflect it (cash 50 + pos1 50 + pos2 25 = 125),
        # and the peak-to-final drawdown must be measured from 125.
        # Trade 2 enters at the $2.00 price, so its own entry
        # price is $2.00, not the history's first price.
        h = _hist("AAA", [(0, 1.0), (3600, 2.0), (7200, 0.5)])
        trades = [_trade("AAA", 0, 7200, 0.5, entry_price=1.0),
                  _trade("AAA", 3600, 7200, 0.5, entry_price=2.0)]
        p = rv.portfolio(trades, [h])
        peak = max(eq for _t, eq in p["equity_curve"])
        self.assertEqual(peak, 125.0)
        self.assertEqual(p["final_equity_usd"], 75.0)
        self.assertEqual(p["max_drawdown_pct"], 40.0)

    def test_empty_trades_stays_flat(self):
        p = rv.portfolio([], [])
        self.assertEqual(p["final_equity_usd"], 100.0)
        self.assertEqual(p["total_return_pct"], 0.0)
        self.assertEqual(p["max_drawdown_pct"], 0.0)
        self.assertEqual(p["equity_curve"], [])


if __name__ == "__main__":
    unittest.main()
