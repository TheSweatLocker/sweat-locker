"""Line history writer — per-book odds trajectory (2026-08-13).

Complements write_line_snapshot.py (OddsCrowd sharp-flow snapshots) by
capturing PER-BOOK ODDS PRICES over time. That's the data behind the
Steam Room tab's price sparklines and the steam/RLM detector.

Two distinct time-series, both feed the Steam Room:
  write_line_snapshot → line_snapshot table → money%/bets%/divergence
                        over time (sharp/public flow)
  write_line_history  → line_history table  → per-book (line, price)
                        over time (odds drift, steam-move detection)

Runs after every odds pull. Reads today's odds_cache rows, iterates the
bookmakers[] arrays, snapshots one row per (game_id, market, book, side)
into line_history.

Sport-universal — SPORT_TO_CACHE_KEY_PREFIX covers all 7 registered sports.
Snapshot cadence matches whatever cron the caller runs at; the 14-day
retention on line_history keeps table size bounded.

CLI:
    python write_line_history.py [--sport MLB] [--dry-run]
"""
from __future__ import annotations
import argparse, os, sys
from datetime import datetime, timezone

import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

from pathlib import Path
_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json', 'Prefer': 'return=minimal'}

# odds_cache stores per-sport per-day rows with the full bookmakers[] array.
SPORT_TO_CACHE_KEY_PREFIX = {
    'MLB':   'odds_games_MLB_',
    'NFL':   'odds_games_NFL_',
    'NCAAF': 'odds_games_NCAAF_',
    'NCAAB': 'odds_games_NCAAB_',
    'NBA':   'odds_games_NBA_',
    'NHL':   'odds_games_NHL_',
    'UFC':   'odds_games_UFC_',
}


def _norm(line, price):
    """Compare shape. PostgREST may hand numerics back as str or float."""
    if line is None or line == '':
        ln = None
    else:
        try:
            ln = float(line)
        except (TypeError, ValueError):
            ln = str(line)
    try:
        pr = int(price)
    except (TypeError, ValueError):
        pr = price
    return (ln, pr)


def latest_by_series(sport: str, want: set, page_cap: int = 14) -> dict | None:
    """Newest stored (line, price) per (game_id, market, book, side).

    Walks the PRIMARY KEY descending, newest first, and stops as soon as
    every series in `want` has been seen. Ids are assigned in insert order,
    so the newest ids are the last poll's rows and one or two pages normally
    cover the whole board.

    Deliberately NOT `captured_at >= today ORDER BY id`: that filters on one
    column while ordering by another, uses neither index, and times out with
    57014 on this table (measured 2026-11-28, and the same shape killed
    refresh_unposted_pick_lines NCAAF).

    Returns None if the read fails -- the caller must then write everything,
    because skipping a write on incomplete knowledge would silently drop
    real line movement.
    """
    out: dict = {}
    last = None
    for _ in range(page_cap):
        p = [('select', 'id,game_id,market,book,side,line,price'),
             ('sport', f'eq.{sport}'), ('order', 'id.desc'), ('limit', '1000')]
        if last is not None:
            p.append(('id', f'lt.{last}'))
        try:
            r = requests.get(f'{SB}/rest/v1/line_history', headers=H_READ,
                             params=p, timeout=60)
        except Exception as e:
            print(f'  ! prior-value read failed ({e.__class__.__name__}) '
                  f'-- writing every row')
            return None
        if r.status_code not in (200, 206):
            print(f'  ! prior-value read HTTP {r.status_code} '
                  f'-- writing every row')
            return None
        body = r.json()
        if not isinstance(body, list) or not body:
            break
        for x in body:
            k = (x.get('game_id'), x.get('market'), x.get('book'),
                 x.get('side'))
            if k not in out:                      # id.desc -> first is newest
                out[k] = _norm(x.get('line'), x.get('price'))
        last = body[-1].get('id')
        if len(body) < 1000 or last is None:
            break
        if want and want.issubset(out.keys()):
            break
    return out


