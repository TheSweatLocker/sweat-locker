"""`audit.signal` must record, as numbers, every term the prose `why` uses.

WHY. Andy: "i need the engine to be thinking like the other agent and
myself are" -> "yes do the structured why field". `audit.why` read "Both
factors agree; rebounding 18.8, biggest on the board. Extra point. Line
moving toward BU" on 99 of 126 owner receipts -- every term measurable,
none of them stored as a number. "Biggest on the board" is the one that
made the stated rule untestable from stored data: it is a PER-NIGHT RANK,
and nothing persisted the slate it was ranked against.
"""
import os, sys
os.environ.setdefault('SUPABASE_URL', 'http://x')
os.environ.setdefault('SUPABASE_KEY', 'x')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import log_owner_card as L

FAILS = []


def check(name, ok, extra=''):
    print(f'  {"PASS" if ok else "FAIL"}  {name}{(" :: " + str(extra)) if not ok else ""}')
    if not ok:
        FAILS.append(name)


# A three-game board. g1 is the play: home leads BOTH factors, and its
# rebounding gap (10.0) is the second biggest of the three.
G1 = {'game_id': 'g1', 'game_date': '2026-12-13', 'home_team': 'Iowa',
      'away_team': 'Indiana', 'close_spread': -4.5, 'open_spread': -3.5,
      'home_ftr_o': 33.8, 'away_ftr_o': 29.2,
      'home_or_o': 40.0, 'away_or_o': 30.0,
      'home_adj_oe': 110.0, 'away_adj_oe': 104.0,
      'home_adj_de': 95.0, 'away_adj_de': 101.0,
      'sweat_score': 62, 'sweat_tier': 'STRONG', 'projected_spread': 7.0,
      'updated_at': '2026-12-13T17:00:00+00:00',
      'game_time_et': '2026-12-14T00:00:00+00:00',
      'oddscrowd_snapshot': {'rl': {'money': 62.0, 'div': 14.0, 'pick': 'HOME'},
                             'ml': {'money': 48.0, 'div': -3.0, 'pick': 'AWAY'}}}
G2 = dict(G1, game_id='g2', home_or_o=50.0, away_or_o=30.0,   # gap 20.0 (biggest)
          home_ftr_o=30.0, away_ftr_o=29.0)                   # ft gap 1.0
G3 = dict(G1, game_id='g3', home_or_o=32.0, away_or_o=30.0,   # gap 2.0
          home_ftr_o=40.0, away_ftr_o=29.0)                   # ft gap 11.0
SLATE = [G1, G2, G3]

# Andy took Iowa -3.5 while the close is -4.5: one extra point.
PLAY = {'team': 'Iowa', 'opp': 'Indiana', 'market': 'spread', 'line': -3.5,
        'price': -110, 'why': 'Both factors agree; rebounding 10.0. Extra point.'}

s = L.signal_snapshot(PLAY, G1, SLATE, 'HOME')

print('=== the gap magnitudes the prose names ===')
check('rebounding gap is 10.0', abs(s['gaps']['or']['gap'] - 10.0) < 1e-6, s['gaps']['or'])
check('free-throw gap is 4.6', abs(s['gaps']['ft']['gap'] - 4.6) < 1e-6, s['gaps']['ft'])
check('both favour HOME', s['gaps']['or']['favours'] == 'HOME'
      and s['gaps']['ft']['favours'] == 'HOME')

print('\n=== "biggest on the board" is a RANK, with its field size ===')
check('rebounding 10.0 ranks 2 of 3', s['gaps']['or']['rank'] == 2
      and s['gaps']['or']['of'] == 3, s['gaps']['or'])
check('free-throw 4.6 ranks 2 of 3', s['gaps']['ft']['rank'] == 2
      and s['gaps']['ft']['of'] == 3, s['gaps']['ft'])
check('a rank is never stored without its denominator',
      all(('of' in g) for g in s['gaps'].values()))

print('\n=== "both factors agree" ===')
check('both_agree True, points at HOME, agrees with the pick',
      s['two_factor'] == {'both_agree': True, 'points_at': 'HOME',
                          'agrees_with_pick': True}, s['two_factor'])
dis = L.signal_snapshot(PLAY, dict(G1, away_or_o=99.0), SLATE, 'HOME')
check('factors disagreeing -> both_agree False, points_at None',
      dis['two_factor']['both_agree'] is False
      and dis['two_factor']['points_at'] is None, dis['two_factor'])

print('\n=== "extra point" is signed, in the PICK\'s frame ===')
check('HOME -3.5 against a -4.5 close is +1.0',
      abs(s['market']['extra_points'] - 1.0) < 1e-6, s['market'])
away = L.signal_snapshot(dict(PLAY, team='Indiana', opp='Iowa', line=5.5),
                         G1, SLATE, 'AWAY')
check('AWAY +5.5 against a +4.5 away close is +1.0',
      abs(away['market']['extra_points'] - 1.0) < 1e-6, away['market'])
