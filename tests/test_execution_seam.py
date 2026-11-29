"""Tests for the one explicit live execution integration seam
(Phase 3 Wave 2, item (o)): daemon/launch_scanner/execution_seam.py.

Offline/inert: stub key provider / RPC / Jupiter, temp home, no
network, no key material. The seam must plan in dry run mode only,
never touch the network or the signing path, refuse live activation
loudly, and fail closed on every gate (kill switch, N5 intelligence
block, risk engine, unconfigured amounts). Also pins the Batch 3
decision: live_select.py is deleted, with no stale imports.
"""
import ast
import json
import math
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from broker.memecoin.execution import mainnet_executor as M
from daemon.launch_scanner import execution_seam as S
from daemon.launch_scanner.execution_seam import DryRunSeam, SeamRefused

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
MINT = "MintX111111111111111111111111111111111111111111"


def _decision(**over):
    d = {"decision_id": "dec-1", "mint": MINT, "lane": "grad",
         "decision": "QUALIFIED", "reason": "qualified:2_positives",
         "score": 3.5}
    d.update(over)
    return d


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        p = mock.patch.dict(os.environ, {"FOREX_AGENT_HOME": self.home})
        p.start()
        self.addCleanup(p.stop)
        self.calls = []
        calls = self.calls

        class Signer:
            def __init__(s, *a, **k):
                calls.append("signer_init")

            def pubkey_str(s):
                return "INERT"

            def keypair(s):
                raise AssertionError("signing boundary reached")

        class Prov:
            def get_key(s, *a):
                raise AssertionError("key read")

        class Jup:
            def get_quote(s, *a, **k):
                calls.append("quote")
                raise AssertionError("network boundary reached")

        class Rpc:
            def get_health(s):
                calls.append("rpc_health")
                return "ok"

            def get_slot(s):
                calls.append("rpc_slot")
                return 1

        for target, val in ((M.signer_mod, "DevnetSigner"),):
            p = mock.patch.object(target, val, Signer)
            p.start()
            self.addCleanup(p.stop)
        self.ex = M.MainnetExecutor(key_provider=Prov(), rpc=Rpc(),
                                    jupiter=Jup())
        self.calls.clear()

    def _seam(self, **over):
        kw = dict(killswitch_gate=lambda lane: True,
                  intelligence_refusal=lambda: None,
                  entry_refusal=lambda lane: None,
                  trade_size_fn=lambda: 1.0,
                  impact_cap_fn=lambda: 2.0)
        kw.update(over)
        return DryRunSeam(self.ex, home=self.home, **kw)

    def _journal(self, seam=None):
        path = (seam._journal_path if seam is not None else
                os.path.join(self.home, "execution_seam",
                             "seam_journal.jsonl"))
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]


class TestDryRunPlan(Base):
    def test_plan_is_complete(self):
        seam = self._seam()
        res = seam.plan(_decision(), sol_price_usd=100.0)
        self.assertEqual(res["outcome"], "planned")
        self.assertEqual(res["mode"], "dry_run")
        self.assertFalse(res["executed"])
        self.assertIsNone(res["refusal"])
        plan = res["plan"]
        self.assertEqual(plan["mode"], "dry_run")
        self.assertFalse(plan["executed"])
        self.assertIsNone(plan["signature"])
        self.assertEqual(plan["mint"], MINT)
        self.assertEqual(plan["decision_id"], "dec-1")
        self.assertEqual(plan["lane"], "execution_seam")
        self.assertEqual(plan["side"], "buy")
        self.assertEqual(plan["output_mint"], MINT)
        self.assertEqual(plan["notional_usd"], 1.0)
        self.assertEqual(plan["notional_source"],
                         "owner_config:trade_amount_usd")
        self.assertEqual(plan["price_impact_cap_pct"], 2.0)
        self.assertEqual(plan["price_impact_cap_source"],
                         "owner_config:max_price_impact_pct")
        self.assertEqual(plan["amount_lamports"], 10_000_000)
        self.assertEqual(plan["amount_lamports_source"],
                         "caller_supplied_sol_price_usd")
        self.assertEqual(plan["would_call"]["method"], "execute_swap")
        self.assertEqual(plan["would_call"]["args"]["amount"],
                         10_000_000)
        self.assertEqual(plan["would_call"]["args"]["slippage_bps"],
                         100)
        self.assertEqual(plan["executor"]["dry_run"], True)
        self.assertIsNone(plan["executor"]["wallet_pubkey"])
        self.assertEqual([g["gate"] for g in res["gates"]],
                         ["fusion_decision", "killswitch",
                          "intelligence_usable", "risk_engine",
                          "trade_amount_configured",
                          "impact_cap_configured", "sol_price_valid"])
        self.assertTrue(all(g["passed"] for g in res["gates"]))
        entries = self._journal(seam)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["outcome"], "planned")
        self.assertEqual(entries[0]["plan"]["decision_id"], "dec-1")

    def test_plan_without_sol_price_defers_conversion(self):
        seam = self._seam()
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "planned")
        self.assertIsNone(res["plan"]["amount_lamports"])
        self.assertIn("deferred",
                      res["plan"]["amount_lamports_source"])
        self.assertEqual(
            res["plan"]["would_call"]["args"]["amount"],
            "deferred_until_send_time")

    def test_plan_never_touches_network_or_signing(self):
        seam = self._seam()
        res = seam.plan(_decision(), sol_price_usd=200.0)
        self.assertEqual(res["outcome"], "planned")
        self.assertEqual(self.calls, [])
        self.assertTrue(self.ex.dry_run)
        self.assertIsNone(self.ex.wallet_pubkey)

    def test_slippage_from_owner_config(self):
        with open(os.path.join(self.home, "owner_config.json"),
                  "w") as fh:
            json.dump({"slippage_bps": 50}, fh)
        seam = self._seam()
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "planned")
        self.assertEqual(res["plan"]["slippage_bps"], 50)
        self.assertEqual(res["plan"]["slippage_source"],
                         "owner_config:slippage_bps")


