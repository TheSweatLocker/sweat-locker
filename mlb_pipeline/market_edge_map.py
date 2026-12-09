#!/usr/bin/env python3
"""THE measured per-(sport, market) edge map, and the publish bar built on it.

== WHY THIS EXISTS ======================================================
ANDY, 2026-12-09: "I dont wnat to kill ml across al sports? In reality we
dont kill anything but midfy how the engine thinks and picks"

Both halves of that are right, and the engine today does neither. It selects
a side by WIN PROBABILITY and ships it at whatever the market charges, which
is why NCAAB sides hit 67.75% straight up and return -11.14%. A high
straight-up rate at a negative ROI is not a broken model; it is a model
answering "who wins" when the only question that pays is "what is mispriced".

So this module does not score picks and does not pick sides. It answers one
question the engine never asks before publishing:

    has this (sport, market) ever been shown to make money, or lose it?

A market whose own record PROVES a loss (negative and past 2 SE on its own
sample) does not get to publish a play. Everything else does. That is the
difference between modifying how it picks and killing a market: the bar is
keyed to each sport's own numbers, so NCAAB's moneyline failing says nothing
about NFL's.

== WHY A STATIC MAP AND NOT A LIVE READ OF surface_records ==============
Reading the live record to decide what to publish is a feedback loop:
suppress a market, its sample stops growing, and the number that justified
the suppression freezes. The registry also measures OUR OWN picks, only ~7%
of which is control-testable (feedback_the_registry_measures_our_picks).

So the map is static and dated, the way spread_convention.CONVENTION is, and
is refreshed only by deliberately re-running the audit below. Each row
carries n and the 2 SE band it was judged against, so a reader can see
whether a verdict was earned or merely asserted
(feedback_verdicts_issued_without_a_sample_size).

== HOW THE MAP WAS MEASURED (2026-12-09) ================================
Every SHIPPED (`_unactionable` not set), priced, graded primary_play since
each sport's season start. Sides graded in THEIR OWN market -- a `type='rl'`
pick graded at the moneyline price is what first made NCAAB dogs read
-38.71% (feedback_a_label_is_not_a_market). Handicaps resolved through
spread_convention.market_home_margin, because NFL is the only sport storing
close_spread as a home MARGIN and hand-rolling that sign turned NFL's true
-1.90% into a fake +20.93%.

    sport   market   record     n     ROI       2SE      verdict
    NCAAB   ml       307-191    498   -12.24%   +/-8.6%  LOSES
    NCAAB   spread     2-16      18   -78.79%  +/-45.3%  LOSES
    NCAAB   rl       107-103    210    -2.73%  +/-13.2%  inconclusive
    NCAAB   total     73-88     161   -13.12%  +/-15.1%  inconclusive
    NBA     ml        44-32      76    -7.47%  +/-22.0%  inconclusive
    NBA     rl       110-115    225    -6.67%  +/-12.8%  inconclusive
    NHL     ml       162-117    279    -1.93%  +/-11.5%  inconclusive
    NHL     rl        41-46      87   -10.03%  +/-20.6%  inconclusive
    NFL     ml        39-16      55    +9.51%  +/-25.9%  inconclusive
    NFL     rl        63-66     129    -6.77%  +/-16.9%  inconclusive
    NCAAF   ml       231-123    354    -1.50%  +/-10.2%  inconclusive
    NCAAF   rl       268-228    496    +3.15%  +/- 8.6%  inconclusive

Only two cells clear. NOTHING is positive past 2 SE in any sport, which is
the honest state of the engine's side selection and the reason this file
contains no promotion logic -- there is nothing measured to promote.
"""
from __future__ import annotations

#: (sport, market) -> (wins, losses, n, roi_pct, two_se_pct, measured_on)
#: `market` is the pick's own `type`, lowercased, after the usual aliases.
EDGE: dict[tuple[str, str], tuple[int, int, int, float, float, str]] = {
    ('NCAAB', 'ml'):     (307, 191, 498, -12.24,  8.6, '2026-12-09'),
    ('NCAAB', 'spread'): (  2,  16,  18, -78.79, 45.3, '2026-12-09'),
    ('NCAAB', 'rl'):     (107, 103, 210,  -2.73, 13.2, '2026-12-09'),
    ('NCAAB', 'total'):  ( 73,  88, 161, -13.12, 15.1, '2026-12-09'),
    ('NBA',   'ml'):     ( 44,  32,  76,  -7.47, 22.0, '2026-12-09'),
    ('NBA',   'rl'):     (110, 115, 225,  -6.67, 12.8, '2026-12-09'),
    ('NHL',   'ml'):     (162, 117, 279,  -1.93, 11.5, '2026-12-09'),
    ('NHL',   'rl'):     ( 41,  46,  87, -10.03, 20.6, '2026-12-09'),
    ('NFL',   'ml'):     ( 39,  16,  55,   9.51, 25.9, '2026-12-09'),
    ('NFL',   'rl'):     ( 63,  66, 129,  -6.77, 16.9, '2026-12-09'),
    ('NCAAF', 'ml'):     (231, 123, 354,  -1.50, 10.2, '2026-12-09'),
    ('NCAAF', 'rl'):     (268, 228, 496,   3.15,  8.6, '2026-12-09'),
}

