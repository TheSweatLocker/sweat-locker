"""`call_market='spread'` must grade exactly like `rl`.

WHY. grade_one dispatched on 'pass'/'ml'/'total'/'rl'/'prop' and fell
through to `return None` for 'spread'. The Void escape hatch could not
collect those rows either -- it requires `not has_pick`, and 'spread' is a
pick -- so they stayed pending forever. Measured 2026-12-13 across all of
jerry_reads: 74 rows carried call_market='spread' (NCAAB 64, NFL 10) and
NOT ONE had ever been graded, while 'rl' had graded 1,131. NCAAB spread
therefore read 0-0 and the engine's spread selection could not be measured
at all.
"""
import os, sys
os.environ.setdefault('SUPABASE_URL', 'http://x')
os.environ.setdefault('SUPABASE_KEY', 'x')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import grade_jerry_reads as G

RES = {'g1': {'game_id': 'g1', 'home_score': 76, 'away_score': 80,
              'run_line_result': 'away_covered', 'spread_line': -13.5}}
FAILS = []


def check(name, got, want):
    ok = got == want
    print(f'  {"PASS" if ok else "FAIL"}  {name}: got {got!r} want {want!r}')
    if not ok:
        FAILS.append(name)


def read(market, side, line, gid='g1'):
    return {'id': 1, 'game_id': gid, 'call_market': market,
            'call_side': side, 'call_line': line, 'game_date': '2026-12-10'}


print('=== spread routes to grade_rl, identically to rl ===')
# Home laid 13.5 and lost outright by 4 -> away covered.
check("spread HOME -13.5 (lost by 4)",
      G.grade_one(read('spread', 'HOME', -13.5), RES), 'Loss')
check("rl     HOME -13.5 (same row)",
      G.grade_one(read('rl', 'HOME', -13.5), RES), 'Loss')
check("spread AWAY +13.5 covers",
      G.grade_one(read('spread', 'AWAY', 13.5), RES), 'Win')
check("rl     AWAY +13.5 covers",
      G.grade_one(read('rl', 'AWAY', 13.5), RES), 'Win')

print('\n=== the regression itself: spread must not return None ===')
check('spread no longer falls through',
      G.grade_one(read('spread', 'HOME', -13.5), RES) is None, False)

print('\n=== markdown-wrapped spelling still normalises ===')
check("'** spread' normalises",
      G.grade_one(read('** spread', 'AWAY', 13.5), RES), 'Win')

print('\n=== our published magnitude still beats the book flag ===')
# Book flag says away_covered at -13.5; we published -3.5 and home lost by
# 4, so at OUR number the home side still loses. Picking AWAY +3.5 wins.
check('spread AWAY +3.5 at our own line',
      G.grade_one(read('spread', 'AWAY', 3.5), RES), 'Win')
check('spread HOME -3.5 at our own line',
      G.grade_one(read('spread', 'HOME', -3.5), RES), 'Loss')

print('\n=== untouched paths ===')
check("'pass' still NO_ACTION", G.grade_one(read('pass', None, None), RES), 'NO_ACTION')
check("'ml' AWAY wins", G.grade_one(read('ml', 'AWAY', None), RES), 'Win')
check("'total' still grades", G.grade_one(read('total', 'OVER', 150.5), RES), 'Win')
check('unknown market still None', G.grade_one(read('teaser', 'HOME', -3.5), RES), None)
check('no result row -> pending',
      G.grade_one(read('spread', 'HOME', -13.5, gid='nope'), RES), None)

print(f"\n{'ALL PASS' if not FAILS else 'FAILURES: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
