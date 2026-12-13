# -*- coding: utf-8 -*-
"""One played game must never end up as three stored rows.

== WHY THIS EXISTS ======================================================
2026-12-13. Murray St. 83 / Santa Clara 65 (a neutral-site game) was
stored THREE times in ncaab_game_results:

    12-12  Murray St. @ Santa Clara   cs  3.5   score 83-65   <- ours
    12-13  Murray St. @ Santa Clara   cs  3.5   score 83-65   <- stray twin
    12-12  Santa Clara @ Murray St.   cs NULL   score 83-65   <- ESPN insert

`remap_onto_swapped_fixture` exists to stop exactly the third row: at a
neutral site ESPN and the odds feed pick opposite home teams, so neither
composed game_id matches and the game goes down the INSERT path. It
refuses when >1 stored row claims the fixture -- correctly, a resolver
must not pick between two -- but REFUSING IS NOT NEUTRAL HERE. The game
falls through to the insert, which is the duplicate it was meant to
prevent.

The tie was manufactured by the stray 12-13 twin. `game_id` embeds a date
and it drifts +1 day on 244 of 1,963 rows (a UTC rollover on a late tip;
measured 2026-12-13, never -1), so the odds pull can file one fixture on
two adjacent dates, and the +-1 day match window then hits both.

ESPN's `game_date` is the ET one -- the date grade_public_receipts shares
with ncaab_game_context (see the R166 note in the resolver) -- so an
EXACT date match names the real row. Measured 11 such pairs since
2026-10-01, 4 of them double-counted in straight-up records, and
Memphis/Iowa St. counted twice at two DIFFERENT closing spreads
(-13.5 and -15.5) off one 76-80 final.

WHAT IS PINNED, and why each one is a mistake someone will actually make:

  1. The real case resolves: an exact-date candidate wins the tie, and
     the PATCH lands on the row that carries the line.
  2. Scores are reassigned BY TEAM NAME, never by position. Swapping on
     position hands the home side the away team's points and grades the
     opposite side of what we published.
  3. Two candidates ON the exact date still refuse. The tie-break is
     only allowed to resolve a date tie, never a real ambiguity --
     loosening it to "pick the first" is the tempting next edit.
  4. No candidate on the ESPN date still refuses, rather than falling
     back to the nearest one.
  5. The single-candidate and empty-index paths are untouched.

Run: python test_ncaab_orientation_tie_break.py   (exit 1 = regression)
"""
import copy
import os
import sys

sys.stdout.reconfigure(encoding='utf-8', errors='replace')
_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
for _l in open(os.path.join(_HERE, '.env'), encoding='utf-8'):
    if '=' in _l and not _l.startswith('#'):
        _k, _v = _l.split('=', 1)
        os.environ.setdefault(_k.strip(), _v.strip())

import resolve_ncaab_results as R           # noqa: E402

PAIR = frozenset(('Santa Clara', 'Murray St.'))


def stored_row(game_id, game_date):
    """A row as the odds pull files it: Santa Clara home, line, no score."""
    return {'game_id': game_id, 'game_date': game_date,
            'home_team': 'Santa Clara', 'away_team': 'Murray St.',
            'home_score': None, 'away_score': None,
            'close_spread': 3.5, 'close_total': None,
            'spread_result': None, 'total_result': None}


def espn_final():
    """ESPN's view of the same game: Murray St. home, final score."""
    return [{'game_id': 'ncaab_20261212_Santa_Clara_Murray_St.',
             'game_date': '2026-12-12',
             'home_team': 'Murray St.', 'away_team': 'Santa Clara',
             'home_score': 83, 'away_score': 65, 'completed': True}]


def run(stored):
    """remap against a fresh copy; the function MUTATES its input."""
    finals = espn_final()
    idx = {PAIR: copy.deepcopy(stored)} if stored else {}
    n = R.remap_onto_swapped_fixture(finals, {}, idx)
    return n, finals[0]


FAILS = []


def check(cond, label):
    print(f'  [{"PASS" if cond else "FAIL"}] {label}')
    if not cond:
        FAILS.append(label)


print(__doc__.split('== WHY')[0].strip())
print()

print('1-2) the real case: stray +1-day twin manufactures the tie')
n, o = run([stored_row('ncaab_20261212_Murray_St._Santa_Clara', '2026-12-12'),
            stored_row('ncaab_20261213_Murray_St._Santa_Clara', '2026-12-13')])
check(n == 1, 'exact ET date breaks the tie (no third row inserted)')
check(o['game_id'] == 'ncaab_20261212_Murray_St._Santa_Clara',
      'PATCH targets the 12-12 row, the one carrying close_spread')
check(o['home_team'] == 'Santa Clara' and o['home_score'] == 65,
      'home side keeps Santa Clara AND Santa Clara\'s 65')
check(o['away_team'] == 'Murray St.' and o['away_score'] == 83,
      'away side keeps Murray St. AND Murray St.\'s 83')

print('3) two candidates ON the exact date -> must still refuse')
n, o = run([stored_row('ncaab_20261212_A', '2026-12-12'),
            stored_row('ncaab_20261212_B', '2026-12-12')])
check(n == 0, 'a real ambiguity is never guessed at')
check(o['game_id'] == 'ncaab_20261212_Santa_Clara_Murray_St.',
      'the final is left untouched for the insert path')

print('4) no candidate on the ESPN date -> must still refuse')
n, _ = run([stored_row('ncaab_20261213_A', '2026-12-13'),
            stored_row('ncaab_20261211_B', '2026-12-11')])
check(n == 0, 'no fallback to the nearest date')

print('5) the untouched paths')
n, o = run([stored_row('ncaab_20261213_Murray_St._Santa_Clara', '2026-12-13')])
check(n == 1 and o['game_id'] == 'ncaab_20261213_Murray_St._Santa_Clara',
      'single candidate still swaps, +-1 day still allowed')
n, _ = run([])
check(n == 0, 'empty index = genuinely new game, still inserts')

print()
if FAILS:
    print(f'FAILED {len(FAILS)} check(s):')
    for f in FAILS:
        print(f'  - {f}')
    sys.exit(1)
print('all checks passed')
