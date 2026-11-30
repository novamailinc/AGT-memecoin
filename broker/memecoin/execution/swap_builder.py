"""Local swap transaction builder (Phase 3 Wave 2 Batch 10,
section 18 item 4).

Jupiter builds the swap transaction today, which is why compute
unit sizing cannot be applied: the sized value is recorded, never
injected. This module is the documented plug in point named in
mainnet_executor.py: build unsigned, then simulate, then size,
then setComputeUnitLimit, then sign, then send.

What this module does, dry run only:

  * build_unsigned_swap_tx(): an unsigned legacy transaction from
    caller supplied swap instructions, with an optional ATA
    creation instruction first and an optional compute budget
    limit instruction first of all.
  * simulate_and_size(): simulate that unsigned transaction
    through an injected RPC (sigVerify False: an unsigned
    transaction has no signatures to verify) and size the compute
    units from the simulation result, using the same
    simulate-then-pad sizing the executor already records.
  * build_sized_swap_tx(): the full order, build, simulate, size,
    rebuild with setComputeUnitLimit, returning the still
    unsigned transaction plus its sizing.
  * plan_local_swap(): the guarded entry point, which evaluates
    the output mint for Token-2022 execution rules and plans ATA
    creation before any building happens.

What this module never does: it never signs and never sends.
There is no sign function and no send function here, and no
import of the signer or the send path. Signing is the caller
job (signer.DevnetSigner for legacy transactions), sending is
the MainnetExecutor job behind its admission gates, and the
Batch 3 seam refuses any armed executor, so no path through this
module can send anything live. The simulation call goes through
the injected RPC object: when that object is a real MainnetRPC,
its N1 accounting records the call in the usage ledger; the fake
and simulated RPCs used in tests have no ledger, which is the
documented gap for simulated runs, not a live accounting hole.
"""

import base64

from broker import BROKER_UNAVAILABLE, BrokerError
from daemon import solana_ids as _solana_ids
from broker.memecoin.execution import fee_policy as fee_policy_mod
from broker.memecoin.execution import token2022_execution as t22_mod
from broker.memecoin.execution import tx as tx_mod

_COMPUTE_BUDGET_PROGRAM_ID = \
    _solana_ids.COMPUTE_BUDGET_PROGRAM_ID

# setComputeUnitLimit discriminator (0x02) plus a u32 little
# endian limit: the v0 compute budget encoding tx.py documents
# in compute_budget_summary().
_CU_LIMIT_DISCRIMINATOR = 2


def build_compute_budget_limit_ix(compute_units):
    """A setComputeUnitLimit instruction for compute_units.

    compute_units must be a positive int within Solana per
    transaction limit (1,400,000). Never silently clamps: an
    out of range value refuses, because a silently lowered limit
    would fail the swap at simulation or on chain.
    """
    try:
        units = int(compute_units)
    except (TypeError, ValueError) as exc:
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "compute unit limit must be an integer") from exc
    if isinstance(compute_units, bool) or units <= 0 \
            or units > 1_400_000:
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "compute unit limit %r is out of range (1..1400000)"
            % (compute_units,))
    from solders.instruction import Instruction
    from solders.pubkey import Pubkey
    data = bytes([_CU_LIMIT_DISCRIMINATOR]) + units.to_bytes(
        4, "little")
    return Instruction(
        Pubkey.from_string(_COMPUTE_BUDGET_PROGRAM_ID), data, [])


def build_unsigned_swap_tx(*, payer, blockhash, swap_instructions,
                           ata_instruction=None, compute_units=None):
    """An unsigned legacy transaction for a swap.

    Instruction order is fixed: compute budget limit first (so
    it applies to the whole transaction), then the ATA creation
    instruction when one is planned, then the caller supplied
    swap instructions. The result is unsigned: tx.is_signed()
    is False and every signature slot is null. Signing and
    sending are the caller job, behind the seam dry run guard.
    """
    tx_mod._require_solders()
    if not swap_instructions:
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "cannot build a swap transaction with no swap "
            "instructions")
    payer_k = tx_mod.pubkey(payer)
    try:
        from solders.hash import Hash
        blockhash_h = Hash.from_string(blockhash)
    except Exception as exc:
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "invalid blockhash for swap transaction") from exc
    instructions = []
    if compute_units is not None:
        instructions.append(
            build_compute_budget_limit_ix(compute_units))
    if ata_instruction is not None:
        instructions.append(ata_instruction)
    instructions.extend(list(swap_instructions))
    from solders.message import Message
    from solders.transaction import Transaction
    msg = Message.new_with_blockhash(instructions, payer_k,
                                     blockhash_h)
    return Transaction.new_unsigned(msg)


def unsigned_tx_base64(unsigned_tx):
    """Base64 of an UNSIGNED transaction, for simulation only.

    Labelled unsigned in the key name at every call site: this
    encoding must never be handed to a send path, which expects
    a signed transaction.
    """
    return base64.b64encode(bytes(unsigned_tx)).decode("ascii")


