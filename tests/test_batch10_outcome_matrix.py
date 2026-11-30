"""Phase 3 Wave 2 Batch 10, section 18 items 3 and 6.

Pytest style (collected by pytest, not the script runner).

  * Outcome classification test matrix: all five section 18
    outcomes driven through the simulated RPC harness, each
    with its expected classification and its expected next
    action (retry, reconcile, or hold). The sim executor
    inject_confirm_outage() harness is extended here to
    blockhash expiry.
  * Seam retry planning: the Batch 3 seam plans a retry only
    after reconcile, never on a timeout alone, never for a
    settled or failed send, once for an unlanded send with the
    same idempotency key, and once for unknown after expiry.

No live sends, no network, no real money: quotes are canned,
the chain is the in memory simulated chain, the seam binds a
dry run executor with stub keys, and every journal and store
lives in a scratch temp dir.
"""

import json
import os
import sys
import tempfile
from contextlib import contextmanager
from unittest import mock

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
from broker.memecoin.execution import sim_executor as SE  # noqa: E402
from broker.memecoin.execution.mainnet_executor import (  # noqa: E402
    MainnetExecutor)
from broker.memecoin.execution.sim_executor import (  # noqa: E402
    BalanceBook, SimulationExecutor)
from daemon.launch_scanner import execution_seam as S  # noqa: E402
from daemon.launch_scanner.execution_seam import DryRunSeam  # noqa: E402

SOL = SE.SOL_MINT
TOK = "TokenMint1111111111111111111111111111111111"
MINT = "MintX111111111111111111111111111111111111111111"


class FakeJupiter:
    def get_quote(self, input_mint, output_mint, amount_lamports,
                  slippage_bps=100):
        return {"outAmount": "2000000", "priceImpactPct": "0.005"}


def _sim_executor(**kw):
    return SimulationExecutor(
        jupiter=FakeJupiter(), book=BalanceBook(10 ** 9), seed=7,
        **kw)


def _outage_result(landed):
    """Run one simulated swap under an injected outage and return
    (error detail, chain record). A fresh executor per case keeps
    the seeded latency draw identical across cases."""
    ex = _sim_executor()
    ex.inject_confirm_outage(landed=landed)
    try:
        ex.execute_swap(SOL, TOK, 10 ** 7)
        raise AssertionError("expected confirm_timeout for %s"
                             % landed)
    except BrokerError as exc:
        detail = exc.detail or {}
        assert detail.get("reason") == "confirm_timeout", detail
        record = ex.reconcile(detail["signature"])
        return detail, record


# -- outcome matrix (item 6) ------------------------------------------

def test_matrix_unlanded_is_unconfirmed_then_reconcile():
    detail, record = _outage_result("unlanded")
    assert record["status"] == "unlanded"
    classified = RP.classify_sim_record(record)
    assert classified["outcome"] == "unconfirmed"
    assert classified["next_action"] == "reconcile"
    assert classified["retry_allowed"] is False
    verdict, expired = RP.verdict_from_chain_status(
        record["status"])
    assert (verdict, expired) == ("unlanded", False)
    policy = RP.RetryPolicy(RP.IdempotencyStore(
        os.path.join(tempfile.mkdtemp(), "idem.json")))
    assert policy.decide(
        {"verdict": verdict, "blockhash_expired": expired},
        idempotency_key="matrix-unlanded")["retry"] is True


def test_matrix_settled_is_success_then_nothing():
    detail, record = _outage_result("settled")
    assert record["status"] == "settled"
    classified = RP.classify_sim_record(record)
    assert classified["outcome"] == "success"
    assert classified["next_action"] == "none"
    verdict, expired = RP.verdict_from_chain_status(
        record["status"])
    policy = RP.RetryPolicy()
    assert policy.decide(
        {"verdict": verdict, "blockhash_expired": expired},
        idempotency_key="matrix-settled")["retry"] is False


