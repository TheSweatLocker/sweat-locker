"""External picks pull — NFL (Wed 6pm ET + Sat 10am ET).

2026-07-22: Ports the MLB template (pull_externals_mlb.py) with NFL
sport-slug URLs. All shared scrapers (Playwright helper, source registry
shape, pull_log flow, ExternalPick dataclass, write_picks/complete_pull_log)
reused from the same code paths — differences are:
  1. sport='NFL' throughout
  2. Sport slug in per-source URLs (/nfl/ instead of /mlb/)
  3. Team-name aliases from nfl_team_aliases (32 NFL teams)
  4. Weekly cadence (Wed pre-slate + Sat lock) instead of daily

Source lineup (start subset — expand as we validate structure per site):
  BOOST:   Dimers NFL wp, Action Network sharp $
  TRUST:   Covers NFL consensus, BettingPros expert picks, PickDawgz free
  NEUTRAL: Pickswise 3-star, VSiN NFL Peterson
  FADE:    Pickswise 5-STAR (audit-flagged public heat)

Every pull writes:
  1. Row(s) in external_pull_log (one per source × timestamp)
  2. Rows in external_picks with pull_id FK

USAGE:
  python pull_externals_nfl.py                        # weekly cron pull
  python pull_externals_nfl.py --refresh              # Sat 10am refresh
  python pull_externals_nfl.py --date 2026-09-08      # specific week
  python pull_externals_nfl.py --dry-run              # print, no write
  python pull_externals_nfl.py --source pickswise     # single source test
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
# Source registry — NFL sport-slug per URL
# ─────────────────────────────────────────────────────────────
SOURCE_REGISTRY = {
    'sbr': {
        # 'fade' like MLB's: SBR is a PUBLIC consensus feed, so an extreme
        # lean is a fade candidate, not a handicapper's opinion to trust.
        # ttl 6h because a public-percentage snapshot goes stale fast even on
        # a week-long football slate.
        'fade_flag': 'fade', 'ttl_hours': 6,
        'base_url': 'https://www.sportsbookreview.com/betting-odds/nfl-football/consensus/',
        'label': 'SBR Consensus NFL',
    },
    'dimers': {
        'fade_flag': 'boost', 'ttl_hours': 48,
        'base_url': 'https://www.dimers.com/bet-hub/nfl/schedule',
        'label': 'Dimers NFL',
    },
    'covers': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://contests.covers.com/consensus/topconsensus/nfl/overall',
        'label': 'Covers NFL',
    },
    'action': {
        'fade_flag': 'trust', 'ttl_hours': 24,
        'base_url': 'https://www.actionnetwork.com/nfl/public-betting',
        'label': 'Action Network NFL',
    },
    'vsin': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://vsin.com/nfl/',
        'label': 'VSiN NFL',
    },
    'bettingpros': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://www.bettingpros.com/nfl/picks/',
        'label': 'BettingPros NFL',
    },
    'pickswise': {
        'fade_flag': 'neutral', 'ttl_hours': 48,
        'base_url': 'https://www.pickswise.com/nfl/picks/',
        'label': 'Pickswise NFL',
    },
    'pickdawgz': {
        'fade_flag': 'trust', 'ttl_hours': 48,
        'base_url': 'https://www.pickdawgz.com/nfl-picks',
        'label': 'PickDawgz NFL',
    },
    'scoresandodds': {
        'fade_flag': 'trust', 'ttl_hours': 12,   # 2026-08-25 SO scraper
        'base_url': 'https://www.scoresandodds.com/nfl',
        'label': 'ScoresAndOdds NFL',
    },
    'oddscrowd': {
        'fade_flag': 'trust', 'ttl_hours': 12,   # money% drifts intraday
        'base_url': 'https://oddscrowd.com/games/upcoming/football',
        'label': 'OddsCrowd NFL',
    },
    'cbs': {
        'fade_flag': 'trust', 'ttl_hours': 12,
        'base_url': 'https://www.cbssports.com/nfl/expert-picks/',
        'label': 'CBS NFL',
    },
    'docsports': {
        'fade_flag': 'trust', 'ttl_hours': 18,
        'base_url': 'https://www.docsports.com/free-picks/nfl/',
        'label': "Doc's Sports NFL",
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


# game_id -> real game_date, filled from the slate in main(). See write_picks.
_SLATE_DATES: dict = {}


def write_picks(picks: list, pull_id: Optional[str]) -> int:
    if not picks: return 0
    payload = []
    fixed = 0
    for p in picks:
        d = asdict(p); d['pull_id'] = pull_id
        # 2026-09-25: stamp every pick with ITS GAME'S date, not the pull
        # anchor. Most fetchers passed `game_date=game_date` (the anchor), so a
        # Sunday game pulled on Tuesday/Wednesday/Thursday was written four
        # times under four different dates. Two consequences, both live:
        #
        #  * The app fetches game detail externals with .eq('game_date', ...)
        #    against the GAME's date, so all the anchor-dated rows were
        #    filtered out. ARI @ SF had 9 external picks and showed ONE — the
        #    only source (covers) that already stamped the real date.
        #  * The unique constraint is (source, game_id, surface, game_date,
        #    pick_side), so a differing date defeated dedup and the same pick
        #    counted once per pull day. Track records were inflated up to
        #    3.81x: scoresandodds showed 202 graded picks against 53 real ones.
        #
        # Normalising here rather than at six call sites means every source —
        # including any added later — is correct by construction, and repeat
        # pulls now merge through the constraint instead of accumulating.
        real = _SLATE_DATES.get(d.get('game_id'))
        if real and d.get('game_date') != real:
            d['game_date'] = real
            fixed += 1
        payload.append(d)
    if fixed:
        print(f'    (re-dated {fixed} pick(s) to their real game date)')
    try:
        # 2026-09-11: on_conflict added to route through the unique constraint
        # `external_picks_dedup_key_v2` (source, game_id, surface, game_date).
        # Without it, POSTs on re-runs of the puller within a day threw 23505
        # every time — spamming the Supabase error log. Merge-duplicates makes
        # the second write a no-op update instead of an error.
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
# NFL slate lookup — nfl_game_context (once shipped) or fallback
# ─────────────────────────────────────────────────────────────
def load_slate(week_start: str) -> list:
    """Return list of upcoming NFL games in a ±7 day window from week_start.

    Reads nfl_game_context first (in-season), falls back to nfl_game_results
    for the week. NFL cadence is weekly, so a single date is treated as a
    week anchor and games within 7 days are returned.
    """
    dt = datetime.fromisoformat(week_start)
    horizon = (dt + timedelta(days=7)).date().isoformat()

    # Try nfl_game_context first (upcoming games with model context)
    r = requests.get(
        f'{SB}/rest/v1/nfl_game_context'
        f'?game_date=gte.{week_start}&game_date=lte.{horizon}'
        f'&select=game_id,home_team,away_team,game_date',
        headers=H_READ, timeout=15,
    )
    if r.status_code == 200 and r.json():
        return r.json()

    # Fallback: nfl_game_results (may only exist post-schedule pull)
    r2 = requests.get(
        f'{SB}/rest/v1/nfl_game_results'
        f'?game_date=gte.{week_start}&game_date=lte.{horizon}'
        f'&select=game_id,home_team,away_team,game_date',
        headers=H_READ, timeout=15,
    )
    return r2.json() if r2.status_code == 200 else []


def _team_matches(name: str, target: str) -> bool:
    """2026-09-03 BUGFIX: prior last-word fallback was safer in NFL than
    NCAA (32 teams, mostly unique mascots) but still had collision risk
    ("Jets" NYJ vs Winnipeg Jets in Sunday NHL, "Giants" NYG vs SF Giants).
    Mirroring the NCAAF fix — block last-word match on generic suffixes,
    substring/exact still primary. Same class as ncaaf/ncaab _team_matches."""
    name = (name or '').lower().strip()
    target = (target or '').lower().strip()
    if not name or not target: return False
    if name in target or target in name:
        return True
    GENERIC_SUFFIX = {'the','of','and','&'}
    n_last = name.split()[-1]
    t_last = target.split()[-1]
    if n_last == t_last and n_last not in GENERIC_SUFFIX:
        return True
    return False


# 2026-09-16 module-level alias cache. Set once from load_nfl_alias_map()
# below (main() call site) so find_game_id can resolve mascot/city hints
# into abbreviations without changing the shared find_game_id_fn
# signature that shared scrapers (externals_scoresandodds,
# externals_oddscrowd) expect.
_ALIAS_CACHE: dict = {}


def find_game_id(slate: list, home_hint: str, away_hint: str) -> Optional[str]:
    # 2026-09-16 alias resolution — ScoresAndOdds slugs like "49ers-vs-
    # dolphins" arrive as mascot-only hints, but slate teams are abbrevs
    # (SF / MIA). _team_matches substring compare fails ('sf' not in
    # '49ers'). Resolve each hint through the alias map first so
    # "49ers" → "SF" matches g['home_team']='SF'. Falls through to raw
    # hint when no alias hit (backward-compat with sources whose names
    # already match slate).
    h_res = _ALIAS_CACHE.get(home_hint) or _ALIAS_CACHE.get(home_hint.title()) or home_hint
    a_res = _ALIAS_CACHE.get(away_hint) or _ALIAS_CACHE.get(away_hint.title()) or away_hint
    for g in slate:
        if _team_matches(g['home_team'], h_res) and \
           _team_matches(g['away_team'], a_res):
            return g['game_id']
    return None


def load_nfl_alias_map() -> dict:
    """Map every team-name variant → canonical abbrev via nfl_team_aliases.
    2026-09-16 EXPANSION: pull mascot + city + alt_names in addition to
    full_name + odds_api_name. Dimers/Action/etc. use mascot-only labels
    ('Lions', 'Bills', 'Patriots'), which the prior full-name-only alias
    map didn't cover — every mascot-based source returned 0 games matched
    despite the fetcher rendering the page cleanly. Adding mascot +
    alt_names + city variants closes the matching gap so short-name
    sources land in the slate.
    """
    r = requests.get(
        f'{SB}/rest/v1/nfl_team_aliases?select=canonical_name,full_name,city,mascot,odds_api_name,espn_name,alt_names',
        headers=H_READ, timeout=15,
    )
    if r.status_code != 200: return {}
    aliases = {}
    for row in r.json():
        canon = row.get('canonical_name')
        if not canon: continue
        for field in ('full_name', 'odds_api_name', 'espn_name', 'city', 'mascot'):
            n = row.get(field)
            if n: aliases[n] = canon
        # alt_names is TEXT[] — list of strings
        for n in (row.get('alt_names') or []):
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
    """Dimers NFL — same layout as MLB (Playwright helper)."""
    try:
        from _playwright_helper import render_page
    except ImportError:
        print('  ⚠ Dimers: _playwright_helper not importable')
        return [], 500
    text, err = render_page('https://www.dimers.com/bet-hub/nfl/schedule')
    if err == 'unavailable':
        print('  ⚠ Dimers: Playwright unavailable — skip')
        return [], 200
    if err:
        print(f'  ⚠ Dimers render error: {err}')
        return [], 500
    if not text: return [], 200

    picks = []; seen = set()
    # 2026-09-16 REGEX UPDATE — Dimers refactored page structure.
    # New per-game block:
    #   AWAY_NAME\n WP%\n [±]SPREAD\n HOME_NAME\n WP%\n [±]SPREAD
    # Old regex expected an optional \d+ (rank) between name and WP%, which
    # never matches new layout (spread comes AFTER, not before). Result:
    # every NFL Dimers pull returned 0 picks (page renders fine, regex misses).
    #
    # ══ 2026-12-01 · ONE PATTERN, FOUR CALLERS ═════════════════════════
    # The pattern now comes from externals_dimers instead of being a
    # fourth private copy. This file's copy had the correct 09-16 SHAPE
    # and the stale NAME CLASS -- `[A-Z][A-Za-z. ]` admits no digit, so
    # it dropped the 49ers from every NFL pull ever run. Measured on the
    # live nfl page today: 13 games with this class, 14 with the shared
    # one, the extra being '49ers / Giants'.
    #
    # NCAAB's copy had drifted much further (pre-09-16 shape, 0 of 52
    # blocks) which is why it now delegates wholesale. This file keeps
    # its own `_team_matches` + `aliases` matching loop below, because
    # that part works and swapping a working resolver is not what this
    # fix is for ([[feedback_a_convention_with_correct_readers]]).
    from externals_dimers import CHUNK_RE as chunk_re
    for m in chunk_re.finditer(text):
        away_name, away_wp, home_name, home_wp = m.groups()
        away_wp = float(away_wp); home_wp = float(home_wp)
        if not (95 <= away_wp + home_wp <= 105): continue
        gid = None; pick_side = None; pick_wp = None
        for g in slate:
            if _team_matches(g.get('away_team'), aliases.get(away_name, away_name)) and \
               _team_matches(g.get('home_team'), aliases.get(home_name, home_name)):
                gid = g['game_id']
                if home_wp >= away_wp: pick_side, pick_wp = 'HOME', home_wp
                else: pick_side, pick_wp = 'AWAY', away_wp
                break
        if not gid or gid in seen: continue
        seen.add(gid)
        fade = 'boost' if pick_wp >= 60 else 'neutral'
        picks.append(ExternalPick(
            game_id=gid, sport='NFL', game_date=game_date, source='dimers',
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
    # 2026-09-25: was wait_until='networkidle', which timed out at 45s on every
    # run — Action Network holds long-lived connections (ads/analytics/websocket)
    # so the network never goes idle and goto() never returns. The page content
    # is present well before that. domcontentloaded + a fixed settle wait is
    # what the other JS sources use and what actually returns.
    text, err = render_page(
        'https://www.actionnetwork.com/nfl/public-betting',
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
        gid = None
        for g in slate:
            if _team_matches(g.get('away_team'), aliases.get(away_name, away_name)) and \
               _team_matches(g.get('home_team'), aliases.get(home_name, home_name)):
                gid = g['game_id']; break
        if not gid or gid in seen: continue
        seen.add(gid)
        side, pct = ('HOME', home_pct) if home_pct > away_pct else ('AWAY', away_pct)
        fade = 'boost' if pct >= 70 else 'neutral'
        picks.append(ExternalPick(
            game_id=gid, sport='NFL', game_date=game_date, source='action',
            surface='ml', pick_side=side, odds_american=None,
            confidence=f'{pct}% public bets',
            raw_text=f'Action bet%: {away_name} {away_pct}% / {home_name} {home_pct}%',
            fade_flag=fade,
        ))
    return picks, 200


def fetch_pickswise(slate: list, game_date: str, aliases: dict) -> tuple:
    """Pickswise NFL — star ratings + moneyline/total/rl patterns.
    Same anchoring approach as MLB but with NFL team-name universe."""
    from bs4 import BeautifulSoup
    r = requests.get(
        'https://www.pickswise.com/nfl/picks/',
        headers={'User-Agent': 'Mozilla/5.0 (Sweat Locker aggregator)'},
        timeout=12,
    )
    if r.status_code != 200:
        # B153: never swallow a non-200 silently -- name it.
        print(f'  ! HTTP {r.status_code} {r.url} :: {r.text[:180]}')
        return [], r.status_code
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
        side, gid = None, None
        for g in slate:
            if _team_matches(g.get('home_team'), team_name):
                side, gid = 'HOME', g['game_id']; break
            if _team_matches(g.get('away_team'), team_name):
                side, gid = 'AWAY', g['game_id']; break
        if side is None or gid in seen_games: continue
        fade = 'fade' if stars and stars >= 5 else ('boost' if stars and stars >= 4 else 'neutral')
        picks.append(ExternalPick(
            game_id=gid, sport='NFL', game_date=game_date, source='pickswise',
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
            game_id=gid, sport='NFL', game_date=game_date, source='pickswise',
            surface='total', pick_side=side, pick_line=line, odds_american=odds,
            confidence=f'{stars}-star' if stars else None,
            raw_text=f'Pickswise: {side} {line} ({odds})' + (f' [{stars}⭐]' if stars else ''),
            fade_flag=fade,
        ))
        seen_games.add(gid)

    for m in rl_re.finditer(text):
        team_name = m.group(1).strip(); rl_line = float(m.group(2)); odds = int(m.group(3))
        stars = _stars_near(m.start())
        side, gid = None, None
        for g in slate:
            if _team_matches(g.get('home_team'), team_name):
                side, gid = 'HOME', g['game_id']; break
            if _team_matches(g.get('away_team'), team_name):
                side, gid = 'AWAY', g['game_id']; break
        if side is None or gid in seen_games: continue
        fade = 'fade' if stars and stars >= 5 else ('boost' if stars and stars >= 4 else 'neutral')
        picks.append(ExternalPick(
            game_id=gid, sport='NFL', game_date=game_date, source='pickswise',
            surface='rl', pick_side=side, pick_line=rl_line, odds_american=odds,
            confidence=f'{stars}-star' if stars else None,
            raw_text=f'Pickswise: {team_name} RL {rl_line} ({odds})' + (f' [{stars}⭐]' if stars else ''),
            fade_flag=fade,
        ))
        seen_games.add(gid)

    return picks, 200


# 2026-09-17: Covers.com NFL public consensus scraper.
# Page: /consensus/topconsensus/nfl/overall — same server-rendered
# table shape as MLB. NFL uses SPREAD consensus (not ML like MLB),
# so we emit surface='spread' with pick_side against the spread.
# Team codes are standard NFL abbreviations with only the first letter
# capitalized (Ten/Nyg/Ne/Buf/Lac) — .upper() maps them directly to
# slate abbrevs (TEN/NYG/NE/BUF/LAC).
def fetch_covers(slate: list, game_date: str, aliases: dict) -> tuple:
    from bs4 import BeautifulSoup
    r = requests.get(
        'https://contests.covers.com/consensus/topconsensus/nfl/overall',
        headers={'User-Agent': 'Mozilla/5.0 (Sweat Locker aggregator)'},
        timeout=15,
    )
    if r.status_code != 200:
        return [], r.status_code
    soup = BeautifulSoup(r.text, 'html.parser')
    table = soup.find('table')
    if not table:
        return [], 200

    picks = []
    # 2026-09-17: NFL runs weekly, so accept Covers rows for ANY slate
    # game date, not just today. MLB scraper filters by today because MLB
    # game_date matches the run date. NFL puller runs mid-week and needs
    # to catch upcoming Sun/Mon games.
    slate_dates = {g.get('game_date') for g in slate if g.get('game_date')}
    for row in table.find_all('tr')[1:]:
        cells = [c.get_text(' ', strip=True) for c in row.find_all(['td', 'th'])]
        if len(cells) < 4: continue

        matchup_txt = cells[0].replace('NFL', '').strip()   # e.g. "Ten Nyg"
        date_txt    = cells[1]
        consensus_txt = cells[2]                             # "18% 82%"
        sides_txt   = cells[3]                               # "+5.5 -5.5"

        row_date = _covers_date_to_iso(date_txt)
        # Skip rows outside the slate window (Covers publishes weeks
        # ahead; we only want the currently-tracked games).
        if not row_date or row_date not in slate_dates:
            continue

        parts = matchup_txt.split()
        if len(parts) < 2: continue
        away_code, home_code = parts[0].upper(), parts[1].upper()

        # Match to slate — slate uses standard NFL abbrevs, so upper()
        # is enough. Some Covers codes may differ (e.g. LV vs OAK for
        # Raiders); fall through to alias lookup if primary abbrev misses.
        gid = find_game_id(slate, home_hint=home_code, away_hint=away_code)
        if not gid:
            continue

        pct_matches = re.findall(r'(\d+)%', consensus_txt)
        away_pct = int(pct_matches[0]) if len(pct_matches) >= 1 else None
        home_pct = int(pct_matches[1]) if len(pct_matches) >= 2 else None

        spread_matches = re.findall(r'([+\-]\d+\.?\d*)', sides_txt)
        away_line = float(spread_matches[0]) if len(spread_matches) >= 1 else None
        home_line = float(spread_matches[1]) if len(spread_matches) >= 2 else None

        # Emit a spread-consensus pick for the higher-% side. NFL Covers
        # column is against-the-spread consensus, not ML.
        if home_pct is not None and away_pct is not None:
            if home_pct > away_pct:
                pick_side, pick_line, pct = 'HOME', home_line, home_pct
            else:
                pick_side, pick_line, pct = 'AWAY', away_line, away_pct
            # Fade heavy consensus (>= 75%) — the public loading up
            # against the spread is our fade signal.
            fade_flag = 'fade' if pct >= 75 else 'neutral'
            picks.append(ExternalPick(
                game_id=gid, sport='NFL', game_date=row_date, source='covers',
                # 2026-09-17: surface='rl' — external_picks has a check
                # constraint (ext_picks_surface_ck) that only allows
                # ml/rl/total/prop. NFL spread = "rl" (run line convention
                # borrowed from baseball for the against-the-spread surface).
                surface='rl', pick_side=pick_side, pick_line=pick_line,
                odds_american=None,   # Covers publishes consensus, not book odds
                confidence=f'{pct}% public',
                raw_text=f'Public spread consensus: {away_pct}% away / {home_pct}% home',
                fade_flag=fade_flag,
            ))
    return picks, 200


def _covers_date_to_iso(date_txt: str) -> str:
    """Convert 'Sun. Sep 27 1:00 pm ET' → '2026-09-27'. Best-effort."""
    from datetime import datetime as _dt
    m = re.search(r'(\w{3})\.?\s+(\w{3})\s+(\d+)', date_txt)
    if not m:
        return ''
    month_abbr, day = m.group(2), m.group(3)
    year = _et_now().year
    try:
        d = _dt.strptime(f'{month_abbr} {day} {year}', '%b %d %Y').date()
        return d.isoformat()
    except Exception:
        return ''


def fetch_vsin(slate: list, game_date: str, aliases: dict) -> tuple:
    return [], 200


def fetch_bettingpros(slate: list, game_date: str, aliases: dict) -> tuple:
    return [], 200


def fetch_pickdawgz(slate: list, game_date: str, aliases: dict) -> tuple:
    """PickDawgz free NFL picks.

    2026-09-21: this was a STUB — `return [], 200` — a silent success with
    zero picks, so pickdawgz looked wired for NFL while only MLB ever
    collected anything (250 picks, 58.5%). Andy: "Pickdawgz is across all
    sports so lets wire that up." Parser lives in externals_pickdawgz so
    every sport shares one implementation instead of drifting copies.
    """
    from externals_pickdawgz import fetch_pickdawgz_generic
    return fetch_pickdawgz_generic(
        sport='NFL', game_date=game_date, slate=slate,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick,
    )


def fetch_oddscrowd(slate: list, game_date: str, aliases: dict) -> tuple:
    """OddsCrowd h2h/rl/total for NFL. Thin wrapper — real work in shared module.
    NOTE: OddsCrowd's /football listing mixes NFL + NCAAF; date+team-name matching
    in the shared code + find_game_id_fn filters to our NFL slate cleanly.
    """
    from externals_oddscrowd import fetch_oddscrowd_generic
    picks_dicts, status = fetch_oddscrowd_generic(
        # 2026-10-07: was 'football', which is a CATCH-ALL feed (soccer,
        # NHL, mixed), not the American-football listing. The league slug is
        # the real page: /games/upcoming/nfl.
        sport_url_slug='nfl',
        league_slug='nfl',
        sport_code='NFL',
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
    """2026-08-25 SO scraper for NFL."""
    from externals_scoresandodds import fetch_scoresandodds_generic
    picks_dicts, status = fetch_scoresandodds_generic(
        league_slug='nfl', sport_code='NFL', game_date=game_date,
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
    """SportsBookReview consensus for NFL — thin wrapper.

    ══ 2026-10-07 · BACKLOG B44, "NFL needs more sources" ══
    NFL had 6 active external sources against MLB's 11, and sbr was among
    the six missing while being the best-performing of them: 56.8% on n=750
    graded picks. externals_consensus.fetch_sbr needed no rewrite — only its
    URL was MLB-specific, now keyed by sport in SBR_URLS.

    On football the CONSENSUS ARRIVES ON THE SPREAD, not the moneyline: SBR
    publishes spread 62/38 with ML at 0/0, the exact reverse of baseball. The
    shared emit gates already handle that without a branch, so football yields
    rl + total rows where MLB yields ml + total.
    """
    from externals_consensus import fetch_sbr as _sbr
    picks_dicts, status = _sbr(slate, game_date, find_game_id, sport='NFL')
    picks = []
    for d in picks_dicts:
        picks.append(ExternalPick(
            game_id=d['game_id'], sport='NFL', game_date=game_date,
            source=d['source'], surface=d['surface'], pick_side=d['pick_side'],
            confidence=d.get('confidence'), raw_text=d.get('raw_text'),
            source_url=d.get('source_url'), fade_flag=d.get('fade_flag'),
        ))
    return picks, status



def fetch_cbs(slate: list, game_date: str, aliases: dict = None) -> tuple:
    """CBS expert picks for NFL. Shared parser, league slug only."""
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
        sport='NFL', slate=slate, game_date=game_date,
        find_game_id_fn=find_game_id, make_pick_fn=ExternalPick,
    )


def fetch_docsports(slate: list, game_date: str,
                    aliases: dict = None) -> tuple:
    """Doc's Sports free picks for NFL."""
    from externals_docsports import fetch_docsports_generic
    return fetch_docsports_generic(
        sport='NFL', slate=slate, game_date=game_date,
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
    print(f'\n=== NFL external pull · {game_date} · {triggered_by} ===')
    slate = load_slate(game_date)
    print(f'  slate: {len(slate)} games in ±7d window')
    # Authoritative game_id -> game_date for write_picks. Built once here so
    # every source is re-dated on the way out, whatever it stamped internally.
    _SLATE_DATES.clear()
    _SLATE_DATES.update({g['game_id']: g['game_date'] for g in slate
                         if g.get('game_id') and g.get('game_date')})
    if not slate:
        print('  ⚠ no NFL games in window — abort')
        return {'games': 0, 'sources_pulled': 0, 'picks_written': 0}

    aliases = load_nfl_alias_map()
    # 2026-09-16: mirror aliases into module cache so find_game_id()
    # can resolve mascot/city hints from shared scraper modules
    # (externals_scoresandodds, externals_oddscrowd) without them
    # having to plumb aliases through their signature.
    _ALIAS_CACHE.clear()
    _ALIAS_CACHE.update(aliases)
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
                source, 'NFL', scheduled_at,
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

    # Compute alignment + oddscrowd snapshot for NFL app UX layer
    # (mirror MLB pattern shipped 2026-07-29)
    if not dry_run and summary['picks_written'] > 0:
        try:
            from compute_align_status_nfl import run as compute_align_run
            print('\n=== Alignment + oddscrowd snapshot (NFL) ===')
            compute_align_run(game_date=game_date, dry_run=False)
        except Exception as e:
            print(f'  ⚠ compute_align_status_nfl failed: {type(e).__name__}: {e}')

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
        # 2026-10-10 · SAME DEFECT AS NCAAF HAD, found by
        # audit_external_source_coverage.py after fixing the NCAAF copy. The
        # subset was ['action', 'vsin', 'bettingpros'], chosen for sources
        # that "publish late-week". Measured over every NFL external_picks row
        # ever written:
        #     action        81 rows · last pulled 2026-10-08
        #     vsin           0 rows · NEVER
        #     bettingpros    0 rows · NEVER
        # So the Saturday refresh fetched ONE working source. vsin and
        # bettingpros are two of the five documented MLB-ONLY sources — they
        # are live for MLB (240 and 199 rows) and have never produced a single
        # NFL row, so this subset was copied from the MLB puller without
        # checking that its members work for this sport.
        #
        # Replaced with the sources that demonstrably produce NFL rows,
        # excluding only oddscrowd: it is the slowest by a wide margin (62s on
        # a 20-game slate) and carries money flow, which the Wednesday full
        # pull already captures and which does not need a Saturday re-read.
        #
        # vsin/bettingpros deliberately NOT retained: a dead source inside a
        # subset is indistinguishable from a live one that returned nothing,
        # which is exactly how this survived a whole season on two sports.
        sources = ['action', 'covers', 'scoresandodds', 'sbr',
                   'dimers', 'pickswise', 'pickdawgz']
        triggered_by = 'cron:sat_nfl_refresh'
    else:
        # Wed 6pm ET — everything (or Thu 2pm TNF card lock)
        sources = list(SOURCE_REGISTRY.keys())
        triggered_by = 'cron:wed_nfl'

    run_pull(date, sources, triggered_by, dry_run=args.dry_run)


if __name__ == '__main__':
    main()
