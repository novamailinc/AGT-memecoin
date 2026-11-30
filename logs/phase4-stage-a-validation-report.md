# Phase 4 Stage A validation report — AGT-memecoin

- Run: `stage-a-2026-11-30`, generated 2026-11-30T05:45:00Z
- Strategy version: main HEAD `b7b802c0` (Phase 3 Wave 2 complete, all 11 batches, CI green)
- Report bundle: `scripts/stage_a/data/stage_a_bundle.json` (machine-readable, with input SHA256 hashes, exact config, all runs, and the gate tables)
- Author: Phase 4 coordinator (subagent session `0929d05b-3a1c-4df0-8767-070494d79dd9`)

## Verdict: DOES NOT QUALIFY

The strategy does not meet the section 13 qualification gates, and the
evidence base is too thin to qualify any version of it. The only real
historical measurement that exists — 450 real closes from the live
paper bot in October 2026, preserved as a scorecard — shows negative
expectancy (−0.3225 per $1 staked), a 18.9% win rate, and a 32.2% rug
rate; expectancy below zero arithmetically implies profit factor below
1, against a gate of at least 1.30. The current code version
(`b7b802c0`) has no historical evidence at all: it has never traded,
and no replayable multi-day graduation cohort could be assembled from
free public data on this run, so the fresh pilot is a single token
(n=1) that also lost (hard stop, −0.5563 per $1). The claimed $10 to
about $8,000 to $9,000 growth and 51.6% win rate remain unverifiable
(Phase 1). Separately, the $10 demo funding model as coded cannot
operate at all — proven by execution — so the demo-scale gates (max
drawdown ≤10%, daily loss ≤3%) are unevaluable at the $10 scale
without a funding-model correction, which is an owner decision, not a
validation finding. Nothing in this report starts the 30-day
qualification clock, lifts the demo deferral, or authorizes Stage B
or Stage C.

## Evidence base (three strands)

| Strand | What it is | n | Result |
|---|---|---|---|
| 1. Prior real measurement | 2026-10-20 real-data scorecard, 450 real closes from the live paper bot (Oct 2026) | 450 closes | Expectancy −0.3225, PF < 1 (derived), FAIL |
| 2. Fresh pilot replay | 1 graduation replayed through the live grad ladder + costs (GeckoTerminal 1-min OHLCV) | 1 trade | Hard-stop loss, expectancy −0.5563, FAIL (n=1, no statistical weight) |
| 3. Structural findings | Code-level proofs about the funding model and the claims | — | Live10 deadlock proven; $10→$8–9k and 51.6% unverifiable; demo-scale gates unevaluable at $10 |

No backtest, demo, or mainnet statistics are mixed anywhere in this
report. Strand 1 is a measurement of the October 2026 strategy, not
of the current code. Strand 2 is a measurement of the current code's
exit ladder on one token. Strand 3 is about whether the gates can
even be evaluated at the configured scale.

## Gate table — section 13

### Strand 1 (450 real closes, Oct 2026 strategy)

| Gate | Value | Gate | Result |
|---|---|---|---|
| Net expectancy positive after all modeled costs | −0.3225 per $1 | > 0 | FAIL |
| Profit factor ≥ 1.30 | < 1 (derived: expectancy < 0 implies gross win < gross loss) | ≥ 1.30 | FAIL |
| Max drawdown ≤ 10% | not derivable (no equity curve in the surviving aggregates) | ≤ 10% | NOT EVALUABLE |
| Daily loss ≤ 3% | not derivable (no per-day equity) | ≤ 3% | NOT EVALUABLE |
| Zero critical risk bypasses | not recorded in the scorecard | 0 | NOT EVALUABLE |
| Unexplained losses classified | partial: rug 145, round-trippers 22, plain-loss 169, breakeven-band 35; funnel classifier left all 383 paper closes unclassifiable | classified | PARTIAL |
| Out-of-sample positive expectancy | no holdout segment in the surviving report | > 0 | NOT EVALUABLE |

