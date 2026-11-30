# Phase 4 Stage A supplement — re-validation on the real owner-agent ledger

- Run: `stage-a-supplement-2026-11-30`, generated 2026-11-30T12:00:00Z
- Strategy version: the owner-agent live bot, Nov 2 to Nov 28 2026 (the strategy as
  it actually traded; NOT current main `dc314801`, which has never traded)
- Source: the owner-agent export Zenas supplied 2026-11-30,
  `live10-demo-day-one-export.zip`, extracted to
  `~/workspace/agt-memecoin/owner-agent-export/live10-demo-export/`
- Report bundle: `scripts/stage_a_supplement/supplement_bundle.json`
  (machine-readable, with input SHA256 hashes, row counts, the join summary,
  recomputed residue, full gate tables, and limitations)
- Verification script (written fresh for this run, owner export code never
  executed): `scripts/stage_a_supplement/verify_supplement.py`
- Verdict and entry-price-fix check:
  `scripts/stage_a_supplement/verdict_and_fix_check.md`
- Authors: Stage A supplement coordinator (subagent session
  `2e71a757-16ef-4237-b9af-6154ef0bc491`), with two worker subagents
  (data analysis; verdict and fix check)

## Verdict: DOES NOT QUALIFY

The strategy does not meet the section 13 qualification gates on the real
ledger. This supplement re-runs Stage A on the actual trades instead of
the aggregates Stage A had, and the verdict is the same, now resting on
1,983 distinct funded closes instead of 450 aggregate closes.

The honest picture, stated first: on the 717 funded closes whose entry
data survives and passes (series S), expectancy is −0.2426 per $1 staked
after all modeled costs, profit factor 0.5334, the $10 demo bankroll is
fully lost on Nov 9, and out-of-sample expectancy is −0.3917. Every
section 13 gate fails. On the wider series that keeps the 762
unclassifiable Nov 4 to Nov 9 closes at face value (series A, n = 1,479),
expectancy and profit factor pass only as point estimates (+0.1511 and
1.3596), and those two passes do not survive the bounded residue for
that window: the honest expectancy lies in [−0.2858, +0.3193] and the
honest profit factor in [0.3199, 2.2669]. Series A also fails max
drawdown (104.98% on the $10 demo basis), worst daily loss (−101.48%
on Nov 17), and out-of-sample expectancy (−0.2418) outright. The paper
headlines (+1.1674 expectancy, profit factor 4.3835) are entirely the
stale entry-price defect: removing the 843 deviating paper closes leaves
expectancy −0.2233 and profit factor 0.5653, and momentum, the one lane
with no deviating closes, is negative on its own (−0.2567, profit
factor 0.37), matching the Stage A October measurement.

The old SURVIVED verdict (100 closes, expectancy +0.51249, net +$51.249)
does not survive: the booked numbers reproduce exactly, but the honesty
correction cannot be applied to that sample at all (73 of its 100 closes
have no surviving record, the other 27 are unclassifiable, void removal
changes it by $0.00), and the export's own residue bounds for that
window dwarf the $51.249 net and straddle zero.

Separately, the Nov 28 entry-price fix is not enforced in the live code:
the live repo has only the post-entry 25% deviation audit flag, which is
explicitly flag-only, and the running Stage B demo has none of the three
fix elements at all. That is a live-code finding, not a verdict input:
this supplement validates the strategy as it traded in November, and the
fix postdates the trading window.

Nothing in this report starts or restarts any qualification clock, lifts
any deferral, or authorizes Stage B or Stage C. Stage B is already
running under Zenas's separate order; this supplement does not change
its funding model, its gates, or its status.

## What changed relative to Stage A (2026-11-30)

- **Phase 1 is superseded.** Stage A reported "no trade ledger exists
  anywhere in the repo or workspace" and the $10 to about $8,000 to
  $9,000 growth and 51.6% win rate as unverifiable. The ledger now
  exists: Zenas fetched the owner-agent export, and this run
  re-derived its figures from the rows. The growth claim is now
  explained, not merely unverifiable: booked $10.00 to $17,712.20 is
  $17,337.57 of verified stale-entry-price residue plus voided
  phantoms, and the retained honest closes net −$2,121.88 (distinct
  rows; the export's stated −$2,114.75 double counts one boundary
  close, see below).
