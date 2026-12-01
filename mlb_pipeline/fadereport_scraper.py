"""Fadereport full-slate splits scraper (rewritten 2026-08-15 pm).

PERMANENT FIX for daily puller. Previous version parsed rendered HTML
text and only captured the visible "sharp signal cards" (~5-10 per sport).
User confirmed FR has splits for EVERY game on their site — the data was
being missed because it lives in the Next.js RSC payload, not in the
rendered card DOM.

Fix: extract the RSC JSON directly from `self.__next_f.push()` chunks.
The payload contains a full games array with public_bets_pct /
sharp_bets_pct / public_money_pct / sharp_money_pct / sharp_side per
game×market. No Playwright / no browser rendering required — plain
HTTP GET.

Bet types in FR data:
  'moneyline' → 'ml'
  'spread'    → 'rl'
  'ou'        → 'total'

game_id format: `mlb_<team1>-vs-<team2>_YYYY-MM-DD_<bet_type>`
Date in game_id is ET-based game_date (source of truth for filtering).

CLI
  python fadereport_scraper.py                     # all sports today
  python fadereport_scraper.py --sport MLB
  python fadereport_scraper.py --dry-run
"""
from __future__ import annotations
import argparse, os, re, sys, json
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Optional

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

import requests

SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

SPORT_URL = {
    'MLB':   'https://www.fadereport.com/mlb',
    'NCAAB': 'https://www.fadereport.com/ncaab',
    'NHL':   'https://www.fadereport.com/nhl',
    'NFL':   'https://www.fadereport.com/nfl',
    'NCAAF': 'https://www.fadereport.com/ncaaf',
    'NBA':   'https://www.fadereport.com/nba',
}

SPORT_TABLE = {
    'MLB':   'mlb_game_context',
    'NCAAB': 'ncaab_game_context',
    'NHL':   'nhl_game_context',
    'NFL':   'nfl_game_context',
    'NCAAF': 'ncaaf_game_context',
    'NBA':   'nba_game_context',
}

BET_TYPE_MAP = {'moneyline': 'ml', 'spread': 'rl', 'ou': 'total'}


def _et_today() -> date:
    return (datetime.now(timezone.utc) - timedelta(hours=4)).date()


def _load_todays_games(sport: str, snap: date) -> dict:
    """Return {(away_last, home_last): game_id} for fuzzy join.

    2026-09-11: widen date filter for football/weekly sports (mirror of
    cleatz_scraper._load_todays_games fix from 2026-09-10). Fadereport
    publishes a full-slate splits view for the coming NFL/NCAAF play-week,
    not just the games kicking off today. When today=Fri and the slate
    is Sat-Mon, the narrow `game_date=eq.today` filter loaded 0
    game_context rows → every fadereport game row failed the fuzzy join
    → 0 signals written for two NFL cycles in a row. Same widening pattern
    as cleatz.
    """
    tbl = SPORT_TABLE.get(sport)
    if not tbl: return {}
    if sport in ('NFL', 'NCAAF', 'NBA', 'NCAAB'):
        end = (snap + timedelta(days=10)).isoformat()
        date_filter = f'and=(game_date.gte.{snap.isoformat()},game_date.lte.{end})'
    else:
        date_filter = f'game_date=eq.{snap.isoformat()}'
    r = requests.get(
        f'{SB}/rest/v1/{tbl}?select=game_id,away_team,home_team&{date_filter}',
        headers=H_READ, timeout=15)
    if r.status_code != 200: return {}
    lookup = {}
    for row in r.json() or []:
        if not isinstance(row, dict): continue
        gid = row.get('game_id')
        away = (row.get('away_team') or '').lower()
        home = (row.get('home_team') or '').lower()
        a_last = away.split()[-1] if away else ''
        h_last = home.split()[-1] if home else ''
        lookup[(a_last, h_last)] = gid
        lookup[(away, home)] = gid
    # 2026-09-11 NFL/NCAAF mascot alias enrichment. Fadereport gives just
    # the mascot ("Saints", "Cowboys") but nfl_game_context stores the
    # canonical abbrev ("NO", "DAL"). Every NFL FR row shipped with
    # game_id=None because last-word match ('saints' vs 'no') fails.
    # Pull nfl_team_aliases mascot column and add mascot-keyed entries
    # pointing at the same game_id, so FR's mascot lookup hits.
    if sport == 'NFL':
        try:
            ar = requests.get(f'{SB}/rest/v1/nfl_team_aliases',
                              headers=H_READ,
                              params={'select': 'canonical_name,mascot'},
                              timeout=10)
            abbrev_to_mascot = {row['canonical_name']: (row.get('mascot') or '').lower()
                                for row in (ar.json() or [])
                                if isinstance(row, dict) and row.get('canonical_name')}
            # Re-scan ctx rows and add mascot-keyed variants
            for row in r.json() or []:
                if not isinstance(row, dict): continue
                gid = row.get('game_id')
                a_abbr = (row.get('away_team') or '').upper()
                h_abbr = (row.get('home_team') or '').upper()
                a_mascot = abbrev_to_mascot.get(a_abbr, '').lower()
                h_mascot = abbrev_to_mascot.get(h_abbr, '').lower()
                if a_mascot and h_mascot:
                    lookup[(a_mascot, h_mascot)] = gid
        except Exception:
            pass
    return lookup


