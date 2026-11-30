"""Retry after reconcile, outcome classification, and idempotency
for Solana execution (Phase 3 Wave 2 Batch 10, section 18 items
3 and 6).

The rule the directive states, as code: a send that times out is
UNKNOWN, never failed, and it is never retried on the timeout
alone. Reconcile first, from signature status and on chain
balances, then retry only when the reconcile proves the send did
not land, or when the blockhash expired after an unknown outcome.
A retried send reuses the same idempotency key, so it can never
double spend, and the retry budget is one per key.

Outcome vocabulary (section 18, five outcomes):

  * success: the transaction confirmed or finalized.
  * failed: the transaction landed and the chain rejected it.
  * unconfirmed: sent, no status yet, blockhash still valid.
  * expired: never landed and the blockhash expired, so it can
    never land; the only outcome whose next action is retry.
  * uncertain: the status lookup itself failed, or the balances
    cannot settle the question; hold and reconcile again.

Reconcile verdicts are a different, smaller vocabulary: settled,
failed, unlanded, unknown. They describe what the chain did,
while the five outcomes describe what the submission did. The
mapping between them lives in verdict_from_chain_status() and
classify_outcome().

No network, no signing, no sending here: the Reconciler only
reads through an injected RPC like object, the store is a local
JSON file, and every decision is a pure function of its inputs
plus the durable store. When the RPC is a real MainnetRPC, its
own N1 accounting records every status call in the usage ledger;
when it is a simulated or fake RPC there is no ledger, and the
optional usage_hook is the place a caller records the reconcile
itself. A hook failure never changes a verdict.
"""

import json
import os
import time

from broker import BROKER_UNAVAILABLE, BrokerError

# -- outcome classification (item 6) --------------------------------

OUTCOMES = ("success", "failed", "unconfirmed", "expired",
            "uncertain")
NEXT_ACTIONS = ("none", "retry", "reconcile", "hold")

OUTCOME_TABLE = {
    "success": {
        "description": "transaction confirmed or finalized; "
                       "amounts measured from balances",
        "next_action": "none",
        "retry_allowed": False,
    },
    "failed": {
        "description": "transaction landed and the chain rejected "
                       "it; fee lost, no fill; a new trade is a "
                       "new decision, never a retry of this send",
        "next_action": "none",
        "retry_allowed": False,
    },
    "unconfirmed": {
        "description": "sent, no status yet, blockhash still "
                       "valid; reconcile from balances before "
                       "deciding anything",
        "next_action": "reconcile",
        "retry_allowed": False,
    },
    "expired": {
        "description": "never landed and the blockhash expired, "
                       "so this transaction can never land; safe "
                       "to retry with a fresh blockhash and the "
                       "same idempotency key",
        "next_action": "retry",
        "retry_allowed": True,
    },
    "uncertain": {
        "description": "the status lookup failed, or the balances "
                       "cannot settle the question; hold, never "
                       "retry blind",
        "next_action": "hold",
        "retry_allowed": False,
    },
}

# Reconcile verdicts: what the chain did.
RECONCILE_VERDICTS = ("settled", "failed", "unlanded", "unknown")

_CONFIRMED = ("confirmed", "finalized", "processed")


def classify_outcome(*, status=None, blockhash_expired=False,
                     error_reason=None, status_error=False):
    """Classify one submission observation into the five section
    18 outcomes, with the next action from OUTCOME_TABLE.

    Inputs, all observations, never guesses:

    * status: one getSignatureStatuses entry (dict) or None when
      the signature was not found.
    * blockhash_expired: True when the transaction blockhash is
      past lastValidBlockHeight, so the transaction can never
      land.
    * error_reason: the detail reason of the BrokerError the
      caller saw, if any ("confirm_timeout",
      "unknown_signature", ...).
    * status_error: True when the status lookup itself failed
      (transport or RPC error), as opposed to returning no
      status.

    Returns {"outcome", "next_action", "retry_allowed",
    "description"}. Never raises: an unrecognised shape is
    uncertain, never a guessed success or failure.
    """
    try:
        if status_error:
            return _classified("uncertain")
        if isinstance(status, dict):
            if status.get("err"):
                return _classified("failed")
            conf = status.get("confirmationStatus")
            if conf in _CONFIRMED:
                return _classified("success")
            if conf is not None:
                return _classified("uncertain")
        if error_reason == "confirm_timeout":
            if blockhash_expired:
                return _classified("expired")
            return _classified("unconfirmed")
        if error_reason in ("unknown_signature",
                            "status_lookup_failed"):
            return _classified("uncertain")
        if status is None and error_reason is None:
            return _classified("unconfirmed")
        return _classified("uncertain")
    except Exception:
        return _classified("uncertain")


