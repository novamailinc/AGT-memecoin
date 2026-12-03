"""Stage B demo tests: technical-guarantee proof plus config tests.

All tests are offline and deterministic: no network, no keys.
The paper-account debit check runs in a subprocess so its
environment (FOREX_AGENT_HOME, gate thresholds) cannot leak into
the test process.
"""
import ast
import fcntl
import json
import os
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STAGE_B = os.path.join(REPO_ROOT, "scripts", "stage_b")
CONFIG_PATH = os.path.join(STAGE_B, "stage_b_config.json")
STAGE_B_HOME = "/home/hatch/.forex-agent-stage-b"

DEMO_PATH_FILES = [
    os.path.join(REPO_ROOT, "scripts", "grad-select-trader"),
    os.path.join(REPO_ROOT, "daemon", "launch_scanner", "grad.py"),
    os.path.join(REPO_ROOT, "daemon", "launch_scanner", "grad_select.py"),
    os.path.join(REPO_ROOT, "daemon", "launch_scanner", "demo_fill.py"),
]
# Names that may be imported from mainnet_executor on the demo path:
# constants only. Anything else (notably MainnetExecutor) fails.
MAINNET_CONSTANTS = {"SOL_MINT", "DEFAULT_PRIORITY_FEE_LAMPORTS"}

GATE_ENV = {
    "PAPER_ACCOUNT_GATES_ENABLED": "1",
    "PAPER_ACCOUNT_MAX_DAILY_LOSS_USD": "3.00",
    "PAPER_ACCOUNT_MAX_DRAWDOWN_PCT": "10",
    "PAPER_ACCOUNT_MAX_EXPOSURE_PCT": "100",
    "PAPER_ACCOUNT_MAX_SIMULTANEOUS": "4",
    "PAPER_ACCOUNT_MAX_POSITIONS": "4",
    "PAPER_ACCOUNT_MAX_TOTAL_EXPOSURE_USD": "100",
    "PAPER_ACCOUNT_MAX_TOKEN_EXPOSURE_USD": "25",
    "PAPER_ACCOUNT_MAX_DATA_AGE_S": "120",
    "PAPER_ACCOUNT_MAX_PRICE_IMPACT_PCT": "5",
}


def _parse(path):
    with open(path, encoding="utf-8") as fh:
        return ast.parse(fh.read(), filename=path)


