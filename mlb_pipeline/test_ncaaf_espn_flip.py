"""A neutral-site final must attach each score to the right TEAM.

2026-12-18. Four NCAAF games sat unscored for up to 16 days while ESPN
reported three of them final. Names resolved perfectly; the ORIENTATION did
not -- every one was neutral-site with ESPN's home team the opposite of
ours. An exact (away, home) tuple cannot match that, so the scores were
skipped and two COVERAGE receipts on Army-Navy were voided with no reason
and never graded.

The dangerous half is not the match, it is the SWAP: grade() reads
close_spread as the HOME handicap in our frame, so a flipped match stored
unswapped attaches each score to the wrong team and grades the spread
backwards -- worse than a missing score.
"""
import os, sys
os.environ.setdefault('SUPABASE_URL', 'http://stub')
os.environ.setdefault('SUPABASE_KEY', 'stub')
import ncaaf_results_espn as M

fails = []
def check(name, cond, detail=''):
    print(('  PASS  ' if cond else '  FAIL  ') + name + ('' if cond else f'  -> {detail}'))
    if not cond: fails.append(name)

# ESPN's real payload for 2026-12-12: away=Navy 24, home=Army 27, neutral.
FINALS = {('Navy', 'Army'): (24, 27, False)}

print('== our row is Army @ Navy; ESPN has it the other way ==')
m = M.match_final('Army', 'Navy', FINALS)
check('a reversed fixture still matches', m is not None, 'got None')
if m:
    asc, hsc, ot, flipped = m
    check('flagged as flipped', flipped is True, f'flipped={flipped}')
    check('ARMY (our away) carries 27', asc == 27, f'away_score={asc}')
    check('NAVY (our home) carries 24', hsc == 24, f'home_score={hsc}')
    # the whole point: unswapped would be (24, 27) and grade backwards
    check('the scores were NOT left in ESPN slot order', (asc, hsc) != (24, 27),
          f'got {(asc, hsc)} which is ESPN order')

print('== a normally-oriented fixture is untouched ==')
m2 = M.match_final('Navy', 'Army', FINALS)
check('exact match found', m2 is not None)
if m2:
    asc, hsc, ot, flipped = m2
    check('not flagged flipped', flipped is False, f'flipped={flipped}')
    check('scores kept as given', (asc, hsc) == (24, 27), f'got {(asc, hsc)}')

print('== an unknown fixture returns None, never a guess ==')
check('no match -> None', M.match_final('Ohio State', 'Michigan', FINALS) is None)

print('== overtime rides along on both paths ==')
OT = {('Navy', 'Army'): (24, 27, True)}
check('ot preserved when flipped', M.match_final('Army', 'Navy', OT)[2] is True)
check('ot preserved when exact',  M.match_final('Navy', 'Army', OT)[2] is True)

print('== grade() reads close_spread as the HOME handicap, in OUR frame ==')
# our row: Army away 27, Navy home 24, close_spread -3.0 (home Navy -3).
# Navy lost by 3 and does not cover -3; the AWAY side covers.
g = M.grade(24, 27, -3.0, 48.5)
check('Army +3 is the covering side', g.get('spread_result') == 'away_covered',
      f"got {g.get('spread_result')}")
# and the inverse, to prove the assertion is not vacuous
g2 = M.grade(27, 24, -3.0, 48.5)
check('with the scores swapped the verdict flips', g2.get('spread_result') != 'away_covered',
      f"got {g2.get('spread_result')} -- assertion would not detect a bad swap")

print()
if fails:
    print(f'FAILED {len(fails)}: ' + ', '.join(fails)); sys.exit(1)
print('all neutral-site flip assertions pass')
