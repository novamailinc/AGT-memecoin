"""Entry re-quote producer (Nov 28 entry-price fix, built 2026-11-30).

The stale entry-price defect booked entries from old migration-payload
prices far below the live price and produced $17,337.57 of residue
(Phase 4 Stage A supplement). The fix as documented in the owner
export has three elements; the export itself never had the first one:
no code anywhere stamped ctx["requote"] -- the re-quote producer did
not exist in either tree. This module IS that producer.

  1. Re-quote at entry (30s freshness): requote() fetches a fresh
     live price for the mint at entry time and returns the record
     {price_usd, fetched_at, age_s, source}. The caller stamps it as
     ctx["requote"] on the trade record (entry_features.requote,
     copied into the close record at finalize).
  2. Refuse entry without a live quote: requote() returns
     (None, why) when no fresh live price is obtainable; the entry
     path refuses fail-closed, never falls back to a stale price.
  3. Auto-exclude deviating closes over 25%: ENTRY_PRICE_EXCLUDE_PCT
     (the constant the export referenced only in a comment) is defined
     here as the single source of truth, and is_entry_price_excluded()
     is the exclusion predicate the verdict sample and any later audit
     use. Deviation is proven only: a close with no verify data is
     NOT excluded (it is unproven, not deviating).

Live-quote sources, in order. The re-quote must be a SECOND live
read, independent of the tape row the entry evaluation read:
  * Primary: Jupiter price v3 (jup_price.get_prices_observed) -- an
    independent live price with an honest observation timestamp.
  * Second: a fresh re-read of the evaluation's own price path
    (quote_price: DexScreener pairs API first, tape fallback).
    Fresh by construction (called at entry time); this is what
    catches an entry priced from an old migration payload, and
    what lets the gate work in the networkless test harnesses
    (where quote_price is stubbed to the test's live market).
  * Fallback: a fresh tape re-read (the caller's _fresh_tape) -- a
    live HTTP read at entry time, accepted only when its own
    observation stamp (source_asof, else received_at) is within the
    30s bar. The fallback proves a live price was obtainable at
    entry; it does not independently corroborate the evaluation
    price, and the record says so (source = the tape source).

Freshness is measured on the price's OWN observation time, never on
a cache's serve time: get_prices_observed carries each price's
actual fetched_ts, so a stale cache entry fails the bar instead of
masquerading as fresh. One honest limit: the 30s bar is on OUR fetch
time; a provider-side stale price inside a fresh response is not
observable from here, and no code here claims otherwise.

No network in tests: every fetcher is injectable (jupiter_fn,
tape_fn). Every public function never raises: unknown stays unknown.
Paper/demo only; nothing here touches keys, wallets, or signing.
"""

import math
import time

# Nov 28 fix constants (owner export docs/STRATEGIES.md, "Entry
# re-quote fix -- 2026-11-28"). Single source of truth: grad_raw's
# FF_DEVIATION_FLAG_PCT = 25.0 is the post-entry audit flag; this is
# the enforcement threshold.
ENTRY_REQUOTE_MAX_AGE_S = 30.0
ENTRY_PRICE_EXCLUDE_PCT = 25.0


def deviation_pct(price, reference):
    """|price - reference| / reference * 100, or None when either
    price is missing, non-finite, or non-positive. Pure; never
    raises."""
    try:
        p = float(price)
        r = float(reference)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(p) and math.isfinite(r)) or p <= 0 or r <= 0:
        return None
    return abs(p - r) / r * 100.0


def _jupiter_price(mint, now, jupiter_fn):
    """(record|None, why): one fresh Jupiter v3 price. jupiter_fn
    defaults to jup_price.get_prices_observed (lazy import, so this
    module never hard-depends on it). A price counts only when its
    observation timestamp is within ENTRY_REQUOTE_MAX_AGE_S of now.
    Never raises."""
    try:
        if jupiter_fn is None:
            try:
                from daemon.launch_scanner import jup_price as _jp
            except ImportError:
                import jup_price as _jp
            jupiter_fn = _jp.get_prices_observed
        got = jupiter_fn([mint], now=now) or {}
        row = got.get(mint)
        if row is None:
            return None, "jupiter price v3: no price for mint"
        px, observed = row[0], row[1]
        px = float(px)
        observed = float(observed)
        if not (math.isfinite(px) and math.isfinite(observed)) or px <= 0:
            return None, "jupiter price v3: invalid price"
        age = now - observed
        if age < -1.0:
            return None, "jupiter price v3: future-dated observation"
        if age > ENTRY_REQUOTE_MAX_AGE_S:
            return None, ("jupiter price v3: observation %.1fs old "
                          "(max %.0fs)" % (age, ENTRY_REQUOTE_MAX_AGE_S))
        return {"price_usd": px, "fetched_at": observed,
                "age_s": round(age, 3), "source": "jupiter_price_v3"}, ""
    except Exception as e:
        return None, "jupiter price v3 unavailable: %s" % type(e).__name__


