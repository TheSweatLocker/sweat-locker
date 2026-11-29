#!/usr/bin/env python3
"""THE spread sign map. One copy, per sport, measured against final scores.

== 2026-11-29 · WHY THIS EXISTS ==========================================
ANDY: "If columns are wrong somewhere this is probably fucking us somewhere
these need to be fixed immediately if found."

`close_spread` and `projected_spread` do NOT mean the same thing across
sports, and three different combining formulas were live in the repo at once:

    ncaab_game_context.py:538      abs(projected_spread + close_spread)
    nba_game_context.py:493        abs(projected_spread - close_spread)
    generate_nba_game_reads.py:45  close_spread - projected_spread
    game_context.py:14 (MLB)       projected_spread + close_spread
    ensemble_scorer.py:2514        projected_spread + close_spread  (all sports)

Each of those is correct for the sport it was written for. The last one is
applied to EVERY sport, and that is the bug this module closes.

== HOW THE MAP WAS DECIDED ===============================================
Not from comments. Two correlations per sport against the ACTUAL final home
margin, on every context row that joins to a graded result:

    corr(field, actual home margin) > 0  ->  field is a home MARGIN
                                             (positive = home favoured)
                                     < 0  ->  field is a home HANDICAP
                                             (negative = home favoured)

    sport   n     corr(close_spread, margin)   corr(projected_spread, margin)
    NFL     166        +0.6238  t=+10.2              +0.3787  t= +5.2
    NCAAF   761        -0.6693  t=-24.8              +0.4923  t=+15.6
    NBA     293        -0.5331  t=-10.7              -0.3913  t= -7.3
    NCAAB   945        -0.7160  t=-31.5              +0.6575  t=+26.8
    NHL     422        -0.2250  t= -4.7              +0.1938  t= +4.0

Every t is well past 3 SE and every sign is unambiguous. NFL is the only
sport storing close_spread as a home MARGIN; NBA is the only sport storing
projected_spread as a home HANDICAP. That is why NFL and NBA both need a
subtraction, in OPPOSITE directions, and why a magnitude-only test
(|sum| vs |diff|) is not enough to pick the formula.

== THE VALIDATOR THAT MAKES THIS SELF-PROVING ============================
For all five sports, the WRONG form correlates +0.93 to +0.98 with the line
itself:

    NFL +0.9410   NCAAF +0.9276   NBA +0.9517   NCAAB +0.9832   NHL +0.9297

So a wrong formula does not merely add noise — it stops measuring
model-vs-market and starts measuring WHICH TEAM IS FAVOURED, at |r| ~ 0.95.
Any new spread-shaped field should be screened the same way
([[feedback_a_gap_of_twice_the_magnitude_is_a_sign]]).

== MEASURED BLAST RADIUS OF THE ensemble_scorer BUG ======================
ensemble_scorer.py:2514 votes HOME when its value >= +1.5 and AWAY when
<= -1.5. Comparing the shipped `ps + cs` against the correct per-sport form:

    sport   n      vote FLIPPED to the opposite side   abstain<->vote   same
    NFL     314            151  (48.1%)                      140          23
    NBA     302            122  (40.4%)                       84          96
    NHL     424              0                                 0         424
    NCAAF   776              0                                 0         776

Both NFL (nfl_game_context.py:1957) and NBA (nba_game_context.py:608) call
ensemble_scorer.score_game, so both were live. On NFL the guard agreed with
the correct answer on 23 of 314 games.

MLB is carried from its own documented convention (game_context.py:14,
`spread_delta = projected_spread + close_spread`) rather than re-measured,
because the MLB season has ended and mlb_game_context has no current rows.
Flagged in MEASURED below so nobody reads it as verified.

Usage:
    from spread_convention import lean_home, market_home_margin
    lh = lean_home('NFL', projected_spread, close_spread)
    if lh is not None and lh >= 1.5:   # our number likes HOME by 1.5+
        ...

    python spread_convention.py          # self-test
"""
from __future__ import annotations

#: sport -> (close_spread is a home MARGIN?, projected_spread is a home MARGIN?)
#: True  = positive means the HOME team is favoured / wins by that much
#: False = negative means the HOME team is favoured (a handicap)
CONVENTION: dict[str, tuple[bool, bool]] = {
    'NFL':   (True,  True),
    'NCAAF': (False, True),
    'NBA':   (False, False),
    'NCAAB': (False, True),
    'NHL':   (False, True),
    'MLB':   (False, True),
}

