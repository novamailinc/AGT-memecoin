#!/usr/bin/env python3
"""Wallet-history read path (Phase 3 Wave 2 Batch 11, item 3;
gap report section 4(d)(6)).

One function — ``wallet_history(mint)`` — reads the wallet
memory the write side already keeps and returns it in one
record::

    {"mint", "deployer", "deployer_source",
     "deployer_launches_24h", "deployer_launches_total",
     "deployer_is_factory", "registry", "cluster",
     "early_buyer_concentration", "evidence", "unknown",
     "version"}

Sources (read-only, local files only, no network, no polling):

  * deployer identity: the explicit ``deployer`` argument, else
    a best-effort scan of the deployer tracker's retained
    launches (``<home>/launch_scanner/deployer_tracker.json``)
    for a launch whose mint matches. The tracker keeps only the
    last 500 launches per deployer, so a mint that rolled off
    reads as "not found", never as "never launched".
  * deployer launches: the tracker's ``launch_ts_log`` (trailing
    24h count) and ``total_launches`` for the resolved deployer.
  * deployer lifetime record: ``deployer_registry.read()`` over
    ``<home>/launch_scanner/deployer_history.json`` (the
    deployers.py registry: launches_seen / hits_2x / rugs /
    dead).
  * funding cluster: the union-find funder registry at
    ``<home>/funding_clusters.json`` (the funding_clusters.py
    registry: ``wallet_cluster`` + ``clusters``), read directly
    from the file — deliberately NOT via the funding_clusters
    module global, whose REGISTRY_PATH is fixed at import time
    and which the bare/package dual import can split into two
    module objects. The ``members_sample`` list is dropped
    from the returned record to keep it lean.

Early-buyer concentration is ALWAYS unknown in this batch: no
per-mint early-buyer store exists anywhere in the tree
(holder_tracker / dossiers keep no per-mint early-buyer
concentration), so it is reported as insufficient evidence,
never as a pass or a fail. A later batch that builds such a
store can fill the field in without changing this shape.

``evidence`` is "observed" when the deployer resolved and both
the 24h launch count and the cluster answered, "partial" when
the deployer resolved and at least one source answered, and
"insufficient" when no deployer resolved or no source answered
at all. ``unknown`` names every field that did not answer.

``observation_for_fusion(history)`` translates one history
record into a fusion observation (see
daemon/intelligence/signals/fusion.py). The observation is
SHADOW ONLY: outcome "flag" when any wallet fact was observed
(advisory, never a qualifying positive, never a score
contributor), outcome "unknown" when the evidence is
insufficient. Verification is "unverified" by construction —
the facts are recorded history, not chain-verified at
observation time — so even a later promotion to pass/fail
evidence cannot qualify on this record until a batch
explicitly re-grades it. The observation never changes an
entry decision.

Pure local reads. Every public function never raises.
Paper only. Nothing here touches real money, keys, or wallets.
"""

import json
import os
import time

try:
    import deployer_registry as _deployer_registry
except Exception:  # pragma: no cover
    try:
        from daemon.launch_scanner import deployer_registry as \
            _deployer_registry
    except Exception:
        _deployer_registry = None  # type: ignore

VERSION = 1
WINDOW_24H_S = 86400.0
TRACKER_REL = os.path.join("launch_scanner",
                           "deployer_tracker.json")
REGISTRY_REL = os.path.join("launch_scanner",
                            "deployer_history.json")
FUNDING_REL = "funding_clusters.json"


def _home(home=None):
    if home:
        return str(home)
    return os.environ.get("FOREX_AGENT_HOME") or os.path.expanduser(
        "~/.forex-agent")


