#!/usr/bin/env python3
"""Tests for Batch 5 liquidity events (Phase 2 item (l) + section 10).

Plain script, run directly with the venv python (never pytest):
    ~/workspace/agt-memecoin/.venv/bin/python tests/test_intelligence_liquidity_events.py

Covers:
- the observed PumpSwap buy_v2 fixture flips buy_v2 to verified;
- the hand-built deposit/withdraw fixtures (provenance HAND-BUILT,
  UNVERIFIED): instruction decodes stay unverified (by analogy, no
  observed transaction), event bodies parse exactly against the IDL,
  and the normalizer routes them to token_liquidity_add/remove so
  they reach fusion;
- fusion: a verified liquidity add is a positive observation, a
  verified liquidity removal is a verified negative that caps the
  decision at SKIP;
- the token-state registry records the latest liquidity op;
- pump sell_v2 decodes by analogy only (always unverified);
- the BQFt bonding-curve program stays unknown (out of scope).

Fixtures are local only: no live provider calls, no live lane
files touched, no daemon restarted. The hand-built fixtures are
NOT presented as observed transactions anywhere in this file.
"""
import json
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from daemon.intelligence.decoders import pumpfun_decoder as pf
from daemon.intelligence.decoders import pumpswap_decoder as ps
from daemon.intelligence.decoders._base58 import b58encode
from daemon.intelligence.events.event_models import LogicalEvent
from daemon.intelligence.events.event_normalizer import EventNormalizer
from daemon.intelligence.events.event_processor import (
    TokenStateRegistry,
)
from daemon.intelligence.signals import FusionEngine
from daemon.intelligence.signals.fusion import (
    DECISION_QUALIFIED,
    DECISION_REVIEW,
    DECISION_SKIP,
    observations_from_events,
)

FAILS = []
PASSES = [0]


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if cond:
        PASSES[0] += 1
    else:
        FAILS.append(name)


DATA = os.path.join(os.path.dirname(__file__), "data", "intelligence")
ATX_MINT = "BiLAn35QaVqQC8f8BGrE92r2n5dcDEJmqJcx1v9Apump"
ATX_POOL = "3Y7Knabn84dpB6yy5LbCFt574E8ifTMeWkBMTPvGZCwE"
PUMPSWAP_PROGRAM = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"


def load_fixture(name):
    with open(os.path.join(DATA, name)) as f:
        wrap = json.load(f)
    return wrap.get("transaction") or wrap.get("rpc_result") or wrap


def load_wrap(name):
    with open(os.path.join(DATA, name)) as f:
        return json.load(f)


def types(events):
    return sorted(e.get("event_type") for e in events)


def by_type(events, event_type):
    for e in events:
        if e.get("event_type") == event_type:
            return e
    return None


# ---------------------------------------------------------------------------
# 1. Observed PumpSwap buy_v2 fixture
# ---------------------------------------------------------------------------
def test_pumpswap_buy_v2_observed():
    wrap = load_wrap("atx_pumpswap_buy_v2.json")
    cap = wrap["capture"]
    check("buy_v2 fixture is observed, not hand-built",
          "hand-built" not in (cap.get("method") or "").lower()
          and cap.get("provenance", "").startswith("observed on chain"))
    tx = wrap["transaction"]
    events = ps.decode_transaction(tx)
    check("buy_v2 fixture event set",
          types(events) == ["event:BuyEvent", "instruction:buy_v2"])
    ix = by_type(events, "instruction:buy_v2")
    ev = by_type(events, "event:BuyEvent")
    check("buy_v2 instruction verified by fixture",
          ix["validation"] == "verified")
    check("buy_v2 args match its BuyEvent amounts",
          ix["fields"].get("base_amount_out")
          == ev["fields"].get("base_amount_out")
          and ix["fields"].get("max_quote_amount_in")
          == ev["fields"].get("max_quote_amount_in")
          and ev["fields"].get("ix_name") == "buy_v2")
    check("buy_v2 fixture is the ATX pool",
          ev["fields"].get("pool") == ATX_POOL)
    ev_norm = EventNormalizer().normalize_observation(
        {"provider": "alchemy", "kind": "getTransaction", "tx": tx,
         "commitment": "confirmed", "observed_at": 1795819200})
    check("buy_v2 normalizes to token_trade, verified",
          ev_norm.event_type == "token_trade"
          and ev_norm.verification_status == "verified"
          and ev_norm.may_update_market_state())


# ---------------------------------------------------------------------------
# 2. Hand-built deposit / withdraw fixtures: provenance + decoding
# ---------------------------------------------------------------------------
def test_handbuilt_fixtures_are_marked_unverified():
    for name, kind in (("atx_pumpswap_deposit_handbuilt.json",
                        "deposit"),
                       ("atx_pumpswap_withdraw_handbuilt.json",
                        "withdraw")):
        wrap = load_wrap(name)
        cap = wrap["capture"]
        check("%s fixture says HAND-BUILT, UNVERIFIED" % kind,
              "HAND-BUILT, UNVERIFIED" in (cap.get("provenance") or "")
              and cap.get("verified") is False)
        check("%s fixture signature is synthetic, not a real sig"
              % kind,
              cap.get("signature", "").startswith(
                  "DepositFixture" if kind == "deposit"
                  else "WithdrawFixture"))


