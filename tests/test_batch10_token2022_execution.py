"""Phase 3 Wave 2 Batch 10, section 18 item 5.

Pytest style (collected by pytest, not the script runner).

  * evaluate_mint_for_execution(): the Batch 2 assess_mint
    unknown verdict refuses before building, a fail refuses
    with its fails, a transfer fee is priced and reported, a
    confidential transfer mint is flagged without blocking a
    plain swap, and a clean SPL mint allows.
  * apply_transfer_fee(): ceiling math, max fee cap, zero fee.
  * ATA creation: a missing ATA plans a create instruction with
    the canonical account order and empty data; a present ATA
    plans none; SPL and Token-2022 derive different ATAs for the
    same mint; an unstated ATA state refuses.

No live sends, no network, no real money: every mint is a
synthetic decoded dict, every key is an inert fixture.
"""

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
from broker.memecoin.execution import token2022_execution as T22  # noqa: E402
from daemon import solana_ids as SIDS  # noqa: E402
from daemon.intelligence.decoders import token_decoder as TD  # noqa: E402

WALLET = "11111111111111111111111111111111"
WSOL = SIDS.WSOL_MINT


def _mint(**over):
    d = {"account_kind": "mint", "program": "token_2022",
         "validation_status": "verified",
         "mint_authority": None, "freeze_authority": None,
         "extensions": [], "extension_names": []}
    d.update(over)
    return d


def _fee_ext(bps, max_fee=None):
    fields = {"transfer_fee_basis_points": bps}
    if max_fee is not None:
        fields["maximum_fee"] = max_fee
    return {"type_name": "transferFeeConfig",
            "parsed_fields": True, "fields": fields}


def test_unknown_verdict_never_reaches_builder():
    decoded = _mint(validation_status="unverified",
                    extensions=[{"type_name": "unknown_extension_9",
                                 "parsed_fields": False,
                                 "fields": {}}],
                    extension_names=["unknown_extension_9"])
    assert TD.assess_mint(decoded)["verdict"] == "unknown"
    got = T22.evaluate_mint_for_execution(decoded)
    assert got["allowed"] is False
    assert got["verdict"] == "unknown"
    assert "never reaches the builder" in got["reason"]


def test_fail_verdicts_refuse_with_fails():
    for names in (["nonTransferable"], ["permanentDelegate"],
                  ["transferHook"]):
        decoded = _mint(extension_names=names,
                        extensions=[{"type_name": names[0],
                                     "parsed_fields": True,
                                     "fields": {}}])
        assert TD.assess_mint(decoded)["verdict"] == "fail"
        got = T22.evaluate_mint_for_execution(decoded)
        assert got["allowed"] is False
        assert got["verdict"] == "fail"
        assert got["fails"], names


def test_transfer_fee_over_cap_refuses():
    decoded = _mint(extension_names=["transferFeeConfig"],
                    extensions=[_fee_ext(1500)])
    got = T22.evaluate_mint_for_execution(decoded)
    assert got["allowed"] is False
    assert got["transfer_fee_bps"] == 1500
    assert "10%" in got["reason"]
    assert T22.TRANSFER_FEE_FAIL_BPS == TD.TRANSFER_FEE_FAIL_BPS


def test_transfer_fee_priced_and_reported():
    decoded = _mint(extension_names=["transferFeeConfig"],
                    extensions=[_fee_ext(250, max_fee=1000)])
    got = T22.evaluate_mint_for_execution(decoded)
    assert got["allowed"] is True
    assert got["transfer_fee_bps"] == 250
    priced = T22.apply_transfer_fee(1_000_000, 250, max_fee=1000)
    assert priced == {"gross": 1_000_000, "fee": 1000,
                      "net": 999_000}


def test_confidential_transfer_flagged_not_blocked():
    decoded = _mint(extension_names=["confidentialTransferMint"],
                    extensions=[{"type_name":
                                 "confidentialTransferMint",
                                 "parsed_fields": True,
                                 "fields": {}}])
    got = T22.evaluate_mint_for_execution(decoded)
    assert got["allowed"] is True
    assert got["confidential_transfer"] is True
    assert any("confidential" in f for f in got["flags"])


