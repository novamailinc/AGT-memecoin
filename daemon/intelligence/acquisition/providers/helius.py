"""Helius provider adapter (Phases 3-4; revised dispatch is the ONLY
dispatch since 2026-11-28, Phase 3 N4/(b)).

Every call goes through ``revised_call``: a method/params shard
picks ONE fixed numbered key source (``HELIUS_API_KEY_1/2/3``),
the call records ``credential_source=keyN`` and bills the single
shared ``helius_main`` account, and any uncertain outcome returns
immediately — never hops to another key, never retries an
uncertain request (budget-reservations contract). The old
non-revised path (delegating to the ``reserves`` transport, which
rotated across the operator's Helius key sources internally so
this layer could not see which key served a call, recording usage
against ``helius_main`` with a rotation caveat) is RETIRED: no
router construction can produce a ``helius_main``-only result for
a call that a key served. ``reserves.helius_rpc_typed`` itself is
retained as a transport primitive for its direct consumers; this
adapter no longer calls it.

Key sources (``numbered_keys``): env ``HELIUS_API_KEY_1/2/3``
(fixed sources sharing one helius_main allowance — the three
sources are NOT three independent billing accounts; never rotate
accounts to evade provider limits); legacy ``HELIUS_API_KEY`` is
slot-1 compatibility only, as is the on-disk
``<home>/helius/api_key`` file (the reserves transport's historical
slot-1 source). Slots 2/3 are env-only. A missing source stays
missing — a pre-I/O skip, never a silent substitution. Vault
fallback (2026-11-30 wiring): when a slot has no env/disk source,
it is filled from the vault credential of the same number
(``custom.helius`` / ``custom.helius-2`` / ``custom.helius-3``)
via the short-lived surrogate; the adapter re-encodes the
surrogate with ``urlencode`` so the request URL is byte-identical
to the helper-built URL. Pacing is the shared account bucket, never
the surrogate value, so rotation of the surrogate changes nothing
about throttling.

NULL VS ERROR (2026-11-22, resolved): a JSON-null answer (e.g.
getTransaction for a not-yet-indexed signature) is reported as
kind "ok" with a null payload instead of being conflated with an
outage. Finer error classes (429 vs timeout) are distinguished
via the shared ``_parse_rpc_body`` contract.

Usage attribution: per-key counters (labels + numbers only, NEVER
key material) in ``helius_key_stats.json``; the router records
every call against ``helius_main`` with the attempt's
``credential_source``.
"""

from __future__ import annotations

import logging
import time

from .base import BaseProviderAdapter, _read_key_file, _result

logger = logging.getLogger(
    "forex_agent.daemon.intelligence.acquisition.providers.helius")


class HeliusAdapter(BaseProviderAdapter):
    """Helius adapter — always the revised per-key dispatch."""

    name = "helius"
    account = "helius_main"

    # ``revised`` is a deprecated no-op kept for callers that set
    # it explicitly (pre-N4 code did ``adapter.revised = True`` to
    # select the revised path). The adapter is revised in every
    # mode now; setting the attribute changes nothing.
    revised = True

    def __init__(self, home=None, transport=None):
        # Home resolves to the agent-home root (FOREX_AGENT_HOME or
        # ~/.forex-agent), NOT the user home the base class
        # defaults to — the per-key stats file and the on-disk
        # slot-1 key live under the agent-home root, the same root
        # the retired reserves path read.
        import os
        super().__init__(
            home=home or os.environ.get('FOREX_AGENT_HOME') or
            os.path.expanduser('~/.forex-agent'),
            transport=transport)

    def configured(self):
        return any(numbered_keys(home=self.home))

    def wss_url(self):
        # The live transport owns the Helius keys; this layer cannot
        # build a WSS URL without handling key material. armed_watch
        # owns the Helius WSS URL. Return None (do not fabricate).
        return None

    def call(self, method, params, timeout=12, max_transport_attempts=None):
        # ALWAYS the revised dispatch (see module docstring). The
        # reserves-rotation branch was removed in Phase 3 N4/(b);
        # there is no code path left that can serve a Helius call
        # without per-key attribution.
        return revised_call(self, method, params, timeout,
                            max_transport_attempts=max_transport_attempts)


