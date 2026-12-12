"""External picks pull — NCAAF (Wed 6pm ET + Sat 10am ET during season).

2026-07-23: Ports the NFL template (pull_externals_nfl.py) with NCAAF
sport-slug URLs. All shared scrapers (Playwright helper, source registry
shape, pull_log flow, ExternalPick dataclass, write_picks/complete_pull_log)
reused from the same code paths — differences are:
  1. sport='NCAAF' throughout
  2. Sport slugs per site — CFB varies widely: /cfb/ (Dimers, BettingPros),
     /ncaaf/ (Covers, Action), /college-football/ (VSiN, Pickswise),
     /college-football-picks (PickDawgz)
  3. Team-name aliases from ncaaf_team_aliases (134 FBS teams)
  4. Weekly cadence (Wed pre-slate + Sat lock) — same as NFL
  5. FCS opponents skipped (not in alias table) — correct for FBS-only v1.0

Source lineup (start subset — expand as we validate structure per site):
  BOOST:   Dimers CFB wp, Action Network sharp $
  TRUST:   Covers CFB consensus, BettingPros expert picks, PickDawgz free
  NEUTRAL: Pickswise 3-star, VSiN CFB Peterson
  FADE:    Pickswise 5-STAR (audit-flagged public heat)

Every pull writes:
  1. Row(s) in external_pull_log (one per source × timestamp)
  2. Rows in external_picks with pull_id FK

USAGE:
  python pull_externals_ncaaf.py                        # weekly cron pull
  python pull_externals_ncaaf.py --refresh              # Sat 10am refresh
  python pull_externals_ncaaf.py --date 2026-09-06      # specific week
  python pull_externals_ncaaf.py --dry-run              # print, no write
  python pull_externals_ncaaf.py --source pickswise     # single source test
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
# Source registry — NCAAF sport-slug per URL (varies per site)
# ─────────────────────────────────────────────────────────────
SOURCE_REGISTRY = {
    'sbr': {
        # 'fade' like MLB's: SBR is a PUBLIC consensus feed, so an extreme
        # lean is a fade candidate, not a handicapper's opinion to trust.
        # ttl 6h because a public-percentage snapshot goes stale fast even on
        # a week-long football slate.
        'fade_flag': 'fade', 'ttl_hours': 6,
        'base_url': 'https://www.sportsbookreview.com/betting-odds/college-football/consensus/',
        'label': 'SBR Consensus NCAAF',
    },
    'dimers': {
        'fade_flag': 'boost', 'ttl_hours': 48,
        'base_url': 'https://www.dimers.com/bet-hub/cfb/schedule',
        'label': 'Dimers CFB',
    },
    'covers': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://contests.covers.com/consensus/topconsensus/ncaaf/overall',
        'label': 'Covers CFB',
    },
    'action': {
        'fade_flag': 'trust', 'ttl_hours': 24,
        'base_url': 'https://www.actionnetwork.com/ncaaf/public-betting',
        'label': 'Action Network CFB',
    },
    'vsin': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://vsin.com/college-football/',
        'label': 'VSiN CFB',
    },
    'bettingpros': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://www.bettingpros.com/cfb/picks/',
        'label': 'BettingPros CFB',
    },
    'pickswise': {
        'fade_flag': 'neutral', 'ttl_hours': 48,
        'base_url': 'https://www.pickswise.com/college-football/picks/',
        'label': 'Pickswise CFB',
    },
    'pickdawgz': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://www.pickdawgz.com/college-football-picks',
        'label': 'PickDawgz CFB',
    },
    'oddscrowd': {
        'fade_flag': 'trust', 'ttl_hours': 12,
        'base_url': 'https://oddscrowd.com/games/upcoming/football',
        'label': 'OddsCrowd CFB',
    },
    'scoresandodds': {
        'fade_flag': 'trust', 'ttl_hours': 12,   # 2026-08-25 SO scraper
        'base_url': 'https://www.scoresandodds.com/ncaaf',
        'label': 'ScoresAndOdds CFB',
    },
    'cbs': {
        'fade_flag': 'trust', 'ttl_hours': 12,
        'base_url': 'https://www.cbssports.com/college-football/expert-picks/',
        'label': 'CBS CFB',
    },
    'docsports': {
        'fade_flag': 'trust', 'ttl_hours': 18,
        'base_url': 'https://www.docsports.com/free-picks/football/',
        'label': "Doc's Sports CFB",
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
        # 2026-08-29: overwrite game_date from slate cache when we
        # resolved a game_id. Fixes future-week picks (Sat 9/5) being
        # stamped with today's date (8/29) → wrong bucketing +
        # unique-key conflicts on re-runs.
        gid = d.get('game_id')
        if gid:
            resolved_date = game_date_for(gid, d.get('game_date') or '')
            if resolved_date:
                d['game_date'] = resolved_date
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
# NCAAF slate lookup — ncaaf_game_context or ncaaf_game_results fallback
# ─────────────────────────────────────────────────────────────
def load_slate(week_start: str) -> list:
    """Return list of upcoming NCAAF games in a ±7 day window from week_start.

    Reads ncaaf_game_context first (in-season), falls back to ncaaf_game_results
    for the week. CFB cadence is weekly (Thu/Fri/Sat), so a single date is
    treated as a week anchor and games within 7 days are returned.
    """
    dt = datetime.fromisoformat(week_start)
    horizon = (dt + timedelta(days=7)).date().isoformat()

    # Try ncaaf_game_context first (upcoming games with model context)
    r = requests.get(
        f'{SB}/rest/v1/ncaaf_game_context'
        f'?game_date=gte.{week_start}&game_date=lte.{horizon}'
        f'&select=game_id,home_team,away_team,game_date',
        headers=H_READ, timeout=15,
    )
    if r.status_code == 200 and r.json():
        return r.json()

    # Fallback: ncaaf_game_results (may only exist post-schedule pull)
    r2 = requests.get(
        f'{SB}/rest/v1/ncaaf_game_results'
        f'?game_date=gte.{week_start}&game_date=lte.{horizon}'
        f'&select=game_id,home_team,away_team,game_date',
        headers=H_READ, timeout=15,
    )
    return r2.json() if r2.status_code == 200 else []


def _team_matches(name: str, target: str) -> bool:
    """Legacy fallback matcher. Prefer resolve_ncaaf_team + canonical compare.

    2026-09-03 BUGFIX: prior last-word fallback matched any two teams
    sharing a generic suffix ("State", "University", "College", "Tech").
    Dimers scraper attached "New Mexico State @ Florida State" wp data
    to the "Ball State @ Ohio State" game because BOTH away teams end
    in "State" and BOTH home teams end in "State" — the last-word
    match fires trivially. Wrong game got the pick.

    Fix: block the last-word match when the shared suffix is generic
    (a filler word that dozens of CFB programs share). Only trust
    last-word match on distinctive mascots/proper nouns.
    """
    name = (name or '').lower().strip()
    target = (target or '').lower().strip()
    if not name or not target: return False
    # Substring match still fine — "Ohio" in "Ohio State" is a real signal
    if name in target or target in name:
        return True
    # Last-word match ONLY when suffix isn't a generic CFB filler word
    GENERIC_SUFFIX = {'state','university','college','tech','a&m','a&t',
                      'the','of','and','&','institute'}
    n_last = name.split()[-1]
    t_last = target.split()[-1]
    if n_last == t_last and n_last not in GENERIC_SUFFIX:
        return True
    return False


def find_game_side(slate: list, team_hint: str) -> tuple[Optional[str], Optional[str]]:
    """Zero-fail single-team lookup — for scrapers that only surface one
    team per pick (e.g. Pickswise "USC ML -22.5"). Returns (game_id, side)
    or (None, None) if the team can't be resolved to a slate game.

    2026-09-03: replaces inline `_team_matches` loops in fetch_pickswise /
    fetch_covers / other single-team-format scrapers. All-or-nothing;
    a miss logs the gap and skips the pick (no wrong game attribution).
    """
    try:
        from team_resolver import resolve_or_log, resolve_ncaaf_team
        canon = resolve_or_log(team_hint, source='external_scrape')
        if not canon: return None, None
        # Canonicalize slate side too (see find_game_id docstring)
        for g in slate:
            slate_home = resolve_ncaaf_team(g.get('home_team') or '') or g.get('home_team')
            slate_away = resolve_ncaaf_team(g.get('away_team') or '') or g.get('away_team')
            if slate_home == canon: return g['game_id'], 'HOME'
            if slate_away == canon: return g['game_id'], 'AWAY'
    except Exception:
        pass
    return None, None


def find_game_id(slate: list, home_hint: str, away_hint: str) -> Optional[str]:
    """Zero-fail NCAAF game-id lookup.

    2026-09-03 REFACTOR: user directive after Ball State/New Mexico State
    Dimers-scraper mis-attribution — no more loose fallback matching.

    Ladder (all-or-nothing):
      1. team_resolver.resolve_or_log both names → canonical
      2. Both must resolve AND both must exact-match a slate game
      3. Any miss → return None + gap is logged for triage
         (better zero external than a WRONG external attached to some
         other game — user has been burned by this every March Madness)

    Legacy loose _team_matches fallback INTENTIONALLY REMOVED. Historical
    Ball State vs "New Mexico State @ Florida State" bug is impossible
    from here on.
    """
    try:
        from team_resolver import resolve_or_log, resolve_ncaaf_team
        canon_home = resolve_or_log(home_hint, source='external_scrape')
        canon_away = resolve_or_log(away_hint, source='external_scrape')
        if not (canon_home and canon_away):
            return None
        # 2026-09-03: canonicalize BOTH sides of the match. Odds API pull
        # stores raw team names ('Eastern Illinois Panthers') while the
        # resolver returns short-form ('Eastern Illinois') — direct
        # exact-match would fail even when both refer to the same team.
        # Resolving the slate side too lets both forms meet in canonical
        # space. Silent slate resolver misses are fine (no gap log for
        # slate side — that's our own data, not external).
        for g in slate:
            slate_home = resolve_ncaaf_team(g.get('home_team') or '') or g.get('home_team')
            slate_away = resolve_ncaaf_team(g.get('away_team') or '') or g.get('away_team')
            if slate_home == canon_home and slate_away == canon_away:
                return g['game_id']
    except Exception:
        return None
    return None


# 2026-08-29: cache slate for game_date lookup by game_id. Prior version
# wrote every external_pick with game_date = today (scrape day), which
# was wrong for future-week games — a pick for a Sat 9/5 game got
# stamped 8/29. Cache lets scrapers resolve the REAL game_date when
# they resolve game_id via find_game_id.
_SLATE_GID_TO_DATE = {}
def _refresh_slate_cache(slate: list) -> None:
    _SLATE_GID_TO_DATE.clear()
    for g in slate:
        gid = g.get('game_id'); gd = g.get('game_date')
        if gid and gd: _SLATE_GID_TO_DATE[gid] = gd
def game_date_for(game_id: str, fallback: str) -> str:
    return _SLATE_GID_TO_DATE.get(game_id, fallback)


def load_ncaaf_alias_map() -> dict:
    """Map full team name → canonical abbrev via ncaaf_team_aliases.

    2026-08-09 fix: previous select requested `odds_api_name` which
    doesn't exist in the schema. Actual columns per audit:
    canonical_name, full_name, location, nickname, alt_names.
    Use alt_names (JSONB/text) for aliases beyond full_name.
    """
    r = requests.get(
        f'{SB}/rest/v1/ncaaf_team_aliases?select=canonical_name,full_name,location,nickname,alt_names',
        headers=H_READ, timeout=15,
    )
    if r.status_code != 200: return {}
    aliases = {}
    for row in r.json():
        canon = row.get('canonical_name')
        if not canon: continue
        for field in ('full_name', 'location', 'nickname'):
            n = row.get(field)
            if n: aliases[n] = canon
        # alt_names may be an array or comma-separated string
        alts = row.get('alt_names')
        if isinstance(alts, list):
            for n in alts:
                if n: aliases[n] = canon
        elif isinstance(alts, str):
            for n in alts.split(','):
                n = n.strip()
                if n: aliases[n] = canon
    return aliases


# ─────────────────────────────────────────────────────────────
# Source fetchers — start with the 3 shared Playwright ones
# (Dimers, Action, BettingPros) + Pickswise + PickDawgz
# ─────────────────────────────────────────────────────────────
#: Sources whose fetcher returns ([], 200) ON PURPOSE -- the site
#: gates picks or money share behind a paywall. Zero picks from one
#: of
#: these is the documented state, not a parser that broke, so the
#: ZERO-EXTRACTION note is suppressed for them. Derived from the
#: fetchers in THIS file on 2026-11-16; a stub that starts working
#: must leave this set in the same edit, or its real failures would
#: be suppressed too.
# 'oddscrowd' retired 2026-12-08 (Cloudflare managed challenge, 403 on
# every path). The single source of truth is pull_status.RETIRED_SOURCES;
# it is named here too so the ZERO-EXTRACTION note stops firing on a
# source we switched off on purpose.
_DELIBERATE_STUBS = {'oddscrowd', 'bettingpros', 'vsin'}


def fetch_dimers(slate: list, game_date: str, aliases: dict) -> tuple:
    """Dimers CFB — same layout as MLB (Playwright helper)."""
    try:
        from _playwright_helper import render_page
    except ImportError:
        print('  ⚠ Dimers: _playwright_helper not importable')
        return [], 500
    text, err = render_page('https://www.dimers.com/bet-hub/cfb/schedule')
    if err == 'unavailable':
        print('  ⚠ Dimers: Playwright unavailable — skip')
        return [], 200
    if err:
        print(f'  ⚠ Dimers render error: {err}')
        return [], 500
    if not text: return [], 200

    picks = []; seen = set()
    # 2026-09-16 REGEX UPDATE (mirror of NFL fix — Dimers refactored page
    # layout). New per-game block:
    #   AWAY_NAME\n WP%\n [±]SPREAD\n HOME_NAME\n WP%\n [±]SPREAD
    # Old regex expected an optional \d+ (rank column) between name and
    # WP%, which never matches new layout (spread is AFTER, not before,
    # and starts with ± not \d). Every NCAAF Dimers pull returned 0
    # picks (page rendered fine, regex missed).
    #
    # ══ 2026-12-01 · ONE PATTERN, FOUR CALLERS ═════════════════════════
    # Sourced from externals_dimers now rather than kept as a private
    # copy. The 09-16 SHAPE above was right; the NAME CLASS was stale.
    # `[A-Z][A-Za-z. ]` admits no digit, hyphen, apostrophe or ampersand,
    # and in college that is not a cosmetic loss -- a hyphenated name
    # matched TRUNCATED, so 'Texas-Arlington' was read as 'Arlington'
    # and 'Southeastern Louisiana' as 'Louisiana', a different real
    # school. That is the Ball State / New Mexico State mis-attribution
    # this function's own comment below says it fixed, arriving instead
    # through the regex ([[feedback_a_display_label_became_an_identity_key]]).
    from externals_dimers import CHUNK_RE as chunk_re
    for m in chunk_re.finditer(text):
        away_name, away_wp, home_name, home_wp = m.groups()
        away_wp = float(away_wp); home_wp = float(home_wp)
        if not (95 <= away_wp + home_wp <= 105): continue
        # 2026-09-03 ZERO-FAIL: route through find_game_id (uses team_resolver
        # + all-or-nothing exact match, no loose fallback). Ball State/New
        # Mexico State mis-attribution impossible from here.
        gid = find_game_id(slate, home_name, away_name)
        if not gid or gid in seen: continue
        seen.add(gid)
        pick_side, pick_wp = ('HOME', home_wp) if home_wp >= away_wp else ('AWAY', away_wp)
        fade = 'boost' if pick_wp >= 60 else 'neutral'
        picks.append(ExternalPick(
            game_id=gid, sport='NCAAF', game_date=game_date, source='dimers',
            surface='ml', pick_side=pick_side, odds_american=None,
            confidence=f'{pick_wp:.1f}% wp',
            raw_text=f'Dimers wp: {away_name} {away_wp:.1f}% / {home_name} {home_wp:.1f}%',
            fade_flag=fade,
        ))
    return picks, 200


def fetch_action(slate: list, game_date: str, aliases: dict) -> tuple:
    """Action Network public betting NFL (Playwright)."""
    try:
        from _playwright_helper import render_page
    except ImportError:
        return [], 500
    # 2026-09-25: networkidle timed out at 45s on every run — Action Network
    # holds long-lived connections so the network never goes idle. Same fix as
    # pull_externals_nfl.py, where it took the source from 0 picks to 13.
    text, err = render_page(
        'https://www.actionnetwork.com/ncaaf/public-betting',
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
        # 2026-09-03 ZERO-FAIL match via team_resolver — no loose fallback.
        gid = find_game_id(slate, home_name, away_name)
        if not gid or gid in seen: continue
        seen.add(gid)
        side, pct = ('HOME', home_pct) if home_pct > away_pct else ('AWAY', away_pct)
        fade = 'boost' if pct >= 70 else 'neutral'
        picks.append(ExternalPick(
            game_id=gid, sport='NCAAF', game_date=game_date, source='action',
            surface='ml', pick_side=side, odds_american=None,
            confidence=f'{pct}% public bets',
            raw_text=f'Action bet%: {away_name} {away_pct}% / {home_name} {home_pct}%',
            fade_flag=fade,
        ))
    return picks, 200


def fetch_pickswise(slate: list, game_date: str, aliases: dict) -> tuple:
    """Pickswise CFB — star ratings + moneyline/total/rl patterns.
    Same anchoring approach as MLB but with NFL team-name universe."""
    from bs4 import BeautifulSoup
    r = requests.get(
        'https://www.pickswise.com/college-football/picks/',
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
        # 2026-09-03 ZERO-FAIL: use team_resolver via find_game_side.
        # No loose _team_matches fallback — mismatch attaches to wrong game.
        gid, side = find_game_side(slate, team_name)
        if side is None or gid in seen_games: continue
        fade = 'fade' if stars and stars >= 5 else ('boost' if stars and stars >= 4 else 'neutral')
        picks.append(ExternalPick(
            game_id=gid, sport='NCAAF', game_date=game_date, source='pickswise',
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
            game_id=gid, sport='NCAAF', game_date=game_date, source='pickswise',
            surface='total', pick_side=side, pick_line=line, odds_american=odds,
            confidence=f'{stars}-star' if stars else None,
            raw_text=f'Pickswise: {side} {line} ({odds})' + (f' [{stars}⭐]' if stars else ''),
            fade_flag=fade,
        ))
        seen_games.add(gid)

    for m in rl_re.finditer(text):
        team_name = m.group(1).strip(); rl_line = float(m.group(2)); odds = int(m.group(3))
        stars = _stars_near(m.start())
        # 2026-09-03 ZERO-FAIL: use team_resolver via find_game_side.
        # No loose _team_matches fallback — mismatch attaches to wrong game.
        gid, side = find_game_side(slate, team_name)
        if side is None or gid in seen_games: continue
        fade = 'fade' if stars and stars >= 5 else ('boost' if stars and stars >= 4 else 'neutral')
        picks.append(ExternalPick(
            game_id=gid, sport='NCAAF', game_date=game_date, source='pickswise',
            surface='rl', pick_side=side, pick_line=rl_line, odds_american=odds,
            confidence=f'{stars}-star' if stars else None,
            raw_text=f'Pickswise: {team_name} RL {rl_line} ({odds})' + (f' [{stars}⭐]' if stars else ''),
            fade_flag=fade,
        ))
        seen_games.add(gid)

    return picks, 200


def fetch_covers(slate: list, game_date: str, aliases: dict) -> tuple:
    """Covers.com public against-the-spread consensus.

    2026-09-25: was a stub returning ([], 200) — a silent success that made
    the source look wired while contributing nothing, for the whole season.
    The NFL puller's version works (557 picks) and the NCAAF endpoint serves
    the identical table (72 rows, verified live), so this now shares one
    implementation instead of carrying a second copy that can drift.
    """
    from externals_covers import fetch_covers_generic
    return fetch_covers_generic(
        sport='NCAAF', slate=slate, year=_et_now().year,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick,
    )


# STILL STUBBED — and deliberately so, as of 2026-09-25. Both sites gate the
# data we would want behind a paywall, which is very likely why these were
# never written. Recorded here so the next person does not spend another hour
# rediscovering it; re-check if either changes its free tier.
#
#   vsin        data.vsin.com/propicks renders client-side behind a sign-in
#               wall. VSiN Pro Picks is a paid product.
#   bettingpros /nfl/picks/spread-projections/ returns a full slate, but every
#               column worth having is premium: all 33 `experts-projection`
#               elements are empty, all 16 games show "0 out of 5 stars", and
#               "% of Money" is locked. What IS free — public bet% and
#               open/consensus lines — duplicates four money-flow sources that
#               already cover the slate completely, plus line_history.
#
# The externals watchdog reports both as NEVER PRODUCED, which is accurate and
# should stay visible rather than being silenced.
def fetch_vsin(slate: list, game_date: str, aliases: dict) -> tuple:
    return [], 200


def fetch_bettingpros(slate: list, game_date: str, aliases: dict) -> tuple:
    return [], 200


def fetch_pickdawgz(slate: list, game_date: str, aliases: dict) -> tuple:
    """PickDawgz free NCAAF picks.

    2026-09-21: this was a STUB — `return [], 200` — a silent success with
    zero picks, so pickdawgz looked wired for NCAAF while only MLB ever
    collected anything (250 picks, 58.5%). Andy: "Pickdawgz is across all
    sports so lets wire that up." Parser lives in externals_pickdawgz so
    every sport shares one implementation instead of drifting copies.
    """
    from externals_pickdawgz import fetch_pickdawgz_generic
    return fetch_pickdawgz_generic(
        sport='NCAAF', game_date=game_date, slate=slate,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick,
    )


def fetch_oddscrowd(slate: list, game_date: str, aliases: dict) -> tuple:
    """OddsCrowd h2h/rl/total for NCAAF. Shared module handles the football
    page (mixed with NFL); slate + team-name matching filters cleanly."""
    from externals_oddscrowd import fetch_oddscrowd_generic
    picks_dicts, status = fetch_oddscrowd_generic(
        # 2026-10-07: was 'football', which is a CATCH-ALL feed (soccer,
        # NHL, mixed), not the American-football listing. The league slug is
        # the real page: /games/upcoming/ncaaf.
        sport_url_slug='ncaaf',
        league_slug='ncaaf',
        sport_code='NCAAF',
        game_date=game_date,
        slate=slate,
        find_game_id_fn=find_game_id,
        # slate is +/-7d; the date filter must match it, not the
        # calendar day (see externals_oddscrowd lookahead_days).
        lookahead_days=8,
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
    """2026-08-25 SO scraper for NCAAF."""
    from externals_scoresandodds import fetch_scoresandodds_generic
    picks_dicts, status = fetch_scoresandodds_generic(
        league_slug='ncaaf', sport_code='NCAAF', game_date=game_date,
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


def fetch_sbr(slate: list, game_date: str, aliases: dict) -> tuple:
    """SportsBookReview consensus for NCAAF — thin wrapper.

    ══ 2026-10-07 · BACKLOG B44, "NFL needs more sources" ══
    NCAAF had 6 active external sources against MLB's 11, and sbr was among
    the six missing while being the best-performing of them: 56.8% on n=750
    graded picks. externals_consensus.fetch_sbr needed no rewrite — only its
    URL was MLB-specific, now keyed by sport in SBR_URLS.

    On football the CONSENSUS ARRIVES ON THE SPREAD, not the moneyline: SBR
    publishes spread 62/38 with ML at 0/0, the exact reverse of baseball. The
    shared emit gates already handle that without a branch, so football yields
    rl + total rows where MLB yields ml + total.
    """
    from externals_consensus import fetch_sbr as _sbr
    picks_dicts, status = _sbr(slate, game_date, find_game_id, sport='NCAAF')
    picks = []
    for d in picks_dicts:
        picks.append(ExternalPick(
            game_id=d['game_id'], sport='NCAAF', game_date=game_date,
            source=d['source'], surface=d['surface'], pick_side=d['pick_side'],
            confidence=d.get('confidence'), raw_text=d.get('raw_text'),
            source_url=d.get('source_url'), fade_flag=d.get('fade_flag'),
        ))
    return picks, status



def fetch_cbs(slate: list, game_date: str, aliases: dict = None) -> tuple:
    """CBS expert picks for NCAAF. Shared parser, league slug only."""
    # == 2026-11-30 . WIRED FOR ALL SPORTS =============================
    # Andy: "they should be wired for all sports since they are
    # available for all sports." Both of these already worked and were
    # simply never registered here. externals_cbs has carried a slug map
    # for all six sports since it shipped but only NBA and NHL called it
    # -- measured today, the CBS NFL page serves 31 team links and NCAAB
    # serves 0, so the sport with the most content was the one not
    # wired. Doc's Sports ran for MLB only, league hardcoded, while it
    # publishes all seven of our sports off one URL space
    # ([[feedback_a_writer_in_no_workflow]]).
    from externals_cbs import fetch_cbs_generic
    return fetch_cbs_generic(
        sport='NCAAF', slate=slate, game_date=game_date,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick,
    )


def fetch_docsports(slate: list, game_date: str,
                    aliases: dict = None) -> tuple:
    """Doc's Sports free picks for NCAAF."""
    from externals_docsports import fetch_docsports_generic
    return fetch_docsports_generic(
        sport='NCAAF', slate=slate, game_date=game_date,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick,
    )


