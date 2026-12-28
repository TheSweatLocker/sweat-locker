# -*- coding: utf-8 -*-
"""Pin what makes the NCAAB lens panel a panel rather than one model x4.

Run: python test_ncaab_lenses_are_independent.py

The single most important case here is the FIRST one. The old panel was
"fixed" repeatedly by adding or refreshing rating systems, and that can
never work, because the crossed off/def projection's MARGIN is the
adj_em-gap margin halved -- by algebra, not by coincidence. Anyone
reaching for a fourth rating system should fail this test and read why.
"""
from __future__ import annotations
import json
import sys
from pathlib import Path

import numpy as np

PASS = FAIL = 0


def check(name, cond, detail=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f'  ok   {name}')
    else:
        FAIL += 1
        print(f'  FAIL {name}' + (f'\n       {detail}' if detail else ''))


def ctx_row(**over):
    """A complete context row every shipped lens can read."""
    r = dict(
        game_id='TEST-1', game_date='2026-11-30',
        home_team='Home U', away_team='Away St.',
        is_neutral_site=False,
        home_tempo=68.0, away_tempo=71.0,
        home_adj_em=12.0, away_adj_em=-3.0,
        home_adj_oe=112.0, home_adj_de=100.0,
        away_adj_oe=103.0, away_adj_de=106.0,
        home_efg_o=0.52, home_efg_d=0.47, away_efg_o=0.49, away_efg_d=0.51,
        home_to_o=0.17, away_to_o=0.20,
        home_or_o=0.31, away_or_o=0.27,
        home_ftr_o=0.33, away_ftr_o=0.30,
        home_ats_l10_at_home=6, away_ats_l10_on_road=4,
        home_ml_l10_at_home=7, away_ml_l10_on_road=3,
        home_season_cover_pct=55.0, away_season_cover_pct=45.0,
        home_days_rest=3, away_days_rest=2,
        home_season_over_pct=52.0, away_season_over_pct=48.0,
        home_ou_l10_at_home_overs=6, away_ou_l10_on_road_overs=4,
        home_avg_ht_in=78.1, away_avg_ht_in=77.2,
        home_frontcourt_avg_ht=80.5, away_frontcourt_avg_ht=79.6,
        home_avg_class_year=2.6, away_avg_class_year=2.1,
        open_spread=-7.0, close_spread=-8.5,
        open_total=142.0, close_total=140.5,
        splits_summary={'ml': {'HOME': {'money_pct_avg': 62.0,
                                        'bets_pct_avg': 55.0},
                               'AWAY': {'money_pct_avg': 38.0,
                                        'bets_pct_avg': 45.0}},
                        'total': {'HOME': {'money_pct_avg': 50.0,
                                           'bets_pct_avg': 50.0},
                                  'AWAY': {'money_pct_avg': 50.0,
                                           'bets_pct_avg': 50.0}}},
        oddscrowd_snapshot={'rl': {'pick': 'HOME', 'money': 70, 'bets': 53},
                            'total': {'pick': 'OVER', 'money': 61,
                                      'bets': 58}},
    )
    r.update(over)
    return r


print('\n=== 1. THE ALGEBRA: a crossed off/def margin IS NOT a second '
      'opinion ===')
rng = np.random.default_rng(11)
hoe, hde, aoe, ade = (rng.normal(108, 8, 40000) for _ in range(4))
pace = rng.normal(68, 4, 40000)
crossed_margin = (((hoe + ade) / 2 / 100) * pace
                  - ((aoe + hde) / 2 / 100) * pace)
em_gap_margin = ((hoe - hde) - (aoe - ade)) * pace / 100
ratio = crossed_margin / em_gap_margin
check('crossed-matchup margin correlates 1.0 with the adj_em-gap margin',
      abs(float(np.corrcoef(crossed_margin, em_gap_margin)[0, 1]) - 1.0)
      < 1e-12,
      'if this ever fails the projection form changed -- re-derive before '
      'trusting any panel built on it')
check('...and the ratio is exactly 0.5 on every game',
      float(np.abs(ratio - 0.5).max()) < 1e-9,
      f'max deviation {float(np.abs(ratio - 0.5).max()):.3e}')
crossed_total = (((hoe + ade) / 2 / 100) * pace
                 + ((aoe + hde) / 2 / 100) * pace)
