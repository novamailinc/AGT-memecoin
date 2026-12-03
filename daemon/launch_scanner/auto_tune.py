#!/usr/bin/env python3
"""Auto tuning for the Stage B grad-select trader (2026-12-02,
owner order: harden and hardcode auto tuning so the trader sees
signals faster and trades faster, autonomously, ASAP).

SPEED ONLY. The tuner decides four knobs from measured latency:

* backfill cadence + pages (GeckoTerminal newest-pools discovery)
* main-loop poll interval (scan + entry-quote retry cadence)
* queue priority (fresh stream candidates before stale retries)
* WebSocket reconnect urgency (mid-stream drops only)

It NEVER touches a trading parameter. The tuner has no reference
to any of them: not the 120 second entry rule, not the money
gates, not conviction, not veto, not one entry per mint, not the
100 close rule, not stake size. Its output keys are exactly
SPEED_KEYS; apply_settings() raises on anything else, and the
tests prove a tuner output applied to a config leaves every
trading value byte-identical.

Rate limits are hard ceilings, not targets. The GeckoTerminal
shared budget is 25 calls/min cross-process (sources.py
_GT_BUDGET_PER_MIN); this trader's backfill is capped at 10
calls/min (60 / cadence * pages <= 10) in every tuner state, so
headroom always remains for the tape fallback and the other
processes. When backfill sweeps start coming back empty (the
provider throttling or failing), the tuner backs off to the
slowest cadence instead of hammering. The PumpPortal handshake
refusal wait (3600s, the anti-ban protection) is NOT a tuner
knob and is never shortened: only the mid-stream-drop backoff
base moves, between 2s and 10s.

Every tuning action is journaled with the measurement that
caused it (JSONL, one line per action: knob, old, new,
measurement, reason) so the reason for each change can be
checked after the fact. Journaling is fail-soft: a bad path
never stops the trader.

Pure decision logic: AutoTuner takes measurements in
(observe_*) and answers in tick(). No imports from the trader,
no network, no ledger I/O. Time is injectable for tests.
"""

from __future__ import annotations

import collections
import json
import os
import threading
import time

# The ONLY keys a tuner output may carry. Anything else is a
# trading parameter and apply_settings() refuses it.
SPEED_KEYS = frozenset({
    "backfill_every_s",
    "backfill_pages",
    "poll_secs",
    "ws_backoff_base_s",
    "fresh_first",
})

# Trading parameters the tuner must never touch. Listed so a
# test can prove none of them is reachable from a tuner output;
# the tuner itself never reads or writes any of these.
TRADING_KEYS = frozenset({
    "entry_max_age_s",
    "max_grad_age_s",
    "daily_loss_usd",
    "max_drawdown_pct",
    "max_positions",
    "stake_usd",
    "notional_usd",
    "conviction",
    "veto",
    "one_entry_per_mint",
    "verdict_sample_closes",
    "hard_stop_mult",
    "leg_a_target",
    "leg_b_target",
    "leg_c_trail",
    "pump_trail_pct",
})

# GeckoTerminal shared budget (sources.py _GT_BUDGET_PER_MIN).
# This trader's backfill never uses more than this share of it.
GT_BUDGET_PER_MIN = 25
BACKFILL_CALLS_PER_MIN_MAX = 10

# Bounds for each knob. Defaults are today's live values.
BACKFILL_EVERY_S_DEFAULT = 60.0
BACKFILL_EVERY_S_MIN = 20.0
BACKFILL_EVERY_S_MAX = 120.0
BACKFILL_PAGES_DEFAULT = 5
BACKFILL_PAGES_MIN = 2
BACKFILL_PAGES_MAX = 5
POLL_SECS_DEFAULT = 5.0
POLL_SECS_MIN = 2.0
POLL_SECS_MAX = 5.0
WS_BACKOFF_BASE_DEFAULT = 10.0
WS_BACKOFF_BASE_MIN = 2.0
WS_BACKOFF_BASE_MAX = 10.0

# Hysteresis: a knob may not move again until its dwell has
# passed, so a noisy measurement can never flap the trader.
DWELL_S = 300.0
POLL_DWELL_S = 60.0

# Decision thresholds, all measured, all in the open.
SLOW_AGE_TIGHTEN_S = 45.0    # median slow_entry age above this: tighten
SLOW_AGE_TIGHT_S = 60.0      # median above this: tightest backfill
SLOW_AGE_RELAX_S = 35.0      # median at/below this + healthy WS: relax
EMPTY_RATE_BACKOFF = 0.25    # backfill empty fraction above this: back off
EMPTY_RATE_RECOVER = 0.10    # empty fraction below this: re-evaluate
MIN_OBSERVATIONS = 5         # rejects needed before the age rule acts


