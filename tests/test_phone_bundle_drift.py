#!/usr/bin/env python3
"""Drift test for tools/phone-test (Batch 6, N8).

DECISION (documented, do not silently reverse): tools/phone-test is
a FROZEN, UNQUALIFIED live-wallet (Termux) bundle, maintained outside
this repo. tools/github-deploy/push_repo.py refuses to sync it and
tests/test_push_guard_phone_bundle.py pins the copy untouched (it
still carries older execution code on purpose). Deleting the snapshot
or regenerating it from the canonical tree at packaging time would
break that freeze and the Batch 3 seam, so neither is done here.
Instead this test makes the drift VISIBLE and pins what must never
drift silently:

- every mirrored copy that states a canonical Solana program ID or
  mint must still state the CURRENT canonical value (a wrong or
  stale program ID in a live-wallet bundle is the exact failure
  mode Phase 2 (d)/(e) already had once);
- the wrong Token-2022 ID appears in no phone-test file, and the
  USDC mint is never labelled WSOL there;
- the packaging guard still refuses the bundle (the freeze is
  enforced, not just documented).

Plain drift (any other line differing between the canonical tree
and the frozen copy) is REPORTED, not failed: the copy is a snapshot
of an older tree by design, so whole-file equality is expected to
fail. The report lists every mirrored file that differs so a
reviewer can see the drift instead of discovering it by accident.
A future batch that qualifies the phone bundle should regenerate it
from the canonical tree, delete this test's drift report, and let
the guard test go with it — that is a deliberate, reviewed change,
not a quiet edit.

Plain script — run directly with the venv python, not pytest.
"""
import importlib.util
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PHONE = os.path.join(REPO, "tools", "phone-test")
sys.path.insert(0, REPO)

FAILS = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name
          + (" | " + str(detail) if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


from daemon import solana_ids as S

WRONG_T2022 = "TokenzQdBNbLQZWM1GjTbvYDbPknHBzqALDFpHHFmDWd"

# -- mirrored copies must state the current canonical values ------
# (text scan only: importing the frozen bundle would execute older
# live-wallet code and risk dual-import hazards.)
MIRRORED_VALUES = [
    ("daemon/launch_scanner/reserves.py",
     [S.TOKEN_PROGRAM_ID, S.TOKEN2022_PROGRAM_ID, S.WSOL_MINT]),
    ("daemon/launch_scanner/funding_clusters.py",
     [S.TOKEN_PROGRAM_ID, S.TOKEN2022_PROGRAM_ID]),
    ("daemon/launch_scanner/instant_safety.py",
     [S.TOKEN_PROGRAM_ID, S.TOKEN2022_PROGRAM_ID]),
    ("broker/memecoin/execution/tx.py",
     [S.TOKEN_PROGRAM_ID, S.TOKEN2022_PROGRAM_ID]),
]
for rel, values in MIRRORED_VALUES:
    path = os.path.join(PHONE, rel)
    if not os.path.isfile(path):
        check("phone-test %s is present" % rel, False, "file missing")
        continue
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    for value in values:
        check("phone-test %s still states canonical %s"
              % (rel, value[:12] + "..."),
              value in text)

# -- the wrong values must be gone from the whole bundle -----------
wrong_hits = []
wsol_usdc_hits = []
for root, dirs, files in os.walk(PHONE):
    dirs[:] = [d for d in dirs if d != "__pycache__"]
    for fn in files:
        if not fn.endswith(".py"):
            continue
        path = os.path.join(root, fn)
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        if WRONG_T2022 in text:
            wrong_hits.append(os.path.relpath(path, REPO))
        if 'WSOL = "%s"' % S.USDC_MINT in text \
                or "WSOL = '%s'" % S.USDC_MINT in text:
            wsol_usdc_hits.append(os.path.relpath(path, REPO))
check("phone-test: wrong Token-2022 ID appears in no file",
      not wrong_hits, ", ".join(wrong_hits))
check("phone-test: USDC mint is never labelled WSOL_MINT",
      not wsol_usdc_hits, ", ".join(wsol_usdc_hits))

# -- the freeze is still enforced by the packaging guard -----------
spec = importlib.util.spec_from_file_location(
    "push_repo", os.path.join(REPO, "tools", "github-deploy",
                             "push_repo.py"))
pr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr)
check("phone-test: packaging guard still refuses the bundle",
      pr.guard_extras(["/x/phone-test/bundle:tools/phone-test"], {})
      is not None)
_d, _c, _k = pr.guard_mirror(
    ["tools/phone-test/a.py", "tools/other/b.py"],
    ["tools/phone-test/z.py", "tools/n.py"], {})
check("phone-test: mirror guard still preserves remote phone-test "
      "paths", _k == 1 and _d == ["tools/other/b.py"])

# -- drift report (informational: the freeze is deliberate) --------
mirrored = []
differing = []
for root, dirs, files in os.walk(PHONE):
    dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
    for fn in files:
        if not fn.endswith(".py"):
            continue
        phone_path = os.path.join(root, fn)
        rel = os.path.relpath(phone_path, PHONE)
        canon_path = os.path.join(REPO, rel)
        if not os.path.isfile(canon_path):
            continue
        mirrored.append(rel)
        with open(phone_path, "rb") as fh:
            phone_bytes = fh.read()
        with open(canon_path, "rb") as fh:
            canon_bytes = fh.read()
        if phone_bytes != canon_bytes:
            differing.append(rel)
print("INFO phone-test drift: %d mirrored .py files, %d identical, "
      "%d differing (frozen snapshot of an older tree; expected)"
      % (len(mirrored), len(mirrored) - len(differing),
         len(differing)))
for rel in sorted(differing)[:25]:
    print("  drift: %s" % rel)
if len(differing) > 25:
    print("  drift: ... and %d more" % (len(differing) - 25))
check("phone-test: drift report ran (mirrored files found)",
      len(mirrored) > 0)

print("\n%d failures" % len(FAILS))
if FAILS:
    print("FAILED: %s" % FAILS)
    sys.exit(1)
print("ALL PASS")