def test_matrix_failed_is_failed_then_nothing():
    detail, record = _outage_result("failed")
    assert record["status"] == "failed"
    classified = RP.classify_sim_record(record)
    assert classified["outcome"] == "failed"
    assert classified["next_action"] == "none"
    verdict, expired = RP.verdict_from_chain_status(
        record["status"])
    policy = RP.RetryPolicy()
    assert policy.decide(
        {"verdict": verdict, "blockhash_expired": expired},
        idempotency_key="matrix-failed")["retry"] is False


def test_matrix_expired_is_expired_then_retry():
    detail, record = _outage_result("expired")
    assert detail.get("blockhash_expired") is True
    assert record["status"] == "expired"
    classified = RP.classify_sim_record(record)
    assert classified["outcome"] == "expired"
    assert classified["next_action"] == "retry"
    assert classified["retry_allowed"] is True
    verdict, expired = RP.verdict_from_chain_status(
        record["status"])
    assert (verdict, expired) == ("unlanded", True)
    policy = RP.RetryPolicy()
    assert policy.decide(
        {"verdict": verdict, "blockhash_expired": expired},
        idempotency_key="matrix-expired")["retry"] is True


def test_matrix_uncertain_is_uncertain_then_hold():
    ex = _sim_executor()
    try:
        ex.reconcile("never-seen-signature")
        raise AssertionError("expected unknown signature refusal")
    except BrokerError as exc:
        assert exc.detail.get("reason") == "unknown_signature"
        classified = RP.classify_outcome(
            error_reason="unknown_signature")
        assert classified["outcome"] == "uncertain"
        assert classified["next_action"] == "hold"
        assert classified["retry_allowed"] is False
        policy = RP.RetryPolicy()
        assert policy.decide(
            {"verdict": "unknown", "blockhash_expired": False},
            idempotency_key="matrix-uncertain")["retry"] is False


def test_expired_outage_is_not_a_land():
    """An expired outage moves no balances: nothing happened,
    no fee paid, so the retry it permits cannot double spend."""
    ex = _sim_executor()
    before = ex.book_balance(SOL)
    ex.inject_confirm_outage(landed="expired")
    try:
        ex.execute_swap(SOL, TOK, 10 ** 7)
        raise AssertionError("expected confirm_timeout")
    except BrokerError as exc:
        assert exc.detail.get("blockhash_expired") is True
    assert ex.book_balance(SOL) == before
    assert ex.book_balance(TOK) == 0


def test_inject_outage_rejects_unknown_mode():
    ex = _sim_executor()
    try:
        ex.inject_confirm_outage(landed="maybe")
        raise AssertionError("expected mode refusal")
    except BrokerError:
        pass


# -- seam retry planning (item 3) --------------------------------------

def _seam(tmp):
    home = tmp
    from broker.memecoin.execution import mainnet_executor as M

    class Signer:
        def __init__(s, *a, **k):
            pass

        def pubkey_str(s):
            return "INERT"

        def keypair(s):
            raise AssertionError("signing boundary reached")

    class Prov:
        def get_key(s, *a):
            raise AssertionError("key read")

    class Jup:
        def get_quote(s, *a, **k):
            raise AssertionError("network boundary reached")

    class Rpc:
        def get_health(s):
            return "ok"

        def get_slot(s):
            return 1

    with mock.patch.object(M.signer_mod, "DevnetSigner", Signer):
        ex = MainnetExecutor(key_provider=Prov(), rpc=Rpc(),
                             jupiter=Jup())
    return DryRunSeam(
        ex, home=home,
        killswitch_gate=lambda lane: True,
        intelligence_refusal=lambda: None,
        entry_refusal=lambda lane: None,
        trade_size_fn=lambda: 1.0,
        impact_cap_fn=lambda: 2.0,
        journal_path=os.path.join(tmp, "journal.jsonl"))


@contextmanager
def _seam_ctx(tmp):
    """A seam bound to a scratch home, with FOREX_AGENT_HOME
    pointed at it for the whole test (owner config reads it)."""
    with mock.patch.dict(os.environ, {"FOREX_AGENT_HOME": tmp}):
        yield _seam(tmp)