def test_deposit_decodes_and_routes():
    tx = load_fixture("atx_pumpswap_deposit_handbuilt.json")
    events = ps.decode_transaction(tx)
    check("deposit fixture event set",
          types(events) == ["event:DepositEvent",
                            "instruction:deposit"])
    ix = by_type(events, "instruction:deposit")
    ev = by_type(events, "event:DepositEvent")
    check("deposit instruction stays unverified (by analogy)",
          ix["validation"] == "unverified"
          and ix["fields"].get("lp_token_amount_out") == 1000000000
          and ix["fields"].get("max_base_amount_in") == 2000000000
          and ix["fields"].get("max_quote_amount_in") == 3000000)
    check("deposit instruction names its IDL accounts",
          (ix["fields"].get("named_accounts") or {}).get("pool")
          == ATX_POOL
          and (ix["fields"].get("named_accounts") or {}).get(
              "base_mint") == ATX_MINT)
    check("deposit event parses exactly against the IDL",
          ev["validation"] == "verified"
          and ev["fields"].get("lp_token_amount_out") == 1000000000
          and ev["fields"].get("base_amount_in") == 1900000000
          and ev["fields"].get("quote_amount_in") == 2800000
          and ev["fields"].get("pool") == ATX_POOL)
    norm = EventNormalizer().normalize_observation(
        {"provider": "alchemy", "kind": "getTransaction", "tx": tx,
         "commitment": "confirmed", "observed_at": 1795819200})
    check("deposit normalizes to token_liquidity_add",
          norm.event_type == "token_liquidity_add")
    check("deposit event reaches market state (verified event)",
          norm.verification_status == "verified"
          and norm.processing_status == "stored"
          and norm.may_update_market_state())
    check("deposit event carries the PumpSwap program id",
          norm.program == PUMPSWAP_PROGRAM)
    check("deposit token movement names the ATX mint",
          any(m.get("mint") == ATX_MINT
              for m in norm.token_movement))
    reg = TokenStateRegistry()
    check("deposit updates token state as a liquidity add",
          reg.update(norm) == ATX_MINT
          and reg.get(ATX_MINT).get("last_liquidity_event") == "add"
          and reg.get(ATX_MINT).get("pool") == ATX_POOL
          and reg.get(ATX_MINT).get("last_pool_base_reserves")
          == 331350650725466)


def test_withdraw_decodes_and_routes():
    tx = load_fixture("atx_pumpswap_withdraw_handbuilt.json")
    events = ps.decode_transaction(tx)
    check("withdraw fixture event set",
          types(events) == ["event:WithdrawEvent",
                            "instruction:withdraw"])
    ix = by_type(events, "instruction:withdraw")
    ev = by_type(events, "event:WithdrawEvent")
    check("withdraw instruction stays unverified (by analogy)",
          ix["validation"] == "unverified"
          and ix["fields"].get("lp_token_amount_in") == 1000000000
          and ix["fields"].get("min_base_amount_out") == 1800000000
          and ix["fields"].get("min_quote_amount_out") == 2500000)
    check("withdraw event parses exactly against the IDL",
          ev["validation"] == "verified"
          and ev["fields"].get("base_amount_out") == 1850000000
          and ev["fields"].get("quote_amount_out") == 2700000
          and ev["fields"].get("pool") == ATX_POOL)
    norm = EventNormalizer().normalize_observation(
        {"provider": "alchemy", "kind": "getTransaction", "tx": tx,
         "commitment": "confirmed", "observed_at": 1795819300})
    check("withdraw normalizes to token_liquidity_remove",
          norm.event_type == "token_liquidity_remove"
          and norm.verification_status == "verified"
          and norm.may_update_market_state())
    reg = TokenStateRegistry()
    check("withdraw updates token state as a liquidity remove",
          reg.update(norm) == ATX_MINT
          and reg.get(ATX_MINT).get("last_liquidity_event") == "remove")


def test_liquidity_events_at_processed_commitment_stay_held():
    # Same deposit at processed commitment: decoded but held, never
    # applied to market state and never fusion evidence.
    tx = load_fixture("atx_pumpswap_deposit_handbuilt.json")
    norm = EventNormalizer().normalize_observation(
        {"provider": "alchemy", "kind": "getTransaction", "tx": tx,
         "commitment": "processed", "observed_at": 1795819200})
    check("processed deposit is unverified and held",
          norm.event_type == "token_liquidity_add"
          and norm.verification_status == "unverified"
          and norm.processing_status == "held"
          and not norm.may_update_market_state())
    obs, excluded, _conf = observations_from_events([norm])
    check("processed deposit is excluded from fusion, not passed",
          obs == [] and len(excluded) == 1)


