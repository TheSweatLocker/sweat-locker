"""External picks pull — NCAAB (evening pre-slate + 30-min pre-tip refresh).

2026-07-23: Ports the NCAAF template (pull_externals_ncaaf.py) with
NCAAB sport-slug URLs. All shared scrapers (Playwright helper, source
registry shape, pull_log flow, ExternalPick dataclass) reused from the
same code paths — differences are:
  1. sport='NCAAB' throughout
  2. Sport slugs per site — CBB varies: /cbb/ (Dimers, BettingPros),
     /ncaab/ (Covers, Action), /college-basketball/ (VSiN, Pickswise),
     /college-basketball-picks (PickDawgz)
  3. Team-name aliases from ncaab_team_aliases (365 D1 basketball teams)
  4. Cadence: 5pm ET weekday primary + 60min pre-tip refresh (per project
     memory project_external_aggregation_launch — Nov-Mar season window)
  5. Non-D1 opponents may skip via alias miss — acceptable for v1

Source lineup (start subset — expand as we validate structure per site):
  BOOST:   Dimers CBB wp, Action Network sharp $
  TRUST:   Covers CBB consensus, BettingPros expert picks, PickDawgz free
  NEUTRAL: Pickswise 3-star, VSiN CBB Peterson
  FADE:    Pickswise 5-STAR (audit-flagged public heat)

Every pull writes:
  1. Row(s) in external_pull_log (one per source × timestamp)
  2. Rows in external_picks with pull_id FK

USAGE:
  python pull_externals_ncaab.py                        # weekly cron pull
  python pull_externals_ncaab.py --refresh              # Sat 10am refresh
  python pull_externals_ncaab.py --date 2026-09-06      # specific week
  python pull_externals_ncaab.py --dry-run              # print, no write
  python pull_externals_ncaab.py --source pickswise     # single source test
"""
import argparse
import os
import re
import sys
import time
import subprocess
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from typing import Optional
import uuid

import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))
SB = os.environ['SUPABASE_URL']
KEY = os.environ['SUPABASE_KEY']
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'return=representation'}

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass


# ─────────────────────────────────────────────────────────────
# Source registry — NCAAB sport-slug per URL (varies per site)
# ─────────────────────────────────────────────────────────────
SOURCE_REGISTRY = {
    'dimers': {
        'fade_flag': 'boost', 'ttl_hours': 48,
        'base_url': 'https://www.dimers.com/bet-hub/cbb/schedule',
        'label': 'Dimers CBB',
    },
    'covers': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://contests.covers.com/consensus/topconsensus/ncaab/overall',
        'label': 'Covers CBB',
    },
    'action': {
        'fade_flag': 'trust', 'ttl_hours': 24,
        'base_url': 'https://www.actionnetwork.com/ncaab/public-betting',
        'label': 'Action Network CBB',
    },
    # 2026-12-11: sbr was wired for every sport BUT this one, the
    # largest slate in the book. See fetch_sbr below -- the only
    # missing piece was a URL, because SBR names the basketball page
    # 'ncaa-basketball' while the football page is 'college-football'.
    'sbr': {
        'fade_flag': 'trust', 'ttl_hours': 24,
        'base_url': ('https://www.sportsbookreview.com/betting-odds/'
                     'ncaa-basketball/consensus/'),
        'label': 'SBR Consensus CBB',
    },
    'vsin': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://vsin.com/college-basketball/',
        'label': 'VSiN CBB',
    },
    'bettingpros': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://www.bettingpros.com/cbb/picks/',
        'label': 'BettingPros CBB',
    },
    'pickswise': {
        'fade_flag': 'neutral', 'ttl_hours': 48,
        'base_url': 'https://www.pickswise.com/college-basketball/picks/',
        'label': 'Pickswise CBB',
    },
    'pickdawgz': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://www.pickdawgz.com/college-basketball-picks',
        'label': 'PickDawgz CBB',
    },
    'oddscrowd': {
        'fade_flag': 'trust', 'ttl_hours': 12,
        'base_url': 'https://oddscrowd.com/games/upcoming/ncaab',
        'label': 'OddsCrowd CBB',
    },
    'scoresandodds': {
        'fade_flag': 'trust', 'ttl_hours': 12,   # 2026-08-25 SO scraper
        'base_url': 'https://www.scoresandodds.com/ncaab',
        'label': 'ScoresAndOdds CBB',
    },
    # 2026-11-30: both of these already worked elsewhere and were simply
    # never registered here. CBS runs for NBA and NHL off a slug map that
    # has always carried 'college-basketball'; Doc's ran for MLB only,
    # with its league hardcoded.
    'cbs': {
        'fade_flag': 'trust', 'ttl_hours': 12,
        'base_url': 'https://www.cbssports.com/college-basketball/'
                    'expert-picks/',
        'label': 'CBS CBB',
    },
    'docsports': {
        'fade_flag': 'trust', 'ttl_hours': 18,
        'base_url': 'https://www.docsports.com/free-picks/'
                    'ncaa-college-basketball/',
        'label': "Doc's Sports CBB",
    },
}


@dataclass
class ExternalPick:
    game_id: str
    sport: str
    game_date: str
    source: str
    surface: str        # 'ml' | 'total' | 'rl' | 'prop' | 'sharp_signal'
    pick_side: Optional[str] = None      # 'HOME' | 'AWAY' | 'OVER' | 'UNDER'
    pick_line: Optional[float] = None
    odds_american: Optional[int] = None
    confidence: Optional[str] = None
    raw_text: Optional[str] = None
    source_url: Optional[str] = None
    fade_flag: Optional[str] = None