def _planned(seam):
    decision = {"decision_id": "dec-1", "mint": MINT,
                "lane": "grad", "decision": "QUALIFIED",
                "reason": "qualified:2_positives", "score": 3.5}
    result = seam.plan(decision, sol_price_usd=100.0)
    assert result["outcome"] == "planned", result
    assert result["plan"]["idempotency_key"] == "seam:dec-1"
    return result


def test_seam_timeout_alone_never_plans_retry():
    tmp = tempfile.mkdtemp()
    with _seam_ctx(tmp) as seam:
        result = _planned(seam)
        retry = seam.plan_retry(result, None)
        assert retry["outcome"] == "refused"
        assert "timeout alone" in retry["refusal"]
        assert retry["plan"] is None
        assert retry["executed"] is False


def test_seam_settled_and_failed_never_retry():
    tmp = tempfile.mkdtemp()
    with _seam_ctx(tmp) as seam:
        result = _planned(seam)
        for verdict in ("settled", "failed"):
            retry = seam.plan_retry(result, verdict)
            assert retry["outcome"] == "refused", verdict
            assert retry["plan"] is None


def test_seam_unlanded_retries_once_with_same_key():
    tmp = tempfile.mkdtemp()
    with _seam_ctx(tmp) as seam:
        result = _planned(seam)
        retry = seam.plan_retry(result, "unlanded",
                                signature="sig-abc")
        assert retry["outcome"] == "planned", retry
        assert retry["plan"]["retry"]["idempotency_key"] == \
            "seam:dec-1"
        assert retry["plan"]["retry"]["attempt"] == 1
        assert retry["plan"]["retry"]["reconcile_verdict"] == \
            "unlanded"
        assert retry["executed"] is False
        assert retry["plan"]["executed"] is False
        # A second retry of the same send refuses: the budget is
        # one.
        again = seam.plan_retry(result, "unlanded",
                                signature="sig-abc")
        assert again["outcome"] == "refused"
        assert "budget spent" in again["refusal"]
    # The journal holds the plan, the retry plan, and the refusal.
    with open(os.path.join(tmp, "journal.jsonl")) as fh:
        entries = [json.loads(line) for line in fh if line.strip()]
    assert len(entries) == 3
    assert entries[1]["plan"]["retry"]["attempt"] == 1
    # The durable idempotency record survives: a fresh seam over
    # the same home still refuses a second retry.
    with _seam_ctx(tmp) as seam2:
        result2 = _planned(seam2)
        again2 = seam2.plan_retry(result2, "unlanded",
                                  signature="sig-abc")
        assert again2["outcome"] == "refused"


def test_seam_unknown_retries_only_after_expiry():
    tmp = tempfile.mkdtemp()
    with _seam_ctx(tmp) as seam:
        result = _planned(seam)
        hold = seam.plan_retry(result, "unknown",
                               blockhash_expired=False)
        assert hold["outcome"] == "refused"
        assert "hold" in hold["refusal"]
        retry = seam.plan_retry(result, "unknown",
                                blockhash_expired=True)
        assert retry["outcome"] == "planned"
        assert retry["plan"]["retry"]["blockhash_expired"] is True


def test_seam_retry_without_prior_plan_refuses():
    tmp = tempfile.mkdtemp()
    with _seam_ctx(tmp) as seam:
        retry = seam.plan_retry(None, "unlanded")
        assert retry["outcome"] == "refused"
        assert "no prior seam plan" in retry["refusal"]


def test_seam_retry_never_touches_signing_or_send():
    tmp = tempfile.mkdtemp()
    with _seam_ctx(tmp) as seam:
        result = _planned(seam)
        retry = seam.plan_retry(result, "unlanded")
        assert retry["outcome"] == "planned"
        assert retry["plan"]["signature"] is None
        assert "would_call" in retry["plan"]["retry"]
        assert retry["plan"]["retry"]["would_call"]["method"] == \
            "execute_swap"