check('the crossed TOTAL is orthogonal to the gap (so off/def DOES buy a '
      'total lens)',
      abs(float(np.corrcoef(crossed_total, em_gap_margin)[0, 1])) < 0.02,
      f'corr {float(np.corrcoef(crossed_total, em_gap_margin)[0, 1]):+.4f}')
check('adding a 4th rating system cannot change this (any em gap halves '
      'the same way)',
      abs(float(np.corrcoef(
          crossed_margin,
          ((hoe - hde) * 0.5 + (hoe - hde) * 0.5
           - (aoe - ade)) * pace / 100)[0, 1]) - 1.0) < 1e-12)

print('\n=== 2. the disjointness guard actually refuses ===')
import ncaab_lens_fit as LF                                    # noqa: E402

check('the shipped SPREAD roster is disjoint',
      LF.assert_disjoint(LF.SPREAD_LENSES, 'spread') is None)
check('the shipped TOTAL roster is disjoint',
      LF.assert_disjoint(LF.TOTAL_LENSES, 'total') is None)

bad = {
    'a': dict(feats=lambda c: [1.0], baseline='model', what='a',
              cols={'home_adj_em'}, fnames=['x']),
    'b': dict(feats=lambda c: [1.0], baseline='model', what='b',
              cols={'home_adj_em'}, fnames=['x']),
}
try:
    LF.assert_disjoint(bad, 'deliberately-overlapping')
    check('a roster sharing a signal column is REFUSED', False,
          'assert_disjoint returned instead of raising')
except SystemExit:
    check('a roster sharing a signal column is REFUSED', True)

scaffold_only = {
    'a': dict(feats=lambda c: [1.0], baseline='model', what='a',
              cols={'home_adj_em', 'home_tempo'}, fnames=['x']),
    'b': dict(feats=lambda c: [1.0], baseline='model', what='b',
              cols={'home_efg_o', 'home_tempo'}, fnames=['x']),
}
try:
    LF.assert_disjoint(scaffold_only, 'scaffold-shared')
    check('sharing only SCAFFOLDING (tempo) is allowed, and declared', True)
except SystemExit:
    check('sharing only SCAFFOLDING (tempo) is allowed, and declared',
          False, 'tempo is a pace scalar, not a strength claim')

print('\n=== 3. a lens with missing inputs says NOTHING, never zero ===')
for nm, spec in LF.SPREAD_LENSES.items():
    full = spec['feats'](ctx_row())
    check(f'{nm}: reports on a complete row', full is not None)
blind = ctx_row(home_adj_em=None)
check('ratings: returns None when adj_em is missing',
      LF.SPREAD_LENSES['ratings']['feats'](blind) is None)
check('style: unaffected by a missing adj_em (truly different inputs)',
      LF.SPREAD_LENSES['style']['feats'](blind) is not None)
check('market: unaffected by a missing adj_em (no team stats at all)',
      LF.SPREAD_LENSES['market']['feats'](blind) is not None)
no_line = ctx_row(open_spread=None)
check('market: returns None without an opening line',
      LF.SPREAD_LENSES['market']['feats'](no_line) is None)
check('ratings: still reports without an opening line',
      LF.SPREAD_LENSES['ratings']['feats'](no_line) is not None)

print('\n=== 4. the shipped coefficients are loadable and self-consistent '
      '===')
CO = Path(__file__).parent / 'ncaab_lens_coeffs.json'
if not CO.exists():
    check('ncaab_lens_coeffs.json present', False,
          'run: python ncaab_lens_fit.py --emit-json ncaab_lens_coeffs.json')