#: Whether the row above was measured against final scores (True) or carried
#: from a documented convention (False). A False here is a to-do, not a fact.
MEASURED: dict[str, bool] = {
    'NFL': True, 'NCAAF': True, 'NBA': True, 'NCAAB': True, 'NHL': True,
    'MLB': False,
}

#: The human-readable formula, for log lines and for anyone auditing this.
FORMULA: dict[str, str] = {
    'NFL': 'ps - cs', 'NCAAF': 'ps + cs', 'NBA': 'cs - ps',
    'NCAAB': 'ps + cs', 'NHL': 'ps + cs', 'MLB': 'ps + cs',
}


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _norm(sport: str) -> str:
    return str(sport or '').strip().upper()


def is_known(sport: str) -> bool:
    return _norm(sport) in CONVENTION


def market_home_margin(sport: str, close_spread):
    """The market's expected home margin. Positive = home expected to win.

    Returns None when the sport is unknown or the input is not numeric —
    never a 0.0, because a 0.0 reads as a pick-em and would silently become
    a real opinion ([[feedback_a_null_never_reaches_a_gate]]).
    """
    cs = _f(close_spread)
    s = _norm(sport)
    if cs is None or s not in CONVENTION:
        return None
    cs_is_margin, _ = CONVENTION[s]
    return cs if cs_is_margin else -cs


def model_home_margin(sport: str, projected_spread):
    """Our projection as a home margin. Positive = we expect home to win."""
    ps = _f(projected_spread)
    s = _norm(sport)
    if ps is None or s not in CONVENTION:
        return None
    _, ps_is_margin = CONVENTION[s]
    return ps if ps_is_margin else -ps


def lean_home(sport: str, projected_spread, close_spread):
    """model_home_margin - market_home_margin, in points.

    POSITIVE = our number likes the HOME side by that many points more than
    the market does. NEGATIVE = we like the AWAY side. None when either input
    is missing or the sport is not in the map.

    This is the ONLY function that should be used to combine a projection
    with a spread. Do not re-derive it inline — three inline versions is how
    ensemble_scorer ended up voting the wrong side on 48% of the NFL board.
    """
    mdl = model_home_margin(sport, projected_spread)
    mkt = market_home_margin(sport, close_spread)
    if mdl is None or mkt is None:
        return None
    return mdl - mkt


def lean_side(sport: str, projected_spread, close_spread, threshold: float = 1.5):
    """'HOME' | 'AWAY' | None (abstain). None also when inputs are missing,
    so callers cannot tell "no opinion" from "no data" by accident — check
    lean_home() first if that distinction matters."""
    lh = lean_home(sport, projected_spread, close_spread)
    if lh is None:
        return None
    if lh >= threshold:
        return 'HOME'
    if lh <= -threshold:
        return 'AWAY'
    return None


