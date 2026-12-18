#!/usr/bin/env python3
"""The scorecard must never call a price a skill.

The first run of line_vs_close_scorecard.py flagged NHL SPREAD as a playable
64.29% edge on n=280, z=+3.99. It was not an edge -- it was a hardcoded -110
break-even applied to the puck line, where a +1.5 dog is routinely -200. At
the real price the same bucket is 62.55% against a 67.82% break-even, ROI
-6.98%. That is the third time in one day the same trap produced a false
finding (the 86% factor moneyline, the 24% money bucket, this), so it gets
pinned rather than remembered.

    python test_line_vs_close_scorecard.py
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

FAILS: list[str] = []


def chk(cond, label):
    print(f'  {"ok  " if cond else "FAIL"} {label}')
    if not cond:
        FAILS.append(label)


def main() -> int:
    import line_vs_close_scorecard as S

    print('\n1. the break-even comes from the price, not from a constant')
    chk(abs(S._be(-110) - 0.5238) < 0.0005,
        f'-110 -> 52.38% (got {100 * S._be(-110):.2f}%)')
    chk(abs(S._be(-200) - 0.6667) < 0.0005,
        f'-200 -> 66.67%, the number that killed the NHL "edge" '
        f'(got {100 * S._be(-200):.2f}%)')
    chk(abs(S._be(+150) - 0.40) < 0.0005,
        f'+150 -> 40.00% (got {100 * S._be(+150):.2f}%)')
    chk(S._be(None) is None and S._be(0) is None,
        'a missing price yields None, never a default')
    chk(abs(S._pay(-200) - 0.5) < 1e-9 and abs(S._pay(+150) - 1.5) < 1e-9,
        'payout: -200 returns 0.5u, +150 returns 1.5u')

    print('\n2. an unpriced bucket is NOT GRADED, not graded at -110')
    src = Path(S.__file__).read_text(encoding='utf-8')
    chk('NOT GRADED' in src,
        'the unpriced branch says so in words')
    chk('_be(b[\'price\'])' in src or '_be(b["price"])' in src,
        'the graded branch reads each bet\'s OWN price')
    # The CLEARS flag must depend on the measured break-even, never BREAK_EVEN.
    tree = ast.parse(src)
    flag_lines = [n for n in ast.walk(tree)
                  if isinstance(n, ast.Assign)
                  and any(getattr(t, 'id', '') == 'flag' for t in n.targets)]
    chk(len(flag_lines) == 1, f'exactly one CLEARS flag (got {len(flag_lines)})')
    seg = ast.unparse(flag_lines[0]) if flag_lines else ''
    chk('bes' in seg and 'BREAK_EVEN' not in seg,
        f'and it compares against the MEASURED break-even, not the -110 '
        f'constant -- {seg[:70]}')

    print('\n3. NHL spread is graded on the puck-line price')
    chk('close_puckline_home_price' in src,
        'close_puckline_home_price is selected; the shared spread-price '
        'column is filled on 2 of 561 NHL rows')

    print('\n4. signs are delegated, never written inline')
    chk('model_home_margin' in src and 'market_home_margin' in src,
        'both spread_convention helpers are used')
    for bad in ("margin + cs", "margin - cs", "ps + cs", "ps - cs"):
        chk(bad not in src, f'no inline {bad!r}')

    print('\n5. the join is the one that actually matches')
    chk("'game_date'], x['home_team'], x['away_team']" in src
        or "(x['game_date'], x['home_team'], x['away_team'])" in src,
        'joined on (game_date, home_team, away_team) -- game_id matches 0% '
        'on NCAAB and 0% on NFL')

    print('\n6. a thin month is suppressed, not reported')
    chk('args.min_n' in src and 'continue' in src,
        'months under --min-n are skipped')
    n, m, sd = S.stats([1.0])
    chk(m is None and sd is None, 'a single observation yields no sd')
    n, m, sd = S.stats([2.0, 4.0])
    chk(abs(m - 3.0) < 1e-9 and abs(sd - 1.4142) < 1e-3,
        f'mean/sd are the sample statistics (got {m}, {sd})')

    print(f'\n{len(FAILS)} FAILED' if FAILS else '\nALL PASS')
    return 1 if FAILS else 0


if __name__ == '__main__':
    raise SystemExit(main())
