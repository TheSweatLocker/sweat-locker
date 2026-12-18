#!/usr/bin/env python3
"""The read of last resort for NBA / NHL / NFL: a direction, never a bet.

== 2026-12-17 · WHY =======================================================
ANDY: "I can't stress enough of training the engine/jerry reads to have a
take on every game ... something has to give, every day its excuses on why
it can't be done."

NCAAB got this first (ncaab_game_context.ncaab_floor_read, 23.7% silent ->
0) and UFC second (73.9% -> 0). These three were measured at the same time
and were never the headline number, but they are the same defect:

    since 2026-12-01      ctx rows   no side   of those, NO market number
    NCAAF                      61         0                            -
    NFL                        93         3                            0
    NBA                       122         4                            2
    NHL                       165         7                            5

So 7 games across the three carry BOTH a projection and a market number and
still said nothing -- a pure threshold gap. The other 7 have no market number
at all, and the first cut of this module called them "correctly silent,
because a read there would be invented". Half right: inventing a LINE would be
fabrication, but naming a SIDE from our own projection invents nothing. Those
7 now get a sideless read too (step 3), so the no-play count across all four
sports is zero wherever a projection exists.

== THE SIGN IS NOT GUESSED HERE ==========================================
Each sport stores its spread differently, and this module takes none of
that on faith -- it delegates every comparison to `spread_convention`,
which carries the map, the measurements and a self-test. Re-derived
independently today against each sport's own results, and it agrees:

    NBA   (hs-as) + close_spread -> home_covered   402/402   100.00%
    NHL   (hs-as) + close_spread -> home_covered   536/536   100.00%
    NFL   (hs-as) - close_spread -> home_covered  7282/7282  100.00%

NFL is the opposite sign from the other two, and a first pass at the NFL
measurement using `+` read 71.08% and looked like a model bias. It was the
formula ([[feedback_ncaaf_signs_the_spread_like_ncaab]]).

== AND THE DE-MEANING THAT NCAAB NEEDED, THESE DO NOT ====================
NCAAB's total edge carries a -4.60 median and centring it on a trailing
median was worth +1.71pp. The same test on these three, walk-forward, graded
on covers:

    sport   lean_home median        raw         centred
    NBA         +2.60 (sd 5.60)   48.07% n=285  48.39% n=279
    NHL         -0.36 (sd 1.22)   65.83% n=120  65.65% n=131
    NFL         +0.93 (sd 5.64)   47.27% n= 55  47.46% n= 59

Centring moves nothing (+0.32 / -0.18 / +0.19 pp) because their offsets are
small against their own spread. So it is NOT applied here. One correction
copied across four sports because it helped in one is the mistake this
whole exercise has been about.

NOTHING HERE IS AN EDGE. NBA 48.07% and NFL 47.27% are under a coin flip at
their rule's own threshold. The read exists so the app is never blank; the
`_unactionable` marker keeps it off every betting surface, where
posted_market_gate.refuses_card_placement is already read by both card
builders.

    python floor_read.py        # self-test
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

#: Sports this module will build a read for. NCAAB has its own
#: (ncaab_floor_read) because it ALSO centres the total and refuses the
#: favourite spread on a measurement these sports have no equivalent of;
#: UFC's lives in its synthesis because a fight has no line at all.
SUPPORTED = ('NBA', 'NHL', 'NFL', 'NCAAF')


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def build(sport: str, ctx: dict) -> dict | None:
    """A floor read for `ctx`, or None when there is nothing to read.

    Three tiers, each one a step further from the market:
      1. spread  -- projection vs posted spread, via spread_convention
      2. total   -- projection vs posted total
      3. ml      -- projection ALONE, no number shown, only when no market
                    number is posted at all

    None is returned only when there is no projection either. Inventing a
    LINE is the one thing this must not do; naming a SIDE from our own
    number is not inventing anything.
    """
    sport = str(sport or '').upper()
    if sport not in SUPPORTED or not isinstance(ctx, dict):
        return None
    home = ctx.get('home_team') or 'Home'
    away = ctx.get('away_team') or 'Away'
    cs = ctx.get('close_spread')
    if cs is None:
        cs = ctx.get('open_spread')
    ct = ctx.get('close_total')
    if ct is None:
        ct = ctx.get('open_total')
    ps = ctx.get('projected_spread')
    pt = ctx.get('projected_total')

    def _mark(pp, why):
        pp['tier'] = 'COVERAGE'
        pp['_floor_read'] = True
        # The existing "visible but never bettable" marker, not a new word.
        # Both card builders read it via
        # posted_market_gate.refuses_card_placement.
        pp['_unactionable'] = f'floor read: {why}'
        pp['signal_floor'] = 0
        pp['_engine'] = 'floor_read'
        try:
            from sweat_dates import et_today as _et
            pp['_unactionable_at'] = _et()
        except Exception:                                      # noqa: BLE001
            pass
        return pp

    # 1. the spread, via the sport's OWN convention
    if ps is not None and cs is not None:
        try:
            import spread_convention as SC
            lean = SC.lean_home(sport, ps, cs)
        except Exception:                                      # noqa: BLE001
            lean = None
        if lean is not None and lean != 0:
            side = 'HOME' if lean > 0 else 'AWAY'
            team = home if side == 'HOME' else away
            # ══ THE DISPLAYED LINE FOLLOWS THE SAME CONVENTION ═════════
            # A first pass used `cs if HOME else -cs`, which is the
            # HANDICAP form, and so labelled the three real NFL games
            # "GB +2.5", "NE +2.5", "SF +1.5" -- every one of them a
            # favourite shown as a dog, because NFL stores close_spread as
            # a home MARGIN. Deriving it from market_home_margin makes the
            # label right in all four sports by construction instead of by
            # the sport happening to share NBA's convention.
            _mhm = SC.market_home_margin(sport, cs)
            line = (None if _mhm is None
                    else (-_mhm if side == 'HOME' else _mhm))
            return _mark({
                'type': 'spread',
                'side': side,
                'line': round(line, 1) if line is not None else None,
                'label': (f'{team} {line:+g}' if line is not None
                          else f'{team} spread'),
                'sub': (f'Thin read — our number likes {team} by '
                        f'{abs(lean):.1f} more than the market, below what '
                        f'the {sport} rules publish. Not a bet.'),
            }, f'{sport} spread lean {lean:+.2f}, not selected by the '
               f'spread rule')

    # 2. the total
    if pt is not None and ct is not None:
        e = _f(pt) - _f(ct)
        if e != 0:
            side = 'OVER' if e > 0 else 'UNDER'
            return _mark({
                'type': 'total',
                'side': side,
                'line': _f(ct),
                'label': f'{side.title()} {_f(ct):g}',
                'sub': (f'Thin read — model {_f(pt):.1f} against a market '
                        f'{_f(ct):g}, below what the {sport} rules publish. '
                        f'Not a bet.'),
            }, f'{sport} total edge {e:+.2f}, not selected by the total rule')

    # ══ 3. PROJECTION ONLY, NO MARKET NUMBER ANYWHERE ═════════════════
    # The first cut of this module stopped at step 2 and called the
    # remaining 7 of 14 "correctly silent, because a read there would be
    # invented". Half right. Inventing a LINE would be fabrication -- but
    # naming a SIDE from our own projection invents nothing; the number is
    # already ours. NBA's own ensemble has always done exactly this: on
    # 12-19/12-20, with close_spread NULL on every row, it shipped
    # "Charlotte Hornets ML", "Atlanta Hawks ATS" and "Over".
    #
    # So this tier names the side and carries NO number at all -- no line,
    # no price. It says who our number likes, not what the market offers,
    # and the distinction is visible in the label ("DET ML", never
    # "DET -1.5").
    #
    # 5 NHL games on 12-19..12-22 are here, with margins from 0.17 to 0.60
    # goals. A 0.17-goal lean is a coin flip and this read says so. It is
    # COVERAGE and `_unactionable` like every other floor read, so it
    # reaches the app and no betting surface.
    #
    # type 'ml' is safe past model_edge.apply_to_pick: that function looks
    # up a price and returns untouched when edge_pp is None, which it is
    # here because a floor read carries no conviction.
    #
    # GATED ON THE MARKET BEING ABSENT, not merely on the earlier tiers
    # declining. Without that guard it fired on a game where the market IS
    # posted and our number agrees with it exactly (ps -1.5 against cs -1.5,
    # total 220 against 220) -- and then printed "no market number is posted
    # for this game yet", which was simply false. A model that agrees with
    # the market to the half-point has no disagreement to report, and that
    # is a different thing from having no market at all.
    if ps is not None and cs is None and ct is None:
        try:
            import spread_convention as SC
            mhm = SC.model_home_margin(sport, ps)
        except Exception:                                      # noqa: BLE001
            mhm = None
        if mhm is not None and mhm != 0:
            side = 'HOME' if mhm > 0 else 'AWAY'
            team = home if side == 'HOME' else away
            return _mark({
                'type': 'ml',
                'side': side,
                'line': None,
                'label': f'{team} ML',
                'sub': (f'Thin read — no {sport} market number is posted for '
                        f'this game yet, so this is our projection alone: it '
                        f'has {team} by {abs(mhm):.2f}. Not a bet.'),
            }, f'{sport} projection-only lean {mhm:+.2f}, no market posted')

    # 4. no projection either. Nothing honest can be said and nothing is.
    return None


def _self_test() -> int:
    fails = []

    def chk(c, label):
        print(f'  {"ok  " if c else "FAIL"} {label}')
        if not c:
            fails.append(label)

    # NBA stores projected_spread as a home HANDICAP: cs - ps is the home
    # lean, so a model handicap MORE negative than the market likes home.
    nba = build('NBA', {'home_team': 'MIN', 'away_team': 'LAL',
                        'projected_spread': -3.3, 'close_spread': -1.5,
                        'projected_total': 226.7, 'close_total': 225.5})
    chk(nba and nba['type'] == 'spread' and nba['side'] == 'HOME',
        f'NBA: a -3.3 model handicap against a -1.5 market leans HOME; '
        f'got {nba and nba.get("side")}')
    chk(nba and nba.get('line') == -1.5,
        f'and the line is the HOME number; got {nba and nba.get("line")}')

    # NFL stores close_spread as a home MARGIN: ps - cs is the home lean.
    nfl = build('NFL', {'home_team': 'GB', 'away_team': 'HOU',
                        'projected_spread': 2.82, 'close_spread': 2.5,
                        'projected_total': 44.5, 'close_total': 42.5})
    chk(nfl and nfl['side'] == 'HOME',
        f'NFL: 2.82 against a 2.5 market leans HOME under ps-cs; '
        f'got {nfl and nfl.get("side")}')
    chk(nfl and nfl.get('line') == -2.5,
        'and GB laying 2.5 is labelled -2.5, NOT +2.5 -- NFL stores '
        f'close_spread as a home MARGIN; got {nfl and nfl.get("line")}')

    nhl = build('NHL', {'home_team': 'PHI', 'away_team': 'DET',
                        'projected_spread': 0.22, 'close_spread': -1.5,
                        'projected_total': 6.01, 'close_total': 5.5})
    chk(nhl and nhl['side'] == 'AWAY',
        f'NHL: ps+cs = -1.28 leans AWAY; got {nhl and nhl.get("side")}')
    chk(nhl and nhl.get('line') == 1.5,
        'and DET, the dog off a -1.5 home line, is labelled +1.5; '
        f'got {nhl and nhl.get("line")}')

    for pp in (nba, nfl, nhl):
        chk(pp and pp['tier'] == 'COVERAGE' and pp.get('_floor_read') is True
            and pp.get('_unactionable') and pp.get('signal_floor') == 0,
            'every floor read is marked unbettable')
        break

    from posted_market_gate import refuses_card_placement as rcp
    chk(all(rcp(p)[0] for p in (nba, nfl, nhl) if p),
        'and the shared card gate refuses all of them')

    # no market -> the total, then nothing. Never an invented number.
    t = build('NBA', {'home_team': 'A', 'away_team': 'B',
                      'projected_total': 230.0, 'close_total': 225.5})
    chk(t and t['type'] == 'total' and t['side'] == 'OVER',
        'with no spread it falls to the total')
    chk(build('NBA', {'home_team': 'A', 'away_team': 'B'}) is None,
        'with no projection AND no market it returns None')
    pm = build('NHL', {'home_team': 'NSH', 'away_team': 'WPG',
                       'projected_spread': 0.17, 'projected_total': 6.17})
    chk(pm and pm['type'] == 'ml' and pm['side'] == 'HOME'
        and pm['line'] is None and pm['label'] == 'NSH ML',
        'with a projection and NO market it names the side and shows NO '
        f'number; got {pm and pm.get("label")!r} line={pm and pm.get("line")}')
    agree = build('NBA', {'home_team': 'A', 'away_team': 'B',
                          'projected_spread': -1.5, 'close_spread': -1.5,
                          'projected_total': 220.0, 'close_total': 220.0})
    chk(agree is None,
        'but a posted market we agree with to the half-point is NOT a '
        '"no market posted" read -- it stays silent')
    chk(build('MLB', {'projected_spread': 1, 'close_spread': 1}) is None,
        'an unsupported sport abstains rather than guessing its sign')
    chk(build('NCAAB', {'projected_spread': 1, 'close_spread': 1}) is None,
        'NCAAB is deliberately excluded -- it has its own floor read that '
        'also centres the total and refuses the favourite')
    chk(build('NBA', None) is None, 'a non-dict does not raise')

    print(f'\n{len(fails)} failed' if fails else '\nALL PASS')
    return 1 if fails else 0


if __name__ == '__main__':
    raise SystemExit(_self_test())
