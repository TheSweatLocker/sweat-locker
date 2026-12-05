# -*- coding: utf-8 -*-
"""A signal measured BELOW its bar must not collect the ramp-up prior.

edge_weight ordered its checks so the sample floor came first:

    if n < SAMPLE_MIN_N:   return RAMP_UP_PRIOR     # 0.50
    ...
    if hit_rate - bar <= 0: return 0.0

so a signal with a KNOWN hit rate under its own break-even never reached
the second test when its sample was small -- it took 0.50, the largest
weight the function emits, which is four times the 0.124 a measured-good
signal earns at n=40 with 1pp of edge.

Measured in signal_registry on 2026-12-04: 303 rows qualified (MLB 187,
NFL 70, NCAAF 13, NCAAB 13, NHL 9, UFC 7, NBA 4). The worst NFL cases were
injury_out at 9.5% right on n=21, injury_body_part at 9.1% on n=22, and
COHORT_NFL_HEAVY_HOME_DOG at 16.7% on n=24 -- 4-20 on signal_was_right,
z=-3.27, the only NFL signal with a significant verdict, kept at full
weight purely because 24 < 25.

This pins the ORDER. It makes no network call and writes nothing.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault('ENSEMBLE_WEIGHT_VERSION', 'v1')

import ensemble_scorer as ES                                    # noqa: E402

BE = ES.BREAKEVEN
MIN_N = ES.SAMPLE_MIN_N
RAMP = ES.RAMP_UP_PRIOR


def main():
    fails = []

    def check(label, got, want, exact=True):
        ok = (got == want) if exact else want(got)
        if not ok:
            fails.append(f'{label}: got {got!r}, want {want!r}')

    # ── the bug: measured bad on a small sample took the max prior ──
    check('16.7% on n=24 (HEAVY_HOME_DOG) earns nothing',
          ES.edge_weight(0.167, 24), 0.0)
    check('9.5% on n=21 (injury_out) earns nothing',
          ES.edge_weight(0.095, 21), 0.0)
    check('9.1% on n=22 (injury_body_part) earns nothing',
          ES.edge_weight(0.091, 22), 0.0)
    # exactly at the bar is not an edge
    check('exactly at breakeven earns nothing',
          ES.edge_weight(BE, MIN_N - 1), 0.0)
    check('a hair under the bar earns nothing',
          ES.edge_weight(BE - 0.001, MIN_N - 1), 0.0)

    # ── the ramp-up must SURVIVE for a signal that is measured GOOD but
    # ── thin. That is the case it was built for and must not regress.
    check('measured ABOVE the bar on a thin sample still ramps',
          ES.edge_weight(BE + 0.10, MIN_N - 1), RAMP)
    check('a hair over the bar on a thin sample still ramps',
          ES.edge_weight(BE + 0.001, MIN_N - 1), RAMP)

    # ── and an entirely UNMEASURED signal is untouched by this change ──
    check('no hit_rate at all still takes the floor',
          ES.edge_weight(None, 0, tier='VALIDATED'),
          ES.UNMEASURED_FLOOR)
    check('n=0 with a hit_rate still takes the floor',
          ES.edge_weight(0.90, 0, tier='VALIDATED'),
          ES.UNMEASURED_FLOOR)

    # ── ANTI_VALIDATED still short-circuits ahead of everything ──
    check('ANTI_VALIDATED earns nothing even when measured good',
          ES.edge_weight(0.90, 500, tier='ANTI_VALIDATED'), 0.0)

    # ── mature signals are unchanged either side of the bar ──
    check('mature and below the bar earns nothing',
          ES.edge_weight(BE - 0.05, 400), 0.0)
    check('mature and above the bar earns something',
          ES.edge_weight(BE + 0.05, 400), lambda v: 0.0 < v <= 1.0, exact=False)

    # ── the inversion itself must be gone: being measured-bad must never
    # ── pay more than being measured-good
    bad_thin = ES.edge_weight(0.167, 24)
    good_mature = ES.edge_weight(BE + 0.01, 40)
    check('measured-bad never outweighs measured-good',
          bad_thin < good_mature or (bad_thin == 0.0 and good_mature >= 0.0),
          True)
    if bad_thin > good_mature:
        fails.append(f'INVERTED: bad-thin {bad_thin} > good-mature {good_mature}')

    # ── the per-market bar is respected, not a flat constant ──
    # ml needs ~58.3%, rl/total ~52.4%. 55% is good for rl, bad for ml.
    check('55% clears the rl bar on a thin sample',
          ES.edge_weight(0.55, MIN_N - 1, breakeven=0.5238), RAMP)
    check('55% does NOT clear the ml bar on a thin sample',
          ES.edge_weight(0.55, MIN_N - 1, breakeven=0.5833), 0.0)

    # ── the shipped source must still carry the reorder ──
    try:
        import io
        raw = io.open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   'ensemble_scorer.py'),
                      encoding='utf-8').read()
        src = '\n'.join(ln for ln in raw.splitlines()
                        if not ln.lstrip().startswith('#'))
        i_bar = src.find('if hit_rate <= _bar_pre:')
        i_ramp = src.find('if n < SAMPLE_MIN_N:')
        if i_bar < 0:
            fails.append('the pre-ramp breakeven test is gone from '
                         'ensemble_scorer')
        elif 0 <= i_ramp < i_bar:
            fails.append('the sample floor is back AHEAD of the breakeven '
                         'test -- a measured-bad thin signal can take the '
                         'ramp-up prior again')
    except Exception as ex:                                      # noqa: BLE001
        fails.append(f'could not read ensemble_scorer.py: {ex}')

    if fails:
        print('FAIL — edge_weight bad-measurement ordering')
        for f in fails:
            print(f'   {f}')
        sys.stderr.write('edge_weight ordering guard FAILED:\n')
        for f in fails:
            sys.stderr.write(f'   {f}\n')
        return 1
    print('all edge_weight ordering cases pass (measured-bad earns 0 at any '
          'n; the ramp-up survives for measured-good thin signals)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