def _self_test() -> int:
    """Pin every sport's formula with a worked example whose answer is known
    from the raw numbers, not from this module's own map."""
    checks: list[tuple[bool, str, str]] = []

    # NFL — real row, 2026-11-29 NO @ CIN. close_spread +9.5 with CIN at ML
    # -554, so the HOME team is favoured by 9.5 (close_spread is a home
    # margin). projected_spread +8.42 = we have home by 8.42. We therefore
    # like home 1.08 LESS than the market -> lean_home negative.
    lh = lean_home('NFL', 8.42, 9.5)
    checks.append((lh is not None and abs(lh - (-1.08)) < 1e-9,
                   'NFL  NO@CIN  proj +8.42 close +9.5 -> lean_home -1.08',
                   f'{lh}'))
    checks.append((lean_side('NFL', 8.42, 9.5) is None,
                   'NFL  that 1.08 is inside the 1.5 band -> abstain',
                   str(lean_side('NFL', 8.42, 9.5))))

    # NFL — SEA @ SF. close_spread -1.5 with SEA (away) at -123, so the AWAY
    # team is favoured by 1.5 -> market home margin -1.5. projected_spread
    # +5.46 = we have HOME by 5.46. lean_home = 5.46 - (-1.5) = +6.96.
    lh = lean_home('NFL', 5.46, -1.5)
    checks.append((lh is not None and abs(lh - 6.96) < 1e-9,
                   'NFL  SEA@SF  proj +5.46 close -1.5 -> lean_home +6.96',
                   f'{lh}'))
    checks.append((lean_side('NFL', 5.46, -1.5) == 'HOME',
                   'NFL  that is a HOME lean', str(lean_side('NFL', 5.46, -1.5))))

    # NBA — the worked example in generate_nba_game_reads.py:42:
    # "Dallas @ Houston proj -12.9 close -8.5 homeML -310", and that file
    # states home_edge = close - proj = -8.5 - -12.9 = +4.4 likes HOME.
    lh = lean_home('NBA', -12.9, -8.5)
    checks.append((lh is not None and abs(lh - 4.4) < 1e-9,
                   'NBA  DAL@HOU  proj -12.9 close -8.5 -> +4.4 (matches '
                   'generate_nba_game_reads)', f'{lh}'))

    # NCAAB — close_spread is a home handicap, projected_spread a home
    # margin, so agreement SUMS to zero, which is what ncaab_game_context
    # has documented since 11-06.
    checks.append((abs(lean_home('NCAAB', 6.5, -6.5) - 0.0) < 1e-9,
                   'NCAAB model +6.5 vs home laying 6.5 -> exactly 0 edge',
                   f"{lean_home('NCAAB', 6.5, -6.5)}"))
    checks.append((lean_home('NCAAB', 9.0, -6.5) == 2.5,
                   'NCAAB model +9.0 vs home laying 6.5 -> +2.5 toward HOME',
                   f"{lean_home('NCAAB', 9.0, -6.5)}"))

    # NCAAF and NHL share NCAAB's shape.
    checks.append((lean_home('NCAAF', 10.0, -7.0) == 3.0,
                   'NCAAF model +10 vs home laying 7 -> +3.0', ''))
    checks.append((lean_home('NHL', 1.0, -1.5) == -0.5,
                   'NHL  model +1.0 vs home laying 1.5 -> -0.5', ''))

    # The two sports that need a subtraction must NOT agree with a sum.
    for sp, ps, cs in (('NFL', 8.42, 9.5), ('NBA', -12.9, -8.5)):
        checks.append((abs(lean_home(sp, ps, cs) - (ps + cs)) > 1e-6,
                       f'{sp}: lean_home is NOT ps + cs (the shipped bug)',
                       f'lean {lean_home(sp, ps, cs)} vs sum {ps + cs}'))

    # Missing data and unknown sports must return None, never 0.0.
    checks.append((lean_home('NFL', None, 3.0) is None,
                   'missing projection -> None, not 0.0', ''))
    checks.append((lean_home('NFL', 3.0, None) is None,
                   'missing spread -> None, not 0.0', ''))
    checks.append((lean_home('CRICKET', 3.0, 3.0) is None,
                   'unknown sport -> None, never a guessed convention', ''))
    checks.append((lean_home('ncaab', 9.0, -6.5) == 2.5,
                   'sport name is case-insensitive', ''))

    # Sign symmetry: flipping both inputs must flip the answer.
    for sp in CONVENTION:
        a, b = lean_home(sp, 7.0, -3.0), lean_home(sp, -7.0, 3.0)
        checks.append((a is not None and b is not None and abs(a + b) < 1e-9,
                       f'{sp}: lean_home is antisymmetric', f'{a} vs {b}'))

    # Every mapped sport needs a FORMULA string and a MEASURED flag.
    checks.append((set(CONVENTION) == set(FORMULA) == set(MEASURED),
                   'CONVENTION, FORMULA and MEASURED cover the same sports',
                   f'{sorted(set(CONVENTION) ^ set(FORMULA) ^ set(MEASURED))}'))

    bad = 0
    for ok, name, detail in checks:
        if not ok:
            bad += 1
        print(f'  {"ok  " if ok else "FAIL"} {name}'
              f'{"" if ok else "  <- " + str(detail)}')
    print(f'\n{"PASS" if not bad else "FAIL"}: '
          f'{len(checks) - bad}/{len(checks)} spread-convention cases')
    unmeasured = [s for s, m in MEASURED.items() if not m]
    if unmeasured:
        print(f'  NOTE: carried from documentation, NOT measured: '
              f'{", ".join(unmeasured)}')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(_self_test())
