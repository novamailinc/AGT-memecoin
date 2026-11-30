"""Phase 3 Wave 2 Batch 10, section 18 items 3 and 6.

Pytest style (collected by pytest, not the script runner).

  * classify_outcome(): all five section 18 outcomes with the
    expected next action.
  * Reconciler: settled / failed / unlanded / unknown from
    signature status, blockhash expiry, and balances.
  * RetryPolicy: a timeout alone never retries, a settled or
    failed send never retries, an unlanded send retries once
    with the same key, unknown retries only after expiry, and
    the budget is one per key.
  * IdempotencyStore: durable record, same key plus same trade
    returns the record, same key plus a different trade refuses,
    corrupt store refuses loudly.
  * verdict_from_chain_status(): the sim chain status mapping,
    including expired.

No live sends, no network, no real money: every RPC is a fake
in memory, every store lives in a scratch temp dir.
"""

import json
import os
import sys
import tempfile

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
from broker.memecoin.execution import retry_policy as RP  # noqa: E402

SIG = "sig11111111111111111111111111111111111111111111111111"


class FakeRpc:
    """In memory stand in for an RPC client."""

    def __init__(self, statuses=None, slot=100,
                 fail_statuses=False):
        self._statuses = statuses
        self._slot = slot
        self._fail = fail_statuses
        self.calls = []

    def get_signature_statuses(self, sigs):
        self.calls.append(("get_signature_statuses", list(sigs)))
        if self._fail:
            raise BrokerError("unavailable", "status lookup down")
        return self._statuses

    def get_slot(self):
        self.calls.append(("get_slot",))
        return self._slot


def _status(err=None, conf=None):
    return {"err": err, "confirmationStatus": conf,
            "slot": 90}


# -- classification table (item 6) -----------------------------------

def test_classify_success_failed_unconfirmed_expired_uncertain():
    cases = [
        ({"status": _status(conf="confirmed")}, "success", "none"),
        ({"status": _status(conf="finalized")}, "success", "none"),
        ({"status": _status(err={"InstructionError": [0, "x"]})},
         "failed", "none"),
        ({"status": None, "error_reason": "confirm_timeout"},
         "unconfirmed", "reconcile"),
        ({"status": None, "error_reason": "confirm_timeout",
          "blockhash_expired": True}, "expired", "retry"),
        ({"status_error": True}, "uncertain", "hold"),
        ({"status": None, "error_reason": "unknown_signature"},
         "uncertain", "hold"),
        ({"status": None}, "unconfirmed", "reconcile"),
    ]
    for kwargs, outcome, action in cases:
        got = RP.classify_outcome(**kwargs)
        assert got["outcome"] == outcome, (kwargs, got)
        assert got["next_action"] == action, (kwargs, got)
        assert got["retry_allowed"] == (outcome == "expired"), got
    assert set(RP.OUTCOME_TABLE) == set(RP.OUTCOMES)
    assert set(RP.OUTCOME_TABLE["expired"]) == {
        "description", "next_action", "retry_allowed"}


def test_classify_never_guesses_on_garbage():
    for kwargs in ({"status": {"confirmationStatus": "weird"}},
                   {"status": "not a dict"},
                   {"error_reason": "something_new"}):
        got = RP.classify_outcome(**kwargs)
        assert got["outcome"] == "uncertain", (kwargs, got)
        assert got["next_action"] == "hold", got


def test_verdict_from_chain_status():
    assert RP.verdict_from_chain_status("settled") == (
        "settled", False)
    assert RP.verdict_from_chain_status("failed") == (
        "failed", False)
    assert RP.verdict_from_chain_status("unlanded") == (
        "unlanded", False)
    assert RP.verdict_from_chain_status("allocated") == (
        "unlanded", False)
    assert RP.verdict_from_chain_status("expired") == (
        "unlanded", True)
    assert RP.verdict_from_chain_status("nope") == (
        "unknown", False)