### Strand 2 pilot (1 trade, current code, grad ladder, full costs)

| Gate | Value | Gate | Result |
|---|---|---|---|
| Net expectancy positive | −0.5563 per $1 | > 0 | FAIL (n=1) |
| Profit factor ≥ 1.30 | 0.0 | ≥ 1.30 | FAIL (n=1) |
| Max drawdown ≤ 10% | 13.91% of $100 bankroll | ≤ 10% | FAIL (n=1: one $25 trade losing 55.6%) |
| Daily loss ≤ 3% | 13.91% of bankroll | ≤ 3% | FAIL (n=1, same single trade) |
| Zero critical risk bypasses | 0 (the engine enforces ladder + costs on every trade) | 0 | PASS |
| Unexplained losses classified | the loss carries exit_reason `hard-stop`, peak 1.2391x, full series record | classified | PASS |
| Out-of-sample positive expectancy | holdout degenerate (dev n=1, eval n=0) | > 0 | NOT EVALUABLE |

The pilot gates fail, but with n=1 they carry no statistical weight:
a single trade cannot establish expectancy, profit factor, drawdown,
or daily-loss behavior. The verdict rests on Strand 1 (n=450) plus
the structural findings. The pilot's value is that the replay
machinery works end to end on real data and that the one token it
could replay lost exactly the way the ladder is designed to lose
(bounded by the hard stop).

## Strand 1 — the prior real measurement (primary evidence)

Source: `tools/memecoin-toolkit-realdata/` — `real-scorecard.md`,
`toolkit08-real-report.json`, `toolkit12-real-autopsy.json`,
`toolkit13-real-scorecard-table.md`. Generated 2026-10-20 from the
live bot's recorded data (backtest_dataset.jsonl + lane ledgers).
The underlying dataset is absent — phone host only, not in the repo
or on this VM — so the aggregates cannot be recounted. This run
verified their internal consistency from the committed JSONs; all
seven checks pass:

- lane counts sum to 450 (383 paper + 37 degen_mirror + 4 hl_mirror + 1 ceo + 18 steady + 7 stacker)
- weighted expectancy reproduces −0.3225 and total P&L −$145.14 at $1/shot
- win counts reproduce (85 >1.0x, 42 ≥1.5x), rug counts reproduce (145)

Numbers (period: October 2026; sample: 450 closes; strategy: the
October 2026 live bot, NOT current main; starting balance: $1/shot
measurement basis):

- expectancy −0.3225 per $1 staked; mean multiple 0.6775
- win rate (>1.0x) 18.9% (85/450); win rate (≥1.5x) 9.3% (42/450; Wilson 95% CI 7.0%–12.4%)
- rug rate 32.2% (145/450; paper recorded-flag 34.5%, 132/383)
- total P&L −$145.14 at $1/shot
- 22 round-trippers (peak ≥2x, closed <1x, average realized 0.191x)
- per lane: paper 383 closes, expectancy −0.3269; degen_mirror 37, −0.4399; steady 18, −0.0063; stacker 7, −0.5617; hl_mirror 4, −0.002; ceo 1, +0.4047

Limitations, stated plainly: the dataset is gone, so this is a
consistency check of surviving aggregates, not a recount. Paper
closes are journaled per leg (two-tier positions journal one row
per leg). Rug rate is mixed basis (recorded flag for paper, proxy
realized ≤0.05x for lane ledgers). The funnel autopsy (toolkit 12)
found 305,799 judge records, 97.73% never-met-bar, and all 383
paper closes unclassifiable (no snapshots, no gate log). Most
important: this measures the pre-Phase-3 strategy. The current code
has changed since (Wave 2, including the conviction gate now
failing closed), so Strand 1 does not validate or invalidate the
current code directly — it establishes that the strategy lineage
has a measured negative expectancy and that no positive historical
evidence exists for any version.

## Strand 2 — fresh pilot replay

### Cohort assembly (what could and could not be obtained)

