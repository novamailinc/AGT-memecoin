# Phase 4 Stage A supplement: verdict and fix check

Read only. No export code was executed, no code was edited, nothing in the
running Stage B demo was touched or restarted. The recomputation below was
done with a fresh script written for this check, reading only the export
CSVs and JSONs.

Sources:

- Export: `~/workspace/agt-memecoin/owner-agent-export/live10-demo-export/`
- Live repo: `~/workspace/agt-memecoin/work/merged/`
- Stage B demo: `~/workspace/agt-memecoin/work/merged/scripts/stage_b/`

## Task 1: the old SURVIVED verdict

### Verdict sample window (UTC)

- Sample start: **2026-11-02 21:35:56.319548 UTC**
  (`sample_start_ts` 1793655356.319548, also `verdict_sample.started_ts`).
- Verdict stamped: **2026-11-05 01:55:08.000601 UTC** (`ts` 1793843708.0006008).
- Window length: 2 days 4 hours 19 minutes.
- Sample definition (mirror code, `code/live10-demo-mirror`, `maybe_verdict`
  lines 381-425; pre-registered rule in `live10_demo_ledger_PRE_RESET.json`,
  `preregistered_verdict`): a sample is **100 FUNDED closes mirrored after
  the sample start**; unfunded closes never advance it. Expectancy is the
  mean scaled pnl per funded close in the sample. Over 0 survives, 0 or
  under halts.
- Baseline at sample start (`verdict_sample`): `funded_start` 3,
  `net_start` -1.9483. Those 3 funded closes and -$1.9483 are the residue
  of the FIRST verdict on this demo: a **HALT** stamped 2026-11-02
  13:32:31 UTC (`restarts[0].old_verdict`: 100 observed closes, only 3
  funded, expectancy -0.649433, net -$1.9483), lifted by the owner's
  unhalt order 2026-11-02 22:32 WAT, which restarted the sample at
  21:35:56 UTC. So the SURVIVED sample is funded closes number 4 to 103
  of the demo's life, 697 observed closes in total at the verdict
  (`n_closes` 697).

### Booked recomputation (as booked, from the surviving rows)

The booked arithmetic reproduces exactly. Two independent cross checks
agree: the ledger aggregates in `live10_demo_ledger_PRE_RESET.json`
(`verdict`, `verdict_sample`, `combined`) and the surviving tail of the
sample in `data/demo/demo_replay_nov5_nov13.csv`.

| Quantity | Value |
|---|---|
| Funded closes in sample | 100 |
| Observed closes at verdict | 697 |
| Sample net, booked | **+$51.249** |
| Expectancy, booked (mean scaled pnl per funded close, demo dollars) | **+$0.51249** |
| Demo stake per close in this window | $2.00 (replay `stake_usd` 2.0 on every tail row; the $2 to $10 stake/floor change is Nov 6 12:43 UTC, after the verdict) |
| Expectancy per $1 staked, booked | **+$0.256245 per $1** (51.249 / (100 x 2)) |
| Wins in the surviving tail | 15 of 27 funded |

Split of the 100 funded closes:

- **Surviving tail, Nov 4 23:50:06 to Nov 5 01:55:05 UTC: 27 funded
  closes, net +$22.9805**, 66 observed closes. These are rows of
  `demo_replay_nov5_nov13.csv` at or before the verdict timestamp.
  Largest single contribution +$4.4583, smallest -$2.0001.
- **Missing head, Nov 2 21:35:56 to Nov 4 23:50:06 UTC: 73 funded
  closes, net +$28.2685** (51.249 - 22.9805), 631 observed closes.
  No individual rows survive for these; the net is by subtraction from
  the ledger totals only.
- Consistency check: the 100th funded close is the last funded replay
  row at or before the verdict, **2026-11-05 01:55:05 UTC, tranche,
  mint H7N5zQwiBMDHxqn3r93VSSqUqHgFUQCU8yRiuGRcpump, -$1.8927**,
  three seconds before the verdict stamp. The tail is the end of the
  sample, not a random slice.

