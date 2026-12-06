"""The Fade wins a SPREAD collision, and only a spread collision.

══ WHY THIS EXISTS ═══════════════════════════════════════════════════════
`consistency_watchdog.cross_surface_opposite_sides` was CRITICAL on an NBA
game: fade on Orlando, sweat_card on Cleveland. Measured 2026-09-01..12-06,
it is systemic, not a glitch -- every opposite-side collision between the
Fade and a curated surface is on the SPREAD market, 11 of 11 (six vs
sweat_card, five vs sharp_card, NBA and NCAAF), and in every one the Fade
took the DOG while the curated surface took the FAVOURITE. The pair goes
exactly 1-1 by construction, so the vig is a guaranteed loss.

Andy asked whether the Fade should win because it is better. On the market
that collides, yes, decisively (graded, posted odds):

    fade / rl        84-64   56.8% (+-4.1)   ROI  +7.93%   n=147
    sharp_card / rl  70-73   49.0% (+-4.2)   ROI  -4.19%   n=119
    sweat_card / rl  32-42   43.2% (+-5.8)   ROI -14.02%   n=62

But NOT anywhere else, which is the part this test exists to hold:

    fade / total     31-35   47.0% (+-6.2)   ROI  -8.82%   n=66
    sweat_card/total 43-20   68.3% (+-6.3)   ROI +30.30% at -110, n=63
    sharp_card / ml 133-76   63.6% (+-3.5)   ROI  +5.43%   n=204

and the Fade has no graded `ml` cell at all. Widening this gate to "the
Fade wins every collision" would hand totals to a -8.82% surface. The
head-to-head record is deliberately unused: fade 5-6 vs curated 6-5 on
n=11, both +-15.1, which decides nothing.

No network, no writes.

Usage:
    python test_fade_collision_gate.py
"""
from __future__ import annotations