Free public endpoints were probed live 2026-11-30 ~05:30–05:55 UTC:

- pump.fun frontend API: Cloudflare-blocked (direct curl error 1016; via egress proxy HTTP 530; v2 API 403 access_denied)
- GMGN: 403 Cloudflare page. PumpPortal: unreachable.
- GeckoTerminal: reachable (HTTP 200) for OHLCV and pools, but
  new_pools caps free-tier paging at page 10 (~200 pools, ~10
  minutes of creations; pages 50/200/500 return 401). The general
  pools endpoint is sorted by trending/volume, not time — a biased
  sample, unusable as a cohort.
- DexScreener token-profiles/latest (30 tokens): almost all created
  in the last 0.2–5h; only 3 had any pair ≥24h old, and the
  PumpSwap pair itself is usually much younger than the token, so
  almost none have a full 24h post-graduation window yet.

Sources used: (A) the repo's own realstack capture
`tests/realstack/data/capture-20261125T064432Z.jsonl` (6 lines,
2026-11-25, 60 candidates seen, 1 qualifying graduation); (B)
DexScreener token-profiles/latest filtered to pump mints with a
≥24h-old graduation pool. Result: **1 replayable token**. All
DexScreener candidates were too young (PumpSwap pool age 0–12h).
A replay needs a full 24h post-entry window (the live time stop),
so graduations collected today cannot be fully replayed until
tomorrow. **No unbiased multi-day graduation cohort is enumerable
from free public endpoints on this VM.** Any pilot run now is
small, single-regime, and cannot qualify.

### The one trade

Token `BwNDeMc9t36b1yk1z83oCyvGRxFi1yhwFRVqh1Bypump` (BEAST),
PumpSwap pool `EbgSu4XBC99ihXHd`, pool created 2026-11-25T06:41:15Z.
13 one-minute candles in the 24h window (a dead token: only 13
minutes with trades in 24h; 3 series gaps flagged).

- Entry 2026-11-25T06:42:00Z at $0.00003346 (first 1-minute close;
  graduation market cap assumed $69,000, the pump.fun migration
  threshold — immaterial, since the engine uses market cap only
  for the ≤$500k entry gate)
- Peak 1.2391x, then a 96% collapse; hard stop fired 5 minutes
  after entry (exit 2026-11-25T06:47:00Z)
- Proceeds 0.4437 per $1 (0.475 hard-stop fill minus costs);
  P&L −0.5563; exit reason `hard-stop`; remainder 0; no open
  inventory; no failed entry/exit executions
- Portfolio (lane-notional $100 bankroll, $25 stake): $100.00 →
  $86.09, return −13.91%, max drawdown 13.91%, worst day −13.91%
  of bankroll (equity curve: [entry $100.00, exit $86.09])

Cost scenario (all labeled scenario assumptions, NOT calibrated
execution evidence): fee 125 bps (pump.fun bonding-curve flat
total, creator 30 + protocol 95, per the captured fee schedule;
PumpSwap tier-1 total is the same 125), slippage 100 bps,
price impact 50 bps, route-failure probability 1% entry / 1%
exit, notional $25, token-account cost $0.1464 (0.00203928 SOL at
the live CoinGecko SOL price $71.78 fetched at run time).

Sensitivity runs (same single trade): costs disabled (diagnostic
only) expectancy −0.525; fees only −0.5508; tranche ladder with
full costs −0.5563 (identical — the hard stop fires before any
take-profit leg in both ladders). Costs are a small drag on this
trade; the loss is dominated by the price move, not by costs.

Holdout: chronological 70/30 split is degenerate at n=1 (dev 1
trade, eval 0 trades). Out-of-sample expectancy is NOT EVALUABLE
from the pilot. Bootstrap CIs are not computable (n=1 < 30, per
directive 13.2); the win-rate Wilson 95% interval is [0.0, 0.7935],
which says nothing useful.

### What the pilot does and does not test

