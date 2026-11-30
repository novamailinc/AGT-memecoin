"""Pytest: wallet-history read path + fusion observation
(Phase 3 Wave 2 Batch 11, item 3; gap report section 4(d)(6)).

wallet_history(mint) reads the wallet memory the write side
already keeps (funding clusters, deployer tracker, deployer
registry) and returns one record; fusion_shadow journals the
resulting observation alongside the lane decision. The
observation is shadow-only: outcome "flag" when a wallet fact
was observed, "unknown" when the evidence is insufficient, and
it never changes a fusion verdict or a lane entry decision. A
missing wallet history is insufficient evidence, never a pass
or a fail. No network; all fixtures are synthetic files in a
scratch home.
"""
import json
import os

import pytest

from daemon.intelligence.signals.decision_journal import (
    DecisionJournal)
from daemon.intelligence.signals.fusion import FusionEngine
from daemon.launch_scanner import fusion_shadow as FS
from daemon.launch_scanner import wallet_history as WH

MINT_A = "WalletA111111111111111111111111111111111111"
MINT_B = "WalletB111111111111111111111111111111111111"
MINT_UNKNOWN = "WalletU11111111111111111111111111111111111"
DEPLOYER = "Deployer1111111111111111111111111111111111"
FUNDER = "Funder1111111111111111111111111111111111111"
NOW = 1800000000.0


def _write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def _seed_home(home):
    """A scratch home with a deployer that launched MINT_A 2h
    ago (plus one launch 30h ago), a funding cluster for it,
    and a deployer-registry entry. MINT_B has no history."""
    _write(home / "launch_scanner" / "deployer_tracker.json",
           {"deployers": {
               DEPLOYER: {
                   "launches": [
                       {"mint": MINT_A, "ts": NOW - 7200.0,
                        "name": "", "symbol": "TKA",
                        "graduated": False, "became_runner": False,
                        "peak_mcap": 0},
                       {"mint": "OldMint111111111111111111111111"
                                "11111111111",
                        "ts": NOW - 108000.0, "name": "",
                        "symbol": "OLD", "graduated": False,
                        "became_runner": False, "peak_mcap": 0}],
                   "graduations": 0, "runners": 0,
                   "first_seen_ts": NOW - 108000.0,
                   "is_factory": False, "total_launches": 2,
                   "launch_ts_log": [NOW - 7200.0,
                                     NOW - 108000.0]}}})
    _write(home / "launch_scanner" / "deployer_history.json",
           {DEPLOYER: {"launches_seen": 5, "hits_2x": 2,
                       "rugs": 0, "dead": 1,
                       "first_seen": NOW - 108000.0,
                       "last_seen": NOW - 7200.0}})
    _write(home / "funding_clusters.json",
           {"version": 1, "updated_ts": NOW,
            "funders": {
                DEPLOYER: {"funder": FUNDER, "ts": NOW - 7200.0,
                           "source": "seed"},
                FUNDER: {"funder": None, "ts": NOW - 7200.0,
                         "source": "seed"}},
            "clusters": {
                FUNDER: {"funder": FUNDER,
                         "members": [DEPLOYER, FUNDER],
                         "size": 2}},
            "wallet_cluster": {DEPLOYER: FUNDER,
                               FUNDER: FUNDER}})


def _journal(home):
    return DecisionJournal(os.path.join(
        str(home), "intelligence", "fusion_shadow.db"))


def _records(home, mint):
    with _journal(home) as j:
        return j.list_by_mint(mint)


def _cand(mint, deployer=None):
    cand = {"mint": mint, "symbol": "TKN", "dex": "pumpswap",
            "pool_address": "POOL" + mint,
            "created_ts": 1000.0, "first_seen_ts": 1000.0,
            "reserve_usd": 6000.0, "fdv_usd": 69000.0}
    if deployer:
        cand["creator"] = deployer
    return cand


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    _seed_home(tmp_path)
    monkeypatch.setenv("FOREX_AGENT_HOME", str(tmp_path))
    monkeypatch.setenv("AGT_FUSION_SHADOW", "1")
    return tmp_path


def test_history_reads_tracked_deployer(seeded):
    hist = WH.wallet_history(MINT_A, home=str(seeded), now=NOW)
    assert hist["deployer"] == DEPLOYER
    assert hist["deployer_source"] == "tracker"
    assert hist["deployer_launches_24h"] == 1
    assert hist["deployer_launches_total"] == 2
    assert hist["deployer_is_factory"] is False
    assert hist["registry"] == {"launches_seen": 5, "hits_2x": 2,
                                "rugs": 0, "dead": 1}
    assert hist["cluster"] == {"cluster_id": FUNDER, "size": 2,
                               "funder": FUNDER}
    assert hist["early_buyer_concentration"] is None
    assert hist["evidence"] == "observed"
    assert "early_buyer_concentration" in hist["unknown"]