ALIASES = {'blue': 'jays', 'red': 'sox', 'white': 'sox'}


def _strip_parens(s: str) -> str:
    """Remove trailing "(FL)", "(OH)" etc that fadereport appends but our
    ncaaf_game_context typically doesn't carry. 2026-09-10: Miami-FAMU
    was skipping matching because FR had "Miami (FL)" but we had "Miami".
    """
    return re.sub(r'\s*\([^)]*\)\s*$', '', s or '').strip()


def _fuzzy_resolve(a: str, h: str, lookup: dict) -> Optional[str]:
    a = (a or '').lower(); h = (h or '').lower()
    # 2026-09-10 also strip parenthetical qualifier: "miami (fl)" → "miami"
    a_stripped = _strip_parens(a).lower()
    h_stripped = _strip_parens(h).lower()
    a_last = a_stripped.split()[-1] if a_stripped else ''
    h_last = h_stripped.split()[-1] if h_stripped else ''
    if (a_last, h_last) in lookup: return lookup[(a_last, h_last)]
    if (a_stripped, h_stripped) in lookup: return lookup[(a_stripped, h_stripped)]
    for (ak, hk), gid in lookup.items():
        if a_last and (a_last in ak.split() or ak.endswith(a_last)) and \
           h_last and (h_last in hk.split() or hk.endswith(h_last)):
            return gid
    return None


def _extract_games_json(html: str) -> list:
    """Parse Next.js self.__next_f.push chunks, extract full game objects.

    The chunk that has the games array contains a JS-escaped RSC string.
    We unescape it, then extract JSON objects matching the game schema.
    """
    pushes = re.findall(r'self\.__next_f\.push\((\[.*?\])\)', html, re.DOTALL)
    for push in pushes:
        m = re.match(r'\[\d+,"(.*)"\]$', push, re.DOTALL)
        if not m: continue
        try:
            decoded = m.group(1).encode('utf-8').decode('unicode_escape', errors='replace')
        except UnicodeDecodeError:
            continue
        if '"sharp_money_pct"' not in decoded: continue
        # Match full game objects: {"id":NNN,"game_id":"...","sport":"...",...,"final_score":<null|...>...}
        pat = re.compile(
            r'\{"id":\d+,"game_id":"[^"]+","sport":"[^"]+"[^}]*?"final_score":[^,}]+[^}]*?\}'
        )
        games = []
        for match in pat.finditer(decoded):
            try:
                obj = json.loads(match.group(0))
                games.append(obj)
            except json.JSONDecodeError:
                continue
        if games:
            return games
    return []