def test_classify_sim_record_covers_all_five():
    cases = [
        ({"status": "settled"}, "success", "none"),
        ({"status": "failed"}, "failed", "none"),
        ({"status": "unlanded"}, "unconfirmed", "reconcile"),
        ({"status": "allocated"}, "unconfirmed", "reconcile"),
        ({"status": "expired"}, "expired", "retry"),
        (None, "uncertain", "hold"),
        ({}, "uncertain", "hold"),
    ]
    for record, outcome, action in cases:
        got = RP.classify_sim_record(record)
        assert got["outcome"] == outcome, (record, got)
        assert got["next_action"] == action, (record, got)


# -- reconciler ---------------------------------------------------------

def test_reconcile_settled_from_status():
    rec = RP.Reconciler(FakeRpc(statuses=[_status(conf="confirmed")]))
    got = rec.reconcile(SIG)
    assert got["verdict"] == "settled"
    assert got["confirmation"] == "confirmed"


def test_reconcile_failed_from_status_err():
    rec = RP.Reconciler(
        FakeRpc(statuses=[_status(err="InstructionError")]))
    got = rec.reconcile(SIG)
    assert got["verdict"] == "failed"


def test_reconcile_unlanded_from_expired_blockhash():
    rpc = FakeRpc(statuses=[None], slot=150)
    rec = RP.Reconciler(rpc)
    got = rec.reconcile(SIG, last_valid_block_height=120)
    assert got["verdict"] == "unlanded"
    assert got["blockhash_expired"] is True


def test_reconcile_unlanded_from_unchanged_balances():
    balances = {"MINT_IN": 500, "MINT_OUT": 0}
    book = dict(balances)
    rec = RP.Reconciler(FakeRpc(statuses=[None]),
                        balance_reader=lambda m: book.get(m, 0))
    got = rec.reconcile(SIG, input_mint="MINT_IN",
                        output_mint="MINT_OUT",
                        balances_before=balances)
    assert got["verdict"] == "unlanded"
    assert got["blockhash_expired"] is False


def test_reconcile_settled_from_output_movement():
    balances = {"MINT_IN": 500, "MINT_OUT": 0}
    book = {"MINT_IN": 400, "MINT_OUT": 900}
    rec = RP.Reconciler(FakeRpc(statuses=[None]),
                        balance_reader=lambda m: book.get(m, 0))
    got = rec.reconcile(SIG, input_mint="MINT_IN",
                        output_mint="MINT_OUT",
                        balances_before=balances)
    assert got["verdict"] == "settled"


def test_reconcile_unknown_without_status_or_balances():
    rec = RP.Reconciler(FakeRpc(statuses=[None]))
    got = rec.reconcile(SIG)
    assert got["verdict"] == "unknown"


def test_reconcile_unknown_when_status_lookup_fails():
    rec = RP.Reconciler(FakeRpc(fail_statuses=True))
    got = rec.reconcile(SIG)
    assert got["verdict"] == "unknown"
    assert "lookup failed" in got["detail"]


def test_reconcile_usage_hook_called_and_failure_counted():
    seen = []

    def hook(**kw):
        seen.append(kw)

    rec = RP.Reconciler(FakeRpc(statuses=[_status(conf="finalized")]),
                        usage_hook=hook)
    rec.reconcile(SIG)
    assert seen and seen[0]["method"] == "reconcile"
    assert seen[0]["kind"] == "settled"
    assert rec.hook_failures == 0

    def bad_hook(**kw):
        raise RuntimeError("ledger down")

    rec2 = RP.Reconciler(
        FakeRpc(statuses=[_status(conf="finalized")]),
        usage_hook=bad_hook)
    got = rec2.reconcile(SIG)
    assert got["verdict"] == "settled"
    assert rec2.hook_failures == 1
    assert rec2.last_hook_error is not None


# -- retry policy -------------------------------------------------------

def _store(tmp=None):
    tmp = tmp or tempfile.mkdtemp()
    return RP.IdempotencyStore(os.path.join(tmp, "idem.json"))


def test_timeout_alone_never_retries():
    policy = RP.RetryPolicy(_store())
    got = policy.decide(None, idempotency_key="k1",
                        timeout_only=True)
    assert got["retry"] is False
    assert "timeout alone" in got["reason"]
    got = policy.decide(None, idempotency_key="k1")
    assert got["retry"] is False