FETCHERS = {
    'dimers': fetch_dimers,
    'covers': fetch_covers,
    'action': fetch_action,
    'vsin': fetch_vsin,
    'bettingpros': fetch_bettingpros,
    'pickswise': fetch_pickswise,
    'pickdawgz': fetch_pickdawgz,
    'oddscrowd': fetch_oddscrowd,
    'scoresandodds': fetch_scoresandodds,
    'sbr': fetch_sbr,
    'cbs': fetch_cbs,
    'docsports': fetch_docsports,
}


# ─────────────────────────────────────────────────────────────
# Main pull orchestrator
# ─────────────────────────────────────────────────────────────
def run_pull(game_date: str, sources: list, triggered_by: str,
             dry_run: bool = False) -> dict:
    print(f'\n=== NCAAF external pull · {game_date} · {triggered_by} ===')
    slate = load_slate(game_date)
    _refresh_slate_cache(slate)   # 2026-08-29: enable game_date_for(gid) lookups
    print(f'  slate: {len(slate)} games in ±7d window')
    if not slate:
        print('  ⚠ no NCAAF games in window — abort')
        return {'games': 0, 'sources_pulled': 0, 'picks_written': 0}

    aliases = load_ncaaf_alias_map()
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
                source, 'NCAAF', scheduled_at,
                triggered_by=triggered_by, source_url=cfg['base_url'],
            )

        started = time.time()
        try:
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
                # this flagged every DELIBERATE stub on every run -- the
                # fetchers that `return [], 200` on purpose because the
                # source gates its picks behind a paywall (recorded
                # 2026-09-25 so nobody re-derives it). A detector that
                # cannot tell a deliberate no-op from a broken parser
                # turns its own signal into noise and buries the oddscrowd
                # finding it was written for; that trap has already muted
                # one invariant in this repo.
                # [[feedback_a_detector_must_know_the_intentional_case]]
                # [[feedback_a_detector_can_be_the_defect]]
                _zn = None
                if (count == 0 and slate
                        and source not in _DELIBERATE_STUBS):
                    _zn = (f'ZERO-EXTRACTION: {len(slate)} slate game(s), '
                           f'0 picks parsed, http {http_status} - the page '
                           f'likely changed shape or dropped the data')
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

    # Compute alignment + oddscrowd snapshot for NCAAF app UX layer
    if not dry_run and summary['picks_written'] > 0:
        try:
            from compute_align_status_ncaaf import run as compute_align_run
            print('\n=== Alignment + oddscrowd snapshot (NCAAF) ===')
            compute_align_run(game_date=game_date, dry_run=False)
        except Exception as e:
            print(f'  ⚠ compute_align_status_ncaaf failed: {type(e).__name__}: {e}')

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
        # Sat 10am ET — the late-week refresh.
        #
        # 2026-10-10 · THIS SUBSET WAS TWO-THIRDS DEAD. It was
        #     ['action', 'vsin', 'bettingpros']
        # chosen for sources that "publish late-week". Measured across every
        # NCAAF external_picks row ever written:
        #     action        233 rows · last pulled 2026-10-10
        #     vsin            0 rows · NEVER
        #     bettingpros     0 rows · NEVER
        # So the Saturday refresh — the pull that runs on the single biggest
        # slate of the week — was fetching ONE working source. vsin is the
        # byline-keyed scraper that went dead (backlog B61) and bettingpros
        # has never produced an NCAAF row at all.
        #
        # Replaced with the sources that demonstrably work, excluding only
        # oddscrowd: it took 62s on a 20-game NHL slate and it carries money
        # flow, which the Wed full pull already captures and which does not
        # need a Saturday re-read. Everything here is fast (covers 0.5s,
        # sbr 1s, dimers 8s on measured runs) so the refresh stays a refresh.
        #
        # vsin/bettingpros are deliberately NOT kept "just in case" — a dead
        # source in a subset is indistinguishable from a working one that
        # returned nothing, which is exactly how this went unnoticed. The
        # dark-source reporter in the workflow is what should surface them
        # coming back.
        sources = ['action', 'covers', 'scoresandodds', 'sbr',
                   'dimers', 'pickswise', 'pickdawgz']
        triggered_by = 'cron:sat_ncaaf_refresh'
    else:
        # Wed 6pm ET — everything (or Thu 2pm TNF card lock)
        sources = list(SOURCE_REGISTRY.keys())
        triggered_by = 'cron:wed_ncaaf'

    run_pull(date, sources, triggered_by, dry_run=args.dry_run)


if __name__ == '__main__':
    main()
