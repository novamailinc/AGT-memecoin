# Stage B demo start report — AGT-memecoin

- Started: 2026-11-30 ~09:34 UTC (supervisor PID 5082, trader PID 5085)
- Commit: `e4a9040f2c06ba1d0451d70f99bbbf554f4b3992` on main (parent `a13cf7c`)
- CI run **46390084028**: conclusion **success**, all three jobs green
  (Python test suites, Worker contract tests, Installer idempotency),
  verified on head `e4a9040f2`.
- Local gate: `pytest tests -q` **4,531 passed, 14 warnings,
  8 subtests passed** in 458s (Stage A baseline 4,524 + 7 new Stage B
  tests). Bare `pytest -q` (whole tree) does NOT collect: 4
  pre-existing duplicate-basename import mismatches under
  `tools/memecoin-toolkit/` vs `tests/` (`test_risk`,
  `test_realdata`, `test_sizing`). That is a local-only artifact of
  running the wrong scope; CI runs `pytest tests -q`, which is what
  was gated on. Script tests cannot run locally (`contained.sh`
  namespace blocked); CI runs them.
- Watchdog cron: `stage-b-demo-watchdog`, every 5 minutes, created
  and verified (manual run: "supervisor alive pid=5082 age=3s
  state=running", exit 0).

## Config summary

- Driver: `scripts/grad-select-trader` ONLY (5s loop, PumpPortal
  migration WebSocket primary + GeckoTerminal newest-pools backfill
  every 60s, DexScreener pricing, exit polling, heartbeat thread).
- Home: `/home/hatch/.forex-agent-stage-b` (fresh; no October ledger
  exists on this VM, nothing disturbed).
- Env: `FOREX_AGENT_HOME` fresh home, `PAPER_ACCOUNT_START=100`,
  `AGT_GRAD_CYCLE_ENABLED` unset (legacy loop runs),
  `PYTHONPATH` repo root.
- Entry: grad_select evidence filters only (serial deployers,
  fast curve, canonical pools only, copycat tickers). NO safety
  gate, NO veto, by design. 10-minute graduation window, one entry
  per mint ever.
- Exit ladder: 50% at 2x, 25% at 3x, final 25% on 30% trailing stop
  armed at 1.5x peak, -50% hard stop, 24h time stop.
- NOT running: Live10 mirror, other lanes, intelligence daemon,
  `daemon/grad_cycle.py`, `daemon/supervisor.py`, the full
  `scripts/supervisor` roster, MainnetExecutor / execution_seam.
- Full recorded config: `scripts/stage_b/stage_b_config.json`.

## Funding model decision (recorded explicitly)

Lane-notional model: **$100 simulated bankroll, $25 stakes**, max 4
concurrent $25 positions, max total exposure $100. Reason: the $10
build-time testing balance (`demo_starting_balance_usd=10.0`) cannot
fund a single $25 lane trade (paper_account.try_debit refuses any
$25 debit against $10 cash, proven by execution in the Stage A
report), and the Live10 mirror is deadlocked by design
(`SHARE_START 2.50 < MIN_BALANCE 10.00`) and is NOT run. The $10
balance stays as recorded history; it does not fund this demo.
Decided under Zenas's blanket authorization for Stage B because the
$10 model cannot fund a trade.

## Design correction: paper-account gates are ON (recorded explicitly)

The brief said to leave the paper-account gates OFF and enforce
section 13 in the supervisor instead. That premise cannot trade at
all in current code, proven by execution during the build:

- `daemon/launch_scanner/paper_account.py` `_try_debit`: with gates
  off every entry is refused ("mandatory gates off; entry blocked
  fail-closed"). Probe: gates off, $25 debit refused with exactly
  that reason.
- `grad.py:1559` passes `max_price_impact_pct()` into the demo
  fill, and `demo_fill._preflight` refuses when the impact cap or
  the max data age is unset.

Correction: `PAPER_ACCOUNT_GATES_ENABLED=1` with the section 13
numbers as the thresholds (daily loss $3.00, drawdown 10%,
exposure 100%, 4 simultaneous trades / 4 positions, $100 total
exposure, $25 per-token exposure, 120s data age, 5% price impact).
The supervisor enforces the same section 13 numbers as a second
layer (polls every 2s from the paper-account ledger plus
DexScreener marks; breach stops the trader with no restart and
writes `run/stage-b/gate_breach.json`). Probe with these env vars:
$25 debit succeeds, $125 debit refused ("spendable cash $75.00 <
stake $125.00"), cash $75.00 after. This is recorded in
`scripts/stage_b/stage_b_config.json` under
`design_correction_gates_on`, not silently changed.

## Technical guarantee proof

No call chain from any paper/demo path to signing or submission
code. Verified in code and by test (all 7 tests in
`tests/test_stage_b_demo.py` pass):

- `test_demo_fill_uses_simulation_executor`: demo_fill imports
  SimulationExecutor, never MainnetExecutor.
- `test_demo_path_mainnet_imports_are_constants_only`: no module
  in {grad-select-trader, grad.py, grad_select.py, demo_fill.py}
  imports anything from mainnet_executor except the constants
  SOL_MINT / DEFAULT_PRIORITY_FEE_LAMPORTS.
- `test_execution_seam_not_imported_by_lane_or_trader`:
  execution_seam is imported by no lane or trader.
- `test_no_deployment_marker_under_stage_b_home`: no
  `live/deployment.json` under the stage-b home, so arm_live
  cannot pass.
- `test_stage_b_config_matches_funding_decision`: config equals
  the recorded funding decision (bankroll 100, stake 25) and gates
  (daily loss 3.00, drawdown 10), verdict rule active, 100 closes.
- `test_paper_account_funds_25_and_refuses_125`: fresh paper
  account with PAPER_ACCOUNT_START=100 funds a $25 debit and
  refuses a $125 debit (fail-closed both ways).
- `test_supervisor_refuses_second_instance`: supervisor exits 2
  while the lock is held.

Arming a live send would need all five conditions together: a new
live path module, a MainnetExecutor built with a real key provider
and RPC URL then armed via arm_live(), a deployment marker at
`FOREX_AGENT_HOME/live/deployment.json` (absent), qualification
registry plus owner admission, and a deliberate code change
swapping the executor. None exists in this demo.

## Daemon + heartbeat evidence

- Supervisor PID **5082**, trader child PID **5085**, both running
  continuously since 09:34 UTC. Restarts 0.
- Heartbeat `run/stage-b/heartbeat.json` advancing every 5s; at
  the last check (10:14 UTC) ts fresh, heartbeat 2s old at every
  poll, state `running`, gate `ok`, uptime 2,421s, entries 0,
  closes 0, open 0, equity $100.00, day realized pnl $0.00,
  drawdown 0.00%.
- Trader log `run/stage-b/trader.log` shows the loop running (5s
  cycle, GT backfill cycles, loop summaries). No errors,
  exceptions, or tracebacks in the log.
- `demo_status.py` verified working (JSON + human summary).

## First trades observed: NONE YET (honest state)

- **0 trades, 0 closes, 0 open positions in ~40 minutes of
  observation** (launch 09:34 UTC through 10:14 UTC, six
  5-minute status polls, all identical: 0 trades).
- Discovery/evaluation counts: **7 candidates evaluated, all
  filter-rejected** — 6 `unknown_canonical`, 1 `copycat_ticker`.
  7 dead mints recorded. Lane ledger: bankroll $100.00 notional,
  state `active`, verdict None, killswitch not halted.
- Paper account **not created yet**: no entry passed the filters,
  so no debit was ever attempted. That is expected at 0 entries,
  not a failure.
- Why so few candidates: **PumpPortal refused the handshake at
  startup** (09:34:27 UTC, "server refused the handshake
  (possible ban) — reconnecting in 3600s"), so the live migration
  stream is down for the first hour and discovery is running on
  GeckoTerminal backfill only. Every loop line shows "0 stream".
  Next PumpPortal retry ~10:34 UTC. If the refusal persists,
  discovery stays thin (backfill only) and entries will be rare.
  This is an open risk, see below.
- Nothing is faked: no trade has landed, and no trade is claimed.

## Provider health-check result

`scripts/rpc_health_check.py` exit 0, all five live (run
2026-11-30 ~09:00 UTC, slots ~475,703,000):

- helius: ok 475703000
- helius-2: ok 475703018
- helius-3: ok 475703035
- alchemy: ok 475703058
- chainstack: ok 475703074

Covered going forward by the 6-hour `rpc-health-watch` cron.

## 100-close verdict note

The pre-registered verdict stays ACTIVE and unchanged: at 100
closes, if mean pnl per close is at most 0, `grad.py`
`_verdict_check` halts the lane permanently via killswitch
(human-only re-enable). The demo may therefore halt at 100 closes
by design if expectancy is not positive, and reaching 500 trades
then needs a strategy change (directive section 14) or Zenas's
word. Current count: 0 closes.

## RPC architecture note

The five RPC providers (Helius 1/2/3, Alchemy, Chainstack) are NOT
on the trade-loop path: the October bot never used them; they feed
the intelligence daemon only. The trade loop uses free public
endpoints only (PumpPortal, GeckoTerminal, DexScreener, Jupiter
`api.jup.ag` swap/v1). No daemon-usable keys exist on this VM (no
env vars, no key files; verified boolean only). The demo fill path
needs Jupiter quotes to price entries; the first live entry will
be the real test of that path from this VM.

## Telegram

No Telegram credential exists on this VM (no env vars, no bot
token file; the Telegram Bot provider was disconnected
2026-11-27). The lane's 2x confirmation card senders fail soft
(no token file under the stage-b home) and nothing is sent to
Telegram. The cards are therefore disabled for this demo by
absence of any credential; do not message Zenas on every 2x
without asking.

## Open risks

1. PumpPortal handshake refused at startup ("possible ban"),
   retry ~10:34 UTC. Discovery is GT-backfill-only until it
   reconnects; if the ban persists, entries will be rare and the
   500-trade / 30-day clock will run slow.
2. ArmedWatcher push pricing unavailable ("WebSocket endpoint
   unavailable: no configured endpoint", recurring warning).
   Exits still poll every 5s (loop) / ~10s (exit poller), so this
   is latency only, not a functional gap, but it is unproven
   under a fast exit.
3. The marks subsystem the paper-account gates depend on is
   unproven live with open positions. The first entry exercises
   it: central marks collection, the Jupiter quote in the demo
   fill, and the supervisor's DexScreener marks. A failure there
   fails closed (entries refused), which is safe but stops
   trading.
4. Host reboots wipe the daemons (known VM behavior). The
   5-minute watchdog cron relaunches the supervisor; the trader
   restarts under it. The lane ledger and paper account persist
   under the stage-b home.
5. Daily-loss gate is tight at $3.00 on a $100 bankroll with $25
   stakes: a single hard-stop loss (-$12.50+ on a $25 stake) can
   breach the daily gate by itself. That is the section 13 rule
   as written, enforced twice over; expect early gate pauses if
   the first trades lose. This is by design, not a bug.

## Incident during the build (recorded, cleaned up)

While verifying the trader could start, I ran
`python3 scripts/grad-select-trader --help` expecting a usage
print. The script ignores arguments and started the live loop
against the DEFAULT home `~/.forex-agent` for ~90 seconds before
it was stopped. It created a fresh `grad_select_ledger.json`
(no October ledger existed there, so nothing was overwritten),
0 entries, 0 closes, 1 select rejection, plus card journals, a
health file, a killswitch lane entry, and usage/quota files.
No trade was placed (the $10 account cannot fund a $25 debit)
and no process remained running. I removed every file the run
created (ledger, lock, health, card journals, killswitch
state.json/.bak/.lock, acquisition usage files, run heartbeat
and pid). Two files it touched may have pre-existed and were
left in place with their modified content:
`acquisition_quota_public.json` (quota counters from 4 calls)
and `ticker_saturation.json` / `rugger_registry.json`
(mtimes 08:47 UTC). The Stage B home was never touched by this
incident.

## Commands

Check status (from the repo root
`~/workspace/agt-memecoin/work/merged`):

```
python3 scripts/stage_b/demo_status.py
python3 scripts/stage_b/stage_b_watchdog.py
cat run/stage-b/heartbeat.json
tail -20 run/stage-b/trader.log
```

Stop the demo (disable the watchdog FIRST or it relaunches the
supervisor within 5 minutes; then SIGTERM the supervisor, which
stops the trader child cleanly):

```
cron.remove id=stage-b-demo-watchdog   # via the cron tool, or disable it
kill -TERM 5082                        # supervisor PID; it stops the trader
```

Restart the demo (from the repo root):

```
nohup python3 scripts/stage_b/stage_b_demo.py > run/stage-b/supervisor.log 2>&1 &
```

or run the watchdog once (it relaunches only when the supervisor
is dead and the lock is free):

```
python3 scripts/stage_b/stage_b_watchdog.py
```

If the state is `paused-gate`, check `run/stage-b/gate_breach.json`
first: the supervisor will not restart the trader until the
breach file is reviewed and removed by a human. If the state is
`halted-verdict`, the 100-close verdict fired; re-enable is
human-only via the killswitch.
