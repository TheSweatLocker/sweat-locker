#!/usr/bin/env python3
"""NBA / NHL / NFL / NCAAF: a game with a number always has a direction.

Companion to test_every_game_gets_a_take.py (NCAAB) and
test_ufc_pass_still_has_a_take.py (UFC). Same directive, different engines:

ANDY 2026-12-17: "I can't stress enough of training the engine/jerry reads
to have a take on every game ... something has to give, every day its
excuses on why it can't be done."

What this pins, and why each pin exists:

 1. THE SIGN. The whole point of floor_read is that it never guesses a
    sport's spread convention -- it asks spread_convention. A first pass
    hardcoded the handicap form and labelled all three real NFL games as
    dogs when every one of them was a favourite. Two checks pin the label
    in both directions.

 2. REACHABILITY, through the real entry point and not a copy of it. The
    NCAAB version of this bug was a gate placed after an early return;
    here the same hazard is _apply_ensemble, which returns in three places
    -- and the two that matter are exactly the ones that leave
    primary_play empty. So this calls nba_game_context.upsert and
    nhl_game_context.upsert_context with dry_run=True and asserts the row
    came back with a read. A test against floor_read.build alone would
    pass with the call site deleted.

 3. IT NEVER OVERWRITES A REAL PICK.

 4. IT NEVER INVENTS A NUMBER. 7 of the 14 silent games measured on
    12-01..17 have no market number at all, and they must stay silent.

 5. IT IS NEVER BETTABLE. Via the shared posted_market_gate both card
    builders already read.

    python test_every_game_gets_a_take_3sport.py
"""
from __future__ import annotations

import contextlib
import io
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

FAILS: list[str] = []


def chk(cond, label):
    print(f'  {"ok  " if cond else "FAIL"} {label}')
    if not cond:
        FAILS.append(label)


def _quiet(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*a, **kw)
    return buf.getvalue()


