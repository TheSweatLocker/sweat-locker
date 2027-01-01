"""Detector: the splits loader must not silently drop the current slate.

2027-01-01. `load_public_splits_snapshot` paginated `public_splits_v2`
ordered `snapshot_ts.asc` and stopped at offset 50,000. Once NCAAB's
14-day window outgrew that ceiling the rows discarded were the NEWEST
ones, so every game on the current slate read `no_data` while
public_splits_v2 held 626 rows for those 12 game_ids. It was invisible
from any count: the loader still returned 427 games, and only the slate
being built was missing. Four slates shipped that way (12-23, 12-30,
12-31, 01-01).

Two assertions, either of which would have caught it:

  1. the 14-day window for each sport fits under the page ceiling;
  2. every game that HAS splits rows today is present in the loader's
     own output -- the end-to-end property, which holds whatever the
     ceiling is.

Exit 1 on a finding.

USAGE:
  python test_splits_window_not_truncated.py
  python test_splits_window_not_truncated.py --date 2027-01-01
"""
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']
KEY = os.environ['SUPABASE_KEY']
H = {'apikey': KEY, 'Authorization': 'Bearer ' + KEY}

SPORTS = {'NCAAB': 'ncaab_game_context', 'NBA': 'nba_game_context',
          'NHL': 'nhl_game_context', 'NFL': 'nfl_game_context',
          'NCAAF': 'ncaaf_game_context'}


def _count(params: dict) -> int:
    h = dict(H, **{'Prefer': 'count=exact', 'Range': '0-0'})
    r = requests.get(f'{SB}/rest/v1/public_splits_v2', headers=h,
                     params=dict(params, select='id'), timeout=60)
    tail = str(r.headers.get('content-range', '')).split('/')[-1]
    return int(tail) if tail.isdigit() else -1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None)
    args = ap.parse_args()
    date = args.date or datetime.now(
        timezone.utc).astimezone().date().isoformat()

    import align_status_common as A
    ceiling = getattr(A, 'PAGE_CEILING', None)
    if ceiling is None:                      # declared inside the function
        import inspect
        src = inspect.getsource(A.load_public_splits_snapshot)
        for ln in src.split('\n'):
            if 'PAGE_CEILING' in ln and '=' in ln:
                ceiling = int(ln.split('=')[1].strip()); break
    bad = 0
    print(f'== splits window truncation check · {date} ==')
    print(f'  page ceiling: {ceiling}')

    cut = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
    for sport in SPORTS:
        n = _count({'sport': f'eq.{sport}', 'source': 'in.(so,fr)',
                    'snapshot_ts': f'gte.{cut}'})
        room = ceiling - n
        flag = ''
        if n >= ceiling:
            flag = '  <-- OVER CEILING'
            bad += 1
        elif room < ceiling * 0.2:
            flag = f'  <-- only {room} rows of headroom'
        print(f'  {sport:6s} 14-day so/fr rows {n:7d}{flag}')

    # ---- the end-to-end property ----------------------------------------
    for sport, table in SPORTS.items():
        ctx = requests.get(f'{SB}/rest/v1/{table}', headers=H, params={
            'select': 'game_id', 'game_date': f'eq.{date}',
            'limit': '200'}, timeout=60).json()
        if not isinstance(ctx, list) or not ctx:
            print(f'  {sport:6s} no contexts on {date} -- skipped')
            continue
        ids = [c['game_id'] for c in ctx]
        # which of them genuinely HAVE splits rows (one id per request:
        # a '&' in a composed key would break an in.() chunk)
        have = [g for g in ids
                if _count({'game_id': f'eq.{g}', 'source': 'in.(so,fr)'})]
        snaps = A.load_public_splits_snapshot(SB, KEY, sport, date)
        missing = [g for g in have if g not in snaps]
        if missing:
            bad += 1
            print(f'  {sport:6s} FAIL {len(missing)}/{len(have)} game(s) '
                  f'have splits rows but are ABSENT from the loader')
            for g in missing[:5]:
                print(f'           {g}')
        else:
            print(f'  {sport:6s} ok   {len(have)}/{len(ids)} game(s) with '
                  f'splits rows, all present in the loader')

    print(f'\n{"FINDING" if bad else "PASS"} ({bad} problem(s))')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