def test_history_explicit_deployer(seeded):
    hist = WH.wallet_history(MINT_B, deployer=DEPLOYER,
                             home=str(seeded), now=NOW)
    assert hist["deployer"] == DEPLOYER
    assert hist["deployer_source"] == "explicit"
    assert hist["deployer_launches_24h"] == 1
    assert hist["evidence"] == "observed"


def test_history_missing_is_insufficient_not_pass_or_fail(
        seeded):
    hist = WH.wallet_history(MINT_UNKNOWN, home=str(seeded),
                             now=NOW)
    assert hist["deployer"] is None
    assert hist["evidence"] == "insufficient"
    assert hist["early_buyer_concentration"] is None
    assert "deployer" in hist["unknown"]
    assert "early_buyer_concentration" in hist["unknown"]
    obs = WH.observation_for_fusion(hist)
    assert obs["name"] == "wallet_history"
    assert obs["outcome"] == "unknown"
    assert obs["verification"] == "unverified"


def test_history_never_raises_on_corrupt_files(tmp_path):
    bad = tmp_path / "launch_scanner"
    bad.mkdir(parents=True)
    (bad / "deployer_tracker.json").write_text("{not json")
    (bad / "deployer_history.json").write_text("{not json")
    hist = WH.wallet_history(MINT_A, home=str(tmp_path), now=NOW)
    assert hist["evidence"] == "insufficient"
    assert hist["deployer"] is None
    assert WH.observation_for_fusion(hist)["outcome"] == "unknown"
    assert WH.observation_for_fusion(None)["outcome"] == "unknown"
    assert WH.observation_for_fusion({})["outcome"] == "unknown"


def test_observation_flag_when_observed(seeded):
    hist = WH.wallet_history(MINT_A, home=str(seeded), now=NOW)
    obs = WH.observation_for_fusion(hist)
    assert obs["outcome"] == "flag"
    assert obs["verification"] == "unverified"
    assert obs["evidence"]["cluster_id"] == FUNDER
    assert obs["evidence"]["deployer_launches_24h"] == 1
    assert "members_sample" not in json.dumps(obs)


def test_wallet_observation_never_changes_fusion_verdict():
    engine = FusionEngine()
    base_signals = [
        {"name": "grad_select_filters", "outcome": "pass",
         "weight": 2.0, "reliability": 1.0, "freshness_s": 10.0,
         "stage": "confirmed", "verification": "verified"},
        {"name": "conviction", "outcome": "pass",
         "weight": 1.5, "reliability": 1.0, "freshness_s": 10.0,
         "stage": "confirmed", "verification": "verified"}]
    plain = engine.fuse(MINT_A, lane="grad",
                        signals=list(base_signals))
    assert plain["decision"] == "QUALIFIED"
    for obs_outcome in ("flag", "unknown"):
        obs = {"name": "wallet_history", "outcome": obs_outcome,
               "hard_veto": False, "security_hard_fail": False,
               "contradictory": False, "weight": 1.0,
               "reliability": 1.0, "freshness_s": 0.0,
               "provider": "wallet_memory", "stage": "confirmed",
               "verification": "unverified",
               "evidence": {"evidence": "observed"},
               "detail": "wallet history"}
        with_obs = engine.fuse(
            MINT_A, lane="grad",
            signals=list(base_signals) + [obs])
        assert with_obs["decision"] == plain["decision"]
        assert with_obs["score"] == plain["score"]
        assert any(s["name"] == "wallet_history"
                   for s in with_obs["per_signal"])


def test_shadow_journals_wallet_observation(seeded):
    rec = FS.observe_candidate(
        MINT_A, "grad", "refuse", "safety: bad mint",
        evidence=_cand(MINT_A, DEPLOYER), home=str(seeded),
        now=NOW)
    assert rec is not None
    assert rec["lane_decision"]["decision"] == "refuse"
    assert rec["lane_decision"]["reason"] == "safety: bad mint"
    names = [s["name"] for s in rec["per_signal"]]
    assert "wallet_history" in names
    assert "wallet_history" in rec["flags"]
    rows = _records(seeded, MINT_A)
    assert len(rows) == 1
    assert rows[0]["decision"] == rec["decision"]
    assert rows[0]["lane_decision"]["decision"] == "refuse"


def test_shadow_missing_history_journals_unknown(seeded):
    rec = FS.observe_candidate(
        MINT_UNKNOWN, "grad", "refuse", "safety: bad mint",
        evidence=_cand(MINT_UNKNOWN), home=str(seeded), now=NOW)
    assert rec is not None
    wallet = [s for s in rec["per_signal"]
              if s["name"] == "wallet_history"]
    assert len(wallet) == 1
    assert wallet[0]["outcome"] == "unknown"
    assert wallet[0]["verified_evidence"] is False
    assert rec["lane_decision"]["decision"] == "refuse"
    rows = _records(seeded, MINT_UNKNOWN)
    assert len(rows) == 1
