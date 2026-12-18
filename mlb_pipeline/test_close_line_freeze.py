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
    real = ctx.requests
    ctx.requests = _Req
    try:
        ctx.upsert_context(rows, dry_run=False)
    finally:
        ctx.requests = real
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

print()
if fails:
    print(f'FAILED {len(fails)}: ' + ', '.join(fails)); sys.exit(1)
print('all close-line freeze assertions pass')
