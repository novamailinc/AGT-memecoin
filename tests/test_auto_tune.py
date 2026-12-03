#!/usr/bin/env python3
"""Auto tuning tests (2026-12-02, owner order: harden and hardcode
auto tuning so the trader sees signals faster and trades faster).

Proves the tuner in daemon/launch_scanner/auto_tune.py:
- it outputs speed knobs only, never a trading parameter;
- applying its output leaves every trading value untouched,
  and a trading key in its output is refused outright;
- the GeckoTerminal backfill never exceeds 10 calls/min in any
  tuner state (shared budget is 25/min);
- hysteresis: no flapping inside the dwell;
- the 3600s handshake-refusal wait is never touched;
- every action is journaled with the measurement that caused it;
- a failing provider makes the tuner back off, not hammer;
- the catch-up backfill is one-shot;
- the reconnect base stays inside [2s, 10s].

No network, no ledger, no trader. pytest style.
"""
import json
import os
import sys
import tempfile

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_REPO_ROOT, "daemon", "launch_scanner"))
sys.path.insert(0, _REPO_ROOT)

from daemon.launch_scanner import auto_tune as AT
from daemon.launch_scanner import pumpportal as PP


class FakeClock:
    def __init__(self, t=1000000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


def _tuner():
    clock = FakeClock()
    path = os.path.join(tempfile.mkdtemp(prefix="autotune-"),
                        "auto_tune.jsonl")
    tuner = AT.AutoTuner(journal_path=path, clock=clock)
    return tuner, clock, path


def _settings_after(tuner, clock, now=None):
    settings, actions = tuner.tick(now=clock.t if now is None else now)
    return settings, actions


def test_output_keys_are_speed_only():
    tuner, clock, _ = _tuner()
    for age in [58.0] * 10:
        tuner.observe_reject("slow_entry", age)
    tuner.observe_ws(False, 1)
    tuner.observe_ws(True, 2)
    settings, _ = _settings_after(tuner, clock)
    assert set(settings) <= AT.SPEED_KEYS
    assert not (set(settings) & AT.TRADING_KEYS)


def test_apply_settings_refuses_every_trading_key():
    base = {"entry_max_age_s": 120.0, "poll_secs": 5.0}
    for key in sorted(AT.TRADING_KEYS):
        try:
            AT.apply_settings(base, {key: 999})
        except ValueError:
            continue
        raise AssertionError("trading key accepted: %s" % key)
    assert base == {"entry_max_age_s": 120.0, "poll_secs": 5.0}


def test_apply_settings_leaves_trading_values_untouched():
    base = {
        "entry_max_age_s": 120.0,
        "daily_loss_usd": 3.00,
        "max_drawdown_pct": 10.0,
        "max_positions": 4,
        "stake_usd": 25.0,
        "verdict_sample_closes": 100,
        "hard_stop_mult": 0.50,
        "poll_secs": 5.0,
        "backfill_every_s": 60.0,
    }
    out = AT.apply_settings(base, {
        "poll_secs": 2.0,
        "backfill_every_s": 20.0,
        "backfill_pages": 3,
        "fresh_first": True,
    })
    for key in ("entry_max_age_s", "daily_loss_usd",
                "max_drawdown_pct", "max_positions", "stake_usd",
                "verdict_sample_closes", "hard_stop_mult"):
        assert out[key] == base[key], key
    assert out["poll_secs"] == 2.0
    assert out["backfill_every_s"] == 20.0
    assert base["poll_secs"] == 5.0  # base dict untouched


def test_backfill_call_ceiling_in_every_state():
    tuner, clock, _ = _tuner()
    seen = set()

    def _record():
        settings, _ = _settings_after(tuner, clock)
        pair = (settings["backfill_every_s"],
                settings["backfill_pages"])
        seen.add(pair)
        assert AT.backfill_calls_per_min(*pair) <= \
            AT.BACKFILL_CALLS_PER_MIN_MAX, pair

    _record()  # defaults: 60s x 5 = 5/min
    for age in [58.0] * 10:
        tuner.observe_reject("slow_entry", age)
    _record()  # tighten: 30s x 5 = 10/min
    clock.advance(301)
    for age in [90.0] * 10:
        tuner.observe_reject("slow_entry", age)
    _record()  # tightest: 20s x 3 = 9/min
    clock.advance(301)
    for _ in range(8):
        tuner.observe_backfill(0)
    for _ in range(2):
        tuner.observe_backfill(5)
    _record()  # empty backoff: 120s x 2 = 1/min
    assert seen == {(60.0, 5), (30.0, 5), (20.0, 3), (120.0, 2)}, seen


def test_hysteresis_no_flap_inside_dwell():
    tuner, clock, _ = _tuner()
    for age in [58.0] * 10:
        tuner.observe_reject("slow_entry", age)
    _, actions1 = _settings_after(tuner, clock)
    assert actions1, "first tick should tighten"
    _, actions2 = _settings_after(tuner, clock)
    assert actions2 == [], actions2
    clock.advance(100)
    _, actions3 = _settings_after(tuner, clock)
    assert actions3 == [], actions3
    clock.advance(201)  # past the 300s dwell
    for age in [90.0] * 10:
        tuner.observe_reject("slow_entry", age)
    _, actions4 = _settings_after(tuner, clock)
    assert actions4, "after the dwell a worse age must act"


def test_handshake_refusal_wait_never_touched():
    assert PP.HANDSHAKE_BACKOFF_S == 3600.0
    tuner, clock, _ = _tuner()
    for _ in range(3):
        tuner.observe_ws(False, 1)
        clock.advance(5)
        tuner.observe_ws(True, 2)
        clock.advance(5)
    settings, _ = _settings_after(tuner, clock)
    assert settings["ws_backoff_base_s"] == 2.0
    assert "handshake" not in str(settings)
    tuner.observe_handshake_refusal()
    clock.advance(301)
    settings, _ = _settings_after(tuner, clock)
    assert settings["ws_backoff_base_s"] == 10.0


def test_ws_backoff_base_stays_in_bounds():
    tuner, clock, _ = _tuner()
    settings, _ = _settings_after(tuner, clock)
    assert settings["ws_backoff_base_s"] == 10.0
    for _ in range(5):
        tuner.observe_ws(False, 1)
        clock.advance(1)
        tuner.observe_ws(True, 2)
        clock.advance(1)
    settings, _ = _settings_after(tuner, clock)
    assert 2.0 <= settings["ws_backoff_base_s"] <= 10.0


def test_every_action_journaled_with_its_measurement():
    tuner, clock, path = _tuner()
    for age in [58.0] * 10:
        tuner.observe_reject("slow_entry", age)
    _, actions = _settings_after(tuner, clock)
    assert actions
    tuner.journal(actions)
    lines = [json.loads(line) for line in open(path)]
    assert len(lines) == len(actions)
    for line in lines:
        assert line["knob"] in AT.SPEED_KEYS
        assert "old" in line and "new" in line
        assert "measurement" in line and "reason" in line
        assert "slow_entry_median_s" in str(line["measurement"])


def test_empty_backfill_backs_off_then_recovers():
    tuner, clock, _ = _tuner()
    for _ in range(8):
        tuner.observe_backfill(0)
    for _ in range(2):
        tuner.observe_backfill(5)
    settings, actions = _settings_after(tuner, clock)
    assert settings["backfill_every_s"] == 120.0
    assert settings["backfill_pages"] == 2
    assert any(a["knob"] == "backfill_every_s" for a in actions)
    clock.advance(301)
    for _ in range(50):
        tuner.observe_backfill(5)
    for age in [20.0] * 20:
        tuner.observe_reject("slow_entry", age)
    tuner.observe_ws(True, 3)
    clock.advance(601)
    settings, _ = _settings_after(tuner, clock)
    assert settings["backfill_every_s"] == 60.0


def test_catch_up_backfill_is_one_shot():
    tuner, clock, _ = _tuner()
    assert tuner.take_catch_up() is False
    tuner.observe_ws(False, 1)
    assert tuner.take_catch_up() is False
    tuner.observe_ws(True, 2)
    assert tuner.take_catch_up() is True
    assert tuner.take_catch_up() is False


def test_poll_fast_on_activity_slow_when_idle():
    tuner, clock, _ = _tuner()
    settings, _ = _settings_after(tuner, clock)
    assert settings["poll_secs"] == 5.0
    tuner.observe_activity(fresh=True)
    settings, _ = _settings_after(tuner, clock)
    assert settings["poll_secs"] == 2.0
    clock.advance(61)  # past the 30s activity window + poll dwell
    settings, _ = _settings_after(tuner, clock)
    assert settings["poll_secs"] == 5.0


def test_fresh_first_on_when_ages_high_off_when_healthy():
    tuner, clock, _ = _tuner()
    settings, _ = _settings_after(tuner, clock)
    assert settings["fresh_first"] is False
    for age in [50.0] * 10:
        tuner.observe_reject("slow_entry", age)
    settings, _ = _settings_after(tuner, clock)
    assert settings["fresh_first"] is True
    clock.advance(301)
    for age in [20.0] * 20:
        tuner.observe_reject("slow_entry", age)
    tuner.observe_ws(True, 3)
    clock.advance(601)
    settings, _ = _settings_after(tuner, clock)
    assert settings["fresh_first"] is False


def test_order_candidates_fresh_first_stable():
    cands = [{"mint": "old1"}, {"mint": "new1"},
             {"mint": "old2"}, {"mint": "new2"}]
    ordered = AT.order_candidates(cands, ["new1", "new2"], True)
    assert [c["mint"] for c in ordered] == [
        "new1", "new2", "old1", "old2"]
    assert AT.order_candidates(cands, ["new1"], False) == cands
    assert AT.order_candidates(cands, [], True) == cands
    assert len(AT.order_candidates(cands, ["new1"], True)) == 4


def test_relax_needs_a_healthy_stream():
    tuner, clock, _ = _tuner()
    for age in [20.0] * 10:
        tuner.observe_reject("slow_entry", age)
    tuner.observe_ws(False, 1)  # stream down: no relax
    clock.advance(601)
    settings, _ = _settings_after(tuner, clock)
    assert settings["backfill_every_s"] == 60.0  # already default
    for age in [58.0] * 20:
        tuner.observe_reject("slow_entry", age)
    settings, _ = _settings_after(tuner, clock)
    assert settings["backfill_every_s"] == 30.0
    clock.advance(301)
    tuner.observe_ws(True, 2)
    clock.advance(601)
    settings, _ = _settings_after(tuner, clock)
    # median is still high (old 58s ages in the window): no relax
    assert settings["backfill_every_s"] == 30.0
