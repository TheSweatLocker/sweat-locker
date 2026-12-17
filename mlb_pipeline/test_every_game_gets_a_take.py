#!/usr/bin/env python3
"""Every game gets a take, and a take is not a bet.

== 2026-12-17 · WHAT ANDY ASKED FOR, TWICE ================================
"jerry read should have a take regardless then we promote our bets ones via
features like POTD, ladder, Sweat card, the sharp", and then: "I can't
stress enough of training the engine/jerry reads to have a take on every
game, it needs to be able to read signals better. Something has to give,
every day its excuses on why it can't be done."

Two measured defects sat behind that, and they pull in opposite directions,
which is why both halves need pinning:

  SILENCE. compute_primary_play returned None on 464 of 1,954 context rows
  (23.7%). On the 333 rows of 12-08..12-17 it was 50, and **every one of
  those 50 carried both a spread and a total** -- 37 had |spread edge| < 2.0
  and 13 pointed at the favourite the measured rule refuses. The silence
  was the thresholds, not the data.

  NOISE. Of the picks it DID make, 711 of 755 totals were UNDER -- 94.2%.
  `projected_total - close_total` has median -4.60 and is negative on 85.2%
  of 1,835 rows, so `abs(total_edge) >= 3.0` was mostly measuring the
  model's constant offset. Rule 2's own note saw one night of this in
  October and capped the tier instead of fixing the signal.

Fixing silence without fixing noise would have published 50 more reads of
the offset. So: the total edge is CENTRED on its own trailing median
(49.66% -> 51.37% graded on final scores, n=876 walk-forward), the spread
edge is NOT (centring costs it 48.86% -> 47.50%, and 50.34% -> 48.46% on
the dog side), and what falls through becomes a floor read that can never
reach a betting surface.

    python test_every_game_gets_a_take.py
"""
from __future__ import annotations

import contextlib
import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

FAILS = []


def chk(cond, label):
    print(f'  {"ok  " if cond else "FAIL"} {label}')
    if not cond:
        FAILS.append(label)


def _quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*a, **k)


def ctx(**kw):
    base = {'home_team': 'Home U', 'away_team': 'Away U',
            'game_date': '2026-12-17', 'signal_confluence_net': 0}
    base.update(kw)
    return base


def test_floor():
    print('\n== the floor read: a take on every game ==')
    import ncaab_game_context as G

    # sub-2.0 edge on the DOG: 43.0 + (-44.5) = -1.5 -> AWAY, away is the dog
    p = _quiet(G.compute_primary_play,
               ctx(projected_spread=43.0, close_spread=-44.5,
                   projected_total=140.0, close_total=141.0))
    chk(bool(p) and bool(p.get('side')),
        'a sub-2.0 spread edge yields a READ, not None')
    chk(bool(p) and p.get('_floor_read') is True
        and p.get('tier') == 'COVERAGE'
        and bool(p.get('_unactionable'))
        and p.get('signal_floor') == 0,
        'and it is unmistakably a floor read, not a pick')
    chk(bool(p) and p.get('type') == 'spread' and p.get('side') == 'AWAY',
        'the dog side is the one it takes')

    # the FAVOURITE side at a sub-threshold edge must NOT become a spread
    # read -- 44.8% on n=422 is the measured losing cell
    # edge = 45.5 + (-44.5) = +1.0 -> HOME, and close_spread < 0 means HOME
    # is the favourite. Sub-threshold AND favourite-pointing. (A first pass
    # at this case used -46.0, giving an edge of -90.5 -- which clears the
    # real spread rule outright and never reaches the floor at all.)
    pf = _quiet(G.compute_primary_play,
                ctx(projected_spread=45.5, close_spread=-44.5,
                    projected_total=140.0, close_total=141.0))
    chk(bool(pf) and pf.get('side'),
        'a favourite-pointing edge still produces a take')
    chk(bool(pf) and pf.get('type') == 'total',
        'but it falls to the TOTAL -- the engine never floors onto the '
        f'favourite spread; got {pf.get("type") if pf else None}')

    # no numbers at all -> still None. Inventing one would be fabrication.
    chk(_quiet(G.compute_primary_play, ctx()) is None,
        'a game with no projection and no market is STILL silent -- 117 of '
        'the 119 residual no-plays are early-November rows where the model '
        'has no projection at all, and a read there would be invented')

    chk(_quiet(G.ncaab_floor_read, ctx(), None, None, None) is None,
        'ncaab_floor_read itself returns None on an empty context')


