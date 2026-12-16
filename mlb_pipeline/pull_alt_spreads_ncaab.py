#!/usr/bin/env python3
"""Capture NCAAB alternate ("cheating") spread prices from the Odds API.

== WHY (2026-12-15) ====================================================
ANDY: *"start capturing alt spread prices"*.

B378 measured that no favourite MONEYLINE band beats its posted price (all
favourites -6.06% ROI on n=1,601 graded 2026-27 games) even though
favourites laying 9+ points win outright 83-94%. The books charge what the
win rate is worth. The one route the measurements did NOT close is the
BOUGHT-DOWN spread -- and the pipeline stored no alternate-spread prices
anywhere, so it could not be tested. This is that capture.

Judge a captured price with `ncaab_alt_line_fair_value.py`, which gives the
no-vig fair price for every (spread laid) x (margin needed) pair from
11,615 graded games.

== API NOTES THAT COST TIME TO LEARN ===================================
* `alternate_spreads` is NOT available on the bulk `/odds` endpoint. It
  only comes from `/events/{id}/odds`, i.e. ONE REQUEST PER GAME.
* Billing is markets x regions per request: 1 market x `us,us2` = 2
  credits per event, ~70 for a 35-game slate. Measured 2026-12-15 at
  45,718 used of 5,000,000 -- immaterial, so this may run hourly.
* Depth varies hugely by book. On the 12-15 Colorado game DraftKings
  posted 48 distinct points and rebet 46, FanDuel only 12.
* `point` is signed from each outcome's own team's view, so the favourite's
  rungs are NEGATIVE. Both sides are stored; filter on sign, do not assume.

== STORAGE =============================================================
Writes `ncaab_alt_spreads` (see migration 20261215a). Deliberately NOT
`line_snapshot`: that table has 20+ readers and several do not filter on
`market`, so ~9,500 alt rows per slate would corrupt their counts.

If the table does not exist yet, captures SPOOL to
`_alt_spreads/NCAAB_<date>.jsonl` so nothing is lost, and `--flush-spool`
replays them once the migration is applied.

    python pull_alt_spreads_ncaab.py                 # today's slate
    python pull_alt_spreads_ncaab.py --date 2026-12-15
    python pull_alt_spreads_ncaab.py --dry-run       # fetch, print, no write
    python pull_alt_spreads_ncaab.py --flush-spool   # replay spooled files
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / '.env')

SB = os.environ.get('SUPABASE_URL')
SB_KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ.get('SUPABASE_KEY')
ODDS_KEY = os.environ.get('ODDS_API_KEY')

ODDS_BASE = 'https://api.the-odds-api.com/v4/sports/basketball_ncaab'
REGIONS = 'us,us2'
TABLE = 'ncaab_alt_spreads'
SPOOL_DIR = HERE / '_alt_spreads'

H_WRITE = {'apikey': SB_KEY or '', 'Authorization': f'Bearer {SB_KEY or ""}',
           'Content-Type': 'application/json', 'Prefer': 'return=minimal'}


def today_et() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=5)).strftime('%Y-%m-%d')


def et_date_of(commence_iso: str) -> str:
    """Slate date in ET. `commence_time` is a real UTC instant, so slicing
    it to 10 chars gives TOMORROW for any evening tip -- the trap recorded
    in feedback_a_utc_instant_sliced_to_a_date_is_the_wrong_slate."""
    try:
        t = datetime.fromisoformat(str(commence_iso).replace('Z', '+00:00'))
    except Exception:
        return str(commence_iso)[:10]
    return (t.astimezone(timezone.utc) - timedelta(hours=5)).strftime('%Y-%m-%d')


def table_exists() -> bool:
    if not (SB and SB_KEY):
        return False
    try:
        r = requests.get(f'{SB}/rest/v1/{TABLE}', params={'select': 'id', 'limit': '1'},
                         headers={'apikey': SB_KEY,
                                  'Authorization': f'Bearer {SB_KEY}'}, timeout=15)
        return r.status_code == 200
    except Exception:
        return False


def fetch_events():
    r = requests.get(f'{ODDS_BASE}/events', params={'apiKey': ODDS_KEY}, timeout=25)
    if r.status_code != 200:
        print(f'  xx  events {r.status_code}: {r.text[:140]}')
        return []
    return r.json()


def fetch_alt(event_id: str):
    r = requests.get(f'{ODDS_BASE}/events/{event_id}/odds',
                     params={'apiKey': ODDS_KEY, 'regions': REGIONS,
                             'markets': 'alternate_spreads',
                             'oddsFormat': 'american'}, timeout=30)
    cost = r.headers.get('x-requests-last')
    left = r.headers.get('x-requests-remaining')
    if r.status_code != 200:
        return None, cost, left, f'{r.status_code}: {r.text[:120]}'
    return r.json(), cost, left, None


def main_spread_of(payload) -> float | None:
    """Consensus standard line from the alt ladder: the point whose two
    sides are closest to even. Only a fallback for bucketing; the real
    close_spread lives in ncaab_game_context."""
    best, best_gap = None, None
    home = payload.get('home_team')
    by_point = {}
    for b in payload.get('bookmakers', []):
        for m in b.get('markets', []):
            if m.get('key') != 'alternate_spreads':
                continue
            for o in m.get('outcomes', []):
                if o.get('name') != home or o.get('point') is None:
                    continue
                by_point.setdefault(float(o['point']), []).append(o.get('price'))
    for pt, prices in by_point.items():
        prices = [p for p in prices if isinstance(p, (int, float))]
        if not prices:
            continue
        gap = abs(sum(prices) / len(prices) + 110)
        if best_gap is None or gap < best_gap:
            best, best_gap = pt, gap
    return best


def rows_from(payload, main_spread) -> list[dict]:
    home, away = payload.get('home_team'), payload.get('away_team')
    gd = et_date_of(payload.get('commence_time'))
    out = []
    for b in payload.get('bookmakers', []):
        for m in b.get('markets', []):
            if m.get('key') != 'alternate_spreads':
                continue
            for o in m.get('outcomes', []):
                pt, pr, nm = o.get('point'), o.get('price'), o.get('name')
                if pt is None or pr is None or not nm:
                    continue
                side = 'HOME' if nm == home else ('AWAY' if nm == away else None)
                out.append({
                    'game_id': payload.get('id'),
                    'sport': 'NCAAB',
                    'game_date': gd,
                    'commence_time': payload.get('commence_time'),
                    'book': b.get('key'),
                    'team': nm,
                    'side': side,
                    'point': float(pt),
                    'price': int(pr),
                    'main_spread': main_spread,
                    'is_favorite': float(pt) < 0,
                    'raw': {'market': 'alternate_spreads',
                            'last_update': m.get('last_update')},
                })
    return out


def write_rows(rows, dry=False) -> tuple[int, str]:
    if not rows:
        return 0, 'nothing'
    if dry:
        return 0, 'dry-run'
    if table_exists():
        ok = 0
        for i in range(0, len(rows), 500):
            chunk = rows[i:i + 500]
            r = requests.post(f'{SB}/rest/v1/{TABLE}', headers=H_WRITE,
                              data=json.dumps(chunk), timeout=45)
            if r.status_code in (200, 201, 204):
                ok += len(chunk)
            else:
                print(f'    xx  insert {r.status_code}: {r.text[:160]}')
        return ok, 'db'
    SPOOL_DIR.mkdir(exist_ok=True)
    gd = rows[0].get('game_date') or today_et()
    p = SPOOL_DIR / f'NCAAB_{gd}.jsonl'
    stamp = datetime.now(timezone.utc).isoformat()
    with p.open('a', encoding='utf-8') as f:
        for row in rows:
            row = dict(row); row['captured_at'] = stamp
            f.write(json.dumps(row) + '\n')
    return len(rows), f'spool:{p.name}'


def flush_spool() -> int:
    if not table_exists():
        print('xx  table still missing - apply migration 20261215a first')
        return 1
    if not SPOOL_DIR.exists():
        print('no spool directory; nothing to replay')
        return 0
    total = 0
    for p in sorted(SPOOL_DIR.glob('NCAAB_*.jsonl')):
        rows = []
        for line in p.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        if not rows:
            continue
        n, how = write_rows(rows)
        print(f'  {p.name}: replayed {n}/{len(rows)} ({how})')
        if n == len(rows):
            p.rename(p.with_suffix('.jsonl.done'))
            total += n
    print(f'flushed {total} rows')
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='ET slate date (default today)')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--flush-spool', action='store_true')
    ap.add_argument('--min-spread', type=float, default=0.0,
                    help='only games whose standard line is at least this big')
    ap.add_argument('--limit', type=int, default=0)
    args = ap.parse_args()

    if args.flush_spool:
        return flush_spool()
    if not ODDS_KEY:
        print('xx  ODDS_API_KEY missing - abort')
        return 1

    target = args.date or today_et()
    evs = fetch_events()
    slate = [e for e in evs if et_date_of(e.get('commence_time')) == target]
    print(f'NCAAB alt spreads - {target} - {len(slate)} of {len(evs)} events on this slate')
    if args.limit:
        slate = slate[:args.limit]
    dest = 'db' if table_exists() else f'spool ({SPOOL_DIR.name}/) - table not created yet'
    print(f'destination: {dest}')

    tot_rows = tot_games = 0
    left = None
    for e in slate:
        payload, cost, left, err = fetch_alt(e['id'])
        name = f"{e.get('away_team')} @ {e.get('home_team')}"
        if err:
            print(f'  xx  {name}: {err}')
            continue
        ms = main_spread_of(payload)
        if args.min_spread and (ms is None or abs(ms) < args.min_spread):
            print(f'  - {name}: standard line {ms} under --min-spread, skipped')
            continue
        rows = rows_from(payload, ms)
        n, how = write_rows(rows, dry=args.dry_run)
        books = len({r['book'] for r in rows})
        print(f'  OK  {name[:44]:44s} line {str(ms):>6s}  '
              f'{len(rows):4d} prices / {books} books -> {how}')
        tot_rows += len(rows) if args.dry_run else n
        tot_games += 1
        time.sleep(0.15)
    print(f'\n{tot_games} games, {tot_rows} prices'
          + (f', API credits remaining {left}' if left else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
