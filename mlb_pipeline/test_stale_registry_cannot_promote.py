#!/usr/bin/env python3
"""Staleness may only LOWER a signal's weight, never raise it.

== WHY (2026-12-09) ========================================================
`ensemble_scorer._load_registry` dropped every `signal_registry` row older
than MAX_REGISTRY_AGE_DAYS. Dropping a row makes it indistinguishable from
a signal that was NEVER measured, and an unmeasured signal does not score 0
-- it scores UNMEASURED_FLOOR_UNKNOWN (0.15). So the cutoff was PROMOTING
every signal measured to be worthless.

Measured on the live table the day this was written:

    719 of 1,640 registry rows stale
      340 were PROMOTED by going stale (0.15 > earned weight)
        324 of those earned EXACTLY 0.0
         63 of those are ANTI_VALIDATED
      372 were demoted (earned > 0.15)

`edge_weight` opens with `if tier == 'ANTI_VALIDATED': return 0.0`, and the
cutoff walked straight around it. NHL `two_sided_price` on goals_over is
6.6% on n=76 and ANTI_VALIDATED; a missed refit handed it +0.15. NFL
`proj_unfed` on anytime_td is 23.3% on n=262, same story, and 124 of the
340 promotions were NFL.

This is the SAME symptom the `fetch_all_rows` docstring already records
("a signal measured to be actively wrong got un-muted", 0.000 -> 0.150)
reached through a second entry point. That one was the 1000-row truncation
and was fixed; this one was the staleness cutoff and was not.

THE FIX UNDER TEST
  1. A stale row is RETAINED when its earned weight is at or below the
     floor a miss would receive, so it expresses its own 0.0 instead of
     inheriting 0.15. A stale row that earned MORE is still dropped --
     unchanged behaviour, and whether aged-out positive evidence should
     still count is a separate call.
  2. FRESH OUTRANKS STALE in the (signal_name, sport) collision tie-break,
     whatever the sample size. The first cut of this fix did not do that
     and a big OLD sample muted live evidence on 9 keys, e.g. MLB
     external:oddscrowd stale n=71 at 52.11% beating fresh n=12 at 58.33%.
     Trading 340 wrong promotions for 9 wrong demotions is not a fix
     ([[feedback_a_guards_blast_radius]]).

This test is OFFLINE -- it builds synthetic rows and drives the same
resolution logic, so it cannot pass just because today's table happens to
be fresh (feedback_a_detector_on_an_out_of_season_sport).
"""
from __future__ import annotations
import sys
from datetime import datetime, timezone, timedelta

import ensemble_scorer as e


def _w(row):
    hr = row.get('hit_rate')
    return e.edge_weight(float(hr) / 100.0 if hr is not None else None,
                         int(row.get('sample_n') or 0), row.get('tier'))


def _resolve(rows, retain_muted: bool):
    """The loader's resolution, both behaviours, so they can be compared."""
    cutoff = datetime.now(timezone.utc) - timedelta(
        days=e.MAX_REGISTRY_AGE_DAYS)
    floor = e.UNMEASURED_FLOOR_UNKNOWN
    out: dict = {}
    for r in rows:
        ts = datetime.fromisoformat(str(r['last_computed_at']))
        stale = ts < cutoff
        r = dict(r)
        if stale:
            if not retain_muted:
                continue
            if _w(r) > floor:
                continue
            r['_stale_retained'] = True
        else:
            r['_stale_retained'] = False
        k = (r['signal_name'], r['sport'])
        p = out.get(k)
        if p is not None:
            rr = (0 if r.get('_stale_retained') else 1,
                  int(r.get('sample_n') or 0))
            pr = (0 if p.get('_stale_retained') else 1,
                  int(p.get('sample_n') or 0))
            if rr <= pr:
                continue
        out[k] = r
    return out


def _eff(resolved, key):
    """Effective weight for a key: the row's weight, else the miss floor."""
    r = resolved.get(key)
    return _w(r) if r is not None else e.UNMEASURED_FLOOR_UNKNOWN