- **The verdict stands and is strengthened.** Stage A rested on 450
  aggregate closes (expectancy −0.3225) plus a one-trade pilot. This
  supplement rests on 1,983 distinct funded closes with per-row entry
  and exit data, and the honest subset is negative in every window
  where honesty can be checked.
- **The Live10 funding deadlock is confirmed by the export, not
  changed by it.** At the reset each lane was set to $2.50, below the
  $10 funding floor, so no close can fund; the current ledger shows
  $10.00 exactly with 0 closes since the reset. The Stage B funding
  decision ($100 lane-notional bankroll, $25 stakes) is unaffected.
- **Two count corrections to the briefed numbers.** The joined series
  has 1,983 distinct funded closes, not 1,984: the replay and the
  last 500 share one boundary close (tranche, mint
  FgGY3F2H38NzqcFHfHdrWXabMPN8yHaWEQ67dGoWpump, +$7.1372), counted
  twice in a naive sum. The missing Nov 2 to Nov 4 funded closes are
  therefore 76, not 75. The same double count explains the $7.14 gap
  between the export's stated retained honest net (−$2,114.75) and
  the distinct-row recomputation (−$2,121.88).

## Evidence base

| Strand | What it is | n | Result |
|---|---|---|---|
| 1. Real demo ledger, honest subset | Funded demo closes Nov 4 to Nov 28 with surviving, passing entry data (series S) | 717 closes | Expectancy −0.2426, PF 0.5334, FAIL |
| 2. Real demo ledger, verified-residue-only exclusion | Same series keeping the 762 unclassifiable Nov 4 to Nov 9 closes at face value (series A) | 1,479 closes | Expectancy +0.1511, PF 1.3596 point-estimate PASS, not robust; DD, daily loss, OOS FAIL |
| 3. Real paper lanes | All five paper lanes Oct 23 to Nov 29, as recorded and honesty-filtered | 2,157 closes | As recorded +1.1674 / PF 4.3835; honesty-filtered −0.2233 / PF 0.5653 |
| 4. Old SURVIVED verdict | 100 funded closes Nov 2 to Nov 5 | 100 closes | Booked reproduces exactly; honesty correction uncomputable; does NOT survive |
| 5. Entry-price fix check | Live repo code and running Stage B demo config | — | Fix not enforced anywhere it matters |

No backtest, demo, or mainnet statistics are mixed anywhere in this
report. Strands 1 and 2 are measurements of the November 2026 live
bot (the owner-agent strategy), not of current main. Strand 3 is the
paper record of the same bot. Strand 4 is a recomputation of the
bot's own earlier verdict. Strand 5 is a code inspection. The Stage B
demo now running is a different measurement (current code, live market,
simulated capital) and its figures appear nowhere here.

## Method

### The join (Task 1)

`data/demo/demo_replay_nov5_nov13.csv` (3,199 rows, Nov 4 23:50:06 to
Nov 13 18:08:22 UTC) and `data/demo/demo_trades_last500.csv` (500
rows, Nov 13 18:08:22 to Nov 28 16:30:45 UTC) join at exactly
2026-11-13T18:08:22Z. One close appears in both files with identical
values (tranche, mint FgGY3F2H38NzqcFHfHdrWXabMPN8yHaWEQ67dGoWpump,
paper P&L +$17.8429, contributed +$7.1372, funded); it is counted
once. Joined distinct rows: 3,698. Distinct funded closes: 1,983
(1,612 replay + 372 last 500 − 1 duplicate; naive sum 1,984).
Ledger total funded closes: 2,059, so 76 funded closes from Nov 2 to
Nov 4 survive only as aggregates: net +$26.3202, 17 wins, 630 observed
closes, derived from the replay JSON end state (Nov 13 18:08 state
minus the 3,199 replay rows). Cross checks: replay CSV vs replay JSON
0 mismatches; last-500 CSV vs PRE_RESET mirrored list 0 missing and
0 mismatches. Per-lane joined funded counts vs ledger: grad_select 862
of 929, tranche 896 of 901, tranche_protect 221 of 223, grad_raw 4 of 6.

