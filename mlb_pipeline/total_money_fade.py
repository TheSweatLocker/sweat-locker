#!/usr/bin/env python3
"""A total pick that agrees with the money is a losing pick -- in COLLEGE only.

== 2026-12-17 · WHY ======================================================
ANDY: "shouldnt we be ... considers money flow all of it and a decision is
made on a total or spread". Measured instead of assumed, on every sport that
has both a projected total and pre-tip money flow.

THE MEASUREMENT. For each settled game: take OUR total side
(`projected_total` vs `close_total`, requiring at least a 0.5-point model
opinion), take the LAST PRE-TIP money capture on the total, and grade our
side by whether it agreed with the money.

    sport    our pick AGREES with money    our pick DISAGREES
    NCAAB     47.17%  n=265  z=-0.92        54.13%  n=436  z=+1.72
    NCAAF     43.66%  n=268  z=-2.08        49.67%  n=300  z=-0.12
    NBA       53.38%  n=148  z=+0.82        47.06%  n=102  z=-0.59
    NHL       54.65%  n= 86  z=+0.86        51.06%  n= 94  z=+0.21
    NFL       53.25%  n= 77  z=+0.57        46.55%  n=116  z=-0.74

**THE SIGN REVERSES BETWEEN COLLEGE AND THE PROS.** NCAAB and NCAAF both
lose when they side with the money; NBA, NHL and NFL all do slightly BETTER
siding with it. None of the three pro numbers is significant (z +0.57 to
+0.86), but the point stands either way: there is no evidence for the fade
there, and wiring it to all five sports would have been the same mistake as
copying NCAAB's total de-meaning across four sports this morning.

So `FADE_SPORTS` is the two college sports and nothing else.

AND THE TWO ARE NOT THE SAME TRADE:
  - **NCAAB** is a real filter. The surviving bucket, 54.13%, CLEARS the
    52.38% break-even at -110, and the standalone version of the same
    signal (money side alone, 46.0% on n=737) survived split-half at
    52.99% / 55.01% when fading.
  - **NCAAF** is suppression only. Its agree bucket at 43.66% (z=-2.08) is
    the strongest single negative measured, but the survivor is 49.67% --
    still UNDER break-even. Dropping the agree half avoids a bad bet; it
    does not produce a good one. NCAAF totals should not be played either
    way, and this module does not pretend otherwise.

IT FAILS OPEN, DELIBERATELY. Money flow lands midday-plus (captures roll
02z through 19z) while the slate is built in the ET morning, so at build
time there is usually NO flow and this returns (False, None) -- publish as
before. Refusing on a missing column would blank good reads
([[feedback_a_gate_reading_an_unselected_column_always_passes]]). That is
also why it is called at the CARD builders, which run later, and not only
at the context build.

    python total_money_fade.py        # self-test
"""
from __future__ import annotations

#: Only where the fade is measured. Do not add a sport without grading it;
#: the pro sports measured the OTHER way.
FADE_SPORTS = ('NCAAB', 'NCAAF')

#: Our model needs an actual opinion before "agreeing" means anything.
MIN_MODEL_EDGE = 0.5


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def money_side_on_total(ctx: dict):
    """('OVER'|'UNDER', money_pct) from the pre-tip snapshot, or (None, None).

    Reads `oddscrowd_snapshot` -- the generic money-flow snapshot. The name
    is a known misnomer: the producer is ScoresAndOdds, and OddsCrowd itself
    is retired. Renaming it needs a migration plus eight readers, so the
    name stays and this comment carries the truth.
    """
    if not isinstance(ctx, dict):
        return None, None
    oc = ctx.get('oddscrowd_snapshot')
    if not isinstance(oc, dict):
        return None, None
    seg = oc.get('total')
    if not isinstance(seg, dict):
        return None, None
    pick = str(seg.get('pick') or '').upper()
    if not pick.startswith('O') and not pick.startswith('U'):
        return None, None
    return ('OVER' if pick.startswith('O') else 'UNDER'), _f(seg.get('money'))


def refuses_total(sport: str, pick: dict, ctx: dict) -> tuple[bool, str | None]:
    """(True, why) when this total pick sides with the money and must not ship.

    (False, None) whenever the question cannot be answered -- wrong sport,
    not a total, no model opinion, or no pre-tip flow. Fail open.
    """
    sport = str(sport or '').upper()
    if sport not in FADE_SPORTS:
        return False, None
    if not isinstance(pick, dict) or not isinstance(ctx, dict):
        return False, None
    if str(pick.get('type') or '').lower() != 'total':
        return False, None
    side = str(pick.get('side') or '').upper()
    if side not in ('OVER', 'UNDER'):
        return False, None

    # A model with no opinion cannot "agree" with anything.
    pt, ct = _f(ctx.get('projected_total')), _f(ctx.get('close_total'))
    if pt is None or ct is None or abs(pt - ct) < MIN_MODEL_EDGE:
        return False, None

    money, pct = money_side_on_total(ctx)
    if money is None:
        return False, None
    if money != side:
        return False, None

    _p = f' at {pct:.0f}% of the money' if pct is not None else ''
    return True, (f'{sport} total siding with the money{_p}: that half of '
                  f'the board hits {"47.2" if sport == "NCAAB" else "43.7"}% '
                  f'against a 52.4% break-even')