def snapshot_from_odds_cache(sport: str, dry_run: bool = False,
                             dedupe: bool = True) -> int:
    prefix = SPORT_TO_CACHE_KEY_PREFIX.get(sport)
    if not prefix:
        print(f'  {sport}: no cache prefix mapping — skip'); return 0

    # Pull today's cache rows — most recent 20 is generous for one sport/day
    r = requests.get(f'{SB}/rest/v1/odds_cache', headers=H_READ,
        params={'cache_key': f'like.{prefix}%',
                'select': 'cache_key,data,fetched_at',
                'order': 'fetched_at.desc', 'limit': 20},
        timeout=15)
    if r.status_code != 200:
        print(f'  odds_cache read failed: {r.status_code}'); return 0
    rows = r.json()
    if not isinstance(rows, list) or not rows:
        print(f'  {sport}: no odds_cache rows found'); return 0

    # 2026-09-11 STALENESS GUARD. write_line_history dutifully snapshotted
    # a 2-day-stale MLB odds_cache row every 15 min for days, tagging it
    # captured_at=now — polluting line_history with fake "movement" and
    # feeding detect_line_movement stale single-book data. Split showed
    # no line movement today because every row was the SAME 9/9 snapshot
    # with our own 'sweatlocker' book only. Fix: skip cache rows older
    # than 12h — if the app hasn't refreshed the cache, don't fake it.
    from datetime import timedelta
    _now = datetime.now(timezone.utc)
    _fresh_rows = []
    for _row in rows:
        try:
            _ft = _row.get('fetched_at')
            if not _ft: continue
            _fd = datetime.fromisoformat(str(_ft).replace('Z', '+00:00'))
            if (_now - _fd) < timedelta(hours=12):
                _fresh_rows.append(_row)
        except (ValueError, TypeError):
            continue
    if not _fresh_rows:
        _newest_age = 'unknown'
        if rows:
            try:
                _fd = datetime.fromisoformat(str(rows[0].get('fetched_at','')).replace('Z','+00:00'))
                _newest_age = f'{(_now - _fd).total_seconds() / 3600:.1f}h old'
            except: pass
        print(f'  {sport}: all odds_cache rows stale (newest {_newest_age}) — skip write')
        return 0
    rows = _fresh_rows

    now = datetime.now(timezone.utc).isoformat()
    written = 0
    seen_keys: set = set()  # dedup within this run — one row per (gid,market,book,side)

    batch: list = []
    for cache_row in rows:
        games = cache_row.get('data') or []
        if not isinstance(games, list): continue
        for game in games:
            gid = game.get('id') or game.get('game_id')
            if not gid: continue
            matchup = f"{game.get('away_team','?')} @ {game.get('home_team','?')}"
            commence = game.get('commence_time')
            bookmakers = game.get('bookmakers') or []
            for bm in bookmakers:
                book = bm.get('key') or bm.get('title')
                if not book: continue
                for mkt in (bm.get('markets') or []):
                    mk = mkt.get('key','')
                    if mk == 'h2h': market = 'ml'
                    elif mk == 'spreads': market = 'spread'
                    elif mk == 'totals': market = 'total'
                    else: continue
                    for outcome in (mkt.get('outcomes') or []):
                        name = (outcome.get('name') or '').lower()
                        if market == 'total':
                            side = 'over' if 'over' in name else 'under' if 'under' in name else None
                        else:
                            home = (game.get('home_team') or '').lower()
                            away = (game.get('away_team') or '').lower()
                            if name == home: side = 'home'
                            elif name == away: side = 'away'
                            else: side = None
                        if not side: continue
                        price = outcome.get('price')
                        if price is None: continue
                        key = (gid, market, book, side)
                        if key in seen_keys: continue
                        seen_keys.add(key)
                        batch.append({
                            'sport': sport,
                            'game_id': gid,
                            'matchup': matchup,
                            'commence_time': commence,
                            'market': market,
                            'book': book,
                            'side': side,
                            'line': outcome.get('point'),
                            'price': int(price),
                            'captured_at': now,
                        })

    if not batch:
        print(f'  {sport}: no bookmaker rows to snapshot'); return 0

    # == 2026-11-28 . WRITE ON CHANGE =====================================
    # MEASURED on the 40,000 newest rows (6,534 distinct series): 30,859 of
    # 33,466 rows that had a prior capture were BYTE-IDENTICAL to it -- 92.2%
    # restatement, 7.8% real movement. line_history is 57.7% of every row in
    # the database and took 89.1% of all writes today (333,866 of 374,521),
    # so ~82% of this database's entire write volume was re-recording a price
    # that had not moved. That is the WAL behind checkpoints flushing 32-65 MB
    # every five minutes, and it is paid for TWICE -- once as an INSERT and
    # again as a DELETE when the 14-day prune reaches it.
    #
    # A row is written only when (line, price) differs from the newest stored
    # row for that series. Every distinct price level still lands, so the
    # sparklines, the steam/RLM detector and the 14-day window are unchanged;
    # what stops is the duplicate between two identical observations.
    #
    # FAIL-SAFE BY CONSTRUCTION: latest_by_series returns None on any read
    # failure and this writes the full batch, which is exactly the old
    # behaviour. Dropping a write on incomplete knowledge would lose real
    # movement, so the degraded path is the LOUD one.
    #
    # Freshness is NOT inferred from these rows: nothing gates on their
    # recency (assert_slate_freshness.py does not read this table) and every
    # run already records itself in workflow_heartbeat.
    skipped = 0
    if dedupe and batch:
        prev = latest_by_series(sport, {(b['game_id'], b['market'], b['book'],
                                         b['side']) for b in batch})
        if prev is not None:
            kept = []
            for b in batch:
                k = (b['game_id'], b['market'], b['book'], b['side'])
                if k in prev and prev[k] == _norm(b['line'], b['price']):
                    skipped += 1
                    continue
                kept.append(b)
            batch = kept

    if dry_run:
        print(f'  {sport}: [DRY] would write {len(batch)} snapshots, '
              f'skipped {skipped} unchanged '
              f'({100.0*skipped/(skipped+len(batch)):.1f}% of the board)'
              if (skipped + len(batch)) else
              f'  {sport}: [DRY] nothing to write')
        for row in batch[:4]:
            print(f'    {row["market"]:6} {row["book"]:15} {row["side"]:5} L{row["line"]} p{row["price"]}')
        return len(batch)

    if not batch:
        print(f'  {sport}: no change on any of {skipped} series -- 0 rows written')
        return 0

    # Chunk insert — 200 per POST keeps under REST payload limits
    for i in range(0, len(batch), 200):
        chunk = batch[i:i+200]
        pr = requests.post(f'{SB}/rest/v1/line_history',
            headers=H_WRITE, json=chunk, timeout=20)
        if pr.status_code in (200, 201, 204):
            written += len(chunk)
        else:
            print(f'  chunk {i}: {pr.status_code} {pr.text[:200]}')
    print(f'  {sport}: wrote {written} snapshots, skipped {skipped} unchanged')
    return written


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--sport', default='ALL',
        help='MLB / NFL / NCAAF / NCAAB / NBA / NHL / UFC / ALL')
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--no-dedupe', action='store_true',
                   help='write every row even when the price has '
                        'not moved (the pre-2026-11-28 behaviour)')
    args = p.parse_args()
    sports = list(SPORT_TO_CACHE_KEY_PREFIX.keys()) if args.sport == 'ALL' else [args.sport]
    total = 0
    for s in sports:
        print(f'=== line_history · {s} ===')
        total += snapshot_from_odds_cache(
            s, dry_run=args.dry_run, dedupe=not args.no_dedupe)
    print(f'\nTOTAL {"would-write" if args.dry_run else "written"}: {total}')


if __name__ == '__main__':
    main()