So the booked verdict is arithmetically correct: 51.249 / 100 = 0.51249,
action SURVIVED.

### Honesty-corrected recomputation: cannot be done

The corrected sample value cannot be recomputed from the rows in this
export. Three separate blockers, each sufficient on its own:

1. **73 of the 100 funded sample closes have no surviving individual
   record.** The export's own coverage map (`docs/README.md`, "Coverage
   map") states Nov 2 to Nov 4 individual demo closes do not survive
   anywhere (Drive archives rotated away, local backups rotated after
   48 hours, no code snapshot holds a ledger); only aggregate totals
   survive. The sample head (Nov 2 21:35 to Nov 4 23:50) is exactly
   that lost window.
2. **The 27 surviving tail closes are unclassifiable.** The
   classification method (`data/analysis/live10_classify_nov5_nov13.py`)
   joins each replay row to the current lane ledgers on
   lane/mint/close_ts and applies
   `reconciliation.is_entry_price_excluded`. The lane ledgers retain
   only the last 500 closes per lane (earliest retained about Nov 9/10),
   so Nov 4 to 5 rows never join. In the saved classify file
   (`data/demo/live10_classify_nov5_nov13.json`) the classifiable
   portion starts Nov 9; the tail's 27 funded closes sit inside the
   762 unclassifiable funded closes (net +$2,454.20) for which no
   entry price data survives. Their entry features, payload prices and
   live-at-entry prices are gone.
3. **Voided phantoms contribute exactly $0 to the sample, so the void
   removal changes nothing.** All four voided closes in
   `data/voided_closes.json` are Nov 22 to 25, weeks after the sample:
   2026-11-22 08:18:44 and 08:18:46 UTC, 2026-11-24 22:26:48 and
   22:37:12 UTC. The two funded phantoms ($5,241.07 + $3,313.33 =
   $8,554.40) are in the last-500 window, not the sample. Removing
   voided phantoms from the sample removes $0.00.

What the export does give, as bounds and rates from other windows:

- The export's own unquantifiable-residue bounds for the Nov 4 to 9
  window are **[-$1,604.66, +$4,058.86]**
  (`data/demo/demo_summary.json`, `honesty`,
  `unquantifiable_nov04_09_residue_bounds_usd`; same in the
  `reset_history` of `live10_demo_ledger_CURRENT.json`). That window
  contains only the tail 27 of the sample's 100 funded closes plus 735
  other funded closes from Nov 5 to 9. The upper bound alone is 79x
  the entire sample net of $51.249, and the interval straddles zero, so
  it cannot sign the sample's corrected net. Its derivation is not in
  the export (it appears as an asserted constant in
  `code/reset-script.py`).
- Residue rates in the two classifiable windows straddle the flip
  point for the sample. Nov 9 to 13 classifiable: excluded (deviating)
  funded closes net **+$7,445.42** out of $9,252.26 total funded net
  (**80.47%**), 422 closes at mean +$17.64, while retained honest
  funded closes net **-$647.36** over 428 closes (mean -$1.51).
  Last 500 (Nov 13 to 28): residue $9,892.15 ($8,554.40 voided +
  $1,337.75 non-phantom deviating) against $8,424.76 funded net
  (**117.4%**), i.e. retained honest closes net **-$1,467.39**.
- Scenario arithmetic on the sample (extrapolation only, NOT a
  recomputation): at the Nov 9 to 13 residue rate of 80.47%, corrected
  sample net would be about +$10.01 (expectancy +$0.1001 per close,
  +$0.0500 per $1), still positive. At the last-500 residue rate of
  117.4%, corrected sample net would be about -$8.94, negative. The
  two available rates give opposite signs.
- Global honesty totals (`demo_summary.json`, `honesty`): booked net
  +$17,696.20, verified residue **$17,337.57 (98.0% of booked net)**,
  retained honest closes net **-$2,114.75**. In every window where
  honesty can be checked, the honest closes lose money.

### Answer: NO, the SURVIVED verdict does not survive