# ─────────────────────────────────────────────────────────────
# Pull log helpers (identical to MLB)
# ─────────────────────────────────────────────────────────────
def _et_now() -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=4)


def _today_et() -> str:
    return _et_now().date().isoformat()


def _git_sha() -> str:
    try:
        return subprocess.check_output(
            ['git', 'rev-parse', '--short', 'HEAD'],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            stderr=subprocess.DEVNULL,
        ).decode().strip()
    except Exception:
        return 'unknown'


def start_pull_log(source: str, sport: str, scheduled_at: datetime,
                   triggered_by: str, source_url: str) -> Optional[str]:
    pull_id = str(uuid.uuid4())
    payload = {
        'pull_id': pull_id, 'sport': sport, 'source': source,
        'scheduled_at': scheduled_at.isoformat(),
        'status': 'running', 'triggered_by': triggered_by,
        'source_url': source_url, 'agent_version': _git_sha(),
    }
    try:
        r = requests.post(
            f'{SB}/rest/v1/external_pull_log',
            headers=H_WRITE, json=payload, timeout=10,
        )
        if r.status_code not in (200, 201, 204):
            print(f'  ⚠ pull_log start failed: {r.status_code} {r.text[:120]}')
            return None
        return pull_id
    except Exception as e:
        print(f'  ⚠ pull_log start exception: {e}')
        return None


def complete_pull_log(pull_id: Optional[str], status: str,
                      picks_pulled: int = 0, games_covered: int = 0,
                      error_message: Optional[str] = None,
                      http_status: Optional[int] = None,
                      duration_ms: Optional[int] = None,
                      notes: Optional[str] = None) -> None:
    if not pull_id: return
    # 2026-11-17 - A 0-PICK RUN FROM A SOURCE THAT WAS ALIVE IS DARK.
    # Every row in this table said 'success' (586 of 586 since 11-10)
    # while oddscrowd pulled 0 picks on 61 of 66 runs. One decision,
    # five callers - see pull_status.py.
    try:
        import pull_status as _ps
        status, notes = _ps.effective_status(
            pull_id, status, picks_pulled, notes)
    except Exception:
        pass
    payload = {
        'completed_at': datetime.now(timezone.utc).isoformat(),
        'status': status, 'picks_pulled': picks_pulled,
        'games_covered': games_covered, 'error_message': error_message,
        'http_status': http_status, 'duration_ms': duration_ms,
    }
    if notes:
        payload['notes'] = str(notes)[:500]
    try:
        requests.patch(
            f'{SB}/rest/v1/external_pull_log?pull_id=eq.{pull_id}',
            headers={**H_WRITE, 'Prefer': 'return=minimal'},
            json=payload, timeout=10,
        )
    except Exception as e:
        print(f'  ⚠ pull_log complete exception: {e}')


def write_picks(picks: list, pull_id: Optional[str]) -> int:
    if not picks: return 0
    payload = []
    for p in picks:
        d = asdict(p); d['pull_id'] = pull_id
        payload.append(d)
    try:
        # 2026-09-11: on_conflict — see pull_externals_nfl.py for full rationale.
        r = requests.post(
            f'{SB}/rest/v1/external_picks?on_conflict=source,game_id,surface,game_date,pick_side',
            headers={**H_WRITE, 'Prefer': 'resolution=merge-duplicates,return=minimal'},
            json=payload, timeout=20,
        )
        if r.status_code not in (200, 201, 204):
            print(f'  ⚠ picks write failed {r.status_code}: {r.text[:120]}')
            return 0
        return len(payload)
    except Exception as e:
        print(f'  ⚠ picks write exception: {e}')
        return 0


# ─────────────────────────────────────────────────────────────
# NCAAB slate lookup — ncaab_game_context or ncaab_game_results fallback
# ─────────────────────────────────────────────────────────────
def load_slate(week_start: str) -> list:
    """Return list of upcoming NCAAB games in a ±2 day window from date.

    Reads ncaab_game_context first (in-season), falls back to ncaab_game_results.
    CBB cadence is daily during season — narrower window than NFL/NCAAF to
    match the same-day/next-day cron pattern.
    """
    dt = datetime.fromisoformat(week_start)
    # CBB is a daily-cadence sport (100+ D1 games/day mid-season). Narrow
    # window to 2 days so we don't grab entire week of picks at once.
    horizon = (dt + timedelta(days=2)).date().isoformat()

    # Try ncaab_game_context first (upcoming games with model context)
    r = requests.get(
        f'{SB}/rest/v1/ncaab_game_context'
        f'?game_date=gte.{week_start}&game_date=lte.{horizon}'
        f'&select=game_id,home_team,away_team,game_date',
        headers=H_READ, timeout=15,
    )
    if r.status_code == 200 and r.json():
        return r.json()

    # Fallback: ncaab_game_results (may only exist post-schedule pull)
    r2 = requests.get(
        f'{SB}/rest/v1/ncaab_game_results'
        f'?game_date=gte.{week_start}&game_date=lte.{horizon}'
        f'&select=game_id,home_team,away_team,game_date',
        headers=H_READ, timeout=15,
    )
    return r2.json() if r2.status_code == 200 else []