class TestRefusals(Base):
    def test_armed_executor_refused_at_construction(self):
        self.ex._dry_run = False
        with self.assertRaises(SeamRefused):
            DryRunSeam(self.ex, home=self.home)
        with self.assertRaises(SeamRefused):
            DryRunSeam(object(), home=self.home)

    def test_live_activation_always_refuses(self):
        with self.assertRaises(SeamRefused) as ctx:
            S.request_live_activation()
        self.assertIn("section 22", str(ctx.exception))
        seam = self._seam()
        with self.assertRaises(SeamRefused):
            seam.request_live_activation("canary when ready")

    def test_killswitch_blocks(self):
        seam = self._seam(killswitch_gate=lambda lane: False)
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "refused")
        self.assertIsNone(res["plan"])
        self.assertIn("kill switch", res["refusal"])
        self.assertEqual(self.calls, [])
        entries = self._journal(seam)
        self.assertEqual(entries[0]["outcome"], "refused")

    def test_killswitch_error_fails_closed(self):
        def _boom(lane):
            raise RuntimeError("state unreadable")
        seam = self._seam(killswitch_gate=_boom)
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "refused")
        self.assertIn("kill switch", res["refusal"])

    def test_intelligence_refusal_blocks(self):
        why = ("intelligence not usable (stale_status); entries "
               "blocked fail closed")
        seam = self._seam(intelligence_refusal=lambda: why)
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "refused")
        self.assertEqual(res["refusal"], why)
        self.assertEqual(self.calls, [])

    def test_intelligence_error_fails_closed(self):
        def _boom():
            raise RuntimeError("runtime down")
        seam = self._seam(intelligence_refusal=_boom)
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "refused")
        self.assertIn("intelligence", res["refusal"])

    def test_risk_engine_refusal_blocks(self):
        why = ("mandatory entry guard: shared paper account not "
               "enabled; entries blocked")
        seam = self._seam(entry_refusal=lambda lane: why)
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "refused")
        self.assertEqual(res["refusal"], why)

    def test_non_qualified_decisions_refuse(self):
        seam = self._seam()
        for verdict in ("BLOCK", "SKIP", "REVIEW", "WATCH"):
            res = seam.plan(_decision(decision=verdict))
            self.assertEqual(res["outcome"], "refused", verdict)
            self.assertIn(verdict, res["refusal"])
            self.assertIsNone(res["plan"])
        self.assertEqual(self.calls, [])

    def test_malformed_decisions_refuse(self):
        seam = self._seam()
        for bad in (None, "QUALIFIED", {}, {"mint": MINT},
                    {"decision_id": "d1"},
                    _decision(mint=""), _decision(decision_id=""),
                    _decision(decision="qualified")):
            res = seam.plan(bad)
            self.assertEqual(res["outcome"], "refused", repr(bad))

    def test_unconfigured_trade_amount_refuses(self):
        seam = self._seam(trade_size_fn=lambda: None)
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "refused")
        self.assertIn("trade amount", res["refusal"])

    def test_unconfigured_impact_cap_refuses(self):
        seam = self._seam(impact_cap_fn=lambda: None)
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "refused")
        self.assertIn("impact cap", res["refusal"])

    def test_invalid_sol_price_refuses(self):
        seam = self._seam()
        for bad in (0, -5.0, float("nan"), float("inf"), "100", True):
            res = seam.plan(_decision(), sol_price_usd=bad)
            self.assertEqual(res["outcome"], "refused", repr(bad))

    def test_journal_failure_refuses(self):
        blocker = os.path.join(self.home, "blocker")
        with open(blocker, "w") as fh:
            fh.write("not a dir")
        seam = self._seam(
            journal_path=os.path.join(blocker, "seam_journal.jsonl"))
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "refused")
        self.assertIn("journal", res["refusal"])