It tests the entry market-cap gate, the exit ladder (including the
hard stop, new in this run), the cost model, and the portfolio
layer on real data. It does NOT test the live safety / conviction /
fusion entry gate: no safety score exists for public-data
histories, so the gate is disabled in the replay
(`min_safety_score` 0, `require_known_safety` false) and the
limitation is stated, not hidden. It does not test regime
behavior (all regime labels are `unknown`: no historical
liquidity in OHLCV, single-regime sample). One-minute closes miss
intra-minute moves; the live engine polls every 30s.

## Strand 3 — structural findings

### Live10 funding deadlock — PROVEN BY EXECUTION

Script `scripts/stage_a/live10_funding_proof.py` (exit 0): a fresh
ledger starts all four lanes at $2.50 (SHARE_START) but mirroring
requires balance ≥ $10.00 (MIN_BALANCE, the next $10 stake). Five
+$100 paper closes (each would scale to +$40.00) all contributed
$0.00; balances froze at $2.50; zero funded closes. Code:
`scripts/live10-demo-mirror` (SHARE_START=2.50, TOTAL_START=10.00,
STAKE=10.00, PAPER_STAKE=25.00, SCALE=0.4, MIN_BALANCE=10.00) and
`apply_close` (`funded = balance >= MIN_BALANCE`).

**Consequence: the $10 demo account as currently configured
cannot fund a single trade.** The §13 demo-scale gates (max
drawdown ≤10%, daily loss ≤3%) are unevaluable at the $10 scale
until the funding model is corrected. That correction is an owner
decision (it changes the configured trade amount, which the
directive forbids changing silently). The shared paper account
($10 start, $25 stakes, debit refused fail-closed) is likewise
inoperable; the only operable model in the code is the
lane-notional model ($100 bankroll, $25 stakes), which the pilot
portfolio uses.

### The claimed figures remain unverifiable (Phase 1, unchanged)

