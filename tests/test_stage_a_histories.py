"""Tests for the Stage A history builder (scripts/stage_a/build_histories.py).

The builder turns 1-minute OHLCV candles into BacktestEngine
history records. Rules under test: mcap at entry is the $69,000
graduation assumption, snapshots sort by time, duplicate
timestamps and bad closes are rejected, gaps are counted and
labeled, and no rug label is ever assigned (a price collapse is
the outcome, not a pre-entry label).
"""

import importlib.util
import unittest
from pathlib import Path

_BH = (Path(__file__).resolve().parents[1]
       / "scripts" / "stage_a" / "build_histories.py")


def _load():
    spec = importlib.util.spec_from_file_location(
        "stage_a_build_histories", str(_BH))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bh = _load()


def _tok():
    return {"mint": "AAA111", "symbol": "", "pool": "POOL1",
            "dex": "pumpswap", "pool_created_at": 1000}


def _candles():
    # (ts, open, high, low, close, volume)
    return [(1000, 1.0, 1.0, 1.0, 1.0, 10.0),
            (1060, 1.0, 2.0, 1.0, 2.0, 10.0),
            (1120, 2.0, 2.0, 1.5, 1.5, 10.0)]


class TestBuildRecord(unittest.TestCase):
    def test_entry_mcap_is_graduation_assumption(self):
        rec = bh.build_record(_tok(), _candles())
        self.assertEqual(rec["snapshots"][0]["mcap_usd"], 69000.0)
        self.assertEqual(rec["entry_price_usd"], 1.0)
        self.assertEqual(rec["snapshots"][1]["mcap_usd"], 138000.0)

    def test_snapshots_sorted_and_monotonic(self):
        shuffled = [_candles()[2], _candles()[0], _candles()[1]]
        rec = bh.build_record(_tok(), shuffled)
        times = [s["t"] for s in rec["snapshots"]]
        self.assertEqual(times, [1000, 1060, 1120])

    def test_no_gaps_label_when_dense(self):
        rec = bh.build_record(_tok(), _candles())
        self.assertEqual(rec["series_gaps"], 0)
        self.assertEqual(rec["series_integrity"],
                         "journal-whole-no-detected-gaps")

    def test_gap_counted_and_labeled(self):
        candles = [(1000, 1.0, 1.0, 1.0, 1.0, 10.0),
                   (1060, 1.0, 1.0, 1.0, 1.0, 10.0),
                   (1120, 1.0, 1.0, 1.0, 1.0, 10.0),
                   (1180, 1.0, 1.0, 1.0, 1.0, 10.0),
                   (10000, 1.0, 1.0, 1.0, 0.5, 10.0)]
        rec = bh.build_record(_tok(), candles)
        self.assertEqual(rec["series_gaps"], 1)
        self.assertEqual(rec["series_integrity"],
                         "sparse-series-gaps-detected")

    def test_duplicate_timestamp_rejected(self):
        candles = [(1000, 1.0, 1.0, 1.0, 1.0, 10.0),
                   (1000, 1.0, 1.0, 1.0, 1.0, 10.0)]
        with self.assertRaises(ValueError):
            bh.build_record(_tok(), candles)

    def test_bad_close_rejected(self):
        for bad in (0.0, -1.0, float("nan"), float("inf")):
            candles = [(1000, 1.0, 1.0, 1.0, bad, 10.0)]
            with self.assertRaises(ValueError):
                bh.build_record(_tok(), candles)

    def test_no_rug_label_assigned(self):
        # Even a token that collapses 96% is not labeled rug: the
        # collapse is the outcome, scored as a loss by the ladder.
        candles = [(1000, 1.0, 1.0, 1.0, 1.0, 10.0),
                   (1060, 1.0, 1.0, 1.0, 0.04, 10.0)]
        rec = bh.build_record(_tok(), candles)
        self.assertFalse(rec["outcome"]["rug"])

    def test_safety_unknown_and_gate_disabled_shape(self):
        rec = bh.build_record(_tok(), _candles())
        self.assertIsNone(rec["safety"]["score"])
        self.assertTrue(rec["safety"]["unknown"])


if __name__ == "__main__":
    unittest.main()