### Residue recomputation (Task 2)

The deviation rule was derived from the exported rows themselves, not
taken on trust: a close is deviating when its paper ledger
`entry_features.payload_verify.deviation_pct` is over 25. The rule
agrees exactly with `payload_verify.status == dq_deviation` on all
1,209 rows carrying a payload-verify record (0 disagreements), and it
reproduces the owner's Nov 9 to Nov 13 residue to the cent. Voids
were matched by lane plus mint with close timestamps within 5 seconds,
because the void file and the ledger disagree by 3e-7 seconds on one
close timestamp and exact float equality misses it.

| Component | Recomputed | Stated in export | Difference |
|---|---|---|---|
| (a) Voided phantoms (2 funded voids: tranche $5,241.07 + $3,313.33) | $8,554.40 | $8,554.40 | $0.00 |
| (b) Non-phantom deviating closes, last 500 (80 closes) | $1,337.75 | $1,337.75 | $0.00 |
| (c) Non-phantom deviating closes, Nov 9 to Nov 13 replay (422 closes) | $7,445.42 | $7,445.42 | $0.00 |
| **Total verified residue** | **$17,337.57** | **$17,337.57** | **$0.00** |

Per-lane detail for (c): grad_select 148 closes $2,901.82, tranche
219 closes $3,394.63, tranche_protect 55 closes $1,148.98, grad_raw 0.
Classifiable funded retained in that window: 428 closes net −$647.36.
Unclassifiable funded closes in that window: 762 closes net +$2,454.20,
whose residue is bounded, not exact: [−$1,604.66, +$4,058.86], also
recomputed and matching the stated bounds. Retained funded in the last
500 after removing voids and deviating closes: 290 closes net
−$1,467.38. Verified retained honest net on distinct rows: **−$2,121.88
on 717 closes**.

### Cost scenario (same as Stage A)

Fee 125 bps per leg, slippage 100 bps, price impact 50 bps, route
failure 1% entry and 1% exit, token-account cost $0.1464 per trade,
paper stake $25. The paper rows already embed the venue fees: across
the paper ledgers the per-leg realized factor has median 0.97516,
exactly (1 − 0.0125) squared, so fees are NOT applied a second time
in the primary adjustment. What is applied incrementally to each row's
realized multiple R = 1 + paper_pnl / stake is the drag factor
0.985 / 1.015 (sell-side 150 bps drag against buy-side 150 bps drag)
plus the token-account cost $0.1464 / stake. Route failure is NOT
applied as a proceeds haircut, per the Stage A engine semantics: a
failed entry produces no trade (it never stakes money, so expectancy
per $1 staked is unaffected) and a failed exit leg retries at the next
snapshot. Sensitivities bound both choices: a 1% exit proceeds haircut
(series A expectancy 0.1396) and fees re-applied (series A expectancy
0.1224). Slippage, impact, and failure rates remain scenario
assumptions, not measured fills, exactly as in Stage A.

Demo-scale dollar figures use each row's own demo scale
(contributed / paper_pnl for funded rows), NOT a blanket 0.4: the
last-500 window contains funded closes at scale 2.0 on Nov 16 to 17
(32 closes) and scale 0.8 on Nov 22 (6 closes), verified against
`balance_after_usd` deltas. Per-$1-staked figures are unaffected by
scale. Rug proxy: raw realized multiple at or below 0.05x. Win
thresholds are on the cost-adjusted proceeds multiple: above 1.0x and
at or above 1.5x. Out-of-sample is a chronological 70/30 split by
close timestamp. Bootstrap confidence intervals use 10,000 resamples,
seed 20261130.

### Equity curves (what they are and are not)