def test_clean_spl_mint_allows():
    decoded = _mint(program="spl_token")
    got = T22.evaluate_mint_for_execution(decoded)
    assert got["allowed"] is True
    assert got["verdict"] == "pass"
    assert got["transfer_fee_bps"] is None


def test_not_a_decoded_mint_refuses():
    got = T22.evaluate_mint_for_execution({"nope": True})
    assert got["allowed"] is False
    assert got["verdict"] == "unknown"
    got = T22.evaluate_mint_for_execution(None)
    assert got["allowed"] is False


def test_apply_transfer_fee_math():
    assert T22.apply_transfer_fee(10_001, 100) == {
        "gross": 10_001, "fee": 101, "net": 9_900}
    assert T22.apply_transfer_fee(1_000, 0) == {
        "gross": 1_000, "fee": 0, "net": 1_000}
    assert T22.apply_transfer_fee(0, 500) == {
        "gross": 0, "fee": 0, "net": 0}
    try:
        T22.apply_transfer_fee(100, 10_001)
        raise AssertionError("expected fee cap refusal")
    except BrokerError:
        pass


def test_ata_present_plans_none():
    plan = T22.plan_ata_for_swap(WALLET, WSOL, ata_exists=True)
    assert plan["exists"] is True
    assert plan["action"] == "none"
    assert plan["instruction"] is None
    assert plan["ata"] == T22.associated_token_address_for_program(
        WALLET, WSOL)


def test_ata_missing_plans_creation_instruction():
    plan = T22.plan_ata_for_swap(WALLET, WSOL, ata_exists=False)
    assert plan["exists"] is False
    assert plan["action"] == "create"
    ix = plan["instruction"]
    assert ix is not None
    assert str(ix.program_id) == \
        SIDS.ASSOCIATED_TOKEN_PROGRAM_ID
    assert bytes(ix.data) == b""
    accounts = list(ix.accounts)
    assert len(accounts) == 7
    assert str(accounts[0].pubkey) == WALLET
    assert accounts[0].is_signer is True
    assert accounts[0].is_writable is True
    assert str(accounts[1].pubkey) == plan["ata"]
    assert accounts[1].is_writable is True
    assert str(accounts[2].pubkey) == WALLET
    assert str(accounts[3].pubkey) == WSOL
    assert str(accounts[4].pubkey) == SIDS.SYSTEM_PROGRAM_ID
    assert str(accounts[5].pubkey) == SIDS.TOKEN_PROGRAM_ID
    assert str(accounts[6].pubkey) == SIDS.RENT_SYSVAR_ID


def test_ata_differs_between_spl_and_token2022():
    spl = T22.associated_token_address_for_program(
        WALLET, WSOL, SIDS.TOKEN_PROGRAM_ID)
    t22 = T22.associated_token_address_for_program(
        WALLET, WSOL, SIDS.TOKEN2022_PROGRAM_ID)
    assert spl != t22
    assert T22.token_program_id_for_decoded(
        _mint(program="token_2022")) == SIDS.TOKEN2022_PROGRAM_ID
    assert T22.token_program_id_for_decoded(
        _mint(program="spl_token")) == SIDS.TOKEN_PROGRAM_ID
    assert T22.token_program_id_for_decoded(
        _mint(program="unknown_program")) is None
    assert T22.token_program_id_for_decoded(None) is None


def test_ata_unstated_state_refuses():
    try:
        T22.plan_ata_for_swap(WALLET, WSOL, ata_exists=None)
        raise AssertionError("expected unstated ATA refusal")
    except BrokerError as exc:
        assert "must be stated" in str(exc)


def test_rent_sysvar_constant():
    assert SIDS.RENT_SYSVAR_ID == \
        "SysvarRent111111111111111111111111111111111"