def _classified(outcome):
    row = OUTCOME_TABLE[outcome]
    return {"outcome": outcome,
            "next_action": row["next_action"],
            "retry_allowed": row["retry_allowed"],
            "description": row["description"]}


def verdict_from_chain_status(status):
    """Map a simulated chain record status to (verdict,
    blockhash_expired).

    The sim executor records one of settled, failed, unlanded,
    allocated, expired. "allocated" is a reservation that never
    executed, provably unlanded. "expired" is a send whose
    blockhash expired before landing, also unlanded, and the
    expiry flag is what lets the retry policy tell it apart from
    a plain unlanded send. Anything else is unknown.
    """
    mapping = {
        "settled": ("settled", False),
        "failed": ("failed", False),
        "unlanded": ("unlanded", False),
        "allocated": ("unlanded", False),
        "expired": ("unlanded", True),
    }
    return mapping.get(status, ("unknown", False))


def classify_sim_record(record):
    """Classify one simulated chain record into the five section
    18 outcomes. A missing record (unknown signature) is
    uncertain, never a guessed outcome."""
    if not isinstance(record, dict):
        return _classified("uncertain")
    status = record.get("status")
    if status == "settled":
        return _classified("success")
    if status == "failed":
        return _classified("failed")
    if status == "expired":
        return _classified("expired")
    if status in ("unlanded", "allocated"):
        return _classified("unconfirmed")
    return _classified("uncertain")


# -- durable idempotency store ---------------------------------------

class IdempotencyStore:
    """One durable record per live send, keyed by idempotency key.

    The record is what makes a retry safe: a retried send reuses
    the key, and the store proves the first send already happened
    (or never did). A key recorded with one trade's parameters
    refuses to be reused for a different trade. Writes are
    atomic (tmp file plus fsync plus replace) so a crash cannot
    leave a half written record; a corrupt file refuses loudly
    at load instead of silently dropping records.
    """

    def __init__(self, path):
        self._path = str(path)
        self._records = {}
        if os.path.exists(self._path):
            try:
                with open(self._path, "r", encoding="utf-8") as fh:
                    loaded = json.load(fh)
            except (ValueError, OSError) as exc:
                raise ValueError(
                    "idempotency store %s unreadable (%s) — "
                    "refusing to proceed without the retry record"
                    % (self._path, type(exc).__name__)) from exc
            if (not isinstance(loaded, dict)
                    or loaded.get("version") != 1
                    or not isinstance(loaded.get("records"), dict)):
                raise ValueError(
                    "idempotency store %s has an unexpected shape "
                    "— refusing to proceed" % self._path)
            self._records = loaded["records"]

    @property
    def path(self):
        return self._path

    def lookup(self, key):
        """The record for key, or None. Never raises on a missing
        key; a missing key means no send was ever recorded."""
        rec = self._records.get(str(key))
        return dict(rec) if isinstance(rec, dict) else None

    def record_send(self, key, *, signature=None, input_mint=None,
                    output_mint=None, amount=None, decision_id=None):
        """Record a send under key. Returns (record, created).

        A second record_send with the same key and the same trade
        parameters returns the existing record (created False):
        the send is already on record, record it once. The same
        key with different trade parameters raises ValueError:
        an idempotency key must never be reused for a different
        trade.
        """
        key = str(key)
        params = {"input_mint": input_mint,
                  "output_mint": output_mint,
                  "amount": amount}
        existing = self._records.get(key)
        if existing is not None:
            old = {k: existing.get(k) for k in params}
            if old != params:
                raise ValueError(
                    "idempotency key %s already recorded for a "
                    "different trade — refusing to reuse it"
                    % key)
            return dict(existing), False
        record = {"key": key, "signature": signature,
                  "input_mint": input_mint,
                  "output_mint": output_mint,
                  "amount": amount, "decision_id": decision_id,
                  "attempts": 0, "last_verdict": None,
                  "created_ts": time.time()}
        self._records[key] = record
        self._persist()
        return dict(record), True

    def record_attempt(self, key):
        """Count one planned retry against key. Raises KeyError
        when the key was never recorded: a retry without a first
        send on record is a refusal, not a fresh send."""
        key = str(key)
        record = self._records.get(key)
        if record is None:
            raise KeyError(
                "no idempotency record for key %s — refusing to "
                "count a retry without a first send" % key)
        record["attempts"] = int(record.get("attempts") or 0) + 1
        self._persist()
        return dict(record)

    def record_outcome(self, key, verdict, *, signature=None):
        """Attach the latest reconcile verdict (and signature,
        when known) to the record. Raises KeyError on an unknown
        key, like record_attempt."""
        key = str(key)
        record = self._records.get(key)
        if record is None:
            raise KeyError(
                "no idempotency record for key %s" % key)
        if verdict not in RECONCILE_VERDICTS:
            raise ValueError("unknown reconcile verdict %r" % verdict)
        record["last_verdict"] = verdict
        if signature is not None:
            record["signature"] = signature
        self._persist()
        return dict(record)

    def _persist(self):
        parent = os.path.dirname(self._path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = self._path + ".tmp"
        payload = {"version": 1, "records": self._records}
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self._path)


