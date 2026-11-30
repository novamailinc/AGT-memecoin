"""Phase 3 Wave 2 Batch 10, section 18 item 4.

Pytest style (collected by pytest, not the script runner).

  * build_unsigned_swap_tx(): well formed unsigned transaction,
    fixed instruction order (compute budget, ATA, swap legs),
    unsigned by construction.
  * simulate_and_size() / build_sized_swap_tx(): the CU limit in
    the rebuilt transaction comes from the simulation result
    (simulate-then-pad), and a simulation with no units falls
    back to the default with source "default".
  * No live send path is reachable: the builder module contains
    no send or sign call, and every plan it returns is unsigned,
    unsent, and signature free.
  * plan_local_swap(): Token-2022 refusal happens before any
    building, and a missing ATA plans a creation instruction
    while a present ATA plans none.

No live sends, no network, no real money: the RPC is a fake
that returns a canned simulation, the swap legs are synthetic
system transfer instructions standing in for route legs, and
the blockhash and keys are inert fixtures.
"""

import ast
import base64
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import tests._guard_fixture as _gfb  # noqa: E402


@pytest.fixture(autouse=True)
def _no_network():
    """Block network per test, then restore it: the block
    monkeypatches socket globally, so a module level call would
    leak into every other test file and break the loopback HTTP
    tests. Per test blocking keeps the guard without poisoning
    the session."""
    _gfb.block_network()
    try:
        yield
    finally:
        _gfb.unblock_network()


from broker import BrokerError  # noqa: E402
from broker.memecoin.execution import swap_builder as SB  # noqa: E402
from broker.memecoin.execution import tx as tx_mod  # noqa: E402
from daemon import solana_ids as SIDS  # noqa: E402

PAYER = "11111111111111111111111111111111"
WSOL = SIDS.WSOL_MINT
USDC = SIDS.USDC_MINT
BLOCKHASH = "4vJ9JU1bJJE96FWSJKvHsmmFADCg4gpZQff4P3bkLKi"


def _swap_legs():
    """Two synthetic swap legs (system transfers) standing in
    for Jupiter route instructions: the builder takes caller
    supplied instructions, and these prove shape and order
    without a live route."""
    from solders.pubkey import Pubkey
    from solders.system_program import TransferParams, transfer
    src = Pubkey.from_string(PAYER)
    dst = Pubkey.from_string(USDC)
    return [transfer(TransferParams(from_pubkey=src,
                                    to_pubkey=dst, lamports=1000))]


class FakeSimRpc:
    """Canned simulateTransaction, recording every call."""

    def __init__(self, units=200_000, err=None):
        self.units = units
        self.err = err
        self.calls = []

    def simulate_transaction(self, b64, sig_verify=True):
        self.calls.append({"b64": b64, "sig_verify": sig_verify})
        if self.err is not None:
            return {"err": self.err}
        return {"value": {"unitsConsumed": self.units}}


def _cu_limit_of(tx):
    """The setComputeUnitLimit value of a transaction first
    instruction, or None."""
    ix = tx.message.instructions[0]
    data = bytes(ix.data)
    assert data[0] == 2, data
    return int.from_bytes(data[1:5], "little")


def _program_of(tx, index):
    ix = tx.message.instructions[index]
    try:
        return str(ix.program_id())
    except Exception:
        return str(tx.message.account_keys[ix.program_id_index])


def test_unsigned_builder_shape_and_order():
    legs = _swap_legs()
    tx = SB.build_unsigned_swap_tx(
        payer=PAYER, blockhash=BLOCKHASH, swap_instructions=legs,
        compute_units=300_000)
    assert tx.is_signed() is False
    assert len(tx.message.instructions) == 2
    assert _program_of(tx, 0) == SIDS.COMPUTE_BUDGET_PROGRAM_ID
    assert _cu_limit_of(tx) == 300_000
    assert str(tx.message.account_keys[0]) == PAYER
    # An unsigned transaction serializes with null signatures.
    raw = base64.b64decode(SB.unsigned_tx_base64(tx))
    assert len(raw) > 0


def test_builder_refuses_empty_instructions_and_bad_cu():
    try:
        SB.build_unsigned_swap_tx(
            payer=PAYER, blockhash=BLOCKHASH, swap_instructions=[])
        raise AssertionError("expected empty instruction refusal")
    except BrokerError:
        pass
    for bad in (0, -5, 1_400_001, "many"):
        try:
            SB.build_compute_budget_limit_ix(bad)
            raise AssertionError("expected CU refusal for %r" % bad)
        except BrokerError:
            pass