class TestRealWiring(Base):
    def test_real_fusion_record_routes(self):
        from daemon.intelligence.signals.fusion import FusionEngine
        signals = [
            {"name": "grad_select_filters", "outcome": "pass",
             "stage": "confirmed", "verification": "verified",
             "freshness_s": 10},
            {"name": "conviction", "outcome": "pass",
             "stage": "confirmed", "verification": "verified",
             "freshness_s": 10},
        ]
        record = FusionEngine().fuse(MINT, lane="grad",
                                     signals=signals)
        self.assertEqual(record["decision"], "QUALIFIED")
        seam = self._seam()
        res = seam.plan(record, sol_price_usd=150.0)
        self.assertEqual(res["outcome"], "planned")
        self.assertEqual(res["decision_id"], record["decision_id"])
        self.assertEqual(res["plan"]["fusion_lane"], "grad")

    def test_real_defaults_refuse_without_usable_intelligence(self):
        # No gates injected: the real kill switch, the real N5
        # intelligence block, and the real risk guard run. With no
        # streams configured the N5 block refuses (fail closed),
        # which is the production behavior on this host.
        seam = DryRunSeam(self.ex, home=self.home)
        res = seam.plan(_decision())
        self.assertEqual(res["outcome"], "refused")
        self.assertTrue(
            "intelligence" in res["refusal"]
            or "kill switch" in res["refusal"]
            or "mandatory entry guard" in res["refusal"],
            res["refusal"])
        self.assertEqual(self.calls, [])


class TestStructural(unittest.TestCase):
    def test_seam_never_calls_the_send_path(self):
        path = os.path.join(ROOT, "daemon", "launch_scanner",
                            "execution_seam.py")
        src = open(path, encoding="utf-8").read()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = ""
                if isinstance(func, ast.Attribute):
                    name = func.attr
                elif isinstance(func, ast.Name):
                    name = func.id
                self.assertNotIn(
                    name,
                    ("execute_swap", "send_transaction",
                     "send_bundle"),
                    "seam calls the send path: %s" % name)
            if isinstance(node, ast.Attribute):
                self.assertNotEqual(
                    node.attr, "arm_live",
                    "seam touches live arming")
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                else:
                    names = [node.module or ""]
                for name in names:
                    self.assertNotIn("signer", name)
                    self.assertNotIn("jupiter", name)
                    self.assertFalse(
                        name.endswith(".rpc") or name == "rpc",
                        "seam imports an rpc module: %s" % name)
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (isinstance(target, ast.Attribute)
                            and target.attr == "_dry_run"):
                        self.fail("seam assigns the dry run flag")
        # The send method name may appear only as a recorded string
        # literal in the would_call plan, never as code: no Call or
        # Attribute node above names it, which the walk already
        # proved.
        self.assertNotIn("arm_live", src)
        self.assertNotIn("send_transaction", src)
        self.assertNotIn("send_bundle", src)
        self.assertNotIn("DevnetSigner", src)
        self.assertNotIn("signer", src)

    def test_live_select_is_gone_with_no_stale_imports(self):
        gone = os.path.join(ROOT, "daemon", "launch_scanner",
                            "live_select.py")
        self.assertFalse(os.path.exists(gone),
                         "live_select.py still exists")
        for name in ("tests/test_live_exits.py",
                     "tests/test_live_safety.py",
                     "tests/test_live_select_gates.py",
                     "tests/test_live_select_strict_safety.py",
                     "tests/test_live_trader.py",
                     "scripts/grad-select-live-trader"):
            self.assertFalse(
                os.path.exists(os.path.join(ROOT, name)),
                "%s still exists" % name)
        stale = []
        # The seam module itself is allow listed: its docstring
        # documents the removal of the live lane module by name, so
        # a reviewer can trace the decision. Every other file must
        # be clean.
        allowed = {os.path.join(
            "daemon", "launch_scanner", "execution_seam.py")}
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames
                           if d not in ("tools", "tests", ".git",
                                        "__pycache__", ".venv")]
            for filename in filenames:
                if not filename.endswith(".py"):
                    continue
                path = os.path.join(dirpath, filename)
                rel = os.path.relpath(path, ROOT)
                if rel in allowed:
                    continue
                with open(path, encoding="utf-8",
                         errors="ignore") as fh:
                    if "live_select" in fh.read():
                        stale.append(rel)
        self.assertEqual(stale, [], "stale live_select refs: %r"
                         % stale)


if __name__ == "__main__":
    unittest.main()