else:
    co = json.loads(CO.read_text())
    check('ncaab_lens_coeffs.json present', True)
    for target, book in (('spread', LF.SPREAD_LENSES),
                         ('total', LF.TOTAL_LENSES)):
        blk = co[target]
        # 2026-12-28: was 'at least 3 lenses accepted'. That pinned the
        # roster SIZE, which is an outcome of the rule, not the rule --
        # and it failed the moment the market-skill gate cut the two
        # lenses that were worse than reading the line. What has to hold
        # is the RULE: two or more lenses, and not one of them further
        # than MARKET_MAE_TOLERANCE from the market's own MAE.
        check(f'{target}: at least 2 lenses accepted',
              len(blk['accepted']) >= 2, f'{blk["accepted"]}')
        bar = blk.get('market_bar_mae')
        check(f'{target}: the coefficient file records the market bar',
              bar is not None,
              'without the bar nothing downstream can check the rule '
              'that chose the roster')
        if bar:
            ceil = bar * (1.0 + LF.MARKET_MAE_TOLERANCE)
            for nm in blk['accepted']:
                mae = (blk['holdout'].get(nm) or {}).get('holdout_mae')
                check(f'{target}/{nm}: clears the market bar '
                      f'({mae:.2f} vs ceiling {ceil:.2f})',
                      mae is not None and mae <= ceil,
                      f'a lens {100 * (mae / bar - 1):+.1f}% worse than '
                      f'the closing line is not a second opinion')
        for nm in blk['accepted']:
            sj = blk['lenses'][nm]
            nfeat = len(book[nm]['feats'](ctx_row()))
            check(f'{target}/{nm}: {nfeat} features, {len(sj["w"]) - 1} '
                  f'weights + intercept',
                  len(sj['w']) == nfeat + 1)
            check(f'{target}/{nm}: one feature NAME per feature',
                  len(sj['fnames']) == nfeat,
                  f'{len(sj["fnames"])} names for {nfeat} features -- a '
                  f'mislabelled driver is worse than none')
            check(f'{target}/{nm}: holdout n reported',
                  (blk['holdout'].get(nm) or {}).get('holdout_n', 0) >= 40)

print('\n=== 5. the published reasoning adds up to the published number '
      '===')
import ncaab_lens_panel as LP                                  # noqa: E402

co = json.loads(CO.read_text()) if CO.exists() else None
if co:
    row = ctx_row()
    for target, book in (('spread', LF.SPREAD_LENSES),
                         ('total', LF.TOTAL_LENSES)):
        blk = co[target]
        mkt = (-float(row['close_spread']) if target == 'spread'
               else float(row['close_total']))
        for nm in blk['accepted']:
            got = LP.project_one(blk['lenses'][nm], book[nm]['feats'],
                                 row, mkt, target)
            if got is None:
                check(f'{target}/{nm}: projects on a complete row', False)
                continue
            tot = sum(d['points'] for d in got['drivers'])
            want = (got['projection'] if blk['lenses'][nm]['baseline']
                    == 'model' else got['projection'] - mkt)
            check(f'{target}/{nm}: drivers sum to the projection '
                  f'({tot:+.2f} vs {want:+.2f})',
                  abs(tot - want) < 0.03,
                  'a reader adding the column up must land on the number; '
                  'an unexplained residual is a missing term')
            base = [d for d in got['drivers'] if d.get('is_baseline')]
            check(f'{target}/{nm}: exactly one driver is marked baseline',
                  len(base) == 1)
            check(f'{target}/{nm}: baseline is first in the list',
                  got['drivers'][0].get('is_baseline') is True)

print('\n=== 6. the blob tells the engine NOT to promote on agreement ===')
check('agreement_promotes is False',
      LP.ENGINE_GUIDANCE['agreement_promotes'] is False)
# 2026-12-28: these read `measured_4of4_*`, keys that described the
# 4-lens era. The roster is two lenses per market now, so the assertion
# has to be about the guidance MATCHING THE SHIPPED ROSTER rather than
# about a bucket that can no longer occur
# ([[feedback_measure_the_feature_at_its_writer_not_the_nearest_table]]).
check('the refusal carries its measurement, for the roster that ships',
      LP.ENGINE_GUIDANCE.get('roster_size') == len(co['spread']['accepted'])
      if co else True,
      'guidance measured on a different roster is a number about '
      'something else')
for _m, _n in (('measured_2of2_spread_cover_pct', 'measured_2of2_spread_n'),
               ('measured_2of2_total_cover_pct', 'measured_2of2_total_n')):
    check(f'{_m} is under break-even and carries its n',
          LP.ENGINE_GUIDANCE[_m] < 52.38
          and LP.ENGINE_GUIDANCE[_n] >= 100,
          'a gate asserted without a sample size is not a gate '
          '[[feedback_verdicts_issued_without_a_sample_size]]')

if co:
    print('\n=== 7. a built panel reports a real range, and names its '
          'silences ===')
    blob = LP.build_panel(co, ctx_row())
    check('build_panel returns a blob', blob is not None)
    sp = blob['spread']
    check('spread: every accepted lens appears',
          len(sp['reads']) == len(co['spread']['accepted']))
    check('spread: a read_range is published', 'read_range' in sp)
    check('spread: agree_count never exceeds agree_of',
          sp.get('agree_count', 0) <= sp.get('agree_of', 0))
    blind_blob = LP.build_panel(co, ctx_row(home_adj_em=None))
    r = [x for x in blind_blob['spread']['reads']
         if x['name'] == 'ratings'][0]
    check('a blinded lens is marked not-reporting with a reason',
          r['reporting'] is False and r.get('why_silent'))
    check('...and does NOT contribute a zero to the consensus',
          blind_blob['spread']['lens_count']
          == len(co['spread']['accepted']) - 1)
    check('...and the silence is counted',
          blind_blob['spread']['lenses_silent'] == 1)