worse = L.signal_snapshot(dict(PLAY, line=-5.5), G1, SLATE, 'HOME')
check('a WORSE number is recorded negative, not hidden',
      abs(worse['market']['extra_points'] + 1.0) < 1e-6, worse['market'])

print('\n=== "line moving toward" ===')
check('close -4.5 from open -3.5 moved toward HOME',
      s['market']['move'] == -1.0 and s['market']['moved_toward_pick'] is True,
      s['market'])
check('the same move is AWAY from an AWAY pick',
      away['market']['moved_toward_pick'] is False, away['market'])
flat = L.signal_snapshot(PLAY, dict(G1, open_spread=-4.5), SLATE, 'HOME')
check('no move -> None, not a false "toward"',
      flat['market']['moved_toward_pick'] is None, flat['market'])

print('\n=== dog / fav ===')
check('HOME at -4.5 is the favourite', s['market']['is_dog'] is False)
check('AWAY at -4.5 is the dog', away['market']['is_dog'] is True)

print('\n=== "money mixed" ===')
check('rl money 62 agrees, ml pick AWAY does not',
      s['flow']['rl']['agrees'] is True and s['flow']['ml']['agrees'] is False,
      s.get('flow'))
# Caught on the real 12-13 board: USC @ Texas Tech stored
# flow.total.agrees = False, which compared an OVER pick against a HOME
# side. A total has no side, so a spurious False would read as "money was
# against us" in any later regression.
tot = L.signal_snapshot(PLAY, dict(G1, oddscrowd_snapshot={
    'rl': {'money': 62.0, 'div': 14.0, 'pick': 'HOME'},
    'total': {'money': 83.0, 'div': -7.0, 'pick': 'OVER'}}), SLATE, 'HOME')
check('an OVER pick cannot agree with a SIDE -> None, not False',
      tot['flow']['total']['agrees'] is None
      and tot['flow']['rl']['agrees'] is True, tot['flow'])

print('\n=== the engine\'s own opinion is on the record ===')
check('engine projects home by 7 against a 4.5 price -> favours HOME, agrees',
      s['engine']['favours'] == 'HOME'
      and s['engine']['agrees_with_pick'] is True, s['engine'])
opp = L.signal_snapshot(PLAY, dict(G1, projected_spread=1.0), SLATE, 'HOME')
check('engine projecting home by 1 on a 4.5 price -> favours AWAY, disagrees',
      opp['engine']['favours'] == 'AWAY'
      and opp['engine']['agrees_with_pick'] is False, opp['engine'])

print('\n=== canonical directions come from side_factors, not a copy ===')
check('factors dict is populated', bool(s.get('factors')), s.get('factors'))
check('FT-rate edge agrees with the canonical definition',
      s['factors'].get('FT-rate edge') == 'HOME', s.get('factors'))
check('agreement is counted', isinstance(s.get('agree_n'), int)
      and isinstance(s.get('oppose_n'), int), (s.get('agree_n'), s.get('oppose_n')))
check('BASELINE rows are excluded from the count',
      s['agree_n'] + s['oppose_n'] ==
      len([k for k in s['factors'] if not k.startswith('BASELINE')]),
      (s['agree_n'], s['oppose_n'], len(s['factors'])))

print('\n=== missing data is absent, never a neutral opinion ===')
bare = L.signal_snapshot({'market': 'spread'},
                         {'game_id': 'x', 'home_team': 'A', 'away_team': 'B'},
                         [], 'HOME')
check('no columns -> no gaps, no crash', bare['gaps'] == {}, bare['gaps'])
check('two_factor is None, not False, when a factor is absent',
      bare['two_factor']['both_agree'] is None, bare['two_factor'])
check('no close -> no extra_points key invented',
      'extra_points' not in bare['market'], bare['market'])
check('ml play (no line) -> no extra_points',
      'extra_points' not in L.signal_snapshot(
          dict(PLAY, line=None), G1, SLATE, 'HOME')['market'])
check('provenance records the stamp and the board size',
      s['provenance']['ctx_updated_at'] == '2026-12-13T17:00:00+00:00'
      and s['provenance']['slate_n'] == 3, s['provenance'])

print('\n=== verify() still does not grade the opinion ===')
import ast
tree = ast.parse(open(L.__file__, encoding='utf-8').read())
fn = [n for n in ast.walk(tree)
      if isinstance(n, ast.FunctionDef) and n.name == 'verify'][0]
names = {x.id for x in ast.walk(fn) if isinstance(x, ast.Name)} | \
        {x.attr for x in ast.walk(fn) if isinstance(x, ast.Attribute)}
check('signal_snapshot is NOT called from verify',
      'signal_snapshot' not in names and not ({'ftr_o', 'or_o'} & names))

print(f"\n{'ALL PASS' if not FAILS else 'FAILURES: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