#: Same aliases the receipt writer uses, so one market does not appear twice
#: under two spellings.
_ALIASES = {'puckline': 'rl', 'pl': 'rl', 'runline': 'rl',
            'over/under': 'total', 'totals': 'total', 'moneyline': 'ml'}


def canon_market(market) -> str:
    m = str(market or '').strip().lower()
    return _ALIASES.get(m, m)


def verdict(sport, market) -> str:
    """'loses' | 'wins' | 'inconclusive' | 'unmeasured'.

    'loses'/'wins' are reserved for a record past its own 2 SE band. An
    unmeasured cell is NEVER 'loses' -- absence of a measurement is not
    evidence of a loss, and a gate that treats it as one goes dark on any
    new sport or market the moment it ships.
    """
    row = EDGE.get((str(sport or '').upper(), canon_market(market)))
    if row is None:
        return 'unmeasured'
    _w, _l, _n, roi, two_se, _d = row
    if roi < 0 and abs(roi) > two_se:
        return 'loses'
    if roi > 0 and roi > two_se:
        return 'wins'
    return 'inconclusive'


def may_publish(sport, market) -> tuple[bool, str]:
    """May the engine publish a PLAY in this (sport, market)? (ok, reason).

    Refuses only a cell whose own record proves a loss. Fails OPEN on
    anything unmeasured or inconclusive.
    """
    v = verdict(sport, market)
    if v != 'loses':
        return True, v
    w, l, n, roi, two_se, when = EDGE[(str(sport).upper(), canon_market(market))]
    return False, ('NO_MEASURED_EDGE: %s %s is %d-%d (n=%d, %+.2f%%, past its '
                   'own 2SE of +/-%.1f%%, measured %s). A market that has been '
                   'shown to lose does not get to publish a play.'
                   % (str(sport).upper(), canon_market(market), w, l, n, roi,
                      two_se, when))


def _self_test() -> int:
    bad = []

    def want(cond, label):
        if not cond:
            bad.append(label)

    # the two cells that clear, and only those, are refused
    want(may_publish('NCAAB', 'ml')[0] is False, 'NCAAB ml should be refused')
    want(may_publish('NCAAB', 'spread')[0] is False, 'NCAAB spread should be refused')
    want(may_publish('NCAAB', 'rl')[0] is True, 'NCAAB rl is inconclusive -> allow')
    want(may_publish('NCAAB', 'total')[0] is True, 'NCAAB total is inconclusive -> allow')

    # Andy's constraint: NCAAB's ml failing must not touch any other sport
    for sp in ('NFL', 'NBA', 'NHL', 'NCAAF'):
        want(may_publish(sp, 'ml')[0] is True, f'{sp} ml must stay publishable')

    # unmeasured fails OPEN, in both directions
    want(may_publish('MLB', 'ml')[0] is True, 'unmeasured sport -> allow')
    want(may_publish('NCAAB', 'first_half')[0] is True, 'unmeasured market -> allow')
    want(verdict('MLB', 'ml') == 'unmeasured', 'MLB ml should read unmeasured')
    want(verdict('WNBA', 'rl') == 'unmeasured', 'unknown sport -> unmeasured')

    # aliases collapse
    want(verdict('NHL', 'puckline') == verdict('NHL', 'rl'), 'puckline -> rl')
    want(verdict('NCAAB', 'moneyline') == verdict('NCAAB', 'ml'), 'moneyline -> ml')
    want(verdict('NCAAB', 'ML') == 'loses', 'case-insensitive market')
    want(verdict('ncaab', 'ml') == 'loses', 'case-insensitive sport')

    # nothing in the map is positive past 2SE today; if that changes, say so
    wins = [k for k in EDGE if verdict(*k) == 'wins']
    want(not wins, f'unexpected proven-winning cells: {wins}')

    # junk input must not raise and must not refuse
    for junk in (None, '', 0, [], {}):
        want(may_publish(junk, junk)[0] is True, f'junk {junk!r} -> allow')

    if bad:
        print('FAIL:')
        for b in bad:
            print('  -', b)
        return 1
    print(f'ok — {len(EDGE)} measured cells, '
          f'{sum(1 for k in EDGE if verdict(*k) == "loses")} refused, '
          f'{len(bad)} failures')
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(_self_test())
