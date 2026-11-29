"""Manifest validity for the Wave 2 Batch 7 deployment descriptor
(Phase 2 item (n)).

The manifest must describe the real deployment, not the paper only
skeleton: Batch 1 intelligence daemon on the supervisor roster with
its scheduler health check job, Batch 2 fusion shadow entry and N5
intelligence entry block, Batch 3 live execution seam in dry run
only with live_select.py removed, Batch 4 wired 10 dollar demo
starting balance, Batch 5 V2 and liquidity decoder fixtures plus the
single pacer parsed events path, Batch 6 portability and hygiene
fixes. mainnet_enabled stays false and mode stays paper until
section 22 qualification is met.

Checks:
  * valid JSON, mainnet_enabled false, mode paper;
  * every component listed in components_started_by_start_sh names
    a file that exists in the tree;
  * description, components and notes name the Batch 1 to 6 items;
  * no stale claim survives: nothing that is not done (2 hour on
    phone soak, phone reboot check, live benchmarks, Stage A
    validation) is claimed done, and live_select.py is not listed
    as part of the deployment (its only allowed mention is the
    Batch 3 note recording its removal).
"""

import json
import os
import re

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(REPO, "deploy", "agt", "manifest.json")


def _load():
    with open(MANIFEST) as fh:
        return json.load(fh)


def _text(manifest):
    with open(MANIFEST) as fh:
        return fh.read()


def test_manifest_valid_json_paper_only():
    manifest = _load()
    assert manifest["mode"] == "paper"
    assert manifest["mainnet_enabled"] is False


def test_manifest_components_exist_in_tree():
    manifest = _load()
    components = manifest["components_started_by_start_sh"]
    assert components, "components_started_by_start_sh must not be empty"
    for entry in components:
        paths = re.findall(r"[A-Za-z0-9_./-]+\.py", entry)
        if "scripts/supervisor" in entry:
            paths.append("scripts/supervisor")
        assert paths, "component names no file: %r" % entry
        for path in paths:
            assert os.path.exists(os.path.join(REPO, path)), (
                "manifest component names a missing file: %s (in %r)"
                % (path, entry))


def test_manifest_names_batch1_intelligence_daemon_and_job():
    manifest = _load()
    blob = "\n".join(manifest["components_started_by_start_sh"])
    blob += "\n" + manifest["description"]
    blob += "\n" + "\n".join(manifest["agt_notes"])
    assert "daemon/intelligence/__main__.py" in blob
    assert "intelligence-health-check" in blob
    assert "scripts/supervisor" in blob
    assert "intelligence/events.db" in blob


def test_manifest_names_batch2_fusion_shadow_and_n5():
    manifest = _load()
    blob = manifest["description"] + "\n" + "\n".join(manifest["agt_notes"])
    assert "fusion_shadow.db" in blob
    assert "ShadowFusionRunner" in blob
    assert "N5" in blob
    assert "intelligence_usable" in blob


def test_manifest_names_batch3_seam_dry_run_only():
    manifest = _load()
    blob = manifest["description"] + "\n" + "\n".join(manifest["agt_notes"])
    assert "execution_seam.py" in blob
    assert "dry run only" in blob
    assert "live activation always refused" in blob or \
        "live activation" in blob


def test_manifest_names_batch4_demo_balance():
    manifest = _load()
    blob = manifest["description"] + "\n" + "\n".join(manifest["agt_notes"])
    assert "demo_starting_balance_usd" in blob
    assert "10 dollar" in blob


def test_manifest_names_batch5_v2_liquidity_pacer():
    manifest = _load()
    blob = manifest["description"] + "\n" + "\n".join(manifest["agt_notes"])
    assert "V2" in blob
    assert "token_liquidity_add" in blob
    assert "token_liquidity_remove" in blob
    assert "pacer" in blob


def test_manifest_names_batch6_portability_hygiene():
    manifest = _load()
    blob = manifest["description"] + "\n" + "\n".join(manifest["agt_notes"])
    assert "portability" in blob.lower()
    assert "solana_ids" in blob


def test_manifest_no_stale_live_select_claim():
    manifest = _load()
    assert "live_select" not in manifest["description"]
    assert not any("live_select" in c
                   for c in manifest["components_started_by_start_sh"])
    for note in manifest["agt_notes"]:
        if "live_select" in note:
            assert "removed" in note, (
                "live_select.py may only be mentioned as removed: %r"
                % note)


def test_manifest_no_undone_work_claimed_done():
    text = _text(_load()).lower()
    for phrase in ("soak passed", "soak complete", "soak done",
                   "benchmarks measured", "benchmarks complete",
                   "stage a complete", "stage a validated",
                   "stage a passed", "stage a done"):
        assert phrase not in text, \
            "manifest claims undone work done: %r" % phrase
    manifest = _load()
    notes = "\n".join(manifest["agt_notes"]).lower()
    for item in ("2 hour", "soak", "reboot", "benchmarks", "stage a"):
        assert item in notes, (
            "manifest must still name %r as remaining work" % item)
