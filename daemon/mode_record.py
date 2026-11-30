"""Authoritative mode record (Phase 3 Wave 2 Batch 9, item 2,
sections 15 and 16).

The gap report is explicit: /status mode lines today report mode
as UNKNOWN or CONFLICT because the system has no explicit
authoritative mode record, and section 16 requires never making
the mode ambiguous. This module is that one record.

One durable file, ``FOREX_AGENT_HOME/mode_record.json`` (mode
0600, atomic tmp plus replace), holding three facts and nothing
else:

  * ``trading_mode``: ``historical`` or ``demo`` only, taken from
    owner_config when the owner set it. There is deliberately no
    live or mainnet value: owner_config refuses those, the Telegram
    dispatcher hard refuses the words, and this module never
    invents a live mode.
  * ``qualification_state``: the section 22 state machine state
    from the qualification registry when one exists, else UNKNOWN.
    A missing registry is reported as UNKNOWN, never as
    DEVELOPMENT: DEVELOPMENT is a state the registry reaches by
    being initialized, not a default this module may assume.
  * ``armed``: whether the deployment marker under
    ``live/deployment.json`` carries ``armed: true``. The record
    also carries ``mainnet_enabled: false`` always: arming is a
    conflict to investigate, never a mode this record can confer.

Default. When no owner_config trading_mode is set, the record
defaults to ``demo``. That is the honest current state, not a
guess: the whole deployment is paper only by construction, the
shared paper account starts simulated, and no command or config
in this tree can put the system in any other mode. The default
is recorded in the file with its source, so a reader can tell a
defaulted value from an owner set one.

The record is a snapshot, not a second source of truth for its
inputs: ``refresh()`` re derives every field from owner_config,
the qualification registry, and the deployment marker, and
rewrites the file only when the derived triple changed. /status
reads through ``refresh()`` so it displays the record without
inferring a mode, and /config_set trading_mode refreshes it when
the owner changes the mode. Nothing here trades, gates, arms,
or activates anything.
"""

from __future__ import annotations

import json
import os
import tempfile
import time

FILENAME = "mode_record.json"
VERSION = 1

TRADING_MODES = ("historical", "demo")

# Section 22 states, mirrored from core/qualification.py so this
# module never imports the registry package to read one string.
QUALIFICATION_STATES = (
    "DEVELOPMENT", "HISTORICAL_VALIDATION", "DEMO_QUALIFICATION",
    "DEMO_QUALIFIED", "MAINNET_READY_PENDING_AUTHORIZATION",
    "MAINNET_CANARY", "MAINNET_RESTRICTED", "MAINNET_EXPANDED",
    "PAUSED", "EMERGENCY_STOP")

UNKNOWN_QUALIFICATION = "UNKNOWN"


def _home(home=None):
    return home or os.environ.get("FOREX_AGENT_HOME") \
        or os.path.expanduser("~/.forex-agent")


def _path(home=None):
    return os.path.join(_home(home), FILENAME)


def _trading_mode(home=None):
    """(mode, source note) from owner_config, defaulting to demo.

    The default is the standing simulated mode of this deployment
    (see module docstring), recorded as a default so it is never
    mistaken for an owner setting.
    """
    try:
        from daemon import owner_config as _oc
    except Exception:
        try:
            import owner_config as _oc  # type: ignore
        except Exception:
            return "demo", "owner_config unreadable, default demo"
    try:
        cur = _oc.load()
    except Exception:
        return "demo", "owner_config unreadable, default demo"
    mode = cur.get("trading_mode")
    if isinstance(mode, str) and mode in TRADING_MODES:
        return mode, "owner_config trading_mode"
    return "demo", "default demo (owner_config trading_mode unset)"


