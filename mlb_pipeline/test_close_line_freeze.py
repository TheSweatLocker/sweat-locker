"""A started game must never have its closing line overwritten.

2026-12-17. `is_pregame()` has existed since 2026-09-21 and four odds
PULLERS call it. The three CONTEXT BUILDERS that write the very same
close_* columns did not, and on 2026-12-17 a build run at 04:09Z wrote
SF @ LAC's in-game line (spread -23.5 at +324/-478, total 38.5) over its
real close (-9.5 at -110, 50.5 at -109, captured 00:56Z, 20 min pre-tip).

These drive the REAL upsert_context, with the network stubbed, so the
test fails if the guard is removed from the shipping path -- not from a
re-implementation of it in the test.
"""
import os, sys, json
from datetime import datetime, timedelta, timezone

os.environ.setdefault('SUPABASE_URL', 'http://stub')
os.environ.setdefault('SUPABASE_KEY', 'stub')

import nfl_game_context as ctx

CLOSE = ('close_spread', 'close_total', 'close_home_ml', 'close_away_ml',
         'close_spread_home_price', 'close_spread_away_price',
         'close_total_over_price', 'close_total_under_price')

STORED_SF = {
    'game_id': 'sf_lac', 'kickoff_utc': '2026-12-18T01:16:15+00:00',
    'open_spread': 2.5, 'open_total': 50.5, 'open_home_ml': -140,
    'open_away_ml': 120, 'primary_play': None,
    'close_spread': -9.5, 'close_total': 50.5,
    'close_home_ml': -420, 'close_away_ml': 330,
    'close_spread_home_price': -110, 'close_spread_away_price': -110,
    'close_total_over_price': -109, 'close_total_under_price': -109,
}

def _live_row(gid, kickoff, **over):
    r = {'game_id': gid, 'game_date': '2026-12-17', 'home_team': 'LAC',
         'away_team': 'SF', 'kickoff_utc': kickoff, 'sweat_score': 50,
         'sweat_tier': 'LEAN',
         'close_spread': -23.5, 'close_total': 38.5,
         'close_home_ml': -478, 'close_away_ml': 324,
         'close_spread_home_price': 324, 'close_spread_away_price': -478,
         'close_total_over_price': 168, 'close_total_under_price': -226}
    r.update(over); return r

class _Resp:
    def __init__(self, code, payload): self.status_code=code; self._p=payload; self.text=''
    def json(self): return self._p

def _run(rows, stored):
    """Call the real upsert_context with the network stubbed."""
    posted = []
    class _Req:
        @staticmethod
        def get(url, **kw): return _Resp(200, stored)
        @staticmethod
        def post(url, **kw):
            posted.append(kw.get('json')); return _Resp(201, [])
        @staticmethod
        def patch(url, **kw): return _Resp(204, [])
    # The freeze lives in close_line_freeze, which holds its OWN `requests`
    # reference -- stubbing only the builder's left the guard talking to the
    # network and silently taking its lookup-failure path.
    import close_line_freeze as clf
    real, real_clf = ctx.requests, clf.requests
    ctx.requests = _Req
    clf.requests = _Req
    try:
        ctx.upsert_context(rows, dry_run=False)
    finally:
        ctx.requests = real
        clf.requests = real_clf
    assert posted, 'upsert_context never POSTed'
    return posted[0]

fails = []
def check(name, cond, detail=''):
    print(('  PASS  ' if cond else '  FAIL  ') + name + ('' if cond else f'  -> {detail}'))
    if not cond: fails.append(name)

print('== started game WITH a stored close: every close_* must revert ==')
out = _run([_live_row('sf_lac', '2026-12-18T01:16:15+00:00')], [STORED_SF])
row = out[0]
for c in CLOSE:
    check(f'{c} frozen at stored', row.get(c) == STORED_SF[c],
          f'got {row.get(c)!r} want {STORED_SF[c]!r}')
check('the live -23.5 did not survive', row.get('close_spread') != -23.5)
check('the live +324 price did not survive', row.get('close_spread_home_price') != 324)

print('== a PREGAME game must keep the fresh pull ==')
future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
out = _run([_live_row('fut', future, close_spread=-11.5,
                      close_spread_home_price=-111)], [])
check('pregame close_spread kept', out[0].get('close_spread') == -11.5,
      f"got {out[0].get('close_spread')!r}")
check('pregame price kept', out[0].get('close_spread_home_price') == -111,
      f"got {out[0].get('close_spread_home_price')!r}")

print('== started game with NO stored row: live line must not become a close ==')
out = _run([_live_row('new_started', '2026-12-18T01:16:15+00:00')], [])
check('unseen started game nulls close_spread', out[0].get('close_spread') is None,
      f"got {out[0].get('close_spread')!r}")
check('unseen started game nulls the price', out[0].get('close_spread_home_price') is None,
      f"got {out[0].get('close_spread_home_price')!r}")

print('== batch keys stay uniform (a popped key 400s the whole slate) ==')
out = _run([_live_row('sf_lac', '2026-12-18T01:16:15+00:00'),
            _live_row('fut', future)], [STORED_SF])
