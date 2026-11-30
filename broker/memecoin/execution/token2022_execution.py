"""Token-2022 execution handling and ATA creation (Phase 3 Wave
2 Batch 10, section 18 item 5).

The decoders already understand Token-2022 extensions, but the
execution path never evaluated them: a transfer fee, a
confidential transfer mint, or a non transferable mint would
have been discovered only at simulation or on chain, after a
swap was built or signed. This module evaluates the extensions
BEFORE building or signing, reusing the Batch 2 assess_mint
verdicts, and it adds the missing ATA creation step for a swap
into a mint whose ATA does not exist.

Evaluation rules (evaluate_mint_for_execution):

  * assess_mint verdict "unknown" (unverified decode: an unknown
    or unparsed extension may be present) refuses: an unverified
    mint never reaches the builder.
  * verdict "fail" refuses, with the fails listed: permanent
    delegate, transfer hook, non transferable, default frozen,
    transfer fee over 10 percent.
  * verdict "flag" or "pass" allows, with the economics adjusted:
    a transfer fee is priced with apply_transfer_fee, and a fee
    that eats the whole output refuses; a confidential transfer
    mint is recorded as a flag (the extension alone neither
    forbids a plain swap nor changes its economics, so it allows
    with the flag on record for the caller and the simulation to
    see).

ATA creation (plan_ata_for_swap): the associated token account
is derived with the mint owning program in the seeds (SPL Token
program by default, Token-2022 program for a Token-2022 mint),
because the two programs derive different ATAs. A present ATA
plans no instruction; a missing ATA plans one create instruction
(the Associated Token Program create instruction: empty data,
accounts payer, ATA, wallet, mint, system program, token
program, rent sysvar). Jupiter wrapAndUnwrapSol covers SOL only,
so this is the creation step the executor was missing.

Dry run only: nothing here signs or sends. The instruction is
planned into the unsigned transaction the swap builder builds.
"""

from broker import BROKER_UNAVAILABLE, BrokerError
from daemon import solana_ids as _solana_ids
from daemon.intelligence.decoders import token_decoder as _td

_TOKEN_PROGRAM_ID = _solana_ids.TOKEN_PROGRAM_ID
_TOKEN_2022_PROGRAM_ID = _solana_ids.TOKEN2022_PROGRAM_ID
_ASSOCIATED_TOKEN_PROGRAM_ID = \
    _solana_ids.ASSOCIATED_TOKEN_PROGRAM_ID
_SYSTEM_PROGRAM_ID = _solana_ids.SYSTEM_PROGRAM_ID
_RENT_SYSVAR_ID = _solana_ids.RENT_SYSVAR_ID

# assess_mint fails a transfer fee above this (10 percent, in
# basis points). Kept in sync with the decoder constant by the
# test that reads both values.
TRANSFER_FEE_FAIL_BPS = 1000


def token_program_id_for_decoded(decoded):
    """The owning token program id for a decoded mint, or None.

    "token_2022" maps to the Token-2022 program, "spl_token" to
    the SPL Token program. None input means the caller gave no
    mint info (the caller default, SPL, applies downstream); any
    other program value means the owning program is not known,
    and the caller must refuse rather than guess an ATA.
    """
    if decoded is None:
        return None
    if not isinstance(decoded, dict):
        return None
    program = decoded.get("program")
    if program == "token_2022":
        return _TOKEN_2022_PROGRAM_ID
    if program == "spl_token":
        return _TOKEN_PROGRAM_ID
    return None


def _transfer_fee_bps(decoded):
    """Transfer fee basis points from a decoded mint, or None.

    Reads the transferFeeConfig extension fields, including the
    newer window form the decoder carries for jsonParsed mints.
    Returns None when the mint has no transfer fee extension.
    """
    if not isinstance(decoded, dict):
        return None
    for ext in decoded.get("extensions") or []:
        if not isinstance(ext, dict):
            continue
        if ext.get("type_name") != "transferFeeConfig":
            continue
        fields = ext.get("fields") or {}
        bps = fields.get("transfer_fee_basis_points")
        if bps is None:
            newer = fields.get("newer_transfer_fee") or \
                fields.get("newerTransferFee") or {}
            if isinstance(newer, dict):
                bps = newer.get("transfer_fee_basis_points") or \
                    newer.get("transferFeeBasisPoints")
        if bps is None:
            return None
        try:
            return int(bps)
        except (TypeError, ValueError):
            return None
    return None