def scrape_sport(sport: str, dry_run: bool = False) -> int:
    url = SPORT_URL.get(sport)
    if not url:
        print(f'  ✗ unknown sport {sport}'); return 0

    snap = _et_today()
    lookup = _load_todays_games(sport, snap)
    print(f'  · loaded {len(lookup)//2} game_context rows for {snap}')

    # RSC endpoint returns the same HTML page but explicitly typed as RSC —
    # both work. Direct GET, no browser needed.
    try:
        r = requests.get(f'{url}?_rsc=1odh1',
                         headers={'User-Agent': 'Mozilla/5.0 (SweatLocker)'},
                         timeout=25)
    except Exception as e:
        print(f'  ✗ fetch fail: {e}'); return 0
    if r.status_code != 200:
        print(f'  ✗ HTTP {r.status_code}'); return 0

    all_games = _extract_games_json(r.text)
    print(f'  · {len(all_games)} game rows in RSC payload (all history)')

    snap_str = snap.isoformat()
    # 2026-09-10 FIX: FR game_id embeds UTC date, but a game starting at
    # 8pm ET on 9/10 = 12am UTC 9/11 → FR slug says 2026-09-11 while our
    # ET-based snap says 2026-09-10. Was missing every night game (incl.
    # Miami-FAMU Wed night). Fix: convert game_time_raw (ISO UTC) to ET
    # date and match on that. Fallback to old slug-substring match when
    # game_time_raw missing.
    # 2026-09-11 FIX 2: for weekly-slate sports (NFL/NCAAF/NBA/NCAAB) accept
    # a 10-day forward window instead of just today. FR ships the full
    # NFL/NCAAF slate at once (Thu-Mon), so filtering to a single date
    # dropped Sat/Sun/Mon games and Wk2 population stopped. Mirrors the
    # cleatz widening pattern from the sibling _load_todays_games.
    wide = sport in ('NFL', 'NCAAF', 'NBA', 'NCAAB')
    win_end = snap + timedelta(days=10) if wide else snap
    def _matches_snap(g: dict) -> bool:
        raw = g.get('game_time_raw') or ''
        if raw:
            try:
                dt_utc = datetime.fromisoformat(raw.replace('Z', '+00:00'))
                # 2026-12-01: this was a hardcoded -4 (EDT). From the first
                # Sunday in November the US is on EST at -5, so every game
                # kicking between 04:00 and 04:59 UTC was dated a day late
                # -- the same -4h constant that once put 210 NBA prop rows
                # on the wrong slate date
                # ([[feedback_each_scraper_invented_its_own_season]]).
                # ZoneInfo applies whichever offset was actually in force.
                et_date = dt_utc.astimezone(
                    ZoneInfo('America/New_York')).date()
                return snap <= et_date <= win_end
            except (ValueError, TypeError):
                pass
        return snap_str in (g.get('game_id') or '')
    today_games = [g for g in all_games if _matches_snap(g)]
    # Dedupe on (game_id) — same row can appear multiple times
    seen = set(); dedup = []
    for g in today_games:
        gid = g.get('game_id')
        if gid in seen: continue
        seen.add(gid); dedup.append(g)
    today_games = dedup
    print(f'  · {len(today_games)} unique game×market rows for {snap_str} (post-dedupe)')

    signals = []
    now_iso = datetime.now(timezone.utc).isoformat()
    for g in today_games:
        bt = BET_TYPE_MAP.get(g.get('bet_type'))
        if not bt: continue

        # Convention observed in FR data: team1 = away, team2 = home
        away_team = g.get('team1'); home_team = g.get('team2')

        sharp_side_raw = g.get('sharp_side') or ''
        if bt == 'total':
            sharp_norm = sharp_side_raw.lower() if sharp_side_raw.lower() in ('over','under') else ''
        else:
            if sharp_side_raw == away_team: sharp_norm = 'away'
            elif sharp_side_raw == home_team: sharp_norm = 'home'
            else: sharp_norm = ''

        money_side  = g.get('sharp_money_pct')
        money_other = g.get('public_money_pct')
        bets_side   = g.get('sharp_bets_pct')
        bets_other  = g.get('public_bets_pct')

        div = g.get('divergence') or 0
        strength = abs(int(div))
        tier_bin = 'strong' if strength >= 20 else ('lean' if strength >= 10 else 'weak')

        our_gid = _fuzzy_resolve(away_team, home_team, lookup)

        signals.append({
            'snapshot_date': snap_str,
            'sport': sport,
            'game_id': our_gid,
            'away_team': (away_team or '')[:100],
            'home_team': (home_team or '')[:100],
            'game_time_et': None,
            'market': bt,
            'sharp_side_raw': sharp_side_raw[:100],
            'sharp_side_norm': sharp_norm,
            'strength_pts': strength,
            'strength_tier': tier_bin,
            'bets_side_pct': bets_side,
            'money_side_pct': money_side,
            'bets_other_pct': bets_other,
            'money_other_pct': money_other,
            'reasoning': (g.get('ai_blurb') or '')[:500] or None,
            'raw_snapshot': {'fr_id': g.get('id'),
                             'game_time_raw': g.get('game_time_raw'),
                             'tier': g.get('tier')},
            'generated_at': now_iso,
        })

    print(f'  parsed {len(signals)} signals from full-slate RSC payload')
    matched = sum(1 for s in signals if s.get('game_id'))
    print(f'  matched to our game_context: {matched}/{len(signals)}')

    if dry_run:
        for s in signals:
            print(f"    {s['away_team']:<20} @ {s['home_team']:<20} · {s['market']:<5} · "
                  f"sharp={s['sharp_side_norm']:<5} · money% {s['money_side_pct']}/{s['money_other_pct']} · "
                  f"bets% {s['bets_side_pct']}/{s['bets_other_pct']} · gid={s['game_id']}")
        return len(signals)

    written = 0
    for i in range(0, len(signals), 100):
        chunk = signals[i:i+100]
        pr = requests.post(
            f'{SB}/rest/v1/fadereport_signals?on_conflict=snapshot_date,sport,away_team,home_team,market',
            headers=H_WRITE, json=chunk, timeout=30)
        if pr.status_code in (200, 201, 204):
            written += len(chunk)
        else:
            print(f'  ✗ chunk {i}: {pr.status_code} {pr.text[:200]}')
    print(f'  ✓ wrote {written} signals')
    return written