def test_cu_sizing_comes_from_simulation():
    rpc = FakeSimRpc(units=200_000)
    legs = _swap_legs()
    built = SB.build_sized_swap_tx(
        rpc=rpc, payer=PAYER, blockhash=BLOCKHASH,
        swap_instructions=legs)
    # simulate-then-pad: max(200000 + 100000, 200000 * 1.2).
    assert built["compute_units"] == 300_000
    assert built["compute_units_source"] == "simulated"
    assert built["units_consumed"] == 200_000
    assert built["signed"] is False
    assert built["signature"] is None
    assert built["executed"] is False
    assert built["has_compute_budget"] is True
    assert built["instruction_count"] == 2
    assert _cu_limit_of(built["unsigned_tx"]) == 300_000
    # The simulation ran against the UNSIGNED transaction, with
    # signature verification off, exactly once.
    assert len(rpc.calls) == 1
    assert rpc.calls[0]["sig_verify"] is False
    raw = base64.b64decode(rpc.calls[0]["b64"])
    assert len(raw) > 0


def test_cu_sizing_falls_back_to_default_without_units():
    class NoUnitsRpc(FakeSimRpc):
        def simulate_transaction(self, b64, sig_verify=True):
            self.calls.append({"b64": b64, "sig_verify": sig_verify})
            return {"value": {}}

    rpc2 = NoUnitsRpc()
    built = SB.build_sized_swap_tx(
        rpc=rpc2, payer=PAYER, blockhash=BLOCKHASH,
        swap_instructions=_swap_legs())
    assert built["compute_units"] == 200_000
    assert built["compute_units_source"] == "default"
    assert built["units_consumed"] is None
    assert _cu_limit_of(built["unsigned_tx"]) == 200_000


def test_failed_simulation_fails_the_build():
    rpc = FakeSimRpc(err="InstructionError")
    try:
        SB.build_sized_swap_tx(
            rpc=rpc, payer=PAYER, blockhash=BLOCKHASH,
            swap_instructions=_swap_legs())
        raise AssertionError("expected simulate failure")
    except BrokerError as exc:
        assert exc.detail.get("reason") == "simulate_failed"


def test_no_live_send_path_is_reachable():
    path = os.path.join(os.path.dirname(__file__), "..",
                        "broker", "memecoin", "execution",
                        "swap_builder.py")
    with open(path) as fh:
        tree = ast.parse(fh.read())
    # Code names only (Name / Attribute nodes): docstrings may
    # NAME the signer and the send path in prose, but no code
    # here may reference them.
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
    for forbidden in ("send_transaction", "send_bundle",
                      "sign_transaction", "sign_versioned_tx",
                      "DevnetSigner", "arm_live"):
        assert forbidden not in names, forbidden
    for name in ("send", "sign"):
        assert not hasattr(SB, name), name
    assert not hasattr(SB, "execute_swap")


def test_plan_local_swap_missing_ata_plans_creation():
    from broker.memecoin.execution import token2022_execution as T22
    rpc = FakeSimRpc(units=150_000)
    plan = SB.plan_local_swap(
        rpc=rpc, payer=PAYER, blockhash=BLOCKHASH,
        swap_instructions=_swap_legs(), output_mint=WSOL,
        decoded_mint=None, ata_exists=False)
    assert plan["ata_action"] == "create"
    assert plan["has_ata_creation"] is True
    assert plan["instruction_count"] == 3
    assert _program_of(plan["unsigned_tx"], 0) == \
        SIDS.COMPUTE_BUDGET_PROGRAM_ID
    assert _program_of(plan["unsigned_tx"], 1) == \
        SIDS.ASSOCIATED_TOKEN_PROGRAM_ID
    assert plan["signed"] is False
    assert plan["signature"] is None
    assert plan["executed"] is False
    ata = T22.associated_token_address_for_program(PAYER, WSOL)
    assert plan["ata"] == ata


def test_plan_local_swap_present_ata_plans_none():
    rpc = FakeSimRpc(units=150_000)
    plan = SB.plan_local_swap(
        rpc=rpc, payer=PAYER, blockhash=BLOCKHASH,
        swap_instructions=_swap_legs(), output_mint=WSOL,
        decoded_mint=None, ata_exists=True)
    assert plan["ata_action"] == "none"
    assert plan["has_ata_creation"] is False
    assert plan["instruction_count"] == 2


def test_plan_local_swap_refuses_unverified_mint_before_build():
    rpc = FakeSimRpc(units=150_000)
    decoded = {"account_kind": "mint", "program": "token_2022",
               "validation_status": "unverified",
               "mint_authority": None, "freeze_authority": None,
               "extensions": [{"type_name": "unknown_extension_9",
                               "parsed_fields": False,
                               "fields": {}}],
               "extension_names": ["unknown_extension_9"]}
    try:
        SB.plan_local_swap(
            rpc=rpc, payer=PAYER, blockhash=BLOCKHASH,
            swap_instructions=_swap_legs(), output_mint=WSOL,
            decoded_mint=decoded, ata_exists=False)
        raise AssertionError("expected unverified mint refusal")
    except BrokerError as exc:
        assert exc.detail.get("reason") == "token2022_refused"
    assert rpc.calls == []