def _qualification_state(home=None):
    """(state, source note) from the qualification registry file.

    Read directly, never imported: the registry module is evidence
    bookkeeping, and this reader only needs its stored state. A
    missing or malformed registry is UNKNOWN, never a guessed
    state.
    """
    home = _home(home)
    path = os.path.join(home, "qualification.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return UNKNOWN_QUALIFICATION, \
            "no qualification registry file"
    except (OSError, ValueError):
        return UNKNOWN_QUALIFICATION, \
            "qualification registry unreadable"
    if not isinstance(data, dict):
        return UNKNOWN_QUALIFICATION, \
            "qualification registry malformed"
    state = data.get("state")
    if data.get("v") != 1 or state not in QUALIFICATION_STATES:
        return UNKNOWN_QUALIFICATION, \
            "qualification registry malformed"
    return state, "qualification registry"


def _armed(home=None):
    """(armed bool, source note) from the deployment marker."""
    home = _home(home)
    path = os.path.join(home, "live", "deployment.json")
    try:
        with open(path, encoding="utf-8") as fh:
            marker = json.load(fh)
    except FileNotFoundError:
        return False, "no deployment marker"
    except (OSError, ValueError):
        return False, "deployment marker unreadable"
    if not isinstance(marker, dict):
        return False, "deployment marker malformed"
    armed = marker.get("armed") is True
    return armed, "deployment marker armed:true" if armed \
        else "deployment marker present, not armed"


def derive(home=None):
    """The record fields as derived right now, with sources.

    Never raises: every source failure degrades to its honest
    default (demo mode, UNKNOWN qualification, unarmed) with a
    source note saying so.
    """
    mode, mode_src = _trading_mode(home)
    qual, qual_src = _qualification_state(home)
    armed, armed_src = _armed(home)
    return {
        "version": VERSION,
        "trading_mode": mode,
        "qualification_state": qual,
        "armed": bool(armed),
        "mainnet_enabled": False,
        "sources": {
            "trading_mode": mode_src,
            "qualification_state": qual_src,
            "armed": armed_src,
        },
    }


def _write(home, record):
    path = _path(home)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path),
                               prefix=".mode_record-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return record


def _read_file(home=None):
    try:
        with open(_path(home), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("version") != VERSION:
        return None
    if data.get("trading_mode") not in TRADING_MODES:
        return None
    if data.get("qualification_state") not in \
            QUALIFICATION_STATES + (UNKNOWN_QUALIFICATION,):
        return None
    if not isinstance(data.get("armed"), bool):
        return None
    if data.get("mainnet_enabled") is not False:
        return None
    return data


def read(home=None):
    """The stored record, creating it with honest defaults when
    missing or corrupt. Never raises: derivation never raises,
    and a write failure returns the derived record unwritten."""
    stored = _read_file(home)
    if stored is not None:
        return stored
    record = derive(home)
    record["updated_ts"] = time.time()
    try:
        _write(home, record)
    except Exception:
        pass
    return record


def refresh(home=None):
    """Re derive from the three sources and rewrite only when the
    derived triple changed. Returns the current record. Never
    raises.
    """
    derived = derive(home)
    stored = _read_file(home)
    if stored is not None and all(
            stored.get(k) == derived[k] for k in
            ("trading_mode", "qualification_state", "armed")):
        return stored
    record = dict(derived)
    record["updated_ts"] = time.time()
    try:
        _write(home, record)
    except Exception:
        pass
    return record


def mode_display_name(record):
    """Section 16 display name for a trading_mode value."""
    mode = (record or {}).get("trading_mode")
    if mode == "historical":
        return "historical testing (simulated)"
    if mode == "demo":
        return "live market demo (simulated)"
    return "unknown"


def render_lines(home=None):
    """Human lines for /status, read from the record, never
    inferred. An armed marker against a paper only record is
    reported as a conflict to investigate, exactly as before.
    """
    record = refresh(home)
    lines = []
    if record.get("armed"):
        lines.append("Mode: UNKNOWN/CONFLICT (mainnet deployment "
                     "marker is armed; verify immediately)")
    else:
        lines.append("Mode: %s" % mode_display_name(record))
    lines.append("Qualification: %s (%s)"
                 % (record.get("qualification_state"),
                    (record.get("sources") or {}).get(
                        "qualification_state") or ""))
    lines.append("Mainnet: DISABLED (authoritative mode record: "
                 "mainnet_enabled false; Telegram cannot arm)")
    lines.append("Mode record: %s (trading_mode source: %s)"
                 % (FILENAME,
                    (record.get("sources") or {}).get(
                        "trading_mode") or ""))
    return lines