def _team_matches(name: str, target: str) -> bool:
    """2026-09-03 BUGFIX: prior last-word fallback matched any two teams
    sharing a generic suffix ("State", "University", "College", "Tech").
    Root cause of NCAAF Dimers scraper attaching "New Mexico State @
    Florida State" wp data to "Ball State @ Ohio State" (both away
    end in State, both home end in State). Same class fixed in
    pull_externals_ncaaf.py — mirroring here since NCAAB has even more
    generic-suffix overlap (Wildcats, Bulldogs, Tigers, State)."""
    name = (name or '').lower().strip()
    target = (target or '').lower().strip()
    if not name or not target: return False
    if name in target or target in name:
        return True
    GENERIC_SUFFIX = {'state','university','college','tech','a&m','a&t',
                      'the','of','and','&','institute',
                      'wildcats','bulldogs','tigers','eagles','panthers',
                      'lions','bears','cardinals','warriors','hawks'}
    n_last = name.split()[-1]
    t_last = target.split()[-1]
    if n_last == t_last and n_last not in GENERIC_SUFFIX:
        return True
    return False


def find_game_id(slate: list, home_hint: str, away_hint: str) -> Optional[str]:
    """Zero-fail NCAAB game-id lookup.

    2026-09-03 REFACTOR: user directive after NCAAF Dimers mis-attribution
    (Ball State/New Mexico State bug) — no more loose fallback matching
    in college sports where hundreds of teams share suffixes. Same
    architecture as pull_externals_ncaaf.find_game_id.

    All-or-nothing:
      1. Resolve both hints via team_resolver.resolve_or_log_ncaab
      2. Both must resolve AND both must exact-match a slate game
      3. Miss → return None + gap is logged for triage
         (better zero external than wrong external — March Madness
         mis-attributions were the poster child for this class of bug)
    """
    try:
        from team_resolver import resolve_or_log_ncaab, resolve_ncaab_team
        canon_home = resolve_or_log_ncaab(home_hint, source='external_scrape')
        canon_away = resolve_or_log_ncaab(away_hint, source='external_scrape')
        if not (canon_home and canon_away):
            return None
        # 2026-09-03: canonicalize slate too — odds pull may store variant
        # names ('Duke Blue Devils') that don't literal-match resolver
        # canonical ('Duke'). See NCAAF find_game_id for full rationale.
        for g in slate:
            slate_home = resolve_ncaab_team(g.get('home_team') or '') or g.get('home_team')
            slate_away = resolve_ncaab_team(g.get('away_team') or '') or g.get('away_team')
            if slate_home == canon_home and slate_away == canon_away:
                return g['game_id']
    except Exception:
        return None
    return None


def find_game_side(slate: list, team_hint: str) -> tuple[Optional[str], Optional[str]]:
    """Zero-fail single-team lookup for one-side-only NCAAB scrapers."""
    try:
        from team_resolver import resolve_or_log_ncaab, resolve_ncaab_team
        canon = resolve_or_log_ncaab(team_hint, source='external_scrape')
        if not canon: return None, None
        for g in slate:
            slate_home = resolve_ncaab_team(g.get('home_team') or '') or g.get('home_team')
            slate_away = resolve_ncaab_team(g.get('away_team') or '') or g.get('away_team')
            if slate_home == canon: return g['game_id'], 'HOME'
            if slate_away == canon: return g['game_id'], 'AWAY'
    except Exception:
        pass
    return None, None


def load_ncaab_alias_map() -> dict:
    """Map every known team name → canonical name via ncaab_team_aliases.

    ══ 2026-12-09 · THE ALIAS MAP WAS EMPTY BECAUSE OF ONE DEAD COLUMN ══
    This selected `canonical_name,full_name,odds_api_name`. There is no
    `full_name` column on ncaab_team_aliases -- the live columns are
    alt_names, bart_name, canonical_name, conference, espn_id, kenpom_name,
    mascot, odds_api_name. So PostgREST answered 400 ("column
    ncaab_team_aliases.full_name does not exist"), the `!= 200` branch
    returned {}, and the puller ran its whole slate with ZERO aliases:
    2026-12-09 printed "aliases: 0 name→abbrev mappings" and then
    `overall=no_data markets=0` on all 38 games while the same run reported
    523 games with S&O snapshots available. The data was there; nothing
    could be joined to it.

    One absent column in a select silences the whole map, because the
    failure mode is a SILENT EMPTY DICT, not an error
    ([[feedback_a_fallback_select_must_degrade_per_column]]).

    `mascot` is deliberately NOT a source of names here. Resolving a bare
    mascot onto a school is what wrote 178 fabricated fixtures into
    ncaab_game_results ([[feedback_ncaab_game_results_holds_fabricated_fixtures]]).
    """
    r = requests.get(
        f'{SB}/rest/v1/ncaab_team_aliases'
        '?select=canonical_name,odds_api_name,kenpom_name,bart_name',
        headers=H_READ, timeout=15,
    )
    if r.status_code != 200:
        print(f'  ! alias map read failed {r.status_code}: {r.text[:120]}')
        return {}
    aliases = {}
    for row in r.json():
        canon = row.get('canonical_name')
        if not canon:
            continue
        aliases[canon] = canon
        for field in ('odds_api_name', 'kenpom_name', 'bart_name'):
            n = row.get(field)
            if n:
                aliases[str(n)] = canon
        # alt_names is NOT read: it holds identity names AND bare mascots
        # in one array ('Mustangs' -> Cal Poly), and a mascot resolved onto a
        # school is what wrote 178 fabricated fixtures. Identity names only.
    if not aliases:
        print('  ! alias map is EMPTY despite a 200 -- refusing to pretend')
    return aliases