The demo CSVs carry no entry timestamps, so no true portfolio
simulation (concurrent positions, fail-closed entries) is possible
from them. The $100 lane-notional basis curves are cumulative sums in
close order. The $10 demo-basis curves apply the as-run funded status
and per-row demo scales and do NOT re-simulate the funding floor: once
the counterfactual balance falls below the floor, the closes would in
reality have contributed $0, so negative equity past the ruin date is
a cumulative sum, not a balance a real account could hold. The
drawdown and daily-loss gate failures do not depend on that tail: the
10% and 3% limits are breached before the ruin date in every honest
variant. The $10-basis curve starts at $36.3202 (the $10 start plus
the Nov 2 to Nov 4 aggregate net of +$26.3202); any Nov 2 to Nov 4
drawdown is unknown because those closes do not survive as rows.

## Gate table — section 13

### Series A: verified residue only removed (n = 1,479)

Definition: joined distinct funded closes minus verified residue only
(2 voided phantoms + 422 replay deviating + 80 last-500 deviating).
The 762 unclassifiable Nov 4 to Nov 9 closes are kept at face value.

| Gate | Value | Gate | Result |
|---|---|---|---|
| Net expectancy positive after all modeled costs | +0.1511 per $1 (bootstrap 95% CI [0.0514, 0.2651]; raw 0.1922) | > 0 | PASS as point estimate — NOT ROBUST (see below) |
| Profit factor ≥ 1.30 | 1.3596 (raw 1.4682) | ≥ 1.30 | PASS as point estimate — NOT ROBUST (see below) |
| Max drawdown ≤ 10% | 104.98% on the $10 demo basis (52.40% on the $100 basis; bankroll fully lost Nov 17 11:54 UTC) | ≤ 10% | FAIL |
| Daily loss ≤ 3% | −101.48% of start-of-day equity on Nov 17 (−45.66% on the $100 basis) | ≤ 3% | FAIL |
| Zero critical risk bypasses | not recorded in the export | 0 | NOT EVALUABLE |
| Unexplained losses classified | rug 221 (14.94%); the 762 unclassifiable closes are the unexplained residue, bounded not classified | classified | PARTIAL |
| Out-of-sample positive expectancy | dev +0.3196 (n = 1,035), eval −0.2418 (n = 444) | > 0 | FAIL |

Win rate above 1.0x: 37.80% (Wilson 95% [35.36%, 40.30%]). Win rate
at or above 1.5x: 29.21% (Wilson 95% [26.95%, 31.58%]). Total P&L
cost-adjusted: −$147.22 at demo scale (+$5,586.98 on the $100
lane-notional basis; the two dollar totals differ because the demo
scale varied across the window, so the per-$1 expectancy and the
demo-scale dollar total need not agree in sign). Max consecutive
losses: 19. Largest loss: −1.0059 per $1.

**Robustness (decisive for the verdict).** Under the owner's bounding
convention, the honest series A expectancy lies in [−0.2858, +0.3193]
and the honest profit factor in [0.3199, 2.2669]. The point-estimate
passes rest entirely on the unclassifiable Nov 4 to Nov 9 window
taken at face value; neither pass survives the bounded residue. The
out-of-sample eval segment, which is mostly verified honest closes,
is already negative at −0.2418.

Series B (stated residue assumption) is identical to series A in
every figure, because all three stated residue components reproduced
to the cent. The only stated-versus-verified difference is the
retained net total, which does not change the removal set.

### Series S: verified honest only (n = 717)

Definition: only the funded closes whose entry data survives and
passes. The 762 unclassifiable Nov 4 to Nov 9 closes are dropped as
unevaluable, not as dishonest. This is a sensitivity, not the full
sample: it answers "what do the closes we can actually verify say?"

