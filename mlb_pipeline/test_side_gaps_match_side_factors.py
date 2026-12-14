"""`side_gaps` must never disagree with `side_factors` about direction.

WHY. `side_factors` reduces every factor to +1/-1 and throws the magnitude
away; `side_gaps` keeps the signed magnitude. That is TWO definitions of
one quantity, which is a drift bug waiting to happen -- so the agreement
is asserted here, on real slate rows, rather than hoped for.

The directions are what `factor_forward_series` is graded on. If a gap's
sign ever disagreed with its vote, the stored magnitude would describe a
different pick than the recorded W/L, and every regression built on it
would be measuring the wrong side.
"""
import os, sys
os.environ.setdefault('SUPABASE_URL', 'http://x')
os.environ.setdefault('SUPABASE_KEY', 'x')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import audit_factor_forward_series as A

FAILS = []


def check(name, ok, extra=''):
    print(f'  {"PASS" if ok else "FAIL"}  {name}{(" :: " + str(extra)) if not ok else ""}')
    if not ok:
        FAILS.append(name)


G = {'home_ftr_o': 33.8, 'away_ftr_o': 29.2,
     'home_or_o': 40.0, 'away_or_o': 30.0,
     'home_efg_o': 52.0, 'away_efg_o': 50.0,
     'home_efg_d': 48.0, 'away_efg_d': 45.0,
     'home_to_o': 15.0, 'away_to_o': 18.0,
     'home_adj_oe': 110.0, 'away_adj_oe': 104.0,
     'home_adj_de': 95.0, 'away_adj_de': 101.0,
     'home_sos': 5.0, 'away_sos': 2.0,
     'home_sor': 7.0, 'away_sor': 3.0,
     'home_avg_ht_in': 78.0, 'away_avg_ht_in': 77.0,
     'home_days_rest': 3, 'away_days_rest': 1,
     'home_season_cover_pct': 60.0, 'away_season_cover_pct': 40.0,
     'h2h_last5_games_played': 3, 'h2h_last5_avg_margin': 4.0,
     'spread_move': -1.5, 'close_spread': -4.5}

print('=== sign agreement on a fully-populated row ===')
gaps, dirs = A.side_gaps(G), A.side_factors(G)
shared = [k for k in gaps if k in dirs]
check('the row exercises many factors', len(shared) >= 12, len(shared))
bad = [(k, gaps[k], dirs[k]) for k in shared
       if (1 if gaps[k] > 0 else -1) != dirs[k]]
check('every shared factor agrees on direction', not bad, bad)

print('\n=== the inverted factors are inverted in BOTH, not one ===')
# home turns it over LESS (15 vs 18) -> turnover edge favours HOME
check('turnover edge: lower is better, favours HOME',
      gaps['turnover edge'] > 0 and dirs['turnover edge'] == 1,
      (gaps.get('turnover edge'), dirs.get('turnover edge')))
# home defends eFG WORSE (48 allowed vs 45) -> favours AWAY
check('eFG defence: lower is better, favours AWAY',
      gaps['eFG defence (lower better)'] < 0
      and dirs['eFG defence (lower better)'] == -1,
      (gaps.get('eFG defence (lower better)'),
       dirs.get('eFG defence (lower better)')))
# home allows fewer points per 100 (95 vs 101) -> favours HOME
check('defence rating gap: lower is better, favours HOME',
      gaps['defence rating gap'] > 0 and dirs['defence rating gap'] == 1)
# close -4.5 from open -3.0 shortened the home side -> toward HOME
check('line move (toward): a shortening home price favours HOME',
      gaps['line move (toward)'] > 0 and dirs['line move (toward)'] == 1)

print('\n=== magnitudes are the real numbers, not normalised ===')
check('FT-rate gap is 33.8-29.2 = 4.6',
      abs(gaps['FT-rate edge'] - 4.6) < 1e-6, gaps['FT-rate edge'])
check('off-reb gap is 40-30 = 10.0',
      abs(gaps['off-reb edge'] - 10.0) < 1e-6, gaps['off-reb edge'])

print('\n=== a missing column is ABSENT, never 0.0 ===')
bare = A.side_gaps({'home_ftr_o': 30.0, 'away_ftr_o': 30.0})
check('an equal gap is 0.0 and side_factors abstains too',
      bare.get('FT-rate edge') == 0.0
      and 'FT-rate edge' not in A.side_factors({'home_ftr_o': 30.0,
                                               'away_ftr_o': 30.0}),
      (bare, 'side_factors drops a zero via put()'))
empty = A.side_gaps({})
check('no columns -> no keys, no zeros', empty == {}, empty)
check('h2h margin needs its game count',
      'h2h avg margin' not in A.side_gaps({'h2h_last5_avg_margin': 4.0}))

print('\n=== money flow is deliberately NOT a gap ===')
check('no money-flow factor appears in the gap spec',
      not [n for n, _ in A._SIDE_GAP_SPEC if 'money' in n.lower()])

print('\n=== rank_gaps: 1 is biggest, and `of` always travels with it ===')
r = A.rank_gaps({'a': {'FT-rate edge': 4.6, 'off-reb edge': 10.0},
                 'b': {'FT-rate edge': -13.3, 'off-reb edge': 0.3},
                 'c': {'FT-rate edge': 1.0}})
check('|13.3| outranks 4.6 outranks 1.0',
      (r['b']['FT-rate edge']['rank'], r['a']['FT-rate edge']['rank'],
       r['c']['FT-rate edge']['rank']) == (1, 2, 3),
      {k: v['FT-rate edge']['rank'] for k, v in r.items()})
check('rank is taken on |gap|, so an AWAY-pointing gap still ranks 1',
      r['b']['FT-rate edge']['favours'] == 'AWAY'
      and r['b']['FT-rate edge']['rank'] == 1)
check('`of` is the per-factor field size, not the slate size',
      r['a']['FT-rate edge']['of'] == 3 and r['a']['off-reb edge']['of'] == 2,
      (r['a']['FT-rate edge']['of'], r['a']['off-reb edge']['of']))
check('the signed gap is kept alongside its absolute value',
      r['b']['FT-rate edge']['gap'] == -13.3
      and r['b']['FT-rate edge']['abs'] == 13.3)
# Caught on the live 12-13 board: `rest edge` stored gap 0.0 with
# favours 'AWAY', because `1 if v > 0 else -1` maps 0.0 to -1. A level
# matchup recorded as favouring away is a fabricated lean; side_factors
# abstains on exactly this case.
z = A.rank_gaps({'q': {'rest edge': 0.0, 'FT-rate edge': 4.0}})
check('a ZERO gap keeps its measurement but gets NO side',
      z['q']['rest edge']['gap'] == 0.0
      and z['q']['rest edge']['favours'] is None
      and z['q']['FT-rate edge']['favours'] == 'HOME',
      z['q'])

tie = A.rank_gaps({'x': {'k': 5.0}, 'y': {'k': -5.0}, 'z': {'k': 1.0}})
check('a tie shares the better rank, neither is demoted',
      tie['x']['k']['rank'] == 1 and tie['y']['k']['rank'] == 1
      and tie['z']['k']['rank'] == 3,
      {k: v['k']['rank'] for k, v in tie.items()})

print('\n=== sport gating is explicit, not a silent empty ===')
check('NCAAB has a gap builder', A.side_gaps_for('NCAAB', G) is not None)
check('NBA returns None (said absent), not {}',
      A.side_gaps_for('NBA', G) is None)
check('an unknown sport returns None', A.side_gaps_for('XXX', G) is None)

print(f"\n{'ALL PASS' if not FAILS else 'FAILURES: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