# ─────────────────────────────────────────────────────────────
# Source fetchers — start with the 3 shared Playwright ones
# (Dimers, Action, BettingPros) + Pickswise + PickDawgz
# ─────────────────────────────────────────────────────────────
def fetch_dimers(slate: list, game_date: str, aliases: dict) -> tuple:
    """Dimers CBB — delegates to the shared fetcher.

    ══ 2026-12-01 · THE 09-16 FIX NEVER REACHED THIS COPY ══════════════
    This was a private duplicate of externals_dimers, and its regex was
    the PRE-09-16 shape:

        NAME \\n [rank] \\n WP% \\n NAME \\n [rank] \\n WP%

    with no slot for a line between the two percentages. On 2026-09-16
    Dimers moved the spread to sit AFTER the percentage, the shared
    module was fixed that day, and this copy was not — exactly the
    "a fix applied to one sport and not its siblings" failure that
    externals_covers.py's own docstring was written to stop.

    It did not fail loudly, which is why it survived: it kept matching
    the subset of games Dimers renders without a line, so NCAAB logged
    342 rows over 21 days and looked alive. Measured against the live
    cbb page today, same page, same minute:

        this private regex   ->  0 valid chunks
        externals_dimers     -> 52 valid chunks

    Delegating rather than patching the regex here, because a second
    correct copy is still a copy and would drift again at the next
    layout change. The shared module also carries today's name-class
    fix, so St. John's, Alabama A&M and Saint Mary's resolve, and
    'Southeastern Louisiana' stops being read as 'Louisiana'.
    """
    from externals_dimers import fetch_dimers_generic
    return fetch_dimers_generic(
        sport='NCAAB', slug='cbb', slate=slate, game_date=game_date,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick)


def fetch_action(slate: list, game_date: str, aliases: dict) -> tuple:
    """Action Network public betting NFL (Playwright)."""
    try:
        from _playwright_helper import render_page
    except ImportError:
        return [], 500
    # 2026-09-25: networkidle timed out at 45s on every run — Action Network
    # holds long-lived connections so the network never goes idle. Same fix as
    # pull_externals_nfl.py, where it took the source from 0 picks to 13.
    # Pre-emptive here: NCAAB is offseason, so this is untested against a live
    # slate and must be re-checked at the 11-03 launch.
    text, err = render_page(
        'https://www.actionnetwork.com/ncaab/public-betting',
        wait_ms=8000, wait_until='domcontentloaded', timeout_ms=45000,
    )
    if err == 'unavailable':
        print('  ⚠ Action: Playwright unavailable — skip')
        return [], 200
    if err:
        print(f'  ⚠ Action render error: {err}')
        return [], 500
    if not text: return [], 200

    picks = []; seen = set()
    chunk_re = re.compile(
        r'([A-Z][A-Za-z ]{2,20}?)\s*\n\s*\d{3,4}\s*\n'
        r'\s*([A-Z][A-Za-z ]{2,20}?)\s*\n\s*\d{3,4}\s*\n'
        r'.*?(\d{1,3})%\s*\n\s*(\d{1,3})%',
        re.DOTALL,
    )
    for m in chunk_re.finditer(text):
        away_name = m.group(1).strip(); home_name = m.group(2).strip()
        away_pct = int(m.group(3)); home_pct = int(m.group(4))
        if not (90 <= away_pct + home_pct <= 110): continue
        # 2026-09-03 ZERO-FAIL match
        gid = find_game_id(slate, home_name, away_name)
        if not gid or gid in seen: continue
        seen.add(gid)
        side, pct = ('HOME', home_pct) if home_pct > away_pct else ('AWAY', away_pct)
        fade = 'boost' if pct >= 70 else 'neutral'
        picks.append(ExternalPick(
            game_id=gid, sport='NCAAB', game_date=game_date, source='action',
            surface='ml', pick_side=side, odds_american=None,
            confidence=f'{pct}% public bets',
            raw_text=f'Action bet%: {away_name} {away_pct}% / {home_name} {home_pct}%',
            fade_flag=fade,
        ))
    return picks, 200