def numbered_keys(home=None):
    """Fixed numbered sources; legacy main is slot1 compatibility only.

    Slot 1: HELIUS_API_KEY_1 env, else HELIUS_API_KEY env, else the
    on-disk <home>/helius/api_key file (the reserves transport's
    historical slot-1 source — kept so a deployment with a
    disk-only slot-1 key does not silently lose Helius when the
    rotation path is retired). Slots 2/3: env only. Values are key
    material: callers must never log or persist them (only labels
    like "key1" are recorded).
    """
    import os
    if home is None:
        home = os.environ.get('FOREX_AGENT_HOME') or \
            os.path.expanduser('~/.forex-agent')
    slot1 = os.environ.get('HELIUS_API_KEY_1') or \
        os.environ.get('HELIUS_API_KEY')
    if not slot1:
        # On-disk slot-1 source: <home>/helius/api_key — the
        # reserves transport's historical slot-1 location. The
        # adapter home resolves to the agent-home root (see
        # HeliusAdapter.__init__), so this is the same file the
        # retired rotation path read.
        slot1 = _read_key_file(os.path.join(str(home), 'helius',
                                            'api_key'))
    if not slot1:
        # Vault fallback (2026-11-30): the linked Helius
        # credential lives in the vault, not on disk. The value is
        # the RAW surrogate; revised_call re-encodes it with
        # urlencode so the request URL is byte-identical to the
        # helper-built URL the reserves path already uses.
        try:
            from . import vault_bridge as _vb
            slot1 = _vb.vault_helius_key(_vb.CRED_HELIUS)
        except Exception:
            slot1 = None
    slot2 = os.environ.get('HELIUS_API_KEY_2')
    if not slot2:
        try:
            from . import vault_bridge as _vb
            slot2 = _vb.vault_helius_key(_vb.CRED_HELIUS_2)
        except Exception:
            slot2 = None
    slot3 = os.environ.get('HELIUS_API_KEY_3')
    if not slot3:
        try:
            from . import vault_bridge as _vb
            slot3 = _vb.vault_helius_key(_vb.CRED_HELIUS_3)
        except Exception:
            slot3 = None
    return [slot1, slot2, slot3]