def simulate_and_size(rpc, unsigned_tx):
    """Simulate an unsigned transaction and size its compute
    units from the result.

    The RPC must expose simulate_transaction(b64, sig_verify=...)
    (MainnetRPC does; a fake in tests may accept the same
    keyword). The simulation runs with sigVerify False because
    the transaction is unsigned by design at this step. A
    simulation that itself errors fails loudly, exactly like the
    executor pre existing on chain error behaviour: a failed sim
    never produces a sized transaction. Returns {"sim",
    "compute_units", "source", "units_consumed"}.
    """
    b64 = unsigned_tx_base64(unsigned_tx)
    try:
        sim = rpc.simulate_transaction(b64, sig_verify=False)
    except TypeError:
        # A minimal fake that only takes the transaction: fall
        # back to the one argument form rather than dropping the
        # simulation.
        sim = rpc.simulate_transaction(b64)
    if isinstance(sim, dict) and sim.get("err"):
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "local swap simulation failed on-chain: "
            "%s" % (str(sim["err"])[:160],),
            detail={"reason": "simulate_failed"})
    value = sim.get("value") if isinstance(sim, dict) else None
    if isinstance(value, dict) and value.get("err"):
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "local swap simulation failed on-chain: "
            "%s" % (str(value["err"])[:160],),
            detail={"reason": "simulate_failed"})
    sized = fee_policy_mod.sized_compute_units_from_sim(sim)
    return {"sim": sim,
            "compute_units": sized["compute_units"],
            "source": sized["source"],
            "units_consumed": sized["units_consumed"]}


def build_sized_swap_tx(*, rpc, payer, blockhash,
                        swap_instructions, ata_instruction=None):
    """Build unsigned, simulate, size, rebuild with the CU limit.

    Returns {"unsigned_tx", "unsigned_base64", "compute_units",
    "compute_units_source", "units_consumed", "simulated",
    "signed", "signature", "executed", "instruction_count",
    "has_compute_budget", "has_ata_creation"}. The returned
    transaction is still unsigned: "signed" is False and
    "signature" is None. The CU limit in the rebuilt transaction
    is exactly the sized value from the simulation, never a
    default smuggled in after the fact: when the simulation
    carries no unitsConsumed, the sizing falls back to the
    200,000 default and the source says "default", so the caller
    can see the fallback happened.
    """
    unsigned = build_unsigned_swap_tx(
        payer=payer, blockhash=blockhash,
        swap_instructions=swap_instructions,
        ata_instruction=ata_instruction)
    sized = simulate_and_size(rpc, unsigned)
    final = build_unsigned_swap_tx(
        payer=payer, blockhash=blockhash,
        swap_instructions=swap_instructions,
        ata_instruction=ata_instruction,
        compute_units=sized["compute_units"])
    return {
        "unsigned_tx": final,
        "unsigned_base64": unsigned_tx_base64(final),
        "compute_units": sized["compute_units"],
        "compute_units_source": sized["source"],
        "units_consumed": sized["units_consumed"],
        "simulated": True,
        "signed": False,
        "signature": None,
        "executed": False,
        "instruction_count": len(final.message.instructions),
        "has_compute_budget": True,
        "has_ata_creation": ata_instruction is not None,
    }


def plan_local_swap(*, rpc, payer, blockhash, swap_instructions,
                    output_mint, decoded_mint=None,
                    ata_exists=None):
    """The guarded entry point: evaluate, plan ATA, then build
    sized.

    decoded_mint, when given, is the Batch 2 decoder output for
    the output mint. An unverified mint (assess_mint verdict
    "unknown") or a failing mint never reaches the builder: the
    call refuses with reason "token2022_refused" before any
    transaction is built. A transfer fee on the mint is priced
    into the evaluation (see token2022_execution); the fee
    adjusted economics are returned for the caller to check
    against the quote.

    ata_exists states whether the wallet ATA for output_mint
    already exists: True plans no creation instruction, False
    plans one, None records "not_checked" and plans none (the
    caller did not state the ATA state, so no creation is
    invented).

    Returns the build_sized_swap_tx result plus {"evaluation",
    "ata_action", "ata", "output_mint"}. Still unsigned, still
    unsent: "signed" False, "signature" None, "executed" False.
    """
    evaluation = None
    if decoded_mint is not None:
        evaluation = t22_mod.evaluate_mint_for_execution(
            decoded_mint)
        if not evaluation.get("allowed"):
            raise BrokerError(
                BROKER_UNAVAILABLE,
                "Token-2022 execution refused for output mint: "
                "%s" % (evaluation.get("reason") or "not allowed",),
                detail={"reason": "token2022_refused",
                        "verdict": evaluation.get("verdict"),
                        "fails": evaluation.get("fails") or []})
    ata_instruction = None
    ata_action = "not_checked"
    ata = None
    program_id = t22_mod.token_program_id_for_decoded(decoded_mint)
    if decoded_mint is not None and program_id is None:
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "cannot determine the owning token program for the "
            "output mint — refusing to derive its ATA",
            detail={"reason": "token_program_unknown"})
    if program_id is None:
        # No mint info was given: the SPL Token program is the
        # default, and the plan says so in the evaluation (None).
        program_id = _solana_ids.TOKEN_PROGRAM_ID
    if ata_exists is True:
        ata_action = "none"
        ata = t22_mod.associated_token_address_for_program(
            payer, output_mint, program_id)
    elif ata_exists is False:
        plan = t22_mod.plan_ata_for_swap(
            payer, output_mint, ata_exists=False,
            token_program_id=program_id)
        ata_instruction = plan["instruction"]
        ata_action = "create"
        ata = plan["ata"]
    built = build_sized_swap_tx(
        rpc=rpc, payer=payer, blockhash=blockhash,
        swap_instructions=swap_instructions,
        ata_instruction=ata_instruction)
    built["evaluation"] = evaluation
    built["ata_action"] = ata_action
    built["ata"] = ata
    built["output_mint"] = output_mint
    return built