def _imports(tree):
    """Yield (module, name) for every import in the tree."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, alias.asname
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                yield node.module or "", alias.name


def test_demo_fill_uses_simulation_executor():
    tree = _parse(os.path.join(
        REPO_ROOT, "daemon", "launch_scanner", "demo_fill.py"))
    imported = list(_imports(tree))
    assert any(name == "SimulationExecutor" for _, name in imported), \
        "demo_fill must import SimulationExecutor"
    assert not any(name == "MainnetExecutor" for _, name in imported), \
        "demo_fill must never import MainnetExecutor"


def test_demo_path_mainnet_imports_are_constants_only():
    for path in DEMO_PATH_FILES:
        tree = _parse(path)
        for module, name in _imports(tree):
            assert "mainnet_executor" not in module or \
                name in MAINNET_CONSTANTS, \
                "%s imports %s from mainnet_executor (not a constant)" % (
                    path, name)
            assert name != "MainnetExecutor", \
                "%s imports MainnetExecutor" % path


def test_execution_seam_not_imported_by_lane_or_trader():
    for path in DEMO_PATH_FILES:
        tree = _parse(path)
        for module, name in _imports(tree):
            assert "execution_seam" not in module, \
                "%s imports execution_seam" % path
            assert "execution_seam" not in (name or ""), \
                "%s imports execution_seam (%s)" % (path, name)


def test_no_deployment_marker_under_stage_b_home():
    marker = os.path.join(STAGE_B_HOME, "live", "deployment.json")
    assert not os.path.exists(marker), \
        "deployment marker present at %s; arm_live could pass" % marker


def test_stage_b_config_matches_funding_decision():
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        config = json.load(fh)
    assert config["mode"] == "stage-b-demo"
    funding = config["funding_model"]
    assert funding["bankroll_usd"] == 100
    assert funding["stake_usd"] == 25
    assert funding["model"] == "lane-notional"
    gates = config["gates_section_13"]
    assert gates["daily_loss_max_usd"] == 3.00
    assert gates["max_drawdown_pct"] == 10
    assert gates["max_simultaneous_positions"] == 4
    assert gates["max_total_exposure_usd"] == 100
    assert config["verdict_rule"]["active"] is True
    assert config["verdict_rule"]["sample_closes"] == 100
    assert "QUALIFYING" in config["verdict_rule"]["rule"]
    fix = config["entry_price_fix"]
    assert fix["active"] is True
    assert fix["requote_max_age_s"] == 30
    assert fix["exclude_deviation_pct"] == 25.0
    env = config["env"]
    assert env["PAPER_ACCOUNT_GATES_ENABLED"] == "1"
    assert env["PAPER_ACCOUNT_START"] == "100"
    assert env["FOREX_AGENT_HOME"] == STAGE_B_HOME


def test_entry_price_fix_constants_match_config():
    """The Nov 28 entry-price fix: the code constants are the source
    of truth; the Stage B config documents the same numbers."""
    from daemon.launch_scanner import entry_requote as er
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        config = json.load(fh)
    fix = config["entry_price_fix"]
    assert er.ENTRY_REQUOTE_MAX_AGE_S == fix["requote_max_age_s"]
    assert er.ENTRY_PRICE_EXCLUDE_PCT == fix["exclude_deviation_pct"]
    grad_src = open(os.path.join(
        REPO_ROOT, "daemon", "launch_scanner", "grad.py"),
        encoding="utf-8").read()
    assert "_entry_requote(mint" in grad_src
    assert "is_entry_price_excluded" in grad_src
    assert "n_excluded_deviation" in grad_src


def test_paper_account_funds_25_and_refuses_125(tmp_path):
    home = str(tmp_path / "home")
    env = dict(os.environ)
    env["FOREX_AGENT_HOME"] = home
    env["PAPER_ACCOUNT_START"] = "100"
    env.update(GATE_ENV)
    probe = (
        "import sys; sys.path.insert(0, %r)\n"
        "from daemon.launch_scanner import paper_account as pa\n"
        "assert pa.start_balance() == 100.0, pa.start_balance()\n"
        "ok, why, pos = pa.try_debit('grad_select',\n"
        "    'MINTTEST1111111111111111111111111111111111',\n"
        "    25.0, 1.0, 'op-test-25')\n"
        "assert ok, why\n"
        "ok2, why2, pos2 = pa.try_debit('grad_select',\n"
        "    'MINTTEST2222222222222222222222222222222222',\n"
        "    125.0, 1.0, 'op-test-125')\n"
        "assert not ok2, 'over-stake debit was admitted'\n"
        "assert 'spendable cash' in why2, why2\n"
        "import json\n"
        "led = json.load(open(%r))\n"
        "assert led['cash'] == 75.0, led['cash']\n"
        "print('paper-account probe ok')\n"
        % (REPO_ROOT,
           os.path.join(home, "paper_account", "ledger.json"))
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe], env=env,
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "paper-account probe ok" in proc.stdout


def test_supervisor_refuses_second_instance(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    lock_path = run_dir / "supervisor.lock"
    with open(lock_path, "a+") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        env = dict(os.environ)
        env["STAGE_B_RUN_DIR"] = str(run_dir)
        env["STAGE_B_HOME"] = str(tmp_path / "home")
        proc = subprocess.run(
            [sys.executable,
             os.path.join(STAGE_B, "stage_b_demo.py")],
            env=env, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2, (proc.returncode,
                                       proc.stdout, proc.stderr)
        assert "already running" in proc.stderr


def test_child_env_enables_paper_account(tmp_path):
    """Regression: the supervisor must pass PAPER_ACCOUNT_ENABLED=1
    to the trader. entry_guard refuses every entry without it
    ("shared paper account not enabled"), so a missing key silently
    blocks all trading even with the gates on (Dec 3 2026: 3 days,
    0 trades, guard refusals in the trader log)."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    probe = (
        "import json, os, sys\n"
        "sys.path.insert(0, %r)\n"
        "import stage_b_demo\n"
        "env = stage_b_demo.Supervisor()._child_env()\n"
        "print(json.dumps({k: env.get(k) for k in %r}))\n"
        % (STAGE_B, ["PAPER_ACCOUNT_ENABLED"] + sorted(GATE_ENV)))
    env = dict(os.environ)
    env["STAGE_B_RUN_DIR"] = str(run_dir)
    env["STAGE_B_HOME"] = str(tmp_path / "home")
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    child_env = json.loads(proc.stdout.strip().splitlines()[-1])
    assert child_env["PAPER_ACCOUNT_ENABLED"] == "1"
    for key, value in GATE_ENV.items():
        assert child_env[key] == value, key
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        config = json.load(fh)
    assert config["env"]["PAPER_ACCOUNT_ENABLED"] == "1"