def test_settled_and_failed_never_retry():
    policy = RP.RetryPolicy(_store())
    for verdict in ("settled", "failed"):
        got = policy.decide({"verdict": verdict,
                             "blockhash_expired": False},
                            idempotency_key="k1")
        assert got["retry"] is False, verdict
        assert got["idempotency_key"] == "k1"


def test_unlanded_retries_once_with_same_key():
    store = _store()
    policy = RP.RetryPolicy(store)
    got = policy.decide({"verdict": "unlanded",
                         "blockhash_expired": False},
                        idempotency_key="k1")
    assert got["retry"] is True
    assert got["attempt"] == 1
    assert got["idempotency_key"] == "k1"
    store.record_send("k1", signature=SIG, input_mint="A",
                      output_mint="B", amount=100)
    store.record_attempt("k1")
    got = policy.decide({"verdict": "unlanded",
                         "blockhash_expired": False},
                        idempotency_key="k1")
    assert got["retry"] is False
    assert "budget spent" in got["reason"]


def test_unknown_retries_only_after_expiry():
    policy = RP.RetryPolicy(_store())
    got = policy.decide({"verdict": "unknown",
                         "blockhash_expired": False},
                        idempotency_key="k1")
    assert got["retry"] is False
    assert "hold" in got["reason"]
    got = policy.decide({"verdict": "unknown",
                         "blockhash_expired": True},
                        idempotency_key="k1")
    assert got["retry"] is True
    assert "expiry" in got["reason"]


def test_no_key_means_no_retry():
    policy = RP.RetryPolicy(_store())
    got = policy.decide({"verdict": "unlanded",
                         "blockhash_expired": False},
                        idempotency_key=None)
    assert got["retry"] is False
    assert "no idempotency key" in got["reason"]


# -- idempotency store --------------------------------------------------

def test_store_round_trip_and_same_trade_replay():
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "idem.json")
    store = RP.IdempotencyStore(path)
    rec, created = store.record_send(
        "k1", signature=SIG, input_mint="A", output_mint="B",
        amount=100, decision_id="dec-1")
    assert created is True
    assert rec["attempts"] == 0
    rec2, created2 = store.record_send(
        "k1", signature=SIG, input_mint="A", output_mint="B",
        amount=100, decision_id="dec-1")
    assert created2 is False
    assert rec2["signature"] == SIG
    # The record survives a reload: the retry guarantee is
    # durable, not in memory only.
    store2 = RP.IdempotencyStore(path)
    assert store2.lookup("k1")["signature"] == SIG
    assert store2.lookup("missing") is None
    out = store2.record_outcome("k1", "unlanded", signature=SIG)
    assert out["last_verdict"] == "unlanded"
    assert RP.IdempotencyStore(path).lookup("k1")[
        "last_verdict"] == "unlanded"


def test_store_refuses_key_reuse_for_a_different_trade():
    store = _store()
    store.record_send("k1", signature=SIG, input_mint="A",
                      output_mint="B", amount=100)
    try:
        store.record_send("k1", signature="other", input_mint="A",
                          output_mint="B", amount=200)
        raise AssertionError("expected key reuse refusal")
    except ValueError as exc:
        assert "different trade" in str(exc)


def test_store_attempt_without_a_send_refuses():
    store = _store()
    try:
        store.record_attempt("never-recorded")
        raise AssertionError("expected KeyError")
    except KeyError:
        pass


def test_store_corrupt_file_refuses_loudly():
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "idem.json")
    with open(path, "w") as fh:
        fh.write("{not json")
    try:
        RP.IdempotencyStore(path)
        raise AssertionError("expected corrupt store refusal")
    except ValueError as exc:
        assert "unreadable" in str(exc)


def test_store_journal_is_valid_json():
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "idem.json")
    store = RP.IdempotencyStore(path)
    store.record_send("k1", signature=SIG, input_mint="A",
                      output_mint="B", amount=100)
    with open(path) as fh:
        payload = json.load(fh)
    assert payload["version"] == 1
    assert payload["records"]["k1"]["amount"] == 100
