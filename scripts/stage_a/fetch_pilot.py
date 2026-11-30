#!/usr/bin/env python3
"""Stage A pilot cohort acquisition (read-only market data, no trading).

Enumerates the pump.fun graduations that can be replayed RIGHT NOW
with a complete 24h post-graduation price history, from the free
public endpoints reachable on this VM:

  Source A: the repo's own realstack capture
    (tests/realstack/data/capture-20261125T064432Z.jsonl) — the one
    graduation the scanner itself picked on 2026-11-25.
  Source B: DexScreener token-profiles/latest — the newest profiled
    tokens; kept only when the token's PumpSwap pair was created at
    least 24h before the run (so a full 24h replay window exists)
    and the creation timestamp is sane (< 30 days old).

Known limits (recorded here so the report can cite them, not hide
them): GeckoTerminal new_pools caps free-tier paging at page 10
(~200 pools, ~10 minutes of creations), pump.fun's own API is
Cloudflare-blocked from this VM, and GMGN is blocked too — so no
unbiased multi-day graduation cohort is enumerable from free
endpoints today. The pilot is therefore SMALL (single digits) and
single-regime: it demonstrates the replay machinery end to end on
real data and checks direction, it is NOT qualification evidence.
The unbiased multi-day cohort needs the live collector
(collect_graduations.py) plus a 24h wait for price history; that
replay is follow-up work, not this run.

For every kept token this script fetches 1-minute OHLCV from the
PumpSwap pool from pool creation through creation + 24h
(GeckoTerminal, free, no key) and writes a raw cache plus a cohort
manifest. One-minute closes are used because memecoin graduations
move inside a single 5-minute candle. Resumable: cached files are
reused, never re-fetched. Rate limited to ~2s between calls
(GeckoTerminal free tier).

Usage: python3 scripts/stage_a/fetch_pilot.py [--out DIR]
Output: <out>/pilot_cohort.json (manifest) and <out>/raw/<mint>.json.
"""

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
MERGED = os.path.dirname(os.path.dirname(HERE))
CAPTURE = os.path.join(
    MERGED, "tests", "realstack", "data",
    "capture-20261125T064432Z.jsonl")

DEX_PROFILES = "https://api.dexscreener.com/token-profiles/latest/v1"
DEX_PAIRS = "https://api.dexscreener.com/token-pairs/v1/solana/%s"
GT_POOLS = ("https://api.geckoterminal.com/api/v2/networks/solana/"
            "tokens/%s/pools?page=1")
GT_OHLCV = ("https://api.geckoterminal.com/api/v2/networks/solana/"
            "pools/%s/ohlcv/minute?aggregate=1&limit=1000"
            "&before_timestamp=%d")

WINDOW_S = 24 * 3600
MAX_AGE_S = 30 * 24 * 3600
# A token is replayable when its series resolves the exit ladder:
# at least 3 one-minute candles, the first within 10 minutes of pool
# creation (the grad lane only enters pools <= 10 minutes old), and
# the last at least 6h after entry (or the trade resolves earlier).
# Five-minute candles were tried first and rejected: memecoin
# graduations move inside a single 5-minute candle (the Nov 25
# pick lost 96% inside its first 5-minute candle), so 1-minute
# closes are the coarsest honest granularity. One-minute closes
# still miss intra-minute moves; that residual is recorded in the
# report, not hidden.
MIN_CANDLES = 3
MAX_FIRST_SNAP_S = 600
MIN_LAST_SNAP_S = 6 * 3600