| Gate | Value | Gate | Result |
|---|---|---|---|
| Net expectancy positive after all modeled costs | −0.2426 per $1 (bootstrap 95% CI [−0.334, −0.139]; raw −0.2135) | > 0 | FAIL |
| Profit factor ≥ 1.30 | 0.5334 (raw 0.5799) | ≥ 1.30 | FAIL |
| Max drawdown ≤ 10% | 6,474.84% on the $10 demo basis (bankroll fully lost Nov 9 19:01 UTC; the figure is the cumulative sum past zero) | ≤ 10% | FAIL |
| Daily loss ≤ 3% | −394.23% of start-of-day equity on Nov 9 | ≤ 3% | FAIL |
| Zero critical risk bypasses | not recorded in the export | 0 | NOT EVALUABLE |
| Unexplained losses classified | rug 128 (17.85%); every close in the series is verified, none unexplained | classified | PASS (within the series) |
| Out-of-sample positive expectancy | dev −0.1783 (n = 501), eval −0.3917 (n = 216) | > 0 | FAIL |

Win rate above 1.0x: 24.13% (Wilson 95% [21.14%, 27.39%]). Win rate
at or above 1.5x: 13.39% (Wilson 95% [11.09%, 16.08%]). Total P&L
cost-adjusted: −$2,351.68 at demo scale (−$4,348.54 on the $100
basis). Max consecutive losses: 19. Largest loss: −1.0059 per $1.

### BOOKED contrast (n = 1,983) — shown only to display the distortion

All distinct funded closes with the residue included. Never presented
as performance. Expectancy +0.9488 per $1, profit factor 3.8212,
out-of-sample eval +1.5965 — yet even the booked numbers fail max
drawdown (29.64%) and worst daily loss (−9.66%). The booked figures
are the defect wearing a profit's clothes: they pass the return gates
and still fail the risk gates.

### Paper lanes (n = 2,157, Oct 23 to Nov 29) — labeled PAPER

As recorded: expectancy +1.1674 per $1 (bootstrap 95% CI [0.5439,
1.9864]), profit factor 4.3835, win rate above 1.0x 48.77% (Wilson 95%
[46.67%, 50.88%]), win rate at or above 1.5x 41.12% (Wilson 95%
[39.06%, 43.21%]), rug rate 11.31% (244), total P&L +$63,932.43
(paper stakes: $25 grad lanes, $1 momentum), out-of-sample eval
+2.2598, max consecutive losses 33, largest loss −1.0998 per $1.

**Honesty note (the paper headlines are the same defect).** Of the
2,157 paper closes, 843 are deviating (entry deviation over 25%) and
their raw paper P&L (+$73,206.46) exceeds the total raw paper P&L
(+$67,730.30). Removing the deviating and voided closes leaves n =
1,314 with expectancy −0.2233 per $1 (bootstrap 95% CI [−0.2972,
−0.1420]), profit factor 0.5653, win rate above 1.0x 24.20%, rug rate
17.2%, total P&L −$6,364.36, out-of-sample eval −0.3047. Momentum,
the one lane with no deviating closes, has expectancy −0.2567 and
profit factor 0.3700 on its own, negative like the Stage A October
measurement (−0.3225). Per-lane curves in the bundle use implied
window-start equity (ledger bankroll now minus the raw P&L of the
retained window closes); grad-lane max drawdowns are 2.4% to 5.9% on
that basis, momentum 41.72%.

## The old SURVIVED verdict does not survive

Verdict record (`live10_demo_ledger_PRE_RESET.json`, `verdict` and
`verdict_sample`): stamped 2026-11-05 01:55:08 UTC, n_closes 697,
funded_closes 100, expectancy +0.51249, net +$51.249, action SURVIVED.
Sample definition (mirror code, `maybe_verdict`): 100 FUNDED closes
mirrored after the sample start; unfunded closes never advance it;
expectancy is the mean scaled P&L per funded close. Sample start
2026-11-02 21:35:56 UTC (`sample_start_ts` 1793655356.319548). The
sample is funded closes number 4 to 103 of the demo's life: the
baseline at sample start (funded_start 3, net_start −$1.9483) is the
residue of the FIRST verdict on this demo the same day, a HALT stamped
2026-11-02 13:32:31 UTC (expectancy −0.649433), lifted by the owner's
unhalt order.