def test_centre():
    print('\n== the total edge is centred; the spread edge is not ==')
    import ncaab_game_context as G

    # raw edge -4.0: UNDER under the old rule. With the measured -4.6
    # centre it is +0.6 -- no total pick at all, which is the point.
    raw = _quiet(G.compute_primary_play,
                 ctx(projected_total=137.0, close_total=141.0,
                     projected_spread=0.0, close_spread=0.0))
    cen = _quiet(G.compute_primary_play,
                 ctx(projected_total=137.0, close_total=141.0,
                     projected_spread=0.0, close_spread=0.0),
                 total_centre=-4.6)
    chk(bool(raw) and raw.get('type') == 'total'
        and raw.get('side') == 'UNDER' and not raw.get('_floor_read'),
        'uncentred, a -4.0 edge is a real UNDER pick (the old behaviour)')
    chk(bool(cen) and cen.get('_floor_read') is True,
        'centred on -4.6, the same game is only a floor read -- the edge '
        f'was the offset; got {cen}')

    # a genuine OVER relative to the model's own baseline
    over = _quiet(G.compute_primary_play,
                  ctx(projected_total=141.0, close_total=141.0,
                      projected_spread=0.0, close_spread=0.0),
                  total_centre=-4.6)
    chk(bool(over) and over.get('type') == 'total'
        and over.get('side') == 'OVER' and not over.get('_floor_read'),
        'and a game AT the market is a real OVER once the -4.6 offset is '
        f'removed; got {over.get("side") if over else None}')

    chk(G.NCAAB_TOTAL_CENTRE_DAYS == 7,
        'the 7-day window is the one measured at 50.0/50.0 OVER/UNDER')
    chk(G.NCAAB_TOTAL_CENTRE_MIN_N >= 30,
        'and it refuses to centre on a thin median')

    got = []
    _quiet(G.ncaab_total_edge_centre, '2026-12-17',
           fetch=lambda **p: got.append(p) or [])
    chk(got and 'game_date.lt.2026-12-17' in str(got[0]),
        'the centre reads only games STRICTLY BEFORE the slate -- a centre '
        f'containing tonight would be leakage; params were {got}')
    chk(_quiet(G.ncaab_total_edge_centre, '2026-12-16',
               fetch=lambda **p: [{'projected_total': 1, 'close_total': 2}]
               ) is None,
        'under MIN_N it returns None, and callers then use the RAW edge -- '
        'failing open to current behaviour, not to a bad estimate')

    src = io.open(Path(__file__).parent / 'ncaab_game_context.py',
                  encoding='utf-8').read()
    chk('spread CENTRED  all n=979  47.50%' in src,
        'the file records the measurement that says NOT to centre the '
        'spread, so nobody "improves" it symmetrically later')
    chk(not re.search(r'spread_edge\s*-\s*(float\()?total_centre', src),
        'and the spread edge is not centred anywhere in the code')


def test_gate():
    print('\n== a floor read can never reach a betting surface ==')
    from posted_market_gate import refuses_card_placement as rcp

    no, why = rcp({'_floor_read': True, '_unactionable': 'floor read: thin'})
    chk(no is True and 'floor' in (why or '').lower(),
        'a floor read is refused by name')
    # The two keys are pinned SEPARATELY. ncaab_floor_read sets both, so a
    # test that only ever sees both cannot tell which branch is doing the
    # work -- a mutation disabling the `_floor_read` branch survived until
    # this case existed.
    chk(rcp({'_floor_read': True})[0] is True,
        '`_floor_read` alone is enough -- the branch is not carried by '
        '`_unactionable` happening to be set beside it')
    chk(rcp({'_unactionable': 'UNQUOTED: no posted spread'})[0] is True,
        'and so is a posted-market withdrawal -- the key was written since '
        '2026-11-05 and had NO reader until today')
    chk(rcp({'tier': 'PRIME', 'side': 'HOME'})[0] is False,
        'a real pick passes')
    chk(rcp(None)[0] is False and rcp('x')[0] is False,
        'a non-dict does not raise')

    for f in ('generate_sharp_card.py', 'generate_sweat_card.py'):
        s = io.open(Path(__file__).parent / f, encoding='utf-8').read()
        body = '\n'.join(ln for ln in s.splitlines()
                         if not ln.lstrip().startswith('#'))
        chk('refuses_card_placement' in body,
            f'{f} actually CALLS the refusal (not just mentions it in a '
            f'comment, which is how _unactionable sat unread for 6 weeks)')


def main():
    test_floor()
    test_centre()
    test_gate()
    print(f'\n{len(FAILS)} failed' if FAILS else '\nALL PASS')
    return 1 if FAILS else 0


if __name__ == '__main__':
    sys.exit(main())