def fetch_pickswise(slate: list, game_date: str, aliases: dict) -> tuple:
    """Pickswise CBB — star ratings + moneyline/total/rl patterns.
    Same anchoring approach as MLB but with NFL team-name universe."""
    from bs4 import BeautifulSoup
    r = requests.get(
        'https://www.pickswise.com/college-basketball/picks/',
        headers={'User-Agent': 'Mozilla/5.0 (Sweat Locker aggregator)'},
        timeout=12,
    )
    if r.status_code != 200: return [], r.status_code
    soup = BeautifulSoup(r.text, 'html.parser')
    text = soup.get_text('\n', strip=True)

    picks = []; seen_games = set()

    def _stars_near(pos: int) -> Optional[int]:
        window = text[max(0, pos-400): pos+200]
        n = window.count('⭐') + window.count('★')
        return n if 1 <= n <= 5 else None

    ml_re = re.compile(
        r'Moneyline\s*[-–]\s*([A-Z][A-Za-z. ]+?)\s*\n\s*([+-]\d{2,4})\b',
    )
    total_re = re.compile(
        r'\b(Over|Under)\s+([\d.]+)\s*\n\s*([+-]\d{2,4})\b', re.I,
    )
    rl_re = re.compile(
        r'(?:Spread|Point Spread)\s*[-–]\s*([A-Z][A-Za-z. ]+?)\s+([+-][\d.]+)\s*\n\s*([+-]\d{2,4})\b',
    )

    for m in ml_re.finditer(text):
        team_name = m.group(1).strip(); odds = int(m.group(2))
        stars = _stars_near(m.start())
        # 2026-09-03 ZERO-FAIL single-team lookup
        gid, side = find_game_side(slate, team_name)
        if side is None or gid in seen_games: continue
        fade = 'fade' if stars and stars >= 5 else ('boost' if stars and stars >= 4 else 'neutral')
        picks.append(ExternalPick(
            game_id=gid, sport='NCAAB', game_date=game_date, source='pickswise',
            surface='ml', pick_side=side, odds_american=odds,
            confidence=f'{stars}-star' if stars else None,
            raw_text=f'Pickswise: {team_name} ML {odds}' + (f' [{stars}⭐]' if stars else ''),
            fade_flag=fade,
        ))
        seen_games.add(gid)

    for m in total_re.finditer(text):
        side = m.group(1).upper(); line = float(m.group(2)); odds = int(m.group(3))
        stars = _stars_near(m.start())
        pre = text[max(0, m.start()-500): m.start()]
        gids_in_pre = set()
        for g in slate:
            for team_field in ('home_team', 'away_team'):
                t = g.get(team_field)
                if t and t.lower() in pre.lower():
                    gids_in_pre.add(g['game_id'])
        if len(gids_in_pre) != 1: continue
        gid = gids_in_pre.pop()
        if gid in seen_games: continue
        fade = 'fade' if stars and stars >= 5 else ('boost' if stars and stars >= 4 else 'neutral')
        picks.append(ExternalPick(
            game_id=gid, sport='NCAAB', game_date=game_date, source='pickswise',
            surface='total', pick_side=side, pick_line=line, odds_american=odds,
            confidence=f'{stars}-star' if stars else None,
            raw_text=f'Pickswise: {side} {line} ({odds})' + (f' [{stars}⭐]' if stars else ''),
            fade_flag=fade,
        ))
        seen_games.add(gid)

    for m in rl_re.finditer(text):
        team_name = m.group(1).strip(); rl_line = float(m.group(2)); odds = int(m.group(3))
        stars = _stars_near(m.start())
        # 2026-09-03 ZERO-FAIL single-team lookup
        gid, side = find_game_side(slate, team_name)
        if side is None or gid in seen_games: continue
        fade = 'fade' if stars and stars >= 5 else ('boost' if stars and stars >= 4 else 'neutral')
        picks.append(ExternalPick(
            game_id=gid, sport='NCAAB', game_date=game_date, source='pickswise',
            surface='rl', pick_side=side, pick_line=rl_line, odds_american=odds,
            confidence=f'{stars}-star' if stars else None,
            raw_text=f'Pickswise: {team_name} RL {rl_line} ({odds})' + (f' [{stars}⭐]' if stars else ''),
            fade_flag=fade,
        ))
        seen_games.add(gid)

    return picks, 200


def fetch_covers(slate: list, game_date: str, aliases: dict) -> tuple:
    """Covers.com public against-the-spread consensus.

    2026-09-25: wired to the shared parser that took NCAAF from 0 to 49 picks.
    NCAAB is offseason, so the endpoint currently serves an empty table and
    this returns 0 picks legitimately — UNTESTED against a live slate, and
    must be re-checked at the 11-03 launch. Wiring it now so launch day is not
    spent rediscovering a stub.
    """
    from externals_covers import fetch_covers_generic
    return fetch_covers_generic(
        sport='NCAAB', slate=slate, year=_et_now().year,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick,
    )


# STILL STUBBED — deliberately, as of 2026-09-25. Both gate what we want
# behind a paywall, which is very likely why they were never written.
# Recorded so nobody re-derives it; re-check if either opens a free tier.
#   vsin        data.vsin.com/propicks is client-rendered behind a sign-in.
#   bettingpros picks, projections, EV and money% are all premium; the free
#               data duplicates money-flow sources we already have.
#: Sources whose fetcher returns ([], 200) ON PURPOSE. Zero picks from one
#: of these is the documented state, not a parser that broke, so the
#: ZERO-EXTRACTION note below is suppressed for them. Keep this set next to
#: the stubs it names — a stub that starts working must leave the set in the
#: same edit, or the real failure would then be suppressed too.
# 'oddscrowd' retired 2026-12-08 (Cloudflare managed challenge, 403 on
# every path). The single source of truth is pull_status.RETIRED_SOURCES;
# it is named here too so the ZERO-EXTRACTION note stops firing on a
# source we switched off on purpose.
_DELIBERATE_STUBS = {'oddscrowd', 'vsin', 'bettingpros'}


def fetch_vsin(slate: list, game_date: str, aliases: dict) -> tuple:
    return [], 200


def fetch_bettingpros(slate: list, game_date: str, aliases: dict) -> tuple:
    return [], 200