**Booked recomputation (reproduces exactly).** Surviving tail Nov 4
23:50:06 to Nov 5 01:55:05 UTC: 27 funded closes, net +$22.9805, 15
wins. The 100th funded close is the last funded replay row at or
before the verdict, 2026-11-05 01:55:05 UTC, tranche, mint
H7N5zQwiBMDHxqn3r93VSSqUqHgFUQCU8yRiuGRcpump, −$1.8927, three seconds
before the verdict stamp. Missing head Nov 2 21:35:56 to Nov 4
23:50:06 UTC: 73 funded closes, net +$28.2685 by subtraction. Demo
stake per close in this window was $2.00 (replay `stake_usd` 2.0 on
every tail row; the $2 to $10 stake and floor change is Nov 6 12:43
UTC, after the verdict), so expectancy per $1 staked, booked, is
+$0.256245. The booked arithmetic is correct: 51.249 / 100 = 0.51249.

**Honesty-corrected recomputation: cannot be done.** Three blockers,
each sufficient on its own: (1) 73 of the 100 funded sample closes
have no surviving individual record (the export's own coverage map:
Nov 2 to Nov 4 closes are gone everywhere); (2) the 27 surviving
tail closes are unclassifiable (the lane ledgers retain only the last
500 closes per lane, earliest about Nov 9/10, so the classify join
misses them; they sit inside the 762 unclassifiable funded closes);
(3) voided phantoms contribute exactly $0.00 to the sample (all four
voids are Nov 22 to Nov 25). The only bounds available, the export's
Nov 4 to Nov 9 unquantifiable residue bounds [−$1,604.66, +$4,058.86],
dwarf the $51.249 net and straddle zero. Scenario rates from
classifiable windows straddle the flip too: at the Nov 9 to Nov 13
residue rate (80.47%) the sample would correct to about +$10.01; at
the last-500 rate (117.4%) to about −$8.94. Globally the correction
removes 98.0% of booked profit ($17,337.57 of $17,696.20), leaving
honest closes at −$2,121.88, negative in every checkable window.

**Answer: NO.** A verdict whose corrected expectancy cannot be shown
above zero, in the earliest and least documented window of the demo,
does not survive the honesty correction as a verified claim. Anyone
quoting +$0.51249 as performance after the correction is quoting the
contaminated number. The pre-sample HALT on the same demo the same day
(expectancy −0.649433) points the same way.

## The Nov 28 entry-price fix is not enforced in the live code

The fix as documented (export `docs/STRATEGIES.md`): (1) re-quote at
entry (30s freshness), (2) refuse entry without a live quote, (3)
auto-exclude deviating closes over 25% from qualification and the
demo. Checked read-only in the live repo (`work/merged/`) and in the
running Stage B demo; nothing was changed, nothing was restarted.

| Element | Live repo (`work/merged/`) | Stage B demo |
|---|---|---|
| 1. Re-quote at entry (30s freshness) | NOT FOUND. Zero occurrences of `requote` in `daemon/launch_scanner/*.py`; `grad_raw.py` has no `_ff_entry_ff` at all; lanes build provenance inline with no re-quote branch (`grad_select.py:2729-2740`, `tranche.py:667`, `tranche_protect.py:658`). | NOT FOUND. No `requote` in `scripts/stage_b/` or the `grad.py` entry path. Only a data-age gate at 120s (`entry_guard.py:219-245`, called at `grad.py:1543-1546`; cap set in `stage_b_demo.py:193`), and `demo_fill.py:12` says the demo fill "never re-quotes". |
| 2. Refuse entry without a live quote | NOT FOUND as specified. Nearest control is the fail-closed data-age gate above (missing row or timestamps refuse); post-entry verify only flags `dq_unverifiable` after entry. | NOT FOUND as specified. Same data-age gate plus refusal when the demo filler is unavailable (`grad.py:1551-1553`); no requirement of a fresh live quote at entry. |
| 3. Auto-exclude deviating closes over 25% | PARTIAL: flag only, no exclusion. `FF_DEVIATION_FLAG_PCT = 25.0` exists (`grad_raw.py:458`, also `moon_lane.py:327`, `raw_tight.py:333`) with identical post-entry verify (delay 15s, window 120s), but `_ff_stamp_verify` states it is "Flag only — nothing is rewritten and no exit path reads it". `is_entry_price_excluded` is defined nowhere in the live repo; the export mirror's exclusion block (lines 306-338) is absent from live `scripts/live10-demo-mirror`. | NOT FOUND. `stage_b_config.json` has no deviation or exclusion term; `grad.py:3091-3137` `_verdict_check` averages all closes with no deviation filter; the Live10 mirror is explicitly not run in Stage B. |