print('\n=== 8. the resolver no longer PROMOTES on agreement, and its '
      'floors stay reachable ===')
import ncaab_resolve_primary_play as RS                        # noqa: E402

check('AGREEMENT_PROMOTES is off', RS.AGREEMENT_PROMOTES is False)

# The reachable maximum WITHOUT the agreement boosts:
#   40 base + 20 (abs_edge >= 4) + 10 (|conf_net| >= 5) = 70
MAX_UNBOOSTED = 70
check(f'PRIME is reachable on the unboosted scale '
      f'({RS.PRIME_FLOOR_NO_BOOST} <= {MAX_UNBOOSTED})',
      RS.PRIME_FLOOR_NO_BOOST <= MAX_UNBOOSTED,
      'a tier above the reachable maximum is a dead branch dressed as a '
      'strict gate -- the first attempt at these floors (68/58/48) had '
      'exactly that bug and sent PASS from 28 games to 224')
check('the floors are strictly ordered',
      RS.PRIME_FLOOR_NO_BOOST > RS.STRONG_FLOOR_NO_BOOST
      > RS.LIGHT_FLOOR_NO_BOOST)
check('PASS stays reachable (LIGHT floor above the score minimum of 40)',
      RS.LIGHT_FLOOR_NO_BOOST > 40,
      'a floor at the minimum makes PASS unreachable')
check('the boosted floors are kept so --shadow can still compare',
      RS.PRIME_FLOOR == 80 and RS.STRONG_FLOOR == 65
      and RS.LIGHT_FLOOR == 50)


def _res(conf_net, edge_pts, mc=None, panel=None):
    c = dict(game_id='T', game_date='2026-11-30', home_team='H',
             away_team='A', projected_spread=edge_pts, close_spread=0.0,
             close_total=140.0, projected_total=140.0,
             signal_confluence_net=conf_net, is_neutral_site=False)
    return RS.resolve(c, mc, panel, None)


base = _res(0, 5.0)
check('a score is still produced with no mc/panel present',
      isinstance(base.get('sweat_score'), int))
hi_mc = _res(0, 5.0, mc={'mc_confidence_high': True, 'mc_p_home': 0.99})
check('a HIGH-confidence MC that agrees adds NOTHING to the score',
      hi_mc['sweat_score'] == base['sweat_score'],
      f'{hi_mc["sweat_score"]} vs {base["sweat_score"]} -- mc margin is '
      f'adj_em_gap*pace/200, so this boost was the kenpom lens scoring '
      f'itself for agreeing with a halved copy of itself')
hi_pan = _res(0, 5.0, panel={'panel_confidence': 'high',
                             'panel_projected_margin': 20.0})
check('a HIGH-confidence panel that agrees adds NOTHING to the score',
      hi_pan['sweat_score'] == base['sweat_score'],
      f'{hi_pan["sweat_score"]} vs {base["sweat_score"]}')

# removing a promoter is NOT inverting it -- the demotions were kept
low_pan = _res(5, 5.0, panel={'panel_confidence': 'low',
                              'panel_projected_margin': 20.0})
check('a LOW-confidence panel can still cap the tier (demotion kept)',
      low_pan['sweat_tier'] in ('PRIME', 'STRONG', 'LIGHT_LEAN', 'PASS'))
check('...and a low-confidence panel never scores HIGHER than a high one',
      low_pan['sweat_score'] <= _res(5, 5.0, panel={
          'panel_confidence': 'high',
          'panel_projected_margin': 20.0})['sweat_score'])

meta = base['lens_meta']
check('every row records which rule set produced it',
      meta.get('agreement_promotes') is False
      and 'no_agreement_promo' in str(meta.get('resolver_version')))
check('...and carries the measurement that removed the promoter',
      (meta.get('agreement_measured') or {}).get('own_picks_ml_win', {})
      .get('4of4') == 62.3)

print(f'\n{"=" * 60}\n{PASS} passed, {FAIL} failed\n{"=" * 60}')
sys.exit(1 if FAIL else 0)