def main() -> int:
    import floor_read as FR

    print('\n1. the sign comes from spread_convention, never from a guess')
    # NFL stores close_spread as a home MARGIN; NBA/NHL/NCAAF as a handicap.
    nfl = FR.build('NFL', {'home_team': 'GB', 'away_team': 'HOU',
                           'projected_spread': 2.82, 'close_spread': 2.5})
    chk(nfl and nfl['side'] == 'HOME' and nfl['line'] == -2.5,
        'NFL: GB laying 2.5 is labelled -2.5, not +2.5 '
        f'(got {nfl and nfl.get("line")})')
    nba = FR.build('NBA', {'home_team': 'MIN', 'away_team': 'LAL',
                           'projected_spread': -4.4, 'close_spread': 1.5})
    chk(nba and nba['side'] == 'HOME' and nba['line'] == 1.5,
        'NBA: MIN getting 1.5 is labelled +1.5 '
        f'(got {nba and nba.get("line")})')
    nhl = FR.build('NHL', {'home_team': 'PHI', 'away_team': 'DET',
                           'projected_spread': 0.22, 'close_spread': -1.5})
    chk(nhl and nhl['side'] == 'AWAY' and nhl['line'] == 1.5,
        'NHL: DET off a -1.5 home line is the +1.5 dog '
        f'(got {nhl and nhl.get("side")} {nhl and nhl.get("line")})')
    ncf = FR.build('NCAAF', {'home_team': 'Tulane', 'away_team': 'Memphis',
                             'projected_spread': 1.0, 'close_spread': -3.5})
    chk(ncf is not None and ncf['side'] == 'AWAY',
        'NCAAF signs like NCAAB, not like NFL, despite NFL-style column '
        f'names (got {ncf and ncf.get("side")})')

    print('\n2. the call sites are REACHABLE -- through the real entry point')
    _base = {'game_id': 'ZZ_guard_test', 'game_date': '2026-12-18',
             'projected_total': 226.7, 'close_total': 225.5}
    import nba_game_context as NBA
    r = {**_base, 'home_team': 'MIN', 'away_team': 'LAL',
         'projected_spread': -3.3, 'close_spread': -1.5}
    _quiet(NBA.upsert, [r], dry_run=True)
    pp = r.get('primary_play') or {}
    chk(pp.get('_floor_read') is True and pp.get('side') == 'HOME',
        'nba_game_context.upsert gives a silent row a read '
        f'(got {pp.get("label")!r})')

    import nhl_game_context as NHL
    r2 = {**_base, 'home_team': 'PHI', 'away_team': 'DET',
          'projected_spread': 0.22, 'close_spread': -1.5,
          'projected_total': 6.01, 'close_total': 5.5}
    _quiet(NHL.upsert_context, [r2], dry_run=True)
    pp2 = r2.get('primary_play') or {}
    chk(pp2.get('_floor_read') is True and pp2.get('side') == 'AWAY',
        'nhl_game_context.upsert_context gives a silent row a read '
        f'(got {pp2.get("label")!r})')

    # NFL/NCAAF build_row needs a live event payload, so pin the PLACEMENT
    # instead: after BOTH primary_play branches. Inside the ensemble branch
    # it would miss the legacy path; before them it would be overwritten.
    for mod, legacy in (('nfl_game_context.py',
                         'legacy_nfl_compute_primary_play'),
                        ('ncaaf_game_context.py',
                         'legacy_ncaaf_compute_primary_play')):
        src = Path(__file__).parent.joinpath(mod).read_text(encoding='utf-8')
        i_legacy = src.find(legacy)
        i_floor = src.find("_FR.build(")
        chk(i_legacy > 0 and i_floor > i_legacy,
            f'{mod}: the floor read sits AFTER both primary_play branches, '
            f'so the legacy path is covered too')

    print('\n3. it never overwrites a real pick')
    real = {**_base, 'home_team': 'MIN', 'away_team': 'LAL',
            'projected_spread': -3.3, 'close_spread': -1.5,
            'primary_play': {'type': 'spread', 'side': 'AWAY',
                             'tier': 'PRIME', 'label': 'LAL +1.5'}}
    _quiet(NBA.upsert, [real], dry_run=True)
    chk(real['primary_play'].get('tier') == 'PRIME'
        and real['primary_play'].get('side') == 'AWAY'
        and not real['primary_play'].get('_floor_read'),
        'a PRIME pick survives the floor-read pass untouched')

    print('\n4. it never invents a NUMBER -- but a side is not a number')
    pm = FR.build('NBA', {'home_team': 'DAL', 'away_team': 'CHI',
                          'projected_spread': -5.4})
    chk(pm and pm['type'] == 'ml' and pm['line'] is None
        and pm['label'] == 'DAL ML',
        'a projection with NO market names the side and shows NO line -- '
        f'inventing a line is the fabrication, naming a side is not '
        f'(got {pm and pm.get("label")!r} line={pm and pm.get("line")})')
    chk(pm and 'no NBA market number is posted' in str(pm.get('sub')),
        'and it says so in the words the user reads')
    chk(FR.build('NBA', {'home_team': 'A', 'away_team': 'B'}) is None,
        'no numbers at all returns None')
    chk(FR.build('NBA', {'home_team': 'A', 'away_team': 'B',
                         'projected_spread': 0.0}) is None,
        'a projection of exactly zero has no side to name')
    chk(FR.build('MLB', {'projected_spread': 1, 'close_spread': 2}) is None
        and FR.build('NCAAB', {'projected_spread': 1,
                               'close_spread': 2}) is None,
        'an unsupported sport abstains rather than guessing its sign')
    zero = FR.build('NBA', {'home_team': 'A', 'away_team': 'B',
                            'projected_spread': -1.5, 'close_spread': -1.5,
                            'projected_total': 220.0, 'close_total': 220.0})
    chk(zero is None,
        'a market we agree with to the half-point is NOT a '
        '"no market posted" read -- it stays silent rather than printing '
        'a false reason')

    print('\n5. and it is never bettable')
    from posted_market_gate import refuses_card_placement as rcp
    reads = [p for p in (nfl, nba, nhl, ncf, pp, pp2, pm) if p]
    chk(len(reads) == 7, f'7 reads built, got {len(reads)}')
    chk(all(rcp(p)[0] for p in reads),
        'the shared card gate refuses every one of them')
    chk(all(p.get('tier') == 'COVERAGE' and p.get('signal_floor') == 0
            and p.get('_unactionable') for p in reads),
        'and each is COVERAGE / signal_floor 0 / _unactionable')
    # _floor_read ALONE must be enough. The UFC version of this test missed
    # a mutation because the read set both keys and the gate read the other.
    chk(rcp({'type': 'spread', 'side': 'HOME', '_floor_read': True})[0],
        '_floor_read alone is refused, without _unactionable')

    print('\n6. and it reaches jerry_reads with NO score attached')
    # The floor read sets no conviction. But the dual write only overrides
    # `conviction` from primary_play, so when primary_play has none the
    # field keeps whatever the LANGUAGE MODEL wrote. Read back on 12-18,
    # eight NCAAB floor reads carried 50 and two carried 53 and 58 -- prose
    # rendered as a score, on reads measured at roughly a coin flip.
    from jerry_reads_dual_write import enforce_primary_play_alignment as E
    _parsed = {'call_market': 'ml', 'call_side': 'HOME', 'call_line': None,
               'call_text': 'NSH ML', 'conviction': 58,
               'short_read': 'Nashville looks the better side here.'}
    _fl = FR.build('NHL', {'home_team': 'NSH', 'away_team': 'WPG',
                           'projected_spread': 0.17})
    _out = E('NHL', dict(_parsed),
             {'home_team': 'NSH', 'away_team': 'WPG', 'primary_play': _fl})
    chk(_out.get('conviction') is None,
        'a floor read is written with conviction NULL, not the LLM\'s 58 '
        f'(got {_out.get("conviction")!r})')
    chk(_out.get('conviction') != 0,
        'and NULL rather than 0 -- zero already means "the engine WITHDREW '
        'this pick", and a falsy zero renders as a confidence')
    chk(_out.get('call_text') == 'NSH ML',
        'while the take itself still ships')
    _real = E('NHL', dict(_parsed),
              {'home_team': 'NSH', 'away_team': 'WPG',
               'primary_play': {'type': 'ml', 'side': 'HOME',
                                'tier': 'COVERAGE', 'label': 'NSH ML',
                                'conviction': 61}})
    chk(_real.get('conviction') == 61,
        'a REAL COVERAGE pick keeps its own conviction -- the rule targets '
        f'floor reads only (got {_real.get("conviction")!r})')

    print(f'\n{len(FAILS)} FAILED' if FAILS else '\nALL PASS')
    return 1 if FAILS else 0


if __name__ == '__main__':
    raise SystemExit(main())