No trade ledger exists anywhere in the repo or workspace. The
$10 → ~$8,000–$9,000 growth and 51.6% win rate are unverifiable.
The only quantified Live10 outcome is a code comment recounting a
wiped ledger (2026-11-04: 36 funded closes, 5 wins, net +$22.46,
13.9% win rate). The only real historical closes are two voided
phantom closes (2026-11-22, ~510x/525x at the 24h time stop with
no close price, paper P&L +$12,724.31 and +$13,102.68, both
voided). The exit study's cited 2,000-close dataset does not
exist; its cited band arithmetic checks out internally but the
underlying closes are absent, and market-cap bands cover only
1,974 closes. The frozen-verdict expectancy is contaminated by
design (includes a stale estimated close's P&L) — never quote it
as performance.

## Method

- Engine: `daemon/launch_scanner/backtest.py` (1,265 lines),
  v2 timestamp-correct replay, chronological dev/eval split.
  Entry: buy at graduation (first snapshot with market cap ≤
  $500k). Exit ladder: LEGS_GRAD from `limit_exits.py` — 50% at
  2x, 25% at 3x, remainder on a 30% trailing stop armed at 1.5x
  peak; −50% hard stop filled at stop × 0.95 (the exit study's
  stop-fill haircut); 24h time stop.
- Engine change made in this run (uncommitted before this
  report): `hard_stop_mult` added to `BacktestEngine` exit rules
  (default None = disabled, preserves all existing replays; when
  set, a quote at/below it sells the remainder at stop × 0.95,
  checked before the trailing leg, matching `limit_exits.py`
  ordering) and `exit_t` added to trade records. 8 new tests in
  `tests/test_backtest_hard_stop.py`; 182 backtest-related tests
  pass.
- Histories: `scripts/stage_a/build_histories.py` (strict JSON:
  duplicate keys rejected, non-finite rejected, UTF-8 strict;
  monotonic timestamps; gap counting; SHA256 manifest per input).
  1-minute closes (5-minute closes were tried first and rejected:
  graduations move inside a single 5-minute candle — the pilot
  token lost 96% inside its first 5-minute candle).
- Portfolio: `scripts/stage_a/run_validation.py::portfolio`
  ($100 bankroll, $25 stakes, fail-closed entries, mark-to-market
  from snapshot series, equity sampled once per timestamp and at
  UTC midnights, max drawdown and worst day from the curve).
- Runner: `scripts/stage_a/run_validation.py` (run
  `stage-a-2026-11-30`); fetcher `scripts/stage_a/fetch_pilot.py`;
  funding proof `scripts/stage_a/live10_funding_proof.py`;
  follow-up collector `scripts/stage_a/collect_graduations.py`
  (committed, not run — see carry-over).
- Unit tests: `tests/test_stage_a_histories.py` (8 tests),
  `tests/test_stage_a_portfolio.py` (4 tests). Two real portfolio
  bugs were found and fixed by these tests: (1) a refused
  entry's exit still credited cash; (2) mark-to-market used the
  history's first price for every trade instead of each trade's
  own entry price; plus same-timestamp equity sampling (group
  events per timestamp before sampling, so two same-timestamp
  exits cannot report a transient drawdown). The pilot numbers
  were unchanged by these fixes (no refused entries, entry price
  equals first snapshot price, single trade).

## What was validated

- The replay engine against the live grad ladder, including the
  hard stop (new): the pilot trade exited exactly at the designed
  stop, 5 minutes after entry, with the designed fill.
- The cost model plumbing: fees, slippage, impact, failure
  probabilities, and account rent all flow through to proceeds
  (costs-off vs full-costs sensitivity: −0.525 vs −0.5563).
- The portfolio layer: bankroll, stake, fail-closed entries,
  mark-to-market, drawdown, worst day (unit-tested, 4 tests).
- The prior scorecard's internal consistency (7 checks, all pass).
- The Live10 funding deadlock, by execution (5 closes, $0.00
  funded).
- The data-availability boundary: which public endpoints answer,
  which are blocked, and why no multi-day cohort is enumerable
  now (paging caps, 24h window, young tokens).

## What remains unvalidated

- The current code version (`b7b802c0`) has no historical
  performance evidence: it has never traded, and the pilot is n=1.
- The live entry gate (safety / conviction / fusion / wallet /
  deployer): not reconstructible from public data, not tested
  here. Only Stage B live demo can validate it.
- Out-of-sample expectancy: no holdout is possible at n=1, and
  Strand 1 has no holdout segment.
- Drawdown and daily-loss behavior at any scale: not derivable
  from Strand 1, and the pilot's single-trade figures carry no
  statistical weight. At the $10 demo scale they are unevaluable
  until the funding model is corrected.
- Regime coverage (bull / weak / sideways / high-vol /
  low-liquidity / selloff): none established; all pilot regime
  labels are `unknown`.
- Cost calibration: fees are from the captured schedule, but
  slippage, impact, and failure rates are assumed, not measured
  from Jupiter quotes.
- Liquidity behavior: no historical liquidity in OHLCV; low-
  liquidity exits untested.
- The tranche buyback-gate checks (F1–F7, F9) remain SKIPPED,
  NOT RUN (awaiting a `scripts/pins.sh` clearance that does not
  exist) — unchanged from the merge report.

## Carry-over for Stage B (and the follow-up replay)

1. **Owner decision — funding model.** The $10 demo account
   cannot fund a trade (Live10 deadlock). Before any demo
   qualification clock can run, Zenas must choose the funding
   model (e.g. seed each lane at the $10 stake, lower the stake,
   or adopt the lane-notional $100 bankroll). Do not change the
   configured trade amount without his word.
2. **Follow-up replay (multi-day cohort).** Run
   `scripts/stage_a/collect_graduations.py` from a persistent
   host (not this reboot-prone VM) for 3+ days, polling
   GeckoTerminal new_pools pages 1–10 every 5 minutes, then
   replay the collected cohort with the same runner. That replay
   is follow-up evidence, not part of this Stage A verdict. The
   collector is committed; it was not run during Stage A.
3. **Stage B is the only path to validating the entry gate.**
   The safety/conviction/fusion gate, regime behavior, and cost
   calibration can only be measured on live-market demo data.
   Stage B still needs his explicit word (2026-11-27 deferral
   stands).
4. **Qualification remains the §13 gates as written.** No gate
   was weakened, and none should be: expectancy > 0, profit
   factor ≥ 1.30, max drawdown ≤ 10%, daily loss ≤ 3%, zero
   critical risk bypasses, unexplained losses classified,
   out-of-sample positive expectancy, ≥500 completed live-market
   demo trades over ≥30 calendar days.
5. **No.13 / No.14 remain not delivered.** §13 needs the demo
   run; §14 needs the adaptation work. Neither exists.

## Reproducibility

Commands (from `~/workspace/agt-memecoin/work/merged`, venv
`~/workspace/agt-memecoin/.venv`):

```
python3 scripts/stage_a/fetch_pilot.py        # cohort (n=1)
python3 scripts/stage_a/build_histories.py    # histories + manifest
python3 scripts/stage_a/run_validation.py     # replay + bundle
python3 scripts/stage_a/live10_funding_proof.py  # deadlock proof
python3 -m pytest tests/test_stage_a_histories.py \
  tests/test_stage_a_portfolio.py tests/test_backtest_hard_stop.py -q
```

Files added in this run (all under `work/merged`, to be pushed
with this report):

- `daemon/launch_scanner/backtest.py` — `hard_stop_mult` + `exit_t`
- `tests/test_backtest_hard_stop.py` (8 tests)
- `tests/test_stage_a_histories.py` (8 tests)
- `tests/test_stage_a_portfolio.py` (4 tests)
- `scripts/stage_a/fetch_pilot.py`
- `scripts/stage_a/build_histories.py`
- `scripts/stage_a/run_validation.py`
- `scripts/stage_a/live10_funding_proof.py`
- `scripts/stage_a/collect_graduations.py`
- `scripts/stage_a/data/pilot_cohort.json`
- `scripts/stage_a/data/pilot_histories.jsonl` (+ manifest)
- `scripts/stage_a/data/stage_a_bundle.json`
- `scripts/stage_a/data/raw/BwNDeMc9t36b1yk1z83oCyvGRxFi1yhwFRVqh1Bypump.json`

Local gate (full suite, run before push): pytest **4,524 passed, 0
failed, 0 errors**, 14 warnings, 8 subtests passed, in 577.19s
(includes the 20 new Stage A tests; the usually flaky local-only
pair did not fail this run). Script tests **not run locally**:
`scripts/contained.sh` cannot create its namespace in this sandbox
(`unshare: mount /proc failed: Operation not permitted`), and the
runner refuses to run outside containment by design, so local
script-test coverage is UNQUALIFIED. Exposure check: 250
script-style tests exist and **zero** of them reference
`backtest`/`BacktestEngine`, and all new Stage A files are pytest
modules, not script tests — so the changed code cannot affect the
script suite. CI runs the full script suite on the pushed head;
its result is recorded in the push verification below.

## Limitations (summary)

- Pilot n=1: machinery demonstration and direction check only.
- Single regime, single day; no regime coverage.
- 1-minute closes miss intra-minute moves.
- Entry gate not reconstructed or tested.
- Costs are scenario assumptions, not calibrated fills.
- No historical liquidity; low-liquidity behavior untested.
- Strand 1 dataset absent; aggregates verified for internal
  consistency only, not recounted; measures the October 2026
  strategy, not current code.
- Demo-scale gates unevaluable at $10 until the funding model
  is corrected (owner decision).

## Push verification

- Commit `78511ff836bafd182ed0efac996b691d7cbd37cf` on main
  (parent `b7b802c0`), pushed 2026-11-30T06:03:20Z.
- CI run **46363676792**: conclusion **success**, all three jobs
  green (Python test suites, Worker contract tests, Installer
  idempotency), verified on head `78511ff8`.