def test_intel_env_carries_streams(tmp_path):
    """Regression (Dec 3 2026, Path A): the supervisor must pass
    INTELLIGENCE_STREAMS to the intelligence daemon. Without it
    the daemon reports unconfigured, status.json never goes ok,
    and entry_guard refuses every entry (14 refusals Dec 3, all
    no_status). The trader itself must NOT carry the key: it never
    reads it, and the guard reads status.json, not the env."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    probe = (
        "import json, os, sys\n"
        "sys.path.insert(0, %r)\n"
        "import stage_b_demo\n"
        "sup = stage_b_demo.Supervisor()\n"
        "print(json.dumps({\n"
        "  'intel': sup._intel_env().get('INTELLIGENCE_STREAMS'),\n"
        "  'trader_has_key': 'INTELLIGENCE_STREAMS' in sup._child_env(),\n"
        "  'streams_const': stage_b_demo.INTEL_STREAMS,\n"
        "  'home': sup._intel_env().get('FOREX_AGENT_HOME')}))\n"
        % STAGE_B)
    env = dict(os.environ)
    env["STAGE_B_RUN_DIR"] = str(run_dir)
    env["STAGE_B_HOME"] = str(tmp_path / "home")
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    assert got["intel"] == got["streams_const"]
    assert got["trader_has_key"] is False
    assert got["home"] == str(tmp_path / "home")


def test_intel_streams_parse_cleanly():
    """The supervisor's stream constant must parse with zero
    errors in the intelligence runtime, as pump + raydium program
    addresses. A malformed entry would make the runtime degraded
    and the guard would keep blocking."""
    sys.path.insert(0, STAGE_B)
    import stage_b_demo
    from daemon.intelligence import runtime as intel_runtime
    streams, errors = intel_runtime.parse_streams(
        stage_b_demo.INTEL_STREAMS)
    assert errors == [], errors
    assert [s.key for s in streams] == ["pump", "raydium"]
    assert streams[0].address == (
        "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P")
    assert streams[1].address == (
        "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8")


def test_intel_config_matches_supervisor():
    sys.path.insert(0, STAGE_B)
    import stage_b_demo
    with open(CONFIG_PATH, encoding="utf-8") as fh:
        config = json.load(fh)
    section = config["intelligence_stage_b_dec_3_2026"]
    assert section["streams"] == stage_b_demo.INTEL_STREAMS
    assert section["date"] == "2026-12-03"
    assert not any("intelligence daemon" in item
                    for item in config["driver"]["not_running"])


def test_supervisor_starts_and_stops_intel(tmp_path):
    """The supervisor starts daemon.intelligence as a module child
    with the stage-b home env, and stops it on request. Popen is
    faked: no live daemon starts in the test."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    probe = (
        "import json, os, sys\n"
        "sys.path.insert(0, %r)\n"
        "import stage_b_demo as S\n"
        "calls = []\n"
        "class FakeProc:\n"
        "    def __init__(self, *a, **k):\n"
        "        self.args = a\n"
        "        self.kwargs = k\n"
        "        self.pid = 4242\n"
        "        self.terminated = False\n"
        "    def poll(self):\n"
        "        return None\n"
        "    def terminate(self):\n"
        "        self.terminated = True\n"
        "    def wait(self, timeout=None):\n"
        "        return 0\n"
        "def fake_popen(*a, **k):\n"
        "    p = FakeProc(*a, **k)\n"
        "    calls.append(p)\n"
        "    return p\n"
        "S.subprocess.Popen = fake_popen\n"
        "sup = S.Supervisor()\n"
        "sup._start_intel()\n"
        "p = calls[0]\n"
        "out = {'cmd': p.args[0], 'cwd': p.kwargs.get('cwd'),\n"
        "       'streams': p.kwargs.get('env', {}).get(\n"
        "           'INTELLIGENCE_STREAMS'),\n"
        "       'log': p.kwargs.get('stdout').name,\n"
        "       'pid': sup.intel_pid,\n"
        "       'restarts': sup.intel_restarts}\n"
        "sup._stop_intel()\n"
        "out['terminated'] = p.terminated\n"
        "out['intel_after_stop'] = sup.intel\n"
        "print(json.dumps(out))\n"
        % STAGE_B)
    env = dict(os.environ)
    env["STAGE_B_RUN_DIR"] = str(run_dir)
    env["STAGE_B_HOME"] = str(tmp_path / "home")
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    assert got["cmd"] == [sys.executable, "-m", "daemon.intelligence"]
    assert got["cwd"] == REPO_ROOT
    assert got["streams"] == (
        "pump=6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P,"
        "raydium=675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8")
    assert got["log"].endswith("intelligence.log")
    assert got["pid"] == 4242
    assert got["restarts"] == 1
    assert got["terminated"] is True
    assert got["intel_after_stop"] is None