def fetch_pickdawgz(slate: list, game_date: str, aliases: dict) -> tuple:
    """PickDawgz free NCAAB picks.

    2026-09-21: was a STUB (`return [], 200`) — silent success, zero
    picks. Shared parser in externals_pickdawgz; NCAAB season opens
    2026-11-03 so this collects nothing until then, which is correct
    rather than broken.
    """
    from externals_pickdawgz import fetch_pickdawgz_generic
    return fetch_pickdawgz_generic(
        sport='NCAAB', game_date=game_date, slate=slate,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick,
    )


def fetch_oddscrowd(slate: list, game_date: str, aliases: dict) -> tuple:
    """OddsCrowd h2h/rl/total for NCAAB. Shared module handles the basketball
    page (mixed with NBA); slate + team-name matching filters cleanly."""
    from externals_oddscrowd import fetch_oddscrowd_generic
    picks_dicts, status = fetch_oddscrowd_generic(
        # == 2026-11-30 . THE LEAGUE SLUG FIX NEVER REACHED NCAAB ==
        # externals_oddscrowd was fixed on 2026-10-07 to take the
        # LEAGUE slug, and its own note says "the callers now pass
        # the LEAGUE slug" -- NFL and NCAAF were updated, NCAAB was
        # not. Measured today, same minute:
        #     /games/upcoming/ncaab        33 NCAAB game links
        #     /games/upcoming/basketball   12, and it is a catch-all
        #                                  that mixes in NHL
        # oddscrowd NCAAB has been frozen since 2026-11-10 on that
        # one word ([[feedback_fix_every_writer_to_the_table]]).
        sport_url_slug='ncaab',
        league_slug='ncaab',
        sport_code='NCAAB',
        game_date=game_date,
        slate=slate,
        find_game_id_fn=find_game_id,
    )
    picks = []
    for d in picks_dicts:
        picks.append(ExternalPick(
            game_id=d['game_id'], sport=d['sport'], game_date=d['game_date'],
            source=d['source'], surface=d['surface'], pick_side=d['pick_side'],
            pick_line=d['pick_line'], odds_american=d['odds_american'],
            confidence=d['confidence'], raw_text=d['raw_text'],
            source_url=d['source_url'], fade_flag=d['fade_flag'],
        ))
    return picks, status


def fetch_scoresandodds(slate: list, game_date: str, aliases: dict) -> tuple:
    """2026-08-25 SO scraper for NCAAB."""
    from externals_scoresandodds import fetch_scoresandodds_generic
    picks_dicts, status = fetch_scoresandodds_generic(
        league_slug='ncaab', sport_code='NCAAB', game_date=game_date,
        slate=slate, find_game_id_fn=find_game_id,
    )
    picks = []
    for d in picks_dicts:
        picks.append(ExternalPick(
            game_id=d['game_id'], sport=d['sport'], game_date=d['game_date'],
            source=d['source'], surface=d['surface'], pick_side=d['pick_side'],
            pick_line=d['pick_line'], odds_american=d['odds_american'],
            confidence=d['confidence'], raw_text=d['raw_text'],
            source_url=d['source_url'], fade_flag=d['fade_flag'],
        ))
    return picks, status


def fetch_cbs(slate: list, game_date: str, aliases: dict = None) -> tuple:
    """CBS expert picks — https://www.cbssports.com/college-basketball/expert-picks/

    == 2026-11-30 · CBS WAS WIRED FOR TWO SPORTS OUT OF SIX ═══════════
    externals_cbs.fetch_cbs_generic has carried a LEAGUE_SLUG map for all
    six sports since it shipped, and NBA (340 rows) and NHL (173) call it.
    NCAAB, NCAAF and NFL never did, so a source that works was absent from
    three sports for no reason other than nobody adding the four lines.
    Andy: "they should be wired for all sports since they are available
    for all sports" ([[feedback_a_writer_in_no_workflow]]).
    """
    from externals_cbs import fetch_cbs_generic
    return fetch_cbs_generic(
        sport='NCAAB', slate=slate, game_date=game_date,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick,
    )


def fetch_docsports(slate: list, game_date: str, aliases: dict = None) -> tuple:
    """Doc's Sports free picks — /free-picks/ncaa-college-basketball/

    == 2026-11-30 · DOC'S EXISTED FOR BASEBALL ONLY ═══════════════════
    A working fetcher lived inside pull_externals_mlb.py with the league
    hardcoded to /free-picks/baseball/. Doc's publishes all seven of our
    sports off one URL space (NCAAB carries 40 articles today), so the
    parser moved to externals_docsports with a slug map and every sport
    now calls it.
    """
    from externals_docsports import fetch_docsports_generic
    return fetch_docsports_generic(
        sport='NCAAB', slate=slate, game_date=game_date,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick,
    )