def _num(v):
    try:
        if v is None or isinstance(v, bool):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _load_json(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _tracker_state(tracker_path):
    """The deployer-tracker state dict, or None. Read-only."""
    return _load_json(tracker_path)


def _resolve_deployer(mint, tracker_path):
    """(deployer, tracker_entry) for a mint from the tracker's
    retained launches, or (None, None). Best-effort only: the
    tracker keeps the last 500 launches per deployer."""
    try:
        state = _tracker_state(tracker_path)
        if not state:
            return None, None
        deployers = state.get("deployers") or {}
        if not isinstance(deployers, dict):
            return None, None
        for deployer, entry in deployers.items():
            if not isinstance(entry, dict):
                continue
            for launch in entry.get("launches") or []:
                if isinstance(launch, dict) \
                        and launch.get("mint") == mint:
                    return deployer, entry
        return None, None
    except Exception:
        return None, None


def _launches_24h(entry, now):
    """Trailing-24h launch count from the tracker entry, or None
    when the entry carries no usable timestamps."""
    try:
        log = entry.get("launch_ts_log")
        stamps = None
        if isinstance(log, list) and log:
            stamps = [_num(t) for t in log]
            stamps = [t for t in stamps if t is not None]
        if not stamps:
            launches = entry.get("launches") or []
            stamps = [_num(l.get("ts")) for l in launches
                      if isinstance(l, dict)]
            stamps = [t for t in stamps if t is not None]
        if not stamps:
            return None
        cutoff = now - WINDOW_24H_S
        return sum(1 for t in stamps if t >= cutoff)
    except Exception:
        return None


def _registry_entry(deployer, registry_path):
    """Lifetime deployer counters from the deployer registry,
    or None when the file/entry is absent or unreadable."""
    try:
        if _deployer_registry is None:
            return None
        reg = _deployer_registry.read(registry_path)
        if not isinstance(reg, dict):
            return None
        entry = reg.get(deployer)
        if not isinstance(entry, dict):
            return None
        return {"launches_seen": entry.get("launches_seen"),
                "hits_2x": entry.get("hits_2x"),
                "rugs": entry.get("rugs"),
                "dead": entry.get("dead")}
    except Exception:
        return None


def _cluster(deployer, funding_registry_path):
    """Funding-cluster info for a deployer, or None.

    Reads the registry file directly (same shape
    funding_clusters.cluster_of() reads: ``wallet_cluster`` +
    ``clusters``). The members_sample list is dropped: cluster
    id + size + funder is the observation, not the member list.
    Never raises."""
    try:
        reg = _load_json(funding_registry_path)
        if not isinstance(reg, dict):
            return None
        wallet = str(deployer or "").strip()
        if not wallet:
            return None
        cid = (reg.get("wallet_cluster") or {}).get(wallet)
        if not cid:
            return None
        c = (reg.get("clusters") or {}).get(cid) or {}
        members = c.get("members") or []
        return {"cluster_id": cid,
                "size": int(c.get("size") or len(members)),
                "funder": c.get("funder")}
    except Exception:
        return None


def wallet_history(mint, deployer=None, home=None, now=None,
                   registry_path=None, tracker_path=None,
                   funding_registry_path=None):
    """Read the wallet memory for one mint.

    ``deployer`` is the token deployer when the caller already
    knows it; otherwise it is resolved from the tracker's
    retained launches. ``home`` is the agent home (default
    FOREX_AGENT_HOME); ``registry_path`` / ``tracker_path`` /
    ``funding_registry_path`` override the three file paths
    (tests). Never raises: any unreadable source reads as
    unknown, never as a pass or a fail."""
    try:
        now = time.time() if now is None else float(now)
    except Exception:
        now = time.time()
    mint = str(mint or "")
    home = _home(home)
    registry_path = registry_path or os.path.join(
        home, REGISTRY_REL)
    tracker_path = tracker_path or os.path.join(
        home, TRACKER_REL)
    funding_registry_path = funding_registry_path or os.path.join(
        home, FUNDING_REL)
    unknown = []
    source = None
    entry = None
    deployer = str(deployer or "").strip() or None
    if deployer:
        source = "explicit"
        state = _tracker_state(tracker_path)
        if isinstance(state, dict):
            deployers = state.get("deployers") or {}
            if isinstance(deployers, dict):
                got = deployers.get(deployer)
                entry = got if isinstance(got, dict) else None
    else:
        deployer, entry = _resolve_deployer(mint, tracker_path)
        if deployer:
            source = "tracker"
    launches_24h = None
    launches_total = None
    is_factory = None
    if entry is not None:
        launches_24h = _launches_24h(entry, now)
        total = _num(entry.get("total_launches"))
        launches_total = int(total) if total is not None else None
        factory = entry.get("is_factory")
        is_factory = bool(factory) if isinstance(factory, bool) \
            else None
    registry = None
    cluster = None
    if deployer:
        registry = _registry_entry(deployer, registry_path)
        cluster = _cluster(deployer, funding_registry_path)
    if deployer is None:
        unknown.append("deployer")
    if launches_24h is None:
        unknown.append("deployer_launches_24h")
    if registry is None:
        unknown.append("registry")
    if cluster is None:
        unknown.append("cluster")
    # No per-mint early-buyer store exists in this tree: always
    # unknown, never a pass or a fail.
    unknown.append("early_buyer_concentration")
    if deployer is None:
        evidence = "insufficient"
    elif launches_24h is not None and cluster is not None:
        evidence = "observed"
    elif launches_24h is not None or registry is not None \
            or cluster is not None:
        evidence = "partial"
    else:
        evidence = "insufficient"
    return {"mint": mint,
            "deployer": deployer,
            "deployer_source": source,
            "deployer_launches_24h": launches_24h,
            "deployer_launches_total": launches_total,
            "deployer_is_factory": is_factory,
            "registry": registry,
            "cluster": cluster,
            "early_buyer_concentration": None,
            "evidence": evidence,
            "unknown": unknown,
            "version": VERSION}


def observation_for_fusion(history, now=None):
    """Translate one wallet_history() record into a fusion
    observation dict (fusion input schema).

    Outcome "flag" when any wallet fact was observed (advisory
    only: flags never score, never count as an independent
    positive, never qualify), outcome "unknown" when the
    evidence is insufficient. Verification is "unverified" —
    recorded history, not chain-verified at observation time —
    so the observation cannot qualify a token even if a later
    batch re-grades its outcome. Never raises."""
    try:
        hist = history if isinstance(history, dict) else {}
        evidence = hist.get("evidence") or "insufficient"
        cluster = hist.get("cluster") or {}
        registry = hist.get("registry") or {}
        ev = {"deployer": hist.get("deployer"),
              "deployer_source": hist.get("deployer_source"),
              "deployer_launches_24h":
                  hist.get("deployer_launches_24h"),
              "deployer_launches_total":
                  hist.get("deployer_launches_total"),
              "deployer_is_factory":
                  hist.get("deployer_is_factory"),
              "cluster_id": cluster.get("cluster_id"),
              "cluster_size": cluster.get("size"),
              "cluster_funder": cluster.get("funder"),
              "registry": dict(registry) if registry else None,
              "evidence": evidence,
              "unknown": list(hist.get("unknown") or [])}
        if evidence == "insufficient":
            return {"name": "wallet_history",
                    "outcome": "unknown",
                    "hard_veto": False,
                    "security_hard_fail": False,
                    "contradictory": False,
                    "weight": 1.0,
                    "reliability": 1.0,
                    "freshness_s": 0.0,
                    "provider": "wallet_memory",
                    "stage": "confirmed",
                    "verification": "unverified",
                    "evidence": ev,
                    "detail": "no wallet history on record "
                              "(insufficient evidence)"}
        return {"name": "wallet_history",
                "outcome": "flag",
                "hard_veto": False,
                "security_hard_fail": False,
                "contradictory": False,
                "weight": 1.0,
                "reliability": 1.0,
                "freshness_s": 0.0,
                "provider": "wallet_memory",
                "stage": "confirmed",
                "verification": "unverified",
                "evidence": ev,
                "detail": "wallet history observed (%s): deployer "
                          "launches_24h=%s, cluster=%s"
                          % (evidence,
                             hist.get("deployer_launches_24h"),
                             cluster.get("cluster_id"))}
    except Exception:
        return {"name": "wallet_history",
                "outcome": "unknown",
                "hard_veto": False,
                "security_hard_fail": False,
                "contradictory": False,
                "weight": 1.0,
                "reliability": 1.0,
                "freshness_s": 0.0,
                "provider": "wallet_memory",
                "stage": "confirmed",
                "verification": "unverified",
                "evidence": {"evidence": "insufficient",
                             "unknown": ["wallet_history"]},
                "detail": "wallet history observation failed "
                          "(insufficient evidence)"}