def _self_test() -> int:
    fails = []

    def chk(c, label):
        print(f'  {"ok  " if c else "FAIL"} {label}')
        if not c:
            fails.append(label)

    over = {'type': 'total', 'side': 'OVER'}
    snap_over = {'projected_total': 150.0, 'close_total': 146.5,
                 'oddscrowd_snapshot': {'total': {'pick': 'OVER',
                                                  'money': 78}}}
    snap_under = {'projected_total': 150.0, 'close_total': 146.5,
                  'oddscrowd_snapshot': {'total': {'pick': 'UNDER',
                                                   'money': 78}}}
    no, why = refuses_total('NCAAB', over, snap_over)
    chk(no and '47.2%' in (why or ''),
        f'NCAAB OVER siding with OVER money is refused -- {why}')
    chk(refuses_total('NCAAB', over, snap_under)[0] is False,
        'and the SAME pick against the money ships')
    chk(refuses_total('NCAAF', over, snap_over)[0] is True,
        'NCAAF is in scope too')
    for sp in ('NBA', 'NHL', 'NFL', 'MLB'):
        chk(refuses_total(sp, over, snap_over)[0] is False,
            f'{sp} is NOT in scope -- it measured the other way')

    chk(refuses_total('NCAAB', {'type': 'spread', 'side': 'HOME'},
                      snap_over)[0] is False,
        'a spread pick is untouched -- this was measured on totals only')
    # The case above passes on the SIDE check (HOME is not OVER/UNDER), so
    # it proves nothing about the TYPE check -- deleting the type guard
    # still passed it. This malformed hybrid isolates the type guard: only
    # that check can refuse it.
    chk(refuses_total('NCAAB', {'type': 'spread', 'side': 'OVER'},
                      snap_over)[0] is False,
        'and the TYPE guard alone rejects a spread carrying an OVER side')
    chk(refuses_total('NCAAB', over,
                      {**snap_over, 'projected_total': 146.7})[0] is False,
        'a model edge under 0.5 cannot "agree" with anything')
    chk(refuses_total('NCAAB', over,
                      {'projected_total': 150.0,
                       'close_total': 146.5})[0] is False,
        'NO flow -> fails OPEN; the morning slate has none and must still '
        'publish')
    chk(refuses_total('NCAAB', over,
                      {**snap_over,
                       'oddscrowd_snapshot': {'total': {}}})[0] is False,
        'a snapshot with no pick fails open too')
    chk(refuses_total('NCAAB', None, snap_over)[0] is False
        and refuses_total('NCAAB', over, None)[0] is False,
        'a non-dict does not raise')
    chk(money_side_on_total(snap_over) == ('OVER', 78.0),
        'the money side and percentage are read straight off the snapshot')

    # ══ THE WAY THIS GATE DIES IS THE SELECT, NOT THE LOGIC ════════
    # generate_sharp_card's own comment: "A GATE ON AN UNSELECTED COLUMN IS
    # A GATE THAT ALWAYS PASSES." It happened there on 2026-11-08 and it
    # would have happened here -- neither builder requested
    # oddscrowd_snapshot when this module was written. Pinned at the source,
    # because every check above passes with the columns absent.
    from pathlib import Path as _P
    _d = _P(__file__).parent
    _sharp = (_d / 'generate_sharp_card.py').read_text(encoding='utf-8')
    _n = _sharp.count('oddscrowd_snapshot,')
    chk(_n >= 4,
        f'every Sharp select branch requests oddscrowd_snapshot (found {_n}, '
        f'need 4 -- ncaab/ncaaf/nhl/nba)')
    chk(_sharp.count('projected_total,oddscrowd_snapshot') >= 4,
        'and projected_total beside it, which the model-opinion test needs')
    _sweat = (_d / 'generate_sweat_card.py').read_text(encoding='utf-8')
    chk("'select': '*'" in _sweat,
        'the Sweat Card selects * so it already carries both columns')
    for _f2, _nm in ((_sharp, 'generate_sharp_card'),
                     (_sweat, 'generate_sweat_card')):
        chk('refuses_total' in _f2,
            f'{_nm} actually calls refuses_total -- a module nothing calls '
            f'is not a gate')

    print(f'\n{len(fails)} failed' if fails else '\nALL PASS')
    return 1 if fails else 0


if __name__ == '__main__':
    raise SystemExit(_self_test())