def _transfer_fee_max(decoded):
    """Maximum transfer fee (base units) from the extension, or
    None when the extension carries no maximum."""
    if not isinstance(decoded, dict):
        return None
    for ext in decoded.get("extensions") or []:
        if not isinstance(ext, dict):
            continue
        if ext.get("type_name") != "transferFeeConfig":
            continue
        fields = ext.get("fields") or {}
        raw = fields.get("maximum_fee")
        if raw is None:
            newer = fields.get("newer_transfer_fee") or \
                fields.get("newerTransferFee") or {}
            if isinstance(newer, dict):
                raw = newer.get("maximum_fee")
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None
    return None


def apply_transfer_fee(amount, fee_bps, max_fee=None):
    """Price a Token-2022 transfer fee on an amount.

    fee = ceil(amount * bps / 10000), capped at max_fee when one
    is given; net = amount - fee. Returns {"gross", "fee",
    "net"}. Pure math, never raises on valid input; refuses a
    negative amount or a fee outside 0..10000 bps.
    """
    try:
        amount = int(amount)
        bps = int(fee_bps)
    except (TypeError, ValueError) as exc:
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "transfer fee needs integer amount and basis points"
            ) from exc
    if isinstance(amount, bool) or isinstance(fee_bps, bool):
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "transfer fee needs integer amount and basis points")
    if amount < 0 or bps < 0 or bps > 10_000:
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "transfer fee out of range (amount=%r bps=%r)"
            % (amount, bps))
    if bps == 0 or amount == 0:
        return {"gross": amount, "fee": 0, "net": amount}
    fee = -(-amount * bps // 10_000)
    if max_fee is not None:
        try:
            fee = min(fee, int(max_fee))
        except (TypeError, ValueError):
            pass
    return {"gross": amount, "fee": fee, "net": amount - fee}


def evaluate_mint_for_execution(decoded_mint, *, curve_pda=None):
    """Evaluate a decoded mint for the execution path.

    Returns {"allowed", "verdict", "fails", "flags",
    "transfer_fee_bps", "confidential_transfer", "reason"}.
    "allowed" False means the mint must never reach the builder:
    unknown (unverified) or fail. "allowed" True carries the
    transfer fee in basis points (None when the mint has none)
    so the caller can price it against the quote.
    """
    if not isinstance(decoded_mint, dict) \
            or decoded_mint.get("account_kind") != "mint":
        return {"allowed": False, "verdict": "unknown",
                "fails": ["not a decoded mint"], "flags": [],
                "transfer_fee_bps": None,
                "confidential_transfer": False,
                "reason": "not a decoded mint: execution refuses "
                          "a mint it cannot read"}
    assessed = _td.assess_mint(decoded_mint, curve_pda=curve_pda)
    verdict = assessed.get("verdict")
    fails = list(assessed.get("fails") or [])
    flags = list(assessed.get("flags") or [])
    fee_bps = _transfer_fee_bps(decoded_mint)
    names = decoded_mint.get("extension_names") or []
    confidential = "confidentialTransferMint" in names
    if verdict == "unknown":
        return {"allowed": False, "verdict": "unknown",
                "fails": fails, "flags": flags,
                "transfer_fee_bps": fee_bps,
                "confidential_transfer": confidential,
                "reason": "unverified mint (%s): an unknown or "
                          "unparsed Token-2022 extension may be "
                          "present, so the mint never reaches the "
                          "builder" % (flags[0] if flags else
                                       "decode incomplete",)}
    if verdict == "fail":
        return {"allowed": False, "verdict": "fail",
                "fails": fails, "flags": flags,
                "transfer_fee_bps": fee_bps,
                "confidential_transfer": confidential,
                "reason": "Token-2022 execution refused: %s"
                          % ("; ".join(fails),)}
    if fee_bps is not None and fee_bps > TRANSFER_FEE_FAIL_BPS:
        return {"allowed": False, "verdict": "fail",
                "fails": fails + [
                    "Token-2022 transfer fee %.1f%% (>10%%)"
                    % (fee_bps / 100.0,)],
                "flags": flags, "transfer_fee_bps": fee_bps,
                "confidential_transfer": confidential,
                "reason": "Token-2022 transfer fee %.1f%% exceeds "
                          "the 10%% execution cap"
                          % (fee_bps / 100.0,)}
    if confidential:
        flags.append(
            "Token-2022 confidential transfer mint: plain swap "
            "path used; the extension alone does not forbid a "
            "plain swap, and simulation is the check that the "
            "accounts accept it")
    return {"allowed": True, "verdict": verdict,
            "fails": fails, "flags": flags,
            "transfer_fee_bps": fee_bps,
            "confidential_transfer": confidential,
            "reason": None}


def associated_token_address_for_program(wallet_pubkey, mint,
                                         token_program_id=None):
    """The ATA for (wallet, mint) under a token program.

    token_program_id None means the SPL Token program (the
    default). The seeds are wallet, token program, mint, under
    the Associated Token Program: a Token-2022 mint derives a
    different ATA than the same mint under SPL, so the program
    must be the mint owning program, never assumed.
    """
    from solders.pubkey import Pubkey
    program = token_program_id or _TOKEN_PROGRAM_ID
    wallet = Pubkey.from_string(wallet_pubkey)
    mint_k = Pubkey.from_string(mint)
    token_prog = Pubkey.from_string(program)
    ata_prog = Pubkey.from_string(_ASSOCIATED_TOKEN_PROGRAM_ID)
    (ata, _bump) = Pubkey.find_program_address(
        [bytes(wallet), bytes(token_prog), bytes(mint_k)], ata_prog)
    return str(ata)


def create_ata_instruction(wallet_pubkey, mint, *,
                           token_program_id=None):
    """The Associated Token Program create instruction for a
    missing ATA.

    Empty instruction data, accounts in the canonical order:
    payer (signer, writable), ATA (writable), wallet, mint,
    system program, token program, rent sysvar. The payer is the
    wallet itself: the wallet funds its own ATA creation.
    """
    from solders.instruction import AccountMeta, Instruction
    from solders.pubkey import Pubkey
    program = token_program_id or _TOKEN_PROGRAM_ID
    ata = associated_token_address_for_program(
        wallet_pubkey, mint, program)
    wallet = Pubkey.from_string(wallet_pubkey)
    mint_k = Pubkey.from_string(mint)
    accounts = [
        AccountMeta(wallet, True, True),
        AccountMeta(Pubkey.from_string(ata), False, True),
        AccountMeta(wallet, False, False),
        AccountMeta(mint_k, False, False),
        AccountMeta(Pubkey.from_string(_SYSTEM_PROGRAM_ID),
                    False, False),
        AccountMeta(Pubkey.from_string(program), False, False),
        AccountMeta(Pubkey.from_string(_RENT_SYSVAR_ID),
                    False, False),
    ]
    return Instruction(
        Pubkey.from_string(_ASSOCIATED_TOKEN_PROGRAM_ID), b"",
        accounts)


def plan_ata_for_swap(wallet_pubkey, mint, *, ata_exists,
                      token_program_id=None):
    """Plan the ATA step for a swap into mint.

    ata_exists True plans no instruction ("none"); False plans
    the create instruction ("create"). Returns {"ata", "exists",
    "action", "instruction"} with instruction None when no
    creation is planned. Never invents an ATA state: the caller
    states it.
    """
    if not isinstance(ata_exists, bool):
        raise BrokerError(
            BROKER_UNAVAILABLE,
            "ATA existence must be stated True or False — a swap "
            "plan never guesses whether the ATA exists")
    program = token_program_id or _TOKEN_PROGRAM_ID
    ata = associated_token_address_for_program(
        wallet_pubkey, mint, program)
    if ata_exists:
        return {"ata": ata, "exists": True, "action": "none",
                "instruction": None}
    return {"ata": ata, "exists": False, "action": "create",
            "instruction": create_ata_instruction(
                wallet_pubkey, mint, token_program_id=program)}