def fetch_sbr(slate: list, game_date: str, aliases: dict = None) -> tuple:
    """SportsBookReview consensus for NCAAB — thin wrapper, no scraping.

    ══ 2026-12-11 · THE LAST SPORT SBR WAS MISSING ════════════════════
    Andy: "Pick dawgz, doc sports, cbs, and other picks should be
    flowing for all sports thats the standard."

    sbr was registered for NBA, NHL, NFL, NCAAF and MLB and NOT for
    NCAAB — the single largest slate in the book. Like the B72 NHL/NBA
    wiring before it this needed ZERO scraping work:
    `externals_consensus.fetch_sbr` has been sport-parameterised since
    B44 and the only missing piece was a URL, because SBR names the
    football page 'college-football' and the basketball page
    'ncaa-basketball' ([[feedback_search_the_abbreviation_before_declaring_absent]]).

    Verified live before wiring: 13 fixtures offered, 13 of 13 resolved
    onto our slate, 9 picks emitted with real consensus percentages on
    rl and total. On basketball the lean arrives on the spread and the
    total, as it does for football.
    """
    from externals_consensus import fetch_sbr as _sbr
    picks_dicts, status = _sbr(slate, game_date, find_game_id,
                               sport='NCAAB')
    picks = []
    for d in (picks_dicts or []):
        picks.append(ExternalPick(
            game_id=d['game_id'], sport='NCAAB', game_date=game_date,
            source=d['source'], surface=d['surface'],
            pick_side=d['pick_side'], confidence=d.get('confidence'),
            raw_text=d.get('raw_text'), source_url=d.get('source_url'),
            fade_flag=d.get('fade_flag'),
        ))
    return picks, status


FETCHERS = {
    'dimers': fetch_dimers,
    'sbr': fetch_sbr,
    'covers': fetch_covers,
    'action': fetch_action,
    'vsin': fetch_vsin,
    'bettingpros': fetch_bettingpros,
    'pickswise': fetch_pickswise,
    'pickdawgz': fetch_pickdawgz,
    'oddscrowd': fetch_oddscrowd,
    'scoresandodds': fetch_scoresandodds,
    'cbs': fetch_cbs,
    'docsports': fetch_docsports,
}