One gap spans both trees: even in the export, the fix is incomplete.
The consumer exists (`_ff_entry_ff`, export `grad_raw.py:733-761`,
called by all four lanes), but **no code anywhere in the export or
the live repo stamps `ctx["requote"]`** — the re-quote producer does
not exist in either tree — and `ENTRY_PRICE_EXCLUDE_PCT` is defined
nowhere (referenced only in an export mirror comment). The "30s
freshness" figure appears in the export only as the Rule A entry-age
bar (graduation age at most 30s), not as a quote-freshness check.

Consequence for Stage B, stated as a finding, not an action: the
running demo's 100-close verdict rule counts every close with no
deviation exclusion, and the demo fill prices entries from a
Jupiter-quote simulation, not from a migration payload price, so the
exact stale-payload booking mechanism is not on the demo path — but
that is a property of the demo fill, not an enforcement of the fix.
If the fix is meant to protect Stage B qualification, it needs to be
built into the live repo and the demo config; this supplement does not
build it, and the running demo was not touched.

## What was validated

- The join of the two demo files, including the one duplicated
  boundary close and the corrected 76-close Nov 2 to Nov 4 gap.
- All three residue components, recomputed from the rows to the cent,
  plus the Nov 4 to Nov 9 bounds.
- Every section 13 gate on the honest funded closes, in three
  variants (verified-only exclusion, stated-residue assumption,
  verified-honest-only sensitivity), with the booked contrast shown
  only as distortion.
- The old SURVIVED verdict's booked arithmetic (exact) and the proof
  that its honesty correction is uncomputable from surviving records.
- The entry-price fix's presence in the live repo and the Stage B
  demo (flag only in the repo; absent in the demo), including the
  missing re-quote producer in both trees.
- The paper lanes' headline figures and their honesty-filtered
  counterparts, including momentum as the defect-free control lane.

## What remains unvalidated

- The full honest net of all 2,059 funded closes is not exactly
  derivable: the Nov 2 to Nov 4 residue is unbounded and the Nov 4
  to Nov 9 residue is bounded, not exact.
- The current code version has no historical performance evidence:
  it has never traded. This supplement validates the November live
  bot, not current main.
- The live entry gate (safety / conviction / fusion / wallet /
  deployer): not reconstructible from these rows, not tested here.
  Only Stage B live demo can validate it.
- Out-of-sample expectancy: negative in every honest variant, so
  the gate fails rather than being unevaluable — but the eval
  segments are the later, verified-honest closes, not a reserved
  final validation period under section 13.3.
- Drawdown and daily-loss behavior as a true portfolio: not
  simulable from close-only rows (no entry timestamps, no
  concurrency, no funding-floor re-simulation). The gate failures
  do not depend on the tail, as stated above.
- Regime coverage: not established from these rows; the cold-market
  dry spell from Nov 21 is visible in the close counts, not measured
  as a regime split.
- Cost calibration: fees are verified as embedded in the rows, but
  slippage, impact, and failure rates are assumed, not measured
  from Jupiter quotes.
- The tranche buyback-gate checks (F1–F7, F9) remain SKIPPED, NOT
  RUN (awaiting a `scripts/pins.sh` clearance that does not exist)
  — unchanged from the merge report.
- Critical risk bypasses: not recorded in the export, so that gate is
  NOT EVALUABLE from this data, not passed.

## Reproducibility

Commands (from `~/workspace/agt-memecoin/work/merged`, venv
`~/workspace/agt-memecoin/.venv`):

```
python3 scripts/stage_a_supplement/verify_supplement.py  # recomputes everything; writes supplement_bundle.json + gates_summary.txt
```