**No.** The booked +$51.249 / +$0.51249 per close (+$0.256245 per $1)
reproduces exactly, but it is booked performance that the export itself
declares not real, and the honesty correction cannot be applied to this
sample at all: 73 of its 100 closes are gone, the other 27 are
unclassifiable, void removal changes it by $0.00, and the only
window-level bounds ([-$1,604.66, +$4,058.86]) dwarf the $51.249 net.
The correction that applies to the same account removes 98.0% of booked
profit and leaves honest closes at -$2,114.75 overall, negative in every
classifiable window. A verdict whose corrected expectancy cannot be shown
above zero, in the earliest and least documented window of the demo,
does not survive the honesty correction as a verified claim. The
pre-sample HALT on the same demo the same day (expectancy -0.649433)
points the same way. No corrected expectancy figure for the sample can
be honestly stated; anyone quoting +$0.51249 as performance after the
correction is quoting the contaminated number.

## Task 2: does the Nov 28 entry-price fix exist in the live code?

The fix as documented (`docs/STRATEGIES.md`, "Entry re-quote fix —
2026-11-28") has three elements: (1) re-quote at entry (30s freshness),
(2) refuse entry without a live quote, (3) auto-exclude deviating closes
over 25% from qualification and the demo.

### How the fix is implemented in the export's own strategy code

The export implements it across three places, and even there it is
incomplete:

- **Shared provenance function** `code/strategy/grad_raw.py:733-761`,
  `_ff_entry_ff`: if the entry context carries `"requote"`, provenance
  is `"live_requote"` and NO post-entry payload verification is
  registered; otherwise a payload-priced entry is `"migration_payload"`
  and verification is registered. All four lanes call it
  (`grad_raw.py:1234`, `grad_select.py:2755`, `tranche.py:688`,
  `tranche_protect.py:679`), and each lane copies the requote audit into
  the close record (`grad_raw.py:414-421`, `grad_select.py:2003-2008`,
  `tranche.py:414-419`, `tranche_protect.py:405-410`).
- **Post-entry verification** `code/strategy/grad_raw.py:835-890`,
  `_ff_verify_pending`, with constants at lines 479-483:
  `FF_DEVIATION_FLAG_PCT = 25.0`, `FF_VERIFY_DELAY_S = 15.0`,
  `FF_VERIFY_WINDOW_S = 120.0`, `FF_VERIFY_TRIES = 3`. A live quote is
  fetched after entry; deviation over 25%, or no live quote inside the
  120s window, sets `entry_dq`. The code states this is a
  data-quality flag ONLY: history is never rewritten and exits keep
  working off live quotes.
- **Demo exclusion** `code/live10-demo-mirror:306-338` (with the
  once-per-process log set at lines 76-83): `apply_close` calls
  `reconciliation.is_entry_price_excluded(close)` and skips an excluded
  close without touching seen/mirrored/balances/counters.
- **Gap in the export itself: no code anywhere in the export stamps
  `ctx["requote"]`.** There is no writer of the `"requote"` key in any
  exported file; the only occurrences are the reads listed above.
  `_ff_build_ctx` (`grad_raw.py:682-731`) returns mint/info/why/
  migration_slot only. The "engine" that supposedly stamps the
  re-quote is not in the exported material. Likewise
  `ENTRY_PRICE_EXCLUDE_PCT` is referenced only in a comment
  (`live10-demo-mirror:308`) and defined nowhere in the export; it
  lived in the owner's `reconciliation.py`, which is not exported.
  The "30s freshness" figure appears in the export only as the Rule A
  entry-age bar (graduation age at most 30s, `grad_raw.py:244-251`),
  not as a quote-freshness check on any re-quote.

### (a) Live repo code, `~/workspace/agt-memecoin/work/merged/`

| Element | Found? | Where |
|---|---|---|
| 1. Re-quote at entry (30s freshness) | **NOT FOUND** | Zero occurrences of the string `requote` in `daemon/launch_scanner/*.py`. `daemon/launch_scanner/grad_raw.py` has no `_ff_entry_ff` function at all (its function list jumps from `_ff_build_ctx` at line 664 to `_ff_register_pending` at line 694), and its `_ff_build_ctx` (lines 664-682) stamps no re-quote. The live lanes build the entry provenance dict inline with no re-quote branch: `daemon/launch_scanner/grad_select.py:2729-2740`, `daemon/launch_scanner/tranche.py:667`, `daemon/launch_scanner/tranche_protect.py:658` (payload-priced branch only). No 30s quote-freshness check exists anywhere; the only 30s figure in this area is Rule A entry age, which is graduation age, not quote freshness. |
| 2. Refuse entry without a live quote | **NOT FOUND as specified** | Nearest control only: `daemon/launch_scanner/entry_guard.py:219-245`, `quote_age_refusal`, applied at `daemon/launch_scanner/grad.py:1543-1546`. It refuses fail-closed when the quote/tape row is missing or its timestamps are missing, non-finite or future-dated, or when the data age exceeds the cap. But the cap is the generic `max_data_age_s` (120s in Stage B), the row can be a tape row rather than a fresh live quote, and there is no re-quote step for it to refuse on. The post-entry verify marks `dq_unverifiable` when no live quote is obtainable inside 120s (`grad_raw.py:764-831`), but that only flags a close after entry; it refuses nothing. |
| 3. Auto-exclude deviating closes over 25% from qualification and the demo | **PARTIAL: the flag exists, the exclusion does not** | Flag present: `daemon/launch_scanner/grad_raw.py:458` `FF_DEVIATION_FLAG_PCT = 25.0` (same in `moon_lane.py:327` and `raw_tight.py:333`), with the identical post-entry verify (`grad_raw.py:764-831`, constants lines 458-462: delay 15s, window 120s, 3 tries) and `entry_dq` stamping (`grad_raw.py:731-758`, `_ff_stamp_verify`, docstring: "Flag only — nothing is rewritten and no exit path reads it"). Exclusion absent: `grad.py`, `grad_select.py`, `tranche.py`, `tranche_protect.py` and `momentum_lane.py` contain zero occurrences of `payload_verify`, `entry_dq`, `FF_DEVIATION`, `entry_requote` or `live_requote`. `reconciliation.is_entry_price_excluded` has **no definition anywhere in the live repo** (no `reconciliation.py` defining it; `core/reconciliation/__init__.py` is an unrelated forex module; `is_voided` exists at `deploy/agt/voided_closes.py:86` only). The Live10 mirror exclusion block present in the export mirror is **absent** from `scripts/live10-demo-mirror` (diff of the two files: export-only lines 76-83 and 306-338; the live file contains no `ENTRY_PRICE_EXCLUDE`, `reconciliation` or `is_entry_price` reference at all). No verdict or qualification code reads `entry_dq`. |

Net for (a): the live repo has the post-entry 25% deviation **audit flag**
in `grad_raw.py` (plus `moon_lane.py` / `raw_tight.py`), byte-identical in
its constants and verify function to the export. It does **not** have the
re-quote step, the refusal, or any exclusion. The export is ahead of the
live repo by exactly the `_ff_entry_ff` shared function, the four lanes'
calls to it, the four lanes' `entry_requote` audit copies, the mirror
exclusion block, and the Rule A 30s re-verification lines, and even the
export lacks the code that produces the re-quote.

### (b) Running Stage B demo

Files checked: `scripts/stage_b/stage_b_config.json`,
`scripts/stage_b/stage_b_demo.py`, `scripts/stage_b/stage_b_watchdog.py`,
`scripts/stage_b/demo_status.py`, plus the entry path they drive
(`scripts/grad-select-trader` → `daemon/launch_scanner/grad_select.py` →
`daemon/launch_scanner/grad.py`, demo fill via
`daemon/launch_scanner/demo_fill.py`).

| Element | Found? | Where |
|---|---|---|
| 1. Re-quote at entry (30s freshness) | **NOT FOUND** | No `requote` string in any file under `scripts/stage_b/` or in the `grad.py` entry path. What exists instead is a data-age gate: `entry_guard.py:219-245` `quote_age_refusal` called at `grad.py:1543-1546`, plus a post-quote commit-time check at `grad.py:1563-1569` (`entry_guard.py:248-280`). The cap is `PAPER_ACCOUNT_MAX_DATA_AGE_S = 120` (`scripts/stage_b/stage_b_demo.py:193`, and `stage_b_config.json` env), not 30s, and it gates the age of the quote/tape row, it does not fetch a fresh live re-quote or compare it against a payload price. `demo_fill.py:12` states the demo fill "never re-quotes or re-rolls the simulated move". |
| 2. Refuse entry without a live quote | **NOT FOUND as specified** | The data-age gate above refuses fail-closed on a missing row or missing timestamps (`entry_guard.py:227-240`), and demo mode refuses when the demo filler is unavailable (`grad.py:1551-1553`, "demo exec: quote-simulation filler unavailable; entry refused"). That is refusal without quotable data / without a filler, not the fix's refusal without a fresh live re-quote. No code in the demo path requires a live quote to have been obtained at entry. Note the demo's booked entry price comes from the demo fill (Jupiter-quote simulation, `grad.py:1555-1578`, `filled = _fill["price_usd"]`), not from a migration payload price, so the exact stale-payload booking mechanism is not on this path; but that is a property of the demo fill, not an enforcement of the fix. |
| 3. Auto-exclude deviating closes over 25% from qualification and the demo | **NOT FOUND** | `stage_b_config.json` contains no re-quote, deviation, `entry_dq` or entry-price-exclusion term anywhere; its `verdict_rule` is "at 100 closes, if mean pnl per close is at most 0, `grad.py` `_verdict_check` halts the lane permanently", with no exclusion. `grad.py:3091-3137` `_verdict_check` computes expectancy over **all** closes in the ledger; its only qualification filter is the notional basis (`_close_basis`), not price deviation. `grad.py` contains zero `entry_dq` / `payload_verify` / `FF_DEVIATION` references. The Live10 mirror is explicitly **not run** in Stage B (`stage_b_config.json`, `driver.not_running`: "`scripts/live10-demo-mirror` (deadlocked by design, superseded by this funding decision)"), so the mirror exclusion could not apply even if the live mirror had it, which it does not. The Stage B supervisor (`stage_b_demo.py`, 435 lines) and watchdog (103 lines) contain no deviation or exclusion logic. |

Net for (b): **none of the three fix elements is enforced in the Stage B
demo.** The demo has a 120s data-age fail-closed gate and a 5% price-impact
cap (`PAPER_ACCOUNT_MAX_PRICE_IMPACT_PCT = 5`, `stage_b_demo.py:195`),
which are real freshness/impact controls but are not the Nov 28 fix: the
thresholds differ (120s vs 30s, 5% impact vs 25% deviation), the mechanism
differs (row age vs live re-quote vs payload-price comparison), and the
25% deviation exclusion from qualification is entirely absent, including
from the 100-close verdict rule that decides SURVIVED vs HALT.

## Bottom line

- **Verdict: NO.** Booked SURVIVED (+$51.249 net, +$0.51249 per funded
  close, +$0.256245 per $1 at the $2 stake) reproduces exactly, but the
  honesty-corrected value is uncomputable from surviving records (73/100
  closes gone, 27/100 unclassifiable, $0.00 of voided phantoms in the
  sample), the export's own bounds ([-$1,604.66, +$4,058.86]) dwarf the
  sample net, and the correction removes 98.0% of the demo's booked
  profit with honest closes net -$2,114.75.
- **Fix: NOT in the live repo as an enforced fix, and NOT in the Stage B
  demo at all.** Only the post-entry 25% deviation audit flag exists in
  the live repo (`grad_raw.py:458`, verify at lines 764-831), and it is
  explicitly flag-only. The re-quote producer exists nowhere (not even
  in the export); the mirror exclusion exists only in the export mirror,
  not the live mirror; `is_entry_price_excluded` is defined nowhere in
  the live repo. Stage B's 100-close verdict counts every close with no
  deviation exclusion.