# -- retry policy ------------------------------------------------------

class RetryPolicy:
    """Decide whether a send may be retried, from a reconcile
    result, never from a timeout alone.

    max_retries is the retry budget per idempotency key (default
    1: one retry, then the key is spent). The store is optional:
    without one, decisions are still correct for a single call,
    but no durable record exists, so decide() says so in the
    reason and a caller that needs the guarantee must pass a
    store. decide() never writes to the store; the caller records
    the attempt when it actually plans the retry.
    """

    def __init__(self, store=None, max_retries=1):
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        self._store = store
        self._max_retries = int(max_retries)

    @property
    def max_retries(self):
        return self._max_retries

    def decide(self, reconcile_result, *, idempotency_key=None,
               timeout_only=False):
        """Return {"retry", "reason", "idempotency_key",
        "attempt", "prior_attempts"}.

        reconcile_result is a reconcile() result dict (verdict,
        blockhash_expired) or None when no reconcile was
        performed. timeout_only True means the caller timed out
        and did not reconcile: the answer is always no retry.
        """
        key = (str(idempotency_key)
               if idempotency_key is not None else None)
        prior_attempts = 0
        if key is not None and self._store is not None:
            record = self._store.lookup(key)
            if record is not None:
                prior_attempts = int(record.get("attempts") or 0)
        base = {"retry": False, "reason": "",
                "idempotency_key": key,
                "attempt": prior_attempts + 1,
                "prior_attempts": prior_attempts}
        if timeout_only or reconcile_result is None:
            base["reason"] = (
                "timeout alone never retries: reconcile from "
                "signature status and balances first")
            return base
        verdict = reconcile_result.get("verdict")
        expired = bool(reconcile_result.get("blockhash_expired"))
        if verdict not in RECONCILE_VERDICTS:
            base["reason"] = (
                "reconcile verdict %r is not recognised — hold, "
                "never retry on an unrecognised verdict"
                % (verdict,))
            return base
        if verdict == "settled":
            base["reason"] = (
                "already settled: never re-send a settled swap")
            return base
        if verdict == "failed":
            base["reason"] = (
                "landed and failed: never retry a failed "
                "transaction; a new trade is a new decision")
            return base
        if verdict == "unknown" and not expired:
            base["reason"] = (
                "unknown and blockhash still valid: hold and "
                "reconcile again; never retry blind")
            return base
        if key is None:
            base["reason"] = (
                "no idempotency key: refusing to retry without a "
                "durable record of the first send")
            return base
        if prior_attempts >= self._max_retries:
            base["reason"] = (
                "retry budget spent (%d attempt(s) already "
                "recorded for this key)" % prior_attempts)
            return base
        if verdict == "unlanded":
            base["retry"] = True
            base["reason"] = (
                "unlanded: nothing happened, no fee paid; safe to "
                "retry once with the same idempotency key")
            return base
        # verdict == "unknown" and expired: the send may or may
        # not have landed, but the blockhash is past validity, so
        # the original transaction can never land now; a retry
        # with a fresh blockhash and the same key cannot double
        # spend the original.
        base["retry"] = True
        base["reason"] = (
            "unknown after blockhash expiry: the original "
            "transaction can never land now; safe to retry once "
            "with a fresh blockhash and the same idempotency key")
        return base


# -- reconciler ---------------------------------------------------------