keysets = {frozenset(r.keys()) for r in out}
check('all rows in the batch carry the same keys', len(keysets) == 1,
      f'{len(keysets)} distinct key sets')

# ── the shared module directly: the NBA/NHL shape ────────────────────────
# Those two builders never put the kickoff ON the row -- the column is
# populated in the table by a different writer. If the guard trusted
# row[kickoff_key] alone it would score a clean zero on both sports.
import close_line_freeze as clf

def _mod_run(rows, stored, status=200):
    class _Req:
        @staticmethod
        def get(url, **kw): return _Resp(status, stored)
    real = clf.requests
    clf.requests = _Req
    try:
        return clf.freeze_started_close('nba_game_context', rows,
                                        'http://stub', {},
                                        kickoff_key='commence_time_utc',
                                        verbose=False)
    finally:
        clf.requests = real

print('== kickoff ONLY in the stored row (NBA/NHL): must still freeze ==')
row = {'game_id': 'g1', 'home_team': 'BOS', 'away_team': 'WAS',
       'close_spread': -23.5, 'close_spread_home_price': 324,
       'close_total': 38.5}
n = _mod_run([row], [{'game_id': 'g1',
                      'commence_time_utc': '2026-12-18T01:16:15+00:00',
                      'close_spread': -9.5, 'close_spread_home_price': -110,
                      'close_total': 50.5}])
check('froze despite no kickoff on the row', n == 1, f'froze {n}')
check('close_spread restored', row['close_spread'] == -9.5, f"got {row['close_spread']!r}")
check('price restored', row['close_spread_home_price'] == -110,
      f"got {row['close_spread_home_price']!r}")

print('== pregame per the stored kickoff: must NOT freeze ==')
fut = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
row2 = {'game_id': 'g2', 'close_spread': -4.5, 'close_total': 220.5}
n = _mod_run([row2], [{'game_id': 'g2', 'commence_time_utc': fut,
                       'close_spread': -9.9, 'close_total': 9.9}])
check('pregame left alone', n == 0, f'froze {n}')
check('fresh close_spread kept', row2['close_spread'] == -4.5, f"got {row2['close_spread']!r}")

print('== lookup FAILS: leave the pull alone, never guess ==')
# The row must carry a PAST kickoff of its own, or this case passes for the
# wrong reason: with no kickoff anywhere the guard bails one step earlier and
# a missing looked_up check would go undetected (mutation MISSED, 2026-12-17).
row3 = {'game_id': 'g3', 'close_spread': -23.5,
        'commence_time_utc': '2026-12-18T01:16:15+00:00'}
n = _mod_run([row3], {'message': 'boom'}, status=500)
check('no freeze on a failed lookup', n == 0, f'froze {n}')
check('close_spread untouched on failure', row3['close_spread'] == -23.5,
      f"got {row3['close_spread']!r}")

print('== MIXED slate: a finished game has no close_* keys of its own ==')
# Once a game is over the Odds API drops it, so enrich_market writes no
# close_* onto that row -- while a pregame sibling does. Key-union
# normalization then sends the started row as an explicit NULL.
gone = {'game_id': 'done', 'home_team': 'IND', 'away_team': 'POR'}
live = {'game_id': 'soon', 'home_team': 'TOR', 'away_team': 'GSW',
        'close_spread': -1.5, 'close_total': 221.5}
n = _mod_run([gone, live],
             [{'game_id': 'done',
               'commence_time_utc': '2026-12-18T01:16:15+00:00',
               'close_spread': -6.5, 'close_total': 219.5},
              {'game_id': 'soon', 'commence_time_utc': fut,
               'close_spread': None, 'close_total': None}])
check('the finished game was frozen', n == 1, f'froze {n}')
check('stored close restored onto a keyless row',
      gone.get('close_spread') == -6.5, f"got {gone.get('close_spread')!r}")
check('stored total restored too', gone.get('close_total') == 219.5,
      f"got {gone.get('close_total')!r}")
check('the pregame sibling kept its fresh pull',
      live['close_spread'] == -1.5, f"got {live['close_spread']!r}")
check('both rows now carry the same close keys',
      {k for k in gone if k.startswith('close_')} ==
      {k for k in live if k.startswith('close_')},
      f"{sorted(k for k in gone if k.startswith('close_'))} vs "
      f"{sorted(k for k in live if k.startswith('close_'))}")

print('== close_columns picks up every naming family ==')
cc = clf.close_columns({'close_spread': 1, 'close_puckline_home_price': 2,
                        'home_ml_close': 3, 'close_price_book': 4,
                        'projected_total': 5, 'home_ml_open': 6})
check('finds close_* and *_ml_close', set(cc) == {
      'close_spread', 'close_puckline_home_price', 'home_ml_close',
      'close_price_book'}, f'got {cc}')
check('does not touch projections or opens',
      'projected_total' not in cc and 'home_ml_open' not in cc, f'got {cc}')

print()
if fails:
    print(f'FAILED {len(fails)}: ' + ', '.join(fails)); sys.exit(1)
print('all close-line freeze assertions pass')