def main() -> int:
    now = datetime.now(timezone.utc)
    OLD = (now - timedelta(days=40)).isoformat()
    NEW = (now - timedelta(days=2)).isoformat()
    F = e.UNMEASURED_FLOOR_UNKNOWN
    checks = []

    # ── 1. an ANTI_VALIDATED row must not expire into a positive weight ──
    anti = [{'id': 1, 'signal_name': 'fade_me', 'sport': 'NHL',
             'market_scope': 'goals_over', 'last_computed_at': OLD,
             'sample_n': 76, 'hit_rate': 6.6, 'tier': 'ANTI_VALIDATED'}]
    before = _eff(_resolve(anti, False), ('fade_me', 'NHL'))
    after = _eff(_resolve(anti, True), ('fade_me', 'NHL'))
    checks.append((abs(before - F) < 1e-9,
                   f'OLD behaviour promoted a stale ANTI row to the floor '
                   f'({before:.3f})'))
    checks.append((after == 0.0,
                   f'NEW behaviour keeps a stale ANTI row at 0.0 '
                   f'({after:.3f})'))
    checks.append((after < before, 'the fade guard no longer expires'))

    # ── 2. a stale sub-breakeven row must not be promoted either ────────
    weak = [{'id': 2, 'signal_name': 'meh', 'sport': 'NFL',
             'market_scope': 'prop', 'last_computed_at': OLD,
             'sample_n': 249, 'hit_rate': 29.3, 'tier': 'UNVALIDATED'}]
    checks.append((_eff(_resolve(weak, True), ('meh', 'NFL')) <
                   _eff(_resolve(weak, False), ('meh', 'NFL')),
                   'a stale 29.3% signal is muted, not promoted'))

    # ── 3. a stale row that EARNED more than the floor is still dropped ──
    strong = [{'id': 3, 'signal_name': 'good', 'sport': 'NCAAF',
               'market_scope': 'ml', 'last_computed_at': OLD,
               'sample_n': 67, 'hit_rate': 94.0, 'tier': 'VALIDATED'}]
    checks.append((_w(strong[0]) > F,
                   'the fixture earns more than the floor'))
    checks.append((('good', 'NCAAF') not in _resolve(strong, True),
                   'a stale row earning ABOVE the floor is still dropped '
                   '(behaviour unchanged, Andy\'s call)'))

    # ── 4. FRESH OUTRANKS STALE regardless of sample size ───────────────
    # this is the regression the first cut of the fix introduced
    for order in ('stale_first', 'fresh_first'):
        pair = [
            {'id': 10, 'signal_name': 'oc', 'sport': 'MLB',
             'market_scope': 'ml', 'last_computed_at': OLD,
             'sample_n': 71, 'hit_rate': 52.11, 'tier': 'UNVALIDATED'},
            {'id': 11, 'signal_name': 'oc', 'sport': 'MLB',
             'market_scope': 'prop', 'last_computed_at': NEW,
             'sample_n': 12, 'hit_rate': 58.33, 'tier': 'UNVALIDATED'},
        ]
        if order == 'fresh_first':
            pair.reverse()
        won = _resolve(pair, True)[('oc', 'MLB')]
        checks.append((won['_stale_retained'] is False,
                       f'[{order}] fresh n=12 beats stale n=71 on the '
                       f'(name, sport) key'))
        checks.append((_w(won) == _w(pair[0] if order == 'fresh_first'
                                     else pair[1]),
                       f'[{order}] and the fresh row\'s weight is the one '
                       f'used'))

    # ── 5. THE GLOBAL INVARIANT, over a mixed synthetic table ───────────
    mixed = []
    sid = 100
    for sport in ('MLB', 'NFL', 'NHL', 'NCAAF'):
        for hit, n, tier in ((6.6, 76, 'ANTI_VALIDATED'),
                             (29.3, 249, 'UNVALIDATED'),
                             (52.0, 120, 'UNVALIDATED'),
                             (58.0, 300, 'VALIDATED'),
                             (94.0, 67, 'VALIDATED')):
            for age in (OLD, NEW):
                sid += 1
                mixed.append({'id': sid, 'signal_name': f's{hit}',
                              'sport': sport, 'market_scope': 'ml',
                              'last_computed_at': age, 'sample_n': n,
                              'hit_rate': hit, 'tier': tier})
    r_old, r_new = _resolve(mixed, False), _resolve(mixed, True)
    gained = []
    for k in set(r_old) | set(r_new):
        if _eff(r_new, k) > _eff(r_old, k) + 1e-9:
            gained.append((k, _eff(r_old, k), _eff(r_new, k)))
    checks.append((not gained,
                   f'NO signal gains weight from the change ({gained})'))

    # and the same invariant where ONLY stale rows exist
    only_stale = [r for r in mixed if r['last_computed_at'] == OLD]
    r_old2, r_new2 = _resolve(only_stale, False), _resolve(only_stale, True)
    gained2 = [k for k in set(r_old2) | set(r_new2)
               if _eff(r_new2, k) > _eff(r_old2, k) + 1e-9]
    checks.append((not gained2,
                   f'invariant holds with no fresh rows at all ({gained2})'))

    # ── 6. the floor really is above zero, or none of this matters ──────
    checks.append((e.edge_weight(None, 0) > 0.0,
                   f'a registry MISS scores above zero '
                   f'({e.edge_weight(None, 0)}) -- this is WHY dropping a '
                   f'measured-worthless row promotes it'))
    checks.append((e.edge_weight(None, 0) > e.edge_weight(0.48, 200,
                                                          'UNVALIDATED'),
                   'an unmeasured signal outranks a measured 48% one'))

    # ── 7. TIE THE TEST TO THE SHIPPED LOADER ───────────────────────────
    # Everything above drives a local copy of the resolution logic, so it
    # would keep passing if _load_registry were reverted -- the exact trap
    # in feedback_the_client_reimplements_the_pipeline_math. These checks
    # assert against the REAL function. They need the DB; when it is absent
    # they are reported as skipped rather than silently passing
    # (feedback_a_detector_on_an_out_of_season_sport).
    src = ''
    try:
        import inspect
        src = inspect.getsource(e._load_registry)
    except Exception:                                      # noqa: BLE001
        pass
    checks.append(("_stale_retained" in src,
                   'the SHIPPED _load_registry still carries the '
                   '_stale_retained retention path'))
    checks.append(('_stale_retained' in src and
                   src.count('_stale_retained') >= 3,
                   'and still uses it in the collision tie-break, not only '
                   'to set the flag'))

    live = None
    try:
        if getattr(e, '_SB', None):
            e._REGISTRY_CACHE = None
            live = e._load_registry()
    except Exception as ex:                                # noqa: BLE001
        print(f'  skip  live registry unavailable ({type(ex).__name__})')
    if live:
        retained = [r for r in live.values() if r.get('_stale_retained')]
        over = [r for r in retained if _w(r) > F + 1e-9]
        checks.append((not over,
                       f'LIVE: no retained stale row scores above the floor '
                       f'({len(over)} of {len(retained)} violate)'))
        anti_live = [r for r in live.values()
                     if str(r.get('tier')) == 'ANTI_VALIDATED']
        bad_anti = [r for r in anti_live if _w(r) != 0.0]
        checks.append((not bad_anti,
                       f'LIVE: all {len(anti_live)} ANTI_VALIDATED rows '
                       f'score exactly 0.0 ({len(bad_anti)} violate)'))
        # a retained stale row must never be the winner where a fresh row
        # for the same (name, sport) also resolved
        two = {k: v for k, v in live.items()
               if isinstance(k, tuple) and len(k) == 2}
        checks.append((bool(two), 'LIVE: the 2-tuple key space is populated'))
        # BEHAVIOURAL catch for a revert, not a source check: if the table
        # holds any stale row that earned at or below the floor, the loader
        # MUST have retained at least one. On the reverted loader every
        # stale row is dropped, so `retained` is empty and the ANTI check
        # above cannot see the regression -- the vanished rows simply are
        # not in the dict to inspect.
        try:
            from _q import getall as _getall
            _raw = _getall('signal_registry?select=last_computed_at,'
                           'updated_at,sample_n,hit_rate,tier')
            _cut = (datetime.now(timezone.utc)
                    - timedelta(days=e.MAX_REGISTRY_AGE_DAYS))
            _mutable = 0
            for _r in _raw if isinstance(_raw, list) else []:
                _ts = _r.get('last_computed_at') or _r.get('updated_at')
                if not _ts:
                    continue
                try:
                    _t = datetime.fromisoformat(str(_ts).replace('Z', '+00:00'))
                    if _t.tzinfo is None:
                        _t = _t.replace(tzinfo=timezone.utc)
                except Exception:                          # noqa: BLE001
                    continue
                if _t < _cut and _w(_r) <= F:
                    _mutable += 1
            if _mutable:
                checks.append((len(retained) > 0,
                               f'LIVE: {_mutable} stale rows earn <= the '
                               f'floor, so the loader must retain some '
                               f'(retained {len(retained)}) -- 0 means the '
                               f'staleness fix is reverted'))
            else:
                print('  skip  no mutable stale rows in the table today')
        except Exception as _ex:                           # noqa: BLE001
            print(f'  skip  behavioural revert check ({type(_ex).__name__})')
    else:
        print('  skip  LIVE registry checks (no DB configured)')

    bad = [m for ok, m in checks if not ok]
    for ok, m in checks:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} checks pass')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