class Reconciler:
    """Reconcile one signature from on chain status and balances.

    rpc is any object with get_signature_statuses([sig]) and,
    for the expiry check, get_slot(). balance_reader is an
    optional callable(mint) -> int (base units); without it, a
    signature the status lookup cannot find is unknown rather
    than guessed. usage_hook, when given, is called as
    usage_hook(method="reconcile", kind=<verdict>, elapsed=<s>)
    after every reconcile; a hook failure is counted in
    hook_failures and never changes the verdict.
    """

    def __init__(self, rpc, balance_reader=None, usage_hook=None):
        self._rpc = rpc
        self._balance_reader = balance_reader
        self._usage_hook = usage_hook
        self.hook_failures = 0
        self.last_hook_error = None

    def reconcile(self, signature, *, input_mint=None,
                  output_mint=None, amount_in=None,
                  expected_out=None, balances_before=None,
                  last_valid_block_height=None):
        """Return {"signature", "verdict", "blockhash_expired",
        "confirmation", "detail", "balances"}.

        verdict is one of settled, failed, unlanded, unknown.
        Order of evidence: signature status first (chain truth),
        then blockhash expiry (a missing signature past validity
        can never land), then balances (output movement proves a
        landing the status lookup missed; unchanged balances
        prove nothing happened). Anything the evidence cannot
        settle is unknown.
        """
        start = time.monotonic()
        result = {"signature": signature, "verdict": "unknown",
                  "blockhash_expired": False,
                  "confirmation": None, "detail": "",
                  "balances": None}
        try:
            statuses = self._rpc.get_signature_statuses([signature])
        except Exception as exc:
            result["detail"] = (
                "signature status lookup failed (%s) — cannot "
                "reconcile; treat as unresolved, not as failure"
                % type(exc).__name__)
            self._hook("unknown", time.monotonic() - start)
            return result
        status = None
        try:
            status = statuses[0] if statuses else None
        except Exception:
            status = None
        if isinstance(status, dict):
            if status.get("err"):
                result["verdict"] = "failed"
                result["confirmation"] = status.get(
                    "confirmationStatus")
                result["detail"] = (
                    "signature landed and the chain rejected it: "
                    "%s" % (str(status.get("err"))[:160],))
                self._hook("failed", time.monotonic() - start)
                return result
            conf = status.get("confirmationStatus")
            if conf in _CONFIRMED:
                result["verdict"] = "settled"
                result["confirmation"] = conf
                result["detail"] = (
                    "signature %s on chain" % conf)
                self._hook("settled", time.monotonic() - start)
                return result
            if conf is not None:
                result["detail"] = (
                    "signature has unrecognised confirmation "
                    "status %r — cannot settle" % (conf,))
                self._hook("unknown", time.monotonic() - start)
                return result
        # No status entry: the signature was not found.
        expired = self._blockhash_expired(last_valid_block_height)
        result["blockhash_expired"] = expired
        if expired:
            result["verdict"] = "unlanded"
            result["detail"] = (
                "signature not found and the blockhash is past "
                "lastValidBlockHeight — this transaction can "
                "never land")
            self._hook("unlanded", time.monotonic() - start)
            return result
        balances = self._read_balances(
            input_mint, output_mint, balances_before)
        result["balances"] = balances
        if balances is None:
            result["detail"] = (
                "signature not found and no balances to reconcile "
                "from — hold, do not guess")
            self._hook("unknown", time.monotonic() - start)
            return result
        out_before, out_after, in_before, in_after = balances
        if output_mint is not None and out_after is not None \
                and out_before is not None \
                and out_after > out_before:
            result["verdict"] = "settled"
            result["detail"] = (
                "signature not found by status lookup, but the "
                "output balance moved +%d — the swap landed"
                % (out_after - out_before,))
            self._hook("settled", time.monotonic() - start)
            return result
        if (in_after is not None and in_before is not None
                and out_after is not None and out_before is not None
                and in_after == in_before
                and out_after == out_before):
            result["verdict"] = "unlanded"
            result["detail"] = (
                "signature not found and input and output balances "
                "are unchanged — nothing happened, no fee paid")
            self._hook("unlanded", time.monotonic() - start)
            return result
        result["detail"] = (
            "signature not found and balances are ambiguous "
            "(input moved without output, or vice versa) — hold")
        self._hook("unknown", time.monotonic() - start)
        return result

    def _blockhash_expired(self, last_valid_block_height):
        """True when the current slot is past the transaction
        blockhash validity. Never raises: without a height, or
        when the slot cannot be read, expiry is unknown (False).
        """
        if last_valid_block_height is None:
            return False
        try:
            slot = self._rpc.get_slot()
        except Exception:
            return False
        try:
            return int(slot) > int(last_valid_block_height)
        except (TypeError, ValueError):
            return False

    def _read_balances(self, input_mint, output_mint,
                       balances_before):
        """(out_before, out_after, in_before, in_after) or None
        when balances cannot be read. Never raises."""
        if self._balance_reader is None or not isinstance(
                balances_before, dict):
            return None
        try:
            out_after = self._balance_reader(output_mint) \
                if output_mint is not None else None
            in_after = self._balance_reader(input_mint) \
                if input_mint is not None else None
        except Exception:
            return None
        return (balances_before.get(output_mint), out_after,
                balances_before.get(input_mint), in_after)

    def _hook(self, kind, elapsed):
        if self._usage_hook is None:
            return
        try:
            self._usage_hook(method="reconcile", kind=kind,
                             elapsed=elapsed)
        except Exception as exc:
            self.hook_failures += 1
            self.last_hook_error = (
                "%s: %s" % ("usage hook failed",
                            type(exc).__name__))