def run(sports: list, dry_run: bool = False):
    # 2026-09-11 LOUD CANARY (mirror of cleatz_scraper.run). See that
    # docstring — emits `🚨 SCRAPER_ZERO` for any in-season sport that
    # comes back empty, so cron logs have one grep target for silent
    # scraper regressions.
    from datetime import date as _date
    _m = _date.today().month
    IN_SEASON = {
        'MLB':   3 <= _m <= 10,
        'NFL':   _m >= 9 or _m <= 2,
        'NCAAF': _m >= 8 or _m <= 1,
        'NBA':   _m >= 10 or _m <= 6,
        'NCAAB': _m >= 11 or _m <= 4,
        'NHL':   _m >= 10 or _m <= 6,
        'CFB':   _m >= 8 or _m <= 1,
    }
    total = 0
    per_sport = {}
    for sport in sports:
        print(f'\n=== fadereport_scraper · {sport} ===')
        try:
            n = scrape_sport(sport, dry_run=dry_run)
            total += n
            per_sport[sport] = n
        except Exception as e:
            print(f'  ✗ {sport} failed: {e}')
            per_sport[sport] = 0
    for sport, n in per_sport.items():
        if n == 0 and IN_SEASON.get(sport, False):
            print(f'🚨 SCRAPER_ZERO · fadereport · {sport} · in-season sport wrote 0 signals')
    print(f'\n✓ done · {total} signals total across {len(sports)} sports')


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--sport', choices=list(SPORT_URL.keys()))
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()
    sports = [args.sport] if args.sport else list(SPORT_URL.keys())
    run(sports, dry_run=args.dry_run)


if __name__ == '__main__':
    main()