def test_intel_restart_brake(tmp_path):
    """A crash looping intelligence daemon is held, not respun:
    5 exits in 300s holds restarts for 300s. The brake only keeps
    the guard blocking; it never opens a trade."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    probe = (
        "import json, os, sys\n"
        "sys.path.insert(0, %r)\n"
        "import stage_b_demo as S\n"
        "calls = []\n"
        "class DeadProc:\n"
        "    def __init__(self, *a, **k):\n"
        "        self.pid = 4242 + len(calls)\n"
        "    def poll(self):\n"
        "        return 1\n"
        "    def terminate(self):\n"
        "        pass\n"
        "    def wait(self, timeout=None):\n"
        "        return 1\n"
        "def fake_popen(*a, **k):\n"
        "    p = DeadProc(*a, **k)\n"
        "    calls.append(p)\n"
        "    return p\n"
        "S.subprocess.Popen = fake_popen\n"
        "sup = S.Supervisor()\n"
        "base = 1700000000.0\n"
        "for i in range(6):\n"
        "    sup._maybe_restart_intel(base + i * 10)\n"
        "print(json.dumps({'starts': len(calls),\n"
        "                  'hold_until': sup._intel_hold_until,\n"
        "                  'base': base}))\n"
        % STAGE_B)
    env = dict(os.environ)
    env["STAGE_B_RUN_DIR"] = str(run_dir)
    env["STAGE_B_HOME"] = str(tmp_path / "home")
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    assert got["starts"] == 5, got
    assert got["hold_until"] > got["base"], got