# ---------------------------------------------------------------------------
# 3. Fusion: add is positive, removal is a verified negative
# ---------------------------------------------------------------------------
def test_fusion_liquidity_add_and_remove():
    engine = FusionEngine()
    add = LogicalEvent(
        signature="sig_liq_add_1", slot=200,
        event_type="token_liquidity_add",
        commitment="confirmed", lifecycle_status="confirmed",
        verification_status="verified",
        normalized_accounts={"mint": ATX_MINT})
    remove = LogicalEvent(
        signature="sig_liq_remove_1", slot=201,
        event_type="token_liquidity_remove",
        commitment="confirmed", lifecycle_status="confirmed",
        verification_status="verified",
        normalized_accounts={"mint": ATX_MINT})
    obs, excluded, _conf = observations_from_events([add, remove])
    check("liquidity add translates to a pass observation",
          any(o["name"] == "event_token_liquidity_add"
              and o["outcome"] == "pass" for o in obs))
    check("liquidity remove translates to a fail observation",
          any(o["name"] == "event_token_liquidity_remove"
              and o["outcome"] == "fail" for o in obs))
    check("no liquidity event is excluded when verified",
          excluded == [])
    rec = engine.fuse(ATX_MINT, lane="grad_select", events=[add],
                      restrictions={"liquidity_usd": 50000.0,
                                    "mcap_usd": 100000.0})
    check("one liquidity add alone never qualifies",
          rec["decision"] == DECISION_REVIEW)
    rec = engine.fuse(ATX_MINT, lane="grad_select",
                      events=[add, remove],
                      restrictions={"liquidity_usd": 50000.0,
                                    "mcap_usd": 100000.0})
    check("verified liquidity removal caps the decision at SKIP",
          rec["decision"] == DECISION_SKIP
          and any("verified_negative:event_token_liquidity_remove"
                  in r for r in rec["reasons"]))
    # A removal on its own also caps at SKIP, never QUALIFIED.
    rec = engine.fuse(ATX_MINT, lane="grad_select", events=[remove],
                      restrictions={"liquidity_usd": 50000.0,
                                    "mcap_usd": 100000.0})
    check("liquidity removal alone cannot qualify",
          rec["decision"] == DECISION_SKIP)


# ---------------------------------------------------------------------------
# 4. Pump sell_v2 by analogy only; BQFt stays unknown
# ---------------------------------------------------------------------------
def test_pump_sell_v2_by_analogy():
    raw = bytes(list(pf._ix_disc("sell_v2"))) + struct.pack(
        "<QQ", 123456789, 1000)
    dec = pf.decode_instruction(raw)
    check("pump sell_v2 decodes unverified by analogy",
          dec["instruction_name"] == "sell_v2"
          and dec["validation"] == "unverified"
          and dec["args"].get("base_amount_in") == 123456789
          and dec["args"].get("min_quote_amount_out") == 1000)


def test_bqft_program_stays_unknown():
    # The newer bonding-curve program is OUT OF SCOPE: a transaction
    # on it must yield no pump events and normalize to unknown,
    # never a claimed decode.
    create_v2_disc = bytes(list(pf._ix_disc("create_v2")))
    args = struct.pack("<I", 4) + b"TEST" + struct.pack("<I", 4) \
        + b"TEST" + struct.pack("<I", 3) + b"uri"
    tx = {
        "slot": 474720694, "blockTime": 1795819130,
        "meta": {"err": None, "innerInstructions": [],
                 "logMessages": []},
        "transaction": {
            "signatures": ["BQFtFixture11111111111111111111111111111111111111111111111111"],
            "message": {
                "accountKeys": ["11111111111111111111111111111111"],
                "instructions": [
                    {"programId": pf.PUMP_PROGRAM_ID_V2,
                     "data": b58encode(create_v2_disc + args),
                     "accounts": []},
                ],
            },
        },
    }
    check("BQFt transaction yields no pump events",
          pf.decode_transaction(tx) == [])
    norm = EventNormalizer().normalize_observation(
        {"provider": "alchemy", "kind": "getTransaction", "tx": tx,
         "commitment": "confirmed", "observed_at": 1795819200})
    check("BQFt transaction normalizes to unknown and is held",
          norm.event_type == "unknown"
          and norm.verification_status == "unverified"
          and norm.processing_status == "held"
          and not norm.may_update_market_state())


def main():
    test_pumpswap_buy_v2_observed()
    test_handbuilt_fixtures_are_marked_unverified()
    test_deposit_decodes_and_routes()
    test_withdraw_decodes_and_routes()
    test_liquidity_events_at_processed_commitment_stay_held()
    test_fusion_liquidity_add_and_remove()
    test_pump_sell_v2_by_analogy()
    test_bqft_program_stays_unknown()
    print("\n%d passed, %d failed" % (PASSES[0], len(FAILS)))
    if FAILS:
        print("FAILURES:")
        for name in FAILS:
            print("  - " + name)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())


if __name__ != "__main__":
    from tests.recorded_checks import recorded_check_guard
