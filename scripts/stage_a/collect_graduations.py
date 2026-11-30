#!/usr/bin/env python3
"""Stage A follow-up collector: live graduation cohort for the
multi-day replay.

The Stage A pilot (2026-11-30) could only enumerate a single
replayable graduation: free public endpoints cap new-pool paging
at ~200 pools (~10 minutes of creations) and a replay needs a
full 24h post-entry window, so graduations collected today cannot
be fully replayed until tomorrow. This collector closes that gap
by polling GeckoTerminal new_pools pages 1-10 every 5 minutes and
appending each previously unseen PumpSwap pool (with its base mint)
to a JSONL ledger. After 3+ days of running, the ledger holds an
unbiased multi-day graduation cohort, which a later run of
fetch_pilot.py (extended to read this ledger) can replay.

NOT run during Stage A: it needs days of continuous runtime and
its output is follow-up evidence, not Stage A evidence. Run it
from a persistent host, not this VM's reboot-prone sandbox.

Usage: python3 scripts/stage_a/collect_graduations.py [--out FILE]
       [--interval S] [--once]
Output ledger: scripts/stage_a/data/graduations_collected.jsonl
(one JSON object per pool: pool address, base mint, dex, created
timestamp, first-seen timestamp).
"""

import argparse
import json
import os
import time
import urllib.request

GT_NEW = ("https://api.geckoterminal.com/api/v2/networks/solana/"
          "new_pools?page=%d")
UA = {"User-Agent": "stage-a-collector/1.0"}


def fetch_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def poll(out_path):
    seen = set()
    if os.path.exists(out_path):
        with open(out_path) as fh:
            for line in fh:
                line = line.strip()
                if line:
                    seen.add(json.loads(line)["pool"])
    added = 0
    with open(out_path, "a") as fh:
        for page in range(1, 11):
            try:
                d = fetch_json(GT_NEW % page)
            except Exception as e:
                print("page %d fetch failed: %s" % (page, e))
                break
            for item in d.get("data", []):
                attr = item.get("attributes", {})
                if attr.get("dex_id") != "pumpswap":
                    continue
                pool = item["id"].split("_", 1)[1]
                if pool in seen:
                    continue
                rel = item.get("relationships", {})
                mint = rel.get("base_token", {}).get("data", {}).get("id", "")
                mint = mint.split("_", 1)[1] if "_" in mint else mint
                rec = {"pool": pool, "mint": mint, "dex": "pumpswap",
                       "pool_created_at": attr.get("pool_created_at"),
                       "first_seen_utc": time.strftime(
                           "%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                fh.write(json.dumps(rec) + "\n")
                seen.add(pool)
                added += 1
            time.sleep(2)
    print("%s: +%d pools (ledger %d)"
          % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
             added, len(seen)))
    return added


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data",
        "graduations_collected.jsonl"))
    ap.add_argument("--interval", type=int, default=300)
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    while True:
        poll(args.out)
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