def _median(values):
    vals = sorted(values)
    n = len(vals)
    if n == 0:
        return None
    if n % 2:
        return float(vals[n // 2])
    return (float(vals[n // 2 - 1]) + float(vals[n // 2])) / 2.0


def backfill_calls_per_min(every_s, pages):
    """GT calls per minute one backfill setting costs. The tuner
    never lets this exceed BACKFILL_CALLS_PER_MIN_MAX."""
    if every_s <= 0:
        return float("inf")
    return 60.0 / float(every_s) * int(pages)


def order_candidates(cands, fresh_mints, fresh_first):
    """Queue priority, pure. When fresh-first is on, candidates
    whose mint arrived on this cycle's stream go first and stale
    watchlist retries go last; the relative order inside each
    group is kept. When off, the input order is returned
    untouched. Never drops or duplicates a candidate."""
    if not fresh_first or not fresh_mints:
        return list(cands)
    fresh = set(str(m) for m in fresh_mints)
    head = [c for c in cands
            if str((c or {}).get("mint") or "") in fresh]
    tail = [c for c in cands
            if str((c or {}).get("mint") or "") not in fresh]
    return head + tail


def apply_settings(base, settings):
    """Apply a tuner output to a settings dict. Returns a NEW
    dict; only SPEED_KEYS may change. Raises ValueError on any
    other key, so a trading parameter can never move through
    the tuner — even by accident. The base dict is untouched."""
    for key in settings:
        if key not in SPEED_KEYS:
            raise ValueError(
                "auto_tune refuses non-speed key %r" % (key,))
    out = dict(base)
    out.update(settings)
    return out


class AutoTuner:
    """Rolling measurements in, speed settings out."""

    def __init__(self, journal_path=None, clock=None):
        self._clock = clock or time.time
        self._journal_path = journal_path
        self._lock = threading.Lock()
        # Rolling measurements (bounded, in-memory only).
        self._slow_ages = collections.deque(maxlen=200)
        self._reject_counts = collections.Counter()
        self._backfill_results = collections.deque(maxlen=50)
        self._scan_seconds = collections.deque(maxlen=50)
        self._ws_healthy = True
        self._ws_connects = 0
        self._ws_last_drop_ts = None
        self._ws_last_recovery_s = None
        self._ws_healthy_since = None
        self._ws_recent_drops = collections.deque(maxlen=10)
        self._ws_refusal_seen = False
        # Current settings (start at today's live values).
        self._settings = {
            "backfill_every_s": BACKFILL_EVERY_S_DEFAULT,
            "backfill_pages": BACKFILL_PAGES_DEFAULT,
            "poll_secs": POLL_SECS_DEFAULT,
            "ws_backoff_base_s": WS_BACKOFF_BASE_DEFAULT,
            "fresh_first": False,
        }
        self._changed_at = {}
        self._catch_up_pending = False
        self._activity_until = 0.0

    # -- measurements (called by the trader; never raise) --------

    def observe_reject(self, reason, grad_age_s=None):
        """One filter/recheck rejection. Only slow_entry carries
        an age; other reasons count toward the totals only."""
        try:
            with self._lock:
                self._reject_counts[str(reason)] += 1
                if str(reason) == "slow_entry" and \
                        isinstance(grad_age_s, (int, float)):
                    self._slow_ages.append(float(grad_age_s))
        except Exception:
            pass

    def observe_backfill(self, rows):
        """One backfill sweep result: row count (0 = empty)."""
        try:
            with self._lock:
                self._backfill_results.append(int(rows or 0))
        except Exception:
            pass

    def observe_scan(self, seconds):
        """One scan cycle duration (evaluation latency)."""
        try:
            with self._lock:
                if isinstance(seconds, (int, float)) and seconds >= 0:
                    self._scan_seconds.append(float(seconds))
        except Exception:
            pass

    def observe_ws(self, healthy, connects):
        """Feed health sample. Tracks drops, recoveries and the
        healthy stretch; a False->True edge arms one catch-up
        backfill (consumed by the trader on the next tick)."""
        try:
            now = self._clock()
            with self._lock:
                healthy = bool(healthy)
                if self._ws_healthy and not healthy:
                    self._ws_last_drop_ts = now
                    self._ws_healthy_since = None
                if not self._ws_healthy and healthy:
                    if self._ws_last_drop_ts is not None:
                        self._ws_last_recovery_s = \
                            now - self._ws_last_drop_ts
                        self._ws_recent_drops.append(
                            self._ws_last_recovery_s)
                    self._ws_healthy_since = now
                    self._catch_up_pending = True
                if healthy and self._ws_healthy_since is None:
                    self._ws_healthy_since = now
                self._ws_healthy = healthy
                try:
                    self._ws_connects = int(connects)
                except Exception:
                    pass
        except Exception:
            pass

    def observe_handshake_refusal(self):
        """A refused handshake (possible server ban). The tuner
        records it so the reconnect base goes back to the slow
        end; the 3600s refusal wait itself is never touched."""
        try:
            with self._lock:
                self._ws_refusal_seen = True
        except Exception:
            pass

    def observe_activity(self, fresh=False, retry_pending=False):
        """Stream or retry activity: keeps the fast poll alive
        for a short window after the last activity."""
        try:
            if fresh or retry_pending:
                with self._lock:
                    self._activity_until = self._clock() + 30.0
        except Exception:
            pass

    # -- decision ---------------------------------------------------

    def settings(self):
        with self._lock:
            return dict(self._settings)

    def take_catch_up(self):
        """Consume the pending catch-up backfill flag (one shot)."""
        with self._lock:
            pending = self._catch_up_pending
            self._catch_up_pending = False
            return pending

    def _may_move(self, knob, now, dwell):
        last = self._changed_at.get(knob)
        return last is None or (now - last) >= dwell

    def _set(self, knob, value, now, measurement, reason, actions,
            dwell_key=None):
        old = self._settings.get(knob)
        if old == value:
            return
        self._settings[knob] = value
        # The dwell is keyed per knob GROUP (backfill_every_s and
        # backfill_pages move together), not per setting key.
        self._changed_at[dwell_key or knob] = now
        actions.append({
            "ts": now,
            "knob": knob,
            "old": old,
            "new": value,
            "measurement": measurement,
            "reason": reason,
        })

    def tick(self, now=None):
        """Decide from the rolling measurements. Returns
        (settings, actions): the new settings dict (speed keys
        only) and the list of tuning actions taken this tick
        (empty when nothing moved). Actions are journaled by
        the caller through journal()."""
        now = self._clock() if now is None else now
        with self._lock:
            actions = []
            med = _median(list(self._slow_ages)) \
                if len(self._slow_ages) >= MIN_OBSERVATIONS else None
            empties = list(self._backfill_results)
            empty_rate = (sum(1 for r in empties if r == 0)
                          / float(len(empties))) if len(empties) >= 5 \
                else None
            healthy_for = None
            if self._ws_healthy and self._ws_healthy_since is not None:
                healthy_for = now - self._ws_healthy_since

            # Backfill cadence + pages (the big lever: discovery
            # delay is uniform 0..cadence, so a tighter cadence
            # moves the whole slow_entry age distribution left).
            # The empty-rate backoff overrides the age rule: a
            # failing provider must be rested, not hammered.
            if empty_rate is not None and \
                    empty_rate > EMPTY_RATE_BACKOFF:
                if self._may_move("backfill", now, DWELL_S):
                    self._set("backfill_every_s",
                              BACKFILL_EVERY_S_MAX, now,
                              {"empty_rate": round(empty_rate, 2),
                               "sweeps": len(empties)},
                              "backfill empty rate %.0f%% over %d "
                              "sweeps: provider may be throttling, "
                              "rest it" % (empty_rate * 100,
                                          len(empties)), actions, dwell_key="backfill")
                    self._set("backfill_pages",
                              BACKFILL_PAGES_MIN, now,
                              {"empty_rate": round(empty_rate, 2)},
                              "same backoff: fewest pages while "
                              "resting", actions, dwell_key="backfill")
            elif med is not None and med > SLOW_AGE_TIGHT_S:
                if self._may_move("backfill", now, DWELL_S):
                    self._set("backfill_every_s", 20.0, now,
                              {"slow_entry_median_s": round(med, 1),
                               "n": len(self._slow_ages)},
                              "median slow_entry age %.1fs: tightest "
                              "backfill" % med, actions, dwell_key="backfill")
                    self._set("backfill_pages", 3, now,
                              {"slow_entry_median_s": round(med, 1)},
                              "3 pages keeps backfill at %.0f "
                              "calls/min" % backfill_calls_per_min(
                                  20.0, 3), actions, dwell_key="backfill")
            elif med is not None and med > SLOW_AGE_TIGHTEN_S:
                if self._may_move("backfill", now, DWELL_S):
                    self._set("backfill_every_s", 30.0, now,
                              {"slow_entry_median_s": round(med, 1),
                               "n": len(self._slow_ages)},
                              "median slow_entry age %.1fs: tighten "
                              "backfill" % med, actions, dwell_key="backfill")
                    self._set("backfill_pages", 5, now,
                              {"slow_entry_median_s": round(med, 1)},
                              "5 pages keeps backfill at %.0f "
                              "calls/min" % backfill_calls_per_min(
                                  30.0, 5), actions, dwell_key="backfill")
            elif (med is None or med <= SLOW_AGE_RELAX_S) and \
                    (empty_rate is None or
                     empty_rate <= EMPTY_RATE_RECOVER) and \
                    healthy_for is not None and healthy_for >= 600.0:
                if self._may_move("backfill", now, DWELL_S):
                    self._set("backfill_every_s",
                              BACKFILL_EVERY_S_DEFAULT, now,
                              {"slow_entry_median_s":
                               (round(med, 1) if med is not None
                                else None),
                               "ws_healthy_s": round(healthy_for)},
                              "ages healthy and stream up 10min: "
                              "relax backfill to the default, save "
                              "quota", actions, dwell_key="backfill")
                    self._set("backfill_pages",
                              BACKFILL_PAGES_DEFAULT, now,
                              {"slow_entry_median_s":
                               (round(med, 1) if med is not None
                                else None)},
                              "same relaxation: full pages again",
                              actions, dwell_key="backfill")

            # Poll interval: fast while there is anything fresh
            # to evaluate or a quote retry pending in-window
            # (more quote attempts inside the 120s entry window);
            # slow when idle.
            active = now < self._activity_until
            want_poll = POLL_SECS_MIN if active else POLL_SECS_MAX
            if self._settings["poll_secs"] != want_poll and \
                    self._may_move("poll", now, POLL_DWELL_S):
                self._set("poll_secs", want_poll, now,
                          {"active": active},
                          "activity in the last 30s, fast poll"
                          if active else "idle, slow poll to save "
                          "cycles", actions, dwell_key="poll")

            # Reconnect urgency: fast base only after a run of
            # mid-stream drops that recovered quickly; any
            # handshake refusal sends it back to the slow end.
            # The 3600s refusal wait is not a knob here.
            if self._ws_refusal_seen:
                if self._settings["ws_backoff_base_s"] != \
                        WS_BACKOFF_BASE_DEFAULT and \
                        self._may_move("ws_backoff", now, DWELL_S):
                    self._set("ws_backoff_base_s",
                              WS_BACKOFF_BASE_DEFAULT, now,
                              {"handshake_refusal": True},
                              "handshake refusal seen: slow "
                              "reconnect base, never hammer a "
                              "possible ban", actions, dwell_key="ws_backoff")
                    self._ws_refusal_seen = False
                    self._ws_recent_drops.clear()
            else:
                drops = list(self._ws_recent_drops)
                fast = len(drops) >= 3 and all(
                    (d is not None and d <= 20.0) for d in drops[-3:])
                want_base = WS_BACKOFF_BASE_MIN if fast \
                    else WS_BACKOFF_BASE_DEFAULT
                if self._settings["ws_backoff_base_s"] != want_base \
                        and self._may_move("ws_backoff", now, DWELL_S):
                    self._set("ws_backoff_base_s", want_base, now,
                              {"recent_recoveries_s":
                               [round(d, 1) for d in drops[-3:]]},
                              "last 3 drops recovered in <=20s: "
                              "fast reconnect base"
                              if fast else "no fast-recovery run: "
                              "default reconnect base", actions, dwell_key="ws_backoff")

            # Queue priority: fresh stream candidates first
            # while the slow_entry ages say backfill rows are
            # crowding the evaluation slots, or the stream is
            # down (backfill is the only source and its rows are
            # the stale ones). Off when ages are healthy.
            want_fresh = False
            if med is not None and med > SLOW_AGE_RELAX_S:
                want_fresh = True
            elif not self._ws_healthy:
                want_fresh = True
            if self._settings["fresh_first"] != want_fresh and \
                    self._may_move("fresh_first", now, DWELL_S):
                self._set("fresh_first", want_fresh, now,
                          {"slow_entry_median_s":
                           (round(med, 1) if med is not None else None),
                           "ws_healthy": self._ws_healthy},
                          "fresh-first on: fresh candidates are "
                          "the only ones that can still enter"
                          if want_fresh else "ages healthy: "
                          "fresh-first off", actions, dwell_key="fresh_first")

            return dict(self._settings), actions

    # -- journal ------------------------------------------------------

    def journal(self, actions):
        """Append tuning actions to the journal file, one JSON
        line each, with the measurement that caused them.
        Fail-soft: never raises."""
        if not actions or not self._journal_path:
            return
        try:
            path = self._journal_path
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "a") as fh:
                for action in actions:
                    fh.write(json.dumps(action, default=str) + "\n")
        except Exception:
            pass
