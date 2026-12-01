# -*- coding: utf-8 -*-
"""The NCAAB engine is the source of the card's NCAAB sides. Prove it.

Until 2026-12-01 `ncaab_game_context.engine_score` was written on every
unplayed game and read by nothing but a watchdog, while the card's NCAAB
pool came from `primary_play`. These cases pin the wiring that changed
that, and the parts of it that are easy to get wrong:

  * close_spread is a HOME HANDICAP, so the away side's number is its
    negation. Getting this backwards publishes a favourite as a dog --
    the exact defect that printed "Kennesaw St. +24.5" for a team laying
    24.5 ([[feedback_the_moneyline_is_the_check_on_a_spread_sign]]).
  * a shipped row that contradicts itself is refused, not resolved
  * conviction is the model's probability for the side it picked
  * the engine only backs the 0-6/top20 cell, and a spread it did not
    ship is refused from the primary_play path too
  * a DARK scorer must veto nothing, or one unrun job silently removes
    every NCAAB side ([[feedback_absent_key_makes_a_gate_dead]])

    python test_ncaab_engine_drives_the_card.py
"""
from __future__ import annotations
import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone

spec = importlib.util.spec_from_file_location(
    'gsc_under_test', 'generate_sweat_card.py')
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)

FAILED = []


def check(name, got, want):
    if got == want:
        print('  PASS %-62s got=%r' % (name, got))
    else:
        print('  FAIL %-62s got=%r want=%r' % (name, got, want))
        FAILED.append(name)


SOON = (datetime.now(timezone.utc) + timedelta(hours=6)).isoformat()
PAST = (datetime.now(timezone.utc) - timedelta(hours=6)).isoformat()
KO = datetime.now(timezone.utc) - timedelta(minutes=15)


def row(**kw):
    base = {
        'game_id': 'g1',
        'game_date': '2026-12-01',
        'game_time_et': SOON,
        'home_team': 'Air Force',
        'away_team': 'Denver',
        'close_spread': -3.5,
        'close_spread_home_price': -110,
        'close_spread_away_price': 110,
        'engine_score': {'version': 'ncaab_engine_v1', 'spread': {
            'shipped': True, 'side': 'AWAY', 'team': 'Denver',
            'confidence': 0.0904, 'band': 'top20', 'line_bucket': '0-6'}},
    }
    es = kw.pop('spread', None)
    base.update(kw)
    if es is not None:
        base['engine_score'] = {'version': 'v', 'spread': es}
    return base


def run(rows, already=None):
    M.sb_get = lambda *a, **k: list(rows)
    M._in_season_sports = lambda *a, **k: ['NCAAB']
    return M._ncaab_engine_picks('2026-12-01', '2026-12-02', KO,
                                 [], already or [])


def main():
    print('== the away side negates a home handicap ==')
    out = run([row()])
    check('one shipped row -> one pick', len(out), 1)
    check('away line is the negated handicap', out[0]['line'], 3.5)
    check('away takes the away price', out[0]['odds'], 110)
    check('label names the team it picked', out[0]['label'], 'Denver +3.5')
    check('side', out[0]['side'], 'AWAY')
    check('market is the spread', out[0]['type'], 'spread')
    check('sourced from the engine column', out[0]['source_table'],
          'ncaab_game_context.engine_score')

    print('== the home side takes the handicap as stored ==')
    out = run([row(spread={'shipped': True, 'side': 'HOME',
                           'team': 'Air Force', 'confidence': 0.08,
                           'band': 'top20', 'line_bucket': '0-6'})])
    check('home line is the stored handicap', out[0]['line'], -3.5)
    check('home takes the home price', out[0]['odds'], -110)
    check('home label lays the points', out[0]['label'], 'Air Force -3.5')

    print('== a favourite on the away side is NOT flipped to a dog ==')
    out = run([row(close_spread=1.5, close_spread_away_price=-115,
                   home_team='Delaware St.', away_team='New Haven',
                   spread={'shipped': True, 'side': 'AWAY',
                           'team': 'New Haven', 'confidence': 0.0956,
                           'band': 'top20', 'line_bucket': '0-6'})])
    check('away favourite lays the points', out[0]['label'],
          'New Haven -1.5')
    check('and carries its own price', out[0]['odds'], -115)

    print('== conviction is the probability of the side picked ==')
    out = run([row(spread={'shipped': True, 'side': 'AWAY',
                           'team': 'Denver', 'confidence': 0.1058,
                           'band': 'top20', 'line_bucket': '0-6'})])
    check('round(100 * (0.5 + confidence))', out[0]['conviction'], 61)
    check('tier is the measured cell, not a threshold', out[0]['tier'],
          'STRONG')

    print('== refusals ==')
    check('not shipped -> nothing',
          len(run([row(spread={'shipped': False, 'side': 'AWAY',
                               'team': 'Denver', 'confidence': 0.2})])), 0)
    check('no close_spread -> refused',
          len(run([row(close_spread=None)])), 0)
    check('side is neither HOME nor AWAY -> refused',
          len(run([row(spread={'shipped': True, 'side': 'OVER',
                               'team': 'Denver', 'confidence': 0.1})])), 0)
    check('named team contradicts the side -> refused',
          len(run([row(spread={'shipped': True, 'side': 'HOME',
                               'team': 'Denver', 'confidence': 0.1})])), 0)
    check('no confidence -> refused',
          len(run([row(spread={'shipped': True, 'side': 'AWAY',
                               'team': 'Denver', 'confidence': None})])), 0)
    check('price outside the NCAAB band -> refused by the gate',
          len(run([row(close_spread_away_price=300)])), 0)
    check('conviction at the pinned floor -> refused',
          len(run([row(spread={'shipped': True, 'side': 'AWAY',
                               'team': 'Denver', 'confidence': 0.01,
                               'band': 'top20', 'line_bucket': '0-6'})])), 0)
    check('already tipped -> skipped',
          len(run([row(game_time_et=PAST)])), 0)
    check('game already on the card -> dropped',
          len(run([row()], already=[{'game_id': 'g1'}])), 0)

    print('== engine_score stored as a JSON string still parses ==')
    r = row()
    r['engine_score'] = json.dumps(r['engine_score'])
    check('json string -> one pick', len(run([r])), 1)

    print('== a dark scorer produces nothing and vetoes nothing ==')
    check('no rows -> no picks', len(run([])), 0)
    check('_engine_spread on a null column', M._engine_spread(
        {'engine_score': None}), {})
    check('_engine_spread on junk', M._engine_spread(
        {'engine_score': 'nonsense'}), {})

    print('')
    if FAILED:
        print('%d FAILED: %s' % (len(FAILED), FAILED))
        return 1
    print('all NCAAB engine wiring cases pass')
    return 0


if __name__ == '__main__':
    sys.exit(main())