# ─────────────────────────────────────────────────────────────
# Main pull orchestrator
# ─────────────────────────────────────────────────────────────
def run_pull(game_date: str, sources: list, triggered_by: str,
             dry_run: bool = False) -> dict:
    print(f'\n=== NCAAB external pull · {game_date} · {triggered_by} ===')
    slate = load_slate(game_date)
    print(f'  slate: {len(slate)} games in ±2d window')
    if not slate:
        print('  ⚠ no NCAAB games in window — abort')
        return {'games': 0, 'sources_pulled': 0, 'picks_written': 0}

    aliases = load_ncaab_alias_map()
    print(f'  aliases: {len(aliases)} name→abbrev mappings')

    scheduled_at = datetime.now(timezone.utc)
    summary = {
        'games': len(slate), 'sources_pulled': 0, 'sources_failed': 0,
        'picks_written': 0, 'source_records': [],
    }

    for source in sources:
        cfg = SOURCE_REGISTRY.get(source)
        if not cfg:
            print(f'  ⚠ unknown source: {source} — skip'); continue
        fetcher = FETCHERS.get(source)
        if not fetcher:
            print(f'  ⚠ no fetcher for {source} — skip'); continue

        pull_id = None
        if not dry_run:
            pull_id = start_pull_log(
                source, 'NCAAB', scheduled_at,
                triggered_by=triggered_by, source_url=cfg['base_url'],
            )

        started = time.time()
        try:
            # Clear first: a diagnosis left by source N would otherwise be
            # reported against source N+1, which is the same class of
            # error as naming a cause nobody measured.
            try:
                from externals_diagnosis import clear as _cleardiag
                _cleardiag()
            except Exception:
                pass
            picks, http_status = fetcher(slate, game_date, aliases)
            for p in picks:
                if not p.source_url: p.source_url = cfg['base_url']
                if not p.fade_flag: p.fade_flag = cfg['fade_flag']

            games_covered = len({p.game_id for p in picks})
            duration_ms = int((time.time() - started) * 1000)

            if dry_run:
                print(f'  [DRY] {cfg["label"]}: {len(picks)} picks / '
                      f'{games_covered} games / {duration_ms}ms')
                for p in picks[:3]:
                    print(f'      {p.game_id[:12]}... {p.surface}:{p.pick_side} '
                          f'{p.confidence or ""}')
            else:
                count = write_picks(picks, pull_id)
                # == 2026-11-16 - A 200 IS TRANSPORT, NOT EXTRACTION ====
                # status is hardcoded 'success' here, and the CHECK
                # constraint allows only success/failed/running, so a
                # source that fetched fine and parsed NOTHING logs exactly
                # like a healthy one. oddscrowd did that for six straight
                # days across every sport -- the site dropped the
                # Bets/Money split block its parser anchors on -- and the
                # biggest external source in the book went dark unseen.
                # `notes` carries what status cannot, and is queryable:
                #   external_pull_log?notes=ilike.*ZERO-EXTRACTION*
                #
                # 2026-11-16, SAME DAY, SECOND PASS: the first version of
                # this flagged vsin and bettingpros on EVERY run. Both are
                # DELIBERATE stubs -- `return [], 200` -- because both gate
                # picks and money% behind a paywall, recorded 2026-09-25 so
                # nobody re-derives it. A detector that cannot tell a
                # deliberate no-op from a broken parser turns its own
                # signal into noise and buries the oddscrowd finding it was
                # written for; that trap has already muted one invariant
                # here. [[feedback_a_detector_must_know_the_intentional_case]]
                # [[feedback_a_detector_can_be_the_defect]]
                #
                # 2026-12-01, THIRD PASS: "the page likely changed shape"
                # was a CAUSE this code cannot know, printed with the same
                # confidence as the facts beside it. dimers NBA wore that
                # sentence for 22 consecutive runs while its page rendered
                # and parsed cleanly -- and NCAAB's own dimers fetcher was
                # meanwhile reading 0 of 52 game blocks for a different
                # reason entirely (a regex frozen on the pre-09-16 layout).
                # Same note, two unrelated causes, neither of them the one
                # it named. A fetcher that measured its own stages now
                # reports them through externals_diagnosis, and absent that
                # the note states what is known and stops
                # ([[feedback_state_the_cause_only_after_measuring]]).
                try:
                    from externals_diagnosis import take_diagnosis as _td
                    _diag = _td()
                except Exception:
                    _diag = None
                _zn = None
                if count == 0 and slate and source not in _DELIBERATE_STUBS:
                    _zn = (f'ZERO-EXTRACTION: {len(slate)} slate game(s), '
                           f'0 picks parsed, http {http_status}'
                           + (f' :: {_diag}' if _diag
                              else ' - cause NOT measured; this source '
                                   'reports no per-stage diagnosis'))
                elif _diag and count == 0:
                    _zn = _diag
                complete_pull_log(
                    pull_id, status='success',
                    picks_pulled=count, games_covered=games_covered,
                    http_status=http_status, duration_ms=duration_ms,
                    notes=_zn,
                )
                print(f'  ✓ {cfg["label"]}: {count} picks / {games_covered} games / '
                      f'{duration_ms}ms')
                summary['picks_written'] += count

            summary['sources_pulled'] += 1
            summary['source_records'].append({
                'source': source, 'picks': len(picks),
                'games': games_covered, 'duration_ms': duration_ms,
            })
        except Exception as e:
            duration_ms = int((time.time() - started) * 1000)
            if not dry_run:
                complete_pull_log(
                    pull_id, status='failed',
                    error_message=f'{type(e).__name__}: {e}',
                    duration_ms=duration_ms,
                )
            print(f'  ✗ {cfg["label"]}: FAILED — {type(e).__name__}: {e}')
            summary['sources_failed'] += 1

    print(f'\n=== Summary ===')
    print(f'  Sources OK/FAIL: {summary["sources_pulled"]}/{summary["sources_failed"]}')
    print(f'  Picks written:   {summary["picks_written"]}')
    print(f'  Games covered:   up to {summary["games"]}')

    # Compute alignment + oddscrowd snapshot for NCAAB app UX layer
    if not dry_run and summary['picks_written'] > 0:
        try:
            from compute_align_status_ncaab import run as compute_align_run
            print('\n=== Alignment + oddscrowd snapshot (NCAAB) ===')
            compute_align_run(game_date=game_date, dry_run=False)
        except Exception as e:
            print(f'  ⚠ compute_align_status_ncaab failed: {type(e).__name__}: {e}')

    return summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None,
                    help='YYYY-MM-DD week anchor (defaults to today ET)')
    ap.add_argument('--refresh', action='store_true',
                    help='Saturday 10am refresh (subset of sources)')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--source', default=None,
                    help='Test a single source in isolation')
    args = ap.parse_args()

    date = args.date or _today_et()

    if args.source:
        sources = [args.source]; triggered_by = f'manual:single:{args.source}'
    elif args.refresh:
        # Pre-tip refresh.
        #
        # 2026-10-10 · THE THIRD COPY OF THE SAME DEFECT, found by
        # audit_external_source_coverage.py. The subset was
        # ['action', 'vsin', 'bettingpros'] — identical to the NFL and NCAAF
        # copies — and vsin/bettingpros are two of the five documented
        # MLB-ONLY sources. They are live for MLB (240 and 199 rows) and have
        # never produced a row for any other sport, so this list was copied
        # from the MLB puller without checking its members work here.
        #
        # ⚠ UNVERIFIABLE TODAY, AND THAT IS THE POINT. NCAAB opens 2026-11-03,
        # so ALL NINE of its defined sources currently show zero rows — this
        # subset cannot be measured until there are games. What IS known is
        # that relying on three names, two of which have never produced
        # outside MLB, would have the refresh fetch at most ONE source on
        # opening night. So it is widened now to the same set that measured
        # 7/7 live on NFL and NCAAF today, which is strictly better than the
        # status quo even unverified.
        #
        # STILL OWED before 2026-11-03 (B72 flagged this): run
        #   python pull_externals_ncaab.py --refresh --dry-run
        # once games exist and confirm these actually fire, rather than
        # discovering it in November. oddscrowd is excluded here for speed
        # (slowest source) and because the full evening pull covers it.
        # 2026-11-30: cbs and docsports added. Both are single-landing-page
        # HTML pulls, so they cost about as much as `covers` and belong in
        # the fast pre-tip refresh rather than only the evening sweep.
        sources = ['action', 'covers', 'scoresandodds',
                   'dimers', 'pickswise', 'pickdawgz', 'cbs', 'docsports']
        triggered_by = 'cron:pretip_ncaab_refresh'
    else:
        # Wed 6pm ET — everything (or Thu 2pm TNF card lock)
        sources = list(SOURCE_REGISTRY.keys())
        triggered_by = 'cron:evening_ncaab'

    run_pull(date, sources, triggered_by, dry_run=args.dry_run)


if __name__ == '__main__':
    main()