import importlib.util
import io
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load():
    os.environ.setdefault('SUPABASE_URL', 'https://example.invalid')
    os.environ.setdefault('SUPABASE_KEY', 'test-key-not-used')
    spec = importlib.util.spec_from_file_location(
        'dg', str(HERE / 'defensive_gates.py'))
    m = importlib.util.module_from_spec(spec)
    sys.modules['dg'] = m
    spec.loader.exec_module(m)
    return m


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:                                          # noqa: BLE001
        pass
    dg = _load()
    g = dg.apply_fade_collision_gate
    cases = []

    # The gate reads the Fade's PUBLISHED plays, not the unrelated
    # `consensus_fade_*` columns -- the first version of it read those and
    # would have withdrawn 0 of 640 spread picks, because three of the five
    # context tables do not even have them. The cache is seeded directly so
    # these cases exercise the gate without a network read.
    GD, GID = '2026-12-06', 'gid-abc'
    dg._FADE_SIDES_CACHE[('NBA', GD)] = {(GID, 'rl'): 'HOME'}
    dg._FADE_SIDES_CACHE[('NHL', GD)] = {(GID, 'rl'): 'HOME'}
    dg._FADE_SIDES_CACHE[('NCAAF', GD)] = {}           # Fade published none
    dg._FADE_SIDES_CACHE[('NFL', GD)] = None           # the read FAILED

    def ctx(sport='NBA', gid=GID):
        return {'sport': sport, 'game_date': GD, 'game_id': gid}

    FADE_HOME = ctx('NBA')
    NO_FADE = ctx('NCAAF')                 # Fade has no play on this game
    UNREADABLE = ctx('NFL')                # the Fade read failed

    def sp(side, market='rl', tier='STRONG', conv=72):
        return {'type': market, 'side': side, 'label': f'{side} -4.5',
                'line': -4.5, 'tier': tier, 'conviction': conv}

    # ── the collision it exists for ─────────────────────────────────────
    out = g(sp('AWAY'), FADE_HOME, sport='NBA')
    cases.append(('an opposing spread is withdrawn',
                  out.get('conviction') == 0
                  and out.get('tier') == 'COVERAGE'
                  and '_fade_collision' in out))
    cases.append(('the withdrawal records both sides and the why',
                  out['_fade_collision'].get('withdrawn_side') == 'AWAY'
                  and out['_fade_collision'].get('fade_side') == 'HOME'
                  and 'n=147' in out['_fade_collision'].get('why', '')))
    cases.append(('the side/label/line are NOT rewritten onto the fade side',
                  out.get('side') == 'AWAY'
                  and out.get('label') == 'AWAY -4.5'
                  and out.get('line') == -4.5))

    # ── everything it must not touch ────────────────────────────────────
    same = sp('HOME')
    cases.append(('a spread the Fade AGREES with is untouched',
                  g(same, FADE_HOME, sport='NBA') == same))
    nof = sp('AWAY')
    cases.append(('the Fade having no play on the game -> untouched',
                  g(nof, NO_FADE, sport='NCAAF') == nof))
    # A context with no game_date/game_id cannot be judged at all. That is
    # a loud skip, not a silent pass: the whole reason this gate stamps
    # `_fade_collision_skipped` is that three sports once ran ungated for
    # two months because an unjudgeable pick looked like a clean one.
    cases.append(('a context with no game_date skips loudly',
                  '_fade_collision_skipped' in g(nof, {}, sport='NBA')))
    cases.append(('that skip leaves the pick itself untouched',
                  g(nof, {}, sport='NBA').get('conviction') == 72
                  and '_fade_collision' not in g(nof, {}, sport='NBA')))
    cases.append(('a FAILED Fade read skips loudly, it does not pass as '
                  '"no play"',
                  '_fade_collision_skipped' in g(sp('AWAY'), UNREADABLE,
                                                 sport='NFL')))
    cases.append(('a None pick stays None', g(None, FADE_HOME) is None))

    # Market scoping: the measurement only supports spreads.
    tot = {'type': 'total', 'side': 'UNDER', 'label': 'Under 150.5',
           'tier': 'STRONG', 'conviction': 70}
    cases.append(('a TOTAL is untouched (fade/total is -8.82%, n=66)',
                  g(tot, FADE_HOME, sport='NBA') == tot))
    ml = {'type': 'ml', 'side': 'AWAY', 'label': 'Orlando ML',
          'tier': 'STRONG', 'conviction': 70}
    cases.append(('a MONEYLINE is untouched (fade has no graded ml cell)',
                  g(ml, FADE_HOME, sport='NBA') == ml))

    # Every spread spelling the codebase uses must be governed.
    for mk in ('rl', 'spread', 'puckline', 'pl'):
        o = g(sp('AWAY', market=mk), ctx('NHL'), sport='NHL')
        if o.get('conviction') != 0:
            cases.append((f'market {mk!r} must be governed', False))
            break
    else:
        cases.append(('every spread spelling is governed '
                      '(rl/spread/puckline/pl)', True))
    cases.append(('total and ml are NOT in the governed set',
                  'total' not in dg.FADE_COLLISION_MARKETS
                  and 'ml' not in dg.FADE_COLLISION_MARKETS))

    # ── the loud-skip and the kill switch ───────────────────────────────
    noside = {'type': 'rl', 'side': None, 'label': 'Orlando +4.5',
              'tier': 'STRONG', 'conviction': 70}
    o = g(noside, FADE_HOME, sport='NBA')
    cases.append(('an unreadable side SKIPS LOUDLY rather than silently',
                  '_fade_collision_skipped' in o
                  and o.get('conviction') == 70))

    _prev = dg.FADE_COLLISION_GATE
    try:
        dg.FADE_COLLISION_GATE = False
        o = g(sp('AWAY'), FADE_HOME, sport='NBA')
        cases.append(('FADE_COLLISION_GATE=0 disables it entirely',
                      o.get('conviction') == 72 and '_fade_collision' not in o))
    finally:
        dg.FADE_COLLISION_GATE = _prev

    # A truthy string flag must work too: a jsonb read can hand back 'true'.
    # The index is cached per (sport, date): a second call must not re-read.
    _before = dict(dg._FADE_SIDES_CACHE)
    g(sp('AWAY'), FADE_HOME, sport='NBA')
    cases.append(('the per-date index is cached, not re-read per pick',
                  dg._FADE_SIDES_CACHE == _before))
    # A game the Fade did not play, on a date where it played others.
    cases.append(('another game on a faded date is untouched',
                  g(sp('AWAY'), ctx('NBA', 'gid-other'), sport='NBA')
                  == sp('AWAY')))

    # ── wiring: defined is not the same as called ───────────────────────
    src = io.open(HERE / 'defensive_gates.py', encoding='utf-8').read()
    code = '\n'.join(l for l in src.split('\n')
                     if not l.lstrip().startswith('#'))
    calls = code.count('apply_fade_collision_gate(pp, ctx, sport=sport)')
    dogs = code.count('apply_ml_dog_corroboration_gate(pp, ctx, sport=sport)')
    cases.append((f'wired into as many chains as the dog gate '
                  f'({calls} vs {dogs})',
                  calls >= 2 and calls == dogs))

    bad = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(f'  {"PASS" if ok else "FAIL"}  {n}')
    print(f'  {len(cases) - len(bad)}/{len(cases)} passed')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(main())