def _record_key_stat(home, label, field, cost=0):
    """Fail-soft per-key counters (labels + numbers only, NEVER key
    material) in helius_key_stats.json: requests, method-weighted
    credits, per-outcome counts. Local counters are a LOWER BOUND on
    true project usage (the vendor-side credit cycle is authoritative;
    sync via the Admin API once the project id is known)."""
    try:
        import fcntl, json, os
        root = home or os.environ.get('FOREX_AGENT_HOME') or \
            os.path.expanduser('~/.forex-agent')
        os.makedirs(root, exist_ok=True)
        path = os.path.join(root, 'helius_key_stats.json')
        lock = open(path + '.lock', 'a+')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                with open(path) as fh:
                    data = json.load(fh)
            except Exception:
                data = {}
            st = data.setdefault(label, {})
            for k, default in (('requests', 0), ('credits', 0.0),
                               ('ok', 0), ('error', 0),
                               ('rate_limited', 0), ('transport_error', 0),
                               ('unconfigured', 0)):
                if k not in st:
                    st[k] = default
            st['requests'] += 1
            st['credits'] += float(cost or 0)
            st[field] = st.get(field, 0) + 1
            tmp = '%s.tmp.%d' % (path, os.getpid())
            with open(tmp, 'w') as fh:
                json.dump(data, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        finally:
            try:
                fcntl.flock(lock, fcntl.LOCK_UN)
            except Exception:
                pass
            lock.close()
    except Exception:
        pass


def revised_call(adapter,method,params,timeout,max_transport_attempts=None):
    """Cooperative multi-key dispatch over ONE conservative account bucket.

    The three numbered keys COOPERATE via stable home-key workload
    distribution: a method/params shard gives every call a home key, so
    distinct calls spread across all three keys ACROSS CALLS. Within one
    call there is NO retry of an uncertain request: any actual transport
    outcome (answer or unknown post-I/O failure such as a timeout, where
    the request may have reached the vendor) returns IMMEDIATELY, never
    hops to another key, and the caller's credit reservation is retained
    (the budget_reservations contract: no refund/retry of an uncertain
    request). Failover to the next key happens ONLY for proven pre-I/O
    skips: an unconfigured key source, where no request was made and no
    credit could have been billed. Every real attempt acquires from the
    SAME aggregate account bucket (rate pacer) first, and the caller
    holds a credit reservation before the attempt, so failover can never
    bypass project throttling, an exhausted shared budget, or the
    max_attempts transport-attempt bound. Vendor 429s are answered, not
    evaded: a rate_limited result is returned immediately with no retry
    on another key. The bucket's rate is the operator's allocation
    policy and is unchanged by this dispatch layer.
    """
    import hashlib,json,urllib.parse
    from .base import http_json_rpc,_parse_rpc_body
    from daemon.launch_scanner import helius_ratelimit
    keys=numbered_keys(home=adapter.home)
    shard=int.from_bytes(hashlib.sha256(json.dumps([method,params],sort_keys=True).encode()).digest()[:8],'big')%3
    def answer(value,kind,elapsed=0.,**kw):
        out=_result(value,kind,elapsed,'helius',**kw);out['account']='helius_main';return out
    from .. import helius_account
    if not helius_account.allowed(adapter.home):
        out=answer(None,'rate_limited',note='shared account hold')
        out['transport_attempts']=0  # pre-I/O refusal: nothing sent
        return out
    bucket=helius_ratelimit.bucket_id_for_key('account:helius_main')
    pacer=helius_ratelimit.pacer()
    transport_attempts=0
    for hop in range(3):
        if max_transport_attempts is not None and transport_attempts>=max_transport_attempts:
            out=answer(None,'rate_limited',note='max_attempts transport-attempt budget exhausted')
            out['transport_attempts']=transport_attempts
            return out
        idx=(shard+hop)%3
        key=keys[idx]
        label='key%d'%(idx+1)
        if not key:
            # Proven pre-I/O skip: no request was made, no credit could
            # have been billed; trying the next key is safe failover.
            _record_key_stat(adapter.home,label,'unconfigured',0)
            continue
        if not pacer.acquire(bucket):
            out=answer(None,'rate_limited',note='shared account cooldown')
            out['transport_attempts']=transport_attempts
            return out
        transport_attempts+=1
        start=time.monotonic()
        # Build the query with urlencode so a vault surrogate is
        # encoded exactly the way the helper builds it (the
        # reserves path's proven URL); plain disk/env keys are
        # unaffected (urlencode is identity for them).
        url = ('https://mainnet.helius-rpc.com/?' +
               urllib.parse.urlencode([('api-key', key)]))
        status,body,err,retry=http_json_rpc(url,method,params,timeout=timeout,_opener=adapter._transport)
        value,kind,wait,rl_kind=_parse_rpc_body('helius',status,body,err,retry_after=retry)
        if err is not None and status is None:
            # UNKNOWN post-I/O transport outcome: the request may have
            # reached the vendor and been billed. Return immediately;
            # NEVER hop to another key (that would retry an uncertain
            # request and multiply real spend against one reservation).
            _record_key_stat(adapter.home,label,'transport_error',
                             adapter.cost(method) or 0)
            out=_result(value,kind,time.monotonic()-start,'helius',http_status=status,wait_hint_s=wait,rate_limit_kind=rl_kind)
            out['credential_source']=label
            out['account']='helius_main'
            out['transport_attempts']=transport_attempts
            out['outcome_unknown']=True
            return out
        if kind=='rate_limited':helius_account.throttled(adapter.home,wait,rl_kind=='monthly_quota')
        if kind in ('ok','rate_limited'):pacer.report(bucket,kind=='ok')
        _record_key_stat(adapter.home,label,kind,
                         adapter.cost(method) or 0)
        note=None
        if kind=='ok' and value is None:
            # NULL VS ERROR (2026-11-22): a JSON-null answer is a
            # completed call whose answer is empty, not an outage.
            # Note it so callers can tell an empty answer from a
            # failure without re-reading the wire body.
            note='null result: provider answered with an empty (null) result'
        out=_result(value,kind,time.monotonic()-start,'helius',http_status=status,wait_hint_s=wait,rate_limit_kind=rl_kind,note=note)
        out['credential_source']=label
        out['account']='helius_main'
        out['transport_attempts']=transport_attempts
        return out
    out=answer(None,'unconfigured',note='no fixed numbered source available')
    out['transport_attempts']=transport_attempts
    return out