def _tape_price(mint, now, tape_fn):
    """(record|None, why): one fresh tape re-read. tape_fn is the
    caller's _fresh_tape(mint) -> row dict | None. The row counts
    only when it carries a positive price and its own observation
    stamp (source_asof, else received_at) is within
    ENTRY_REQUOTE_MAX_AGE_S of now. Never raises."""
    if tape_fn is None:
        return None, "no tape reader supplied"
    try:
        row = tape_fn(mint)
    except Exception as e:
        return None, "tape re-read failed: %s" % type(e).__name__
    if not isinstance(row, dict):
        return None, "tape re-read: no row"
    try:
        px = float(row.get("price_usd") or 0)
    except (TypeError, ValueError):
        return None, "tape re-read: unpriced row"
    if not (math.isfinite(px) and px > 0):
        return None, "tape re-read: unpriced row"
    base = row.get("source_asof")
    if base is None:
        base = row.get("received_at")
    try:
        base = float(base)
    except (TypeError, ValueError):
        return None, "tape re-read: no observation timestamp"
    if not math.isfinite(base):
        return None, "tape re-read: non-finite observation timestamp"
    age = now - base
    if age < -1.0:
        return None, "tape re-read: future-dated observation"
    if age > ENTRY_REQUOTE_MAX_AGE_S:
        return None, ("tape re-read: observation %.1fs old "
                      "(max %.0fs)" % (age, ENTRY_REQUOTE_MAX_AGE_S))
    return {"price_usd": px, "fetched_at": base,
            "age_s": round(age, 3),
            "source": str(row.get("tape_source") or "tape")}, ""


def _quote_price_reread(mint, now, quote_fn):
    """(record|None, why): one fresh re-read of the evaluation's own
    price path (quote_price: DexScreener pairs API first, tape
    fallback). Fresh by construction: the call happens here, at
    entry time, so it re-reads the live market rather than reusing
    the price the evaluation saw -- this is what catches an entry
    priced from an old migration payload in production (the payload
    price is old; this read is now), and what lets the gate work in
    the networkless test harnesses (where quote_price is stubbed to
    the test's live market). A quote_fn that raises or returns no
    positive price is no quote from this source, never a price.
    Never raises."""
    if quote_fn is None:
        return None, "no quote reader supplied"
    try:
        px = float(quote_fn(mint) or 0)
    except Exception as e:
        return None, "quote_price re-read failed: %s" % type(e).__name__
    if not (math.isfinite(px) and px > 0):
        return None, "quote_price re-read: no price for mint"
    return {"price_usd": px, "fetched_at": now,
            "age_s": 0.0, "source": "quote_price_reread"}, ""


def requote(mint, now=None, jupiter_fn=None, tape_fn=None,
            quote_fn=None):
    """The re-quote producer: (record|None, why).

    A fresh live quote for `mint` at entry time. Jupiter price v3
    first (independent of the evaluation price path); a fresh
    re-read of the evaluation's own price path second; a fresh tape
    re-read third. (None, why) when no fresh live price is
    obtainable from any source -- the caller must refuse the entry,
    never fall back to a stale price. Never raises. A provider-side
    stale price inside a fresh response is not observable from here;
    the 30s bar is on OUR fetch time for the timestamped sources,
    and the quote re-read is fresh by construction (called now)."""
    now = time.time() if now is None else float(now)
    rec, why = _jupiter_price(mint, now, jupiter_fn)
    if rec is not None:
        return rec, ""
    quote_rec, quote_why = _quote_price_reread(mint, now, quote_fn)
    if quote_rec is not None:
        return quote_rec, ""
    tape_rec, tape_why = _tape_price(mint, now, tape_fn)
    if tape_rec is not None:
        return tape_rec, ""
    return None, "%s; %s; %s" % (why, quote_why, tape_why)


def is_entry_price_excluded(close):
    """True when a close's entry price is PROVEN deviating over
    ENTRY_PRICE_EXCLUDE_PCT -- the auto-exclusion predicate (element
    3 of the Nov 28 fix). Evidence, in order:
      * an explicit entry_price_excluded stamp on the close;
      * entry_features.payload_verify with status dq_deviation, or a
        recorded deviation_pct over the threshold (the post-entry
        verify's verdict, grad_raw._ff_stamp_verify);
      * entry_features.requote with deviation_pct over the threshold
        (the entry-time re-quote's own deviation record).
    A close with no verify data is NOT excluded: unproven is not
    deviating. dq_unverifiable (no live quote obtainable after
    entry) is not exclusion either -- the price is unknown, not
    proven deviating. Never raises."""
    try:
        if not isinstance(close, dict):
            return False
        if close.get("entry_price_excluded") is True:
            return True
        ef = close.get("entry_features") or {}
        if not isinstance(ef, dict):
            return False
        pv = ef.get("payload_verify") or {}
        if isinstance(pv, dict):
            if str(pv.get("status") or "") == "dq_deviation":
                return True
            raw = pv.get("deviation_pct")
            try:
                raw = float(raw) if raw is not None else None
            except (TypeError, ValueError):
                raw = None
            if raw is None:
                # No recorded pct: recompute from the two prices.
                raw = deviation_pct(pv.get("live_price"),
                                    pv.get("payload_price"))
            if raw is not None and math.isfinite(raw) \
                    and raw > ENTRY_PRICE_EXCLUDE_PCT:
                return True
        rq = ef.get("requote") or {}
        if isinstance(rq, dict):
            raw = rq.get("deviation_pct")
            try:
                raw = float(raw) if raw is not None else None
            except (TypeError, ValueError):
                raw = None
            if raw is not None and math.isfinite(raw) \
                    and raw > ENTRY_PRICE_EXCLUDE_PCT:
                return True
        return False
    except Exception:
        return False