def fetch_json(url, tries=4):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "Mozilla/5.0",
                              "Accept-Encoding": "identity"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except Exception as e:  # noqa: BLE001 - retry then report
            last = e
            time.sleep(2 + i)
    raise RuntimeError("fetch failed %s: %s" % (url, last))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_pool(mint):
    """Return (pool_address, created_epoch, dex) for the token's
    graduation pool, or None. Prefers the earliest PumpSwap pool
    (the modern graduation venue); falls back to the earliest
    Raydium pool (the legacy venue). DexScreener's token-pairs
    endpoint does not reliably index these pairs, so GeckoTerminal's
    token-pools endpoint is the resolver."""
    import datetime
    d = fetch_json(GT_POOLS % mint)
    cands = []
    for p in d.get("data", []):
        dex = p.get("relationships", {}).get("dex", {}).get("data", {}).get("id")
        if dex not in ("pumpswap", "raydium"):
            continue
        created = p.get("attributes", {}).get("pool_created_at")
        addr = p["id"].split("_", 1)[1] if "_" in p["id"] else p["id"]
        if not created or not addr:
            continue
        try:
            ts = datetime.datetime.strptime(
                created, "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            continue
        cands.append((dex, ts, addr))
    if not cands:
        return None
    cands.sort(key=lambda c: (0 if c[0] == "pumpswap" else 1, c[1]))
    dex, ts, addr = cands[0]
    return addr, ts, dex


def fetch_ohlcv(pool, created_at, raw_path):
    """1-minute candles from pool creation through +24h. Returns the
    candle list (each [ts, open, high, low, close, volume]).
    Two paged calls (limit 1000 each) cover the 1440 minutes."""
    if os.path.exists(raw_path):
        with open(raw_path) as fh:
            return json.load(fh)["candles"]
    end = int(created_at + WINDOW_S)
    all_cl = []
    before = end
    for _ in range(2):
        d = fetch_json(GT_OHLCV % (pool, before))
        cl = d.get("data", {}).get("attributes", {}).get("ohlcv_list", [])
        if not cl:
            break
        all_cl.extend(cl)
        before = min(c[0] for c in cl) - 1
        if min(c[0] for c in cl) <= int(created_at):
            break
        time.sleep(2)
    seen_ts = set()
    cl = []
    for c in sorted(all_cl, key=lambda x: x[0]):
        if c[0] < int(created_at) or c[0] in seen_ts:
            continue
        seen_ts.add(c[0])
        cl.append(c)
    with open(raw_path, "w") as fh:
        json.dump({"pool": pool, "created_at": created_at,
                   "candles": cl}, fh)
    return cl


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "data"))
    args = ap.parse_args()
    out = args.out
    raw_dir = os.path.join(out, "raw")
    os.makedirs(raw_dir, exist_ok=True)
    now = time.time()
    cohort = []
    seen = set()

    def add(mint, pool, created_at, source, symbol="", dex=""):
        if mint in seen:
            return "duplicate"
        seen.add(mint)
        raw_path = os.path.join(raw_dir, mint + ".json")
        try:
            cl = fetch_ohlcv(pool, created_at, raw_path)
        except Exception as e:  # noqa: BLE001 - record, do not abort
            print("FAIL %s (%s): %s" % (mint, source, e))
            return "fetch-failed"
        if len(cl) < MIN_CANDLES:
            print("SKIP %s (%s): only %d candles in 24h window"
                  % (mint, source, len(cl)))
            return "short-window"
        first_off = cl[0][0] - int(created_at)
        last_off = cl[-1][0] - int(created_at)
        if first_off > MAX_FIRST_SNAP_S:
            print("SKIP %s (%s): first candle %ds after creation "
                  "(lane only enters <=600s)" % (mint, source, first_off))
            return "late-first-snapshot"
        if last_off < MIN_LAST_SNAP_S:
            print("SKIP %s (%s): last candle only %ds after creation"
                  % (mint, source, last_off))
            return "short-window"
        cohort.append({
            "mint": mint, "symbol": symbol, "pool": pool, "dex": dex,
            "pool_created_at": int(created_at), "source": source,
            "n_candles": len(cl),
            "raw_file": os.path.relpath(raw_path, out),
            "raw_sha256": sha256_file(raw_path),
            "raw_bytes": os.path.getsize(raw_path),
        })
        print("OK %s (%s): %d candles from %s"
              % (mint, source, len(cl),
                 time.strftime("%Y-%m-%dT%H:%M:%SZ",
                               time.gmtime(created_at))))
        return "ok"

    # Source A: the scanner's own Nov 25 pick.
    picked = None
    with open(CAPTURE) as fh:
        for line in fh:
            r = json.loads(line)
            if r.get("picked_mints"):
                picked = r["picked_mints"][0]
    if picked:
        try:
            got = resolve_pool(picked)
        except Exception as e:  # noqa: BLE001 - record, continue
            print("SKIP %s (realstack): pool lookup failed: %s" % (picked, e))
            got = None
        if got:
            pool, created_ts, dex = got
            add(picked, pool, created_ts, "realstack-2026-11-25", dex=dex)
            time.sleep(2)
        else:
            print("SKIP %s (realstack): no PumpSwap/Raydium pool" % picked)

    # Source B: newest DexScreener profiles with a >=24h-old graduation pool.
    profiles = fetch_json(DEX_PROFILES)
    for p in profiles:
        mint = p.get("tokenAddress") or ""
        if not mint.endswith("pump") or mint in seen:
            continue
        try:
            got = resolve_pool(mint)
        except Exception as e:  # noqa: BLE001 - record, continue
            print("SKIP %s (profiles): pool lookup failed: %s" % (mint, e))
            continue
        if not got:
            print("SKIP %s (profiles): no PumpSwap/Raydium pool" % mint)
            continue
        pool, created_ts, dex = got
        age = now - created_ts
        if age < WINDOW_S or age > MAX_AGE_S:
            print("SKIP %s (profiles): %s pool age %.1fh, need 24h-30d"
                  % (mint, dex, age / 3600.0))
            continue
        add(mint, pool, created_ts, "dexscreener-profiles",
            p.get("description", "")[:32], dex=dex)
        time.sleep(2)

    manifest = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                time.gmtime(now)),
                "window_s": WINDOW_S,
                "n_tokens": len(cohort),
                "tokens": cohort}
    mpath = os.path.join(out, "pilot_cohort.json")
    with open(mpath, "w") as fh:
        json.dump(manifest, fh, indent=1)
    print("cohort: %d tokens -> %s" % (len(cohort), mpath))
    return 0


if __name__ == "__main__":
    sys.exit(main())