The script reads ONLY the owner export under
`~/workspace/agt-memecoin/owner-agent-export/live10-demo-export/`
plus the Stage A cost scenario definition. It never executes owner
export code and never fetches anything from the web. The export itself
is Zenas-supplied data and lives in the workspace, not in the repo;
the bundle carries SHA256 hashes of every input file used, so any
change to the export is detectable. A re-run of the script on this VM
reproduced the bundle identically except for the `generated_utc`
timestamp (all figures identical; the summary file reproduced
byte-identically).

Files added in this run (all under `work/merged`, pushed with this
report):

- `scripts/stage_a_supplement/verify_supplement.py` — the fresh
  verification script
- `scripts/stage_a_supplement/supplement_bundle.json` — machine bundle
  with input hashes, join summary, residue recomputation, gate tables
- `scripts/stage_a_supplement/gates_summary.txt` — headline numbers
- `scripts/stage_a_supplement/verdict_and_fix_check.md` — the
  SURVIVED recomputation and the entry-price-fix check
- `logs/phase4-stage-a-supplement-owner-ledger.md` — this report

## Limitations (summary)

- Nov 2 to Nov 4 individual closes do not survive anywhere: 76
  funded closes, net +$26.3202, 17 wins are known only as
  aggregates; their residue is unbounded and they cannot enter any
  gate series.
- Nov 4 to Nov 9 residue is bounded, not exact: the 762
  unclassifiable funded closes carry residue inside [−$1,604.66,
  +$4,058.86]. Series A keeps those closes; series S drops them.
  The full honest net of all 2,059 funded closes is therefore not
  exactly derivable; the verified retained distinct net is −$2,121.88
  on 717 closes.
- The demo CSVs carry no entry timestamps, so no true portfolio
  simulation is possible from them; the $100 basis curves are
  cumulative sums in close order.
- Route failure 1% entry and exit is treated in expectation, not as
  a proceeds haircut, per the Stage A engine semantics; a 1% exit
  haircut sensitivity is reported alongside.
- Paper P&L already embeds the 125 bps per leg venue fees
  (verified median leg factor 0.97516); fees are not applied a
  second time in the primary cost adjustment. A fees-reapplied
  sensitivity bounds that choice.
- The demo mirror did not use a constant 0.4 scale: 32 funded closes
  on Nov 16 to Nov 17 ran at scale 2.0 and 6 on Nov 22 at scale 0.8.
  Demo-scale dollar figures use each row's own scale; per-$1 figures
  are unaffected.
- The export's stated retained honest net −$2,114.75 double counts
  the Nov 13 18:08:22 UTC boundary close (+$7.1372), which appears
  in both source files; the distinct-row total is −$2,121.88. The
  briefed figure of 75 missing Nov 2 to Nov 4 closes is the same
  double count: the correct distinct count is 76.
- Slippage, impact, and failure rates are Stage A scenario
  assumptions, not measured fills.
- The `is_entry_price_excluded` source function is not in the export
  (it lived in the owner Forex agent repo, absent from this VM). The
  deviation rule used here was derived from the exported rows
  themselves and reproduces the owner's Nov 9 to Nov 13 residue and
  the last-500 residue exactly, which is the verification that
  matters.
- Series A keeps the unclassifiable Nov 4 to Nov 9 window at face
  value; its expectancy and profit factor point-estimate passes do
  not survive the bounded residue range reported above.
- Paper lane equity curves start at the implied window-start equity
  (ledger bankroll now minus the raw P&L of the retained window
  closes); increments are cost-adjusted per row.
- The Nov 2 to Nov 4 window and the SURVIVED sample window overlap
  almost exactly, which is why the verdict's honesty correction is
  uncomputable: the least documented window is the one the verdict
  was drawn from.

## Push verification

- Commit `0239bf80770c652657876e2926ebef00b1db6460` on main
  (parent `dc314801`), pushed 2026-11-30T11:46:05Z.
- CI run **46412332794**: conclusion **success**, all three jobs
  green (Python test suites, Worker contract tests, Installer
  idempotency), verified on head `0239bf80`.
