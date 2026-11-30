#!/usr/bin/env python3
"""Stage A history builder: pilot cohort OHLCV -> BacktestEngine histories.

Reads scripts/stage_a/data/pilot_cohort.json (plus its raw OHLCV
cache) and writes scripts/stage_a/data/pilot_histories.jsonl, one
engine history record per token, plus a manifest with SHA256 hashes
of every input (frozen-history-evaluation-plan discipline: hash
exact bytes before parsing; strict JSON; no silent dedup).

History record shape (daemon/launch_scanner/backtest.py):
  mint, symbol, chain, source, t0, snapshots, safety_eval_t,
  safety, sentiment, narratives, outcome.
Snapshots are the 1-minute closes: {"t", "price_usd",
"mcap_usd"}. mcap_usd is price-implied from the graduation market
cap of $69,000 (pump.fun migrates at ~$69k mcap): mcap(t) =
69000 * price(t) / entry_price. The engine only uses mcap for the
entry gate (<= $500k), which passes at $69k regardless of a few
thousand dollars of error in the assumption, so the approximation
is immaterial to the result and is stated here, not hidden.

No safety score exists for public-data histories (the live safety
gate cannot be reconstructed from price data), so safety is
{"score": None, "unknown": True} and the runner disables the
safety gate (min_safety_score 0, require_known_safety False).
That is a scope limit, not a fudge: this replay tests the entry
mcap gate + the exit ladder + costs on the graduated cohort, NOT
the live conviction/fusion/safety gate. The full gate is only
testable in Stage B live demo.

No rug label is assigned: a price collapse is the outcome, not a
pre-entry label, and the engine's v2 rug guard requires
contemporaneous provenance the public data does not carry. Tokens
that go to zero are scored as losses through the exit ladder,
which is the conservative treatment.

Series integrity: gaps > max(5x median interval, 300s) are counted
and the record is labeled "sparse-series-gaps-detected" (the
engine's own diagnostic wording); a record with no such gaps is
"journal-whole-no-detected-gaps". Sparse is expected for dead
tokens and does NOT exclude a record: the ladder resolves from
whatever snapshots exist, and the gaps are reported, not hidden.

Usage: python3 scripts/stage_a/build_histories.py [--data DIR]
"""

import argparse
import hashlib
import json
import os
import sys

GRAD_MCAP_USD = 69000.0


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


def load_json_strict(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    return json.loads(raw.decode("utf-8"),
                      object_pairs_hook=_no_dup_object,
                      parse_constant=_bad_const), raw


def build_record(tok, candles):
    snaps = []
    for c in candles:
        ts, _o, _h, _l, close, _v = c
        if not (isinstance(close, (int, float)) and close > 0
                and close == close and abs(close) != float("inf")):
            raise ValueError("bad close %r in %s" % (close, tok["mint"]))
        snaps.append((int(ts), float(close)))
    snaps.sort()
    times = [t for t, _ in snaps]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("non-monotonic timestamps in %s" % tok["mint"])
    entry_price = snaps[0][1]
    entry_t = snaps[0][0]
    out_snaps = []
    for t, px in snaps:
        out_snaps.append({
            "t": t, "price_usd": px,
            "mcap_usd": GRAD_MCAP_USD * px / entry_price,
        })
    gaps = 0
    if len(times) >= 3:
        intervals = sorted(b - a for a, b in zip(times, times[1:]))
        median = intervals[len(intervals) // 2]
        thresh = max(5 * median, 300)
        gaps = sum(1 for d in intervals if d > thresh)
    integrity = ("journal-whole-no-detected-gaps" if gaps == 0
                 else "sparse-series-gaps-detected")
    return {
        "mint": tok["mint"], "symbol": tok.get("symbol") or "",
        "chain": "solana", "source": "graduation",
        "t0": float(entry_t), "snapshots": out_snaps,
        "safety_eval_t": None,
        "safety": {"score": None, "passed": False, "fails": [],
                   "unknown": True},
        "sentiment": None, "narratives": [],
        "outcome": {"peak_mult": None, "peak_t": None, "rug": False,
                    "end_t": float(times[-1]), "recorded_t": float(times[-1])},
        "series_integrity": integrity,
        "series_gaps": gaps,
        "pool": tok["pool"], "dex": tok.get("dex", ""),
        "pool_created_at": tok["pool_created_at"],
        "entry_price_usd": entry_price,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data"))
    args = ap.parse_args()
    data = args.data
    manifest_path = os.path.join(data, "pilot_cohort.json")
    cohort, cohort_raw = load_json_strict(manifest_path)
    inputs = [{"path": "pilot_cohort.json",
               "sha256": hashlib.sha256(cohort_raw).hexdigest(),
               "bytes": len(cohort_raw)}]
    records = []
    excluded = []
    for tok in cohort["tokens"]:
        raw_path = os.path.join(data, tok["raw_file"])
        raw, raw_bytes = load_json_strict(raw_path)
        inputs.append({"path": tok["raw_file"],
                       "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                       "bytes": len(raw_bytes)})
        try:
            rec = build_record(tok, raw["candles"])
        except ValueError as e:
            excluded.append({"mint": tok["mint"], "reason": str(e)})
            print("EXCLUDE %s: %s" % (tok["mint"], e))
            continue
        records.append(rec)
        print("OK %s: %d snapshots, entry $%.3g, gaps=%d, %s"
              % (tok["mint"], len(rec["snapshots"]), rec["entry_price_usd"],
                 rec["series_gaps"], rec["series_integrity"]))
    out_path = os.path.join(data, "pilot_histories.jsonl")
    with open(out_path, "w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, allow_nan=False) + "\n")
    manifest = {
        "generated_utc": cohort["generated_utc"],
        "inputs": inputs,
        "n_histories": len(records),
        "n_excluded": len(excluded),
        "excluded": excluded,
        "histories_sha256": sha256_file(out_path),
        "histories_bytes": os.path.getsize(out_path),
        "grad_mcap_usd_assumption": GRAD_MCAP_USD,
    }
    mpath = os.path.join(data, "pilot_histories_manifest.json")
    with open(mpath, "w") as fh:
        json.dump(manifest, fh, indent=1)
    print("histories: %d -> %s (excluded %d)"
          % (len(records), out_path, len(excluded)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
