"""NFL game context pipeline — server-side analog of mlb_game_context /
ncaab_game_context.

Pulls today's + upcoming NFL games from the Odds API, joins nfl_team_stats,
computes EPA-based projections + signal confluence + sweat score +
primary_play, and upserts to nfl_game_context.

Model (v1 — Week 1 baseline, iterates once we have live 2026 data):
  home_off_rating = (pass_epa + rush_epa) / games         (from nfl_team_stats)
  power_diff       = home_off_rating - away_off_rating
  projected_spread = power_diff * K_PTS + HOME_FIELD      (positive = home fav)
  projected_total  = base_total + weather/roof adjustments

Cohort tags computed inline (mirrors nfl_cohort_backfill logic).

Sign convention: nflverse standard (close_spread > 0 = home favored).
nfl_odds_pull.py flips Odds API native at write time to match. This
script assumes nflverse convention throughout.

Usage:
    python nfl_game_context.py             # today + next 7 days
    python nfl_game_context.py --dry-run

Required env: SUPABASE_URL, SUPABASE_KEY, ODDS_API_KEY
"""
import argparse
import functools
import os
import sys
from datetime import datetime, date, timedelta, timezone
from typing import Optional
import requests
from dotenv import load_dotenv
import nfl_roof as _roof          # one definition of outdoor/indoor (2026-11-12)

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))
SB = os.environ.get('SUPABASE_URL')
KEY = os.environ.get('SUPABASE_KEY')
ODDS_KEY = os.environ.get('ODDS_API_KEY')
H_READ = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

ODDS_API_BASE = 'https://api.the-odds-api.com/v4/sports'

# Calibration constants (revisit after Week 4 with live 2026 data)
K_PTS = 0.15               # EPA-diff → spread points scaling
HOME_FIELD_PTS = 2.2       # league-avg HFA in modern era
BASE_TOTAL = 44.5          # 2022-2025 league-avg total
DOME_ADJ = 1.5             # dome → +1.5 total
COLD_ADJ = -2.0            # temp <= 35°F → -2.0 total
WIND_ADJ = -1.5            # wind >= 15 → -1.5 total

# From nfl_cohort_backfill
NFL_DIVISION = {
    'BUF':'AFC East','MIA':'AFC East','NE':'AFC East','NYJ':'AFC East',
    'BAL':'AFC North','CIN':'AFC North','CLE':'AFC North','PIT':'AFC North',
    'HOU':'AFC South','IND':'AFC South','JAX':'AFC South','TEN':'AFC South',
    'DEN':'AFC West','KC':'AFC West','LV':'AFC West','LAC':'AFC West',
    'DAL':'NFC East','NYG':'NFC East','PHI':'NFC East','WAS':'NFC East',
    'CHI':'NFC North','DET':'NFC North','GB':'NFC North','MIN':'NFC North',
    'ATL':'NFC South','CAR':'NFC South','NO':'NFC South','TB':'NFC South',
    'ARI':'NFC West','LA':'NFC West','SF':'NFC West','SEA':'NFC West',
}

WEST_COAST = {'LA', 'LAC', 'SF', 'SEA'}


def _et_now():
    return datetime.now(timezone.utc) - timedelta(hours=4)


def _f(v):
    try: return float(v) if v is not None else None
    except (TypeError, ValueError): return None


def _i(v):
    try: return int(v) if v is not None else None
    except (TypeError, ValueError): return None


def load_alias_map() -> dict:
    r = requests.get(
        f'{SB}/rest/v1/nfl_team_aliases?select=canonical_name,odds_api_name,full_name',
        headers=H_READ, timeout=15,
    )
    if r.status_code != 200: return {}
    aliases = {}
    for row in r.json():
        canonical = row.get('canonical_name')
        for field in ('odds_api_name', 'full_name'):
            n = row.get(field)
            if n and canonical: aliases[n] = canonical
    return aliases


def load_team_stats(season: int) -> dict:
    """Return dict[team_abbrev → stats row] for the given season."""
    r = requests.get(
        f'{SB}/rest/v1/nfl_team_stats?season=eq.{season}&season_type=eq.REG&select=*',
        headers=H_READ, timeout=15,
    )
    if r.status_code != 200: return {}
    return {row['team']: row for row in r.json()}


def load_team_def_stats(season: int) -> dict:
    """2026-08-09 Phase 2: return dict[team_abbrev → def_stats row].
    Falls back to prior season if current is empty (preseason case)."""
    for candidate in (season, season - 1):
        r = requests.get(
            f'{SB}/rest/v1/nfl_team_defense_stats?season=eq.{candidate}&season_type=eq.REG&select=*',
            headers=H_READ, timeout=15,
        )
        if r.status_code == 200:
            rows = r.json()
            if rows:
                return {row['team']: row for row in rows}
    return {}


@functools.lru_cache(maxsize=1)
def load_qb_home_road_splits(current_season: int) -> dict:
    """{qb_name: {career/recent home-road split}} from nfl_game_results.

    ══ 2026-10-12 · FOUR SIGNALS HAVE NEVER FIRED FOR WANT OF THIS ══
    nfl_home_qb_home_dominant, nfl_home_qb_recent_home_hot,
    nfl_away_qb_road_struggles and nfl_away_qb_road_inverse all read
    columns nobody ever wrote — *_career_h_r_delta_pp,
    *_career_home_starts, *_career_road_starts, *_recent_home_starts,
    *_recent_home_win_pct. They have sat "enabled" in the registry,
    unable to fire, inflating our signal count.

    I nearly filed this as "needs a feature built". It does not: every
    input is already in nfl_game_results — home_qb_name, away_qb_name,
    home_score, away_score, season — back to 2020. Checking before
    deferring is the whole lesson.

    UNITS MATTER AND THEY ARE NOT CONSISTENT, so they are matched to what
    each condition actually tests:
        *_career_h_r_delta_pp   PERCENTAGE POINTS (thresholds +/-10..15)
        *_recent_home_win_pct   a FRACTION        (threshold 0.65)
    Returning a fraction where points are expected would silently make
    every one of these conditions false again, which is the state we are
    trying to leave.

    NO LEAK: only games with a final score are counted, and this enriches
    UPCOMING games, so a QB's record is strictly prior information. If
    this is ever used to backfill historical rows it MUST be bounded by
    that row's own game_date instead.
    """
    rows, off = [], 0
    while True:
        r = requests.get(f'{SB}/rest/v1/nfl_game_results', headers=H_READ,
                         params={'select': 'season,home_qb_name,away_qb_name,'
                                           'home_score,away_score',
                                 'home_score': 'not.is.null',
                                 'limit': '1000', 'offset': str(off)},
                         timeout=30)
        if r.status_code not in (200, 206):
            return {}
        b = r.json() or []
        rows += b
        if len(b) < 1000 or len(rows) >= 20000:
            break
        off += 1000

    RECENT_SEASONS = 2          # current + prior
    agg: dict = {}

    def _slot(name):
        return agg.setdefault(name, {'hs': 0, 'hw': 0, 'rs': 0, 'rw': 0,
                                     'rec_hs': 0, 'rec_hw': 0})

    for g in rows:
        try:
            hs, as_ = float(g['home_score']), float(g['away_score'])
        except (TypeError, ValueError, KeyError):
            continue
        recent = (g.get('season') or 0) >= current_season - (RECENT_SEASONS - 1)
        hq, aq = g.get('home_qb_name'), g.get('away_qb_name')
        if hq:
            s = _slot(hq)
            s['hs'] += 1
            if hs > as_:
                s['hw'] += 1
            if recent:
                s['rec_hs'] += 1
                if hs > as_:
                    s['rec_hw'] += 1
        if aq:
            s = _slot(aq)
            s['rs'] += 1
            if as_ > hs:
                s['rw'] += 1

    out = {}
    for name, s in agg.items():
        home_pct = (s['hw'] / s['hs']) if s['hs'] else None
        road_pct = (s['rw'] / s['rs']) if s['rs'] else None
        delta_pp = (round((home_pct - road_pct) * 100, 1)
                    if (home_pct is not None and road_pct is not None)
                    else None)
        out[name] = {
            'career_home_starts': s['hs'],
            'career_road_starts': s['rs'],
            'career_h_r_delta_pp': delta_pp,
            'recent_home_starts': s['rec_hs'],
            'recent_home_win_pct': (round(s['rec_hw'] / s['rec_hs'], 3)
                                    if s['rec_hs'] else None),
        }
    return out


def load_team_games_played(season: int) -> dict:
    """2026-09-09 BLEND: Return {team: games_completed} for current season
    from nfl_game_results. NFL's `games` field on nfl_team_stats can lag
    behind actual games played (nflverse aggregates at week-end). Counting
    completed rows in game_results gives the authoritative per-team sample
    that drives _blend_pg weighting Wks 1-3.
    """
    out: dict = {}
    r = requests.get(
        f'{SB}/rest/v1/nfl_game_results',
        headers=H_READ,
        params={'season': f'eq.{season}',
                'home_score': 'not.is.null',
                'select': 'home_team,away_team',
                'limit': '1500'},
        timeout=15,
    )
    if r.status_code != 200: return out
    for row in (r.json() or []):
        if not isinstance(row, dict): continue
        for k in ('home_team', 'away_team'):
            t = row.get(k)
            if t: out[t] = out.get(t, 0) + 1
    return out


# 2026-09-09 BLEND: same convention as ncaaf_game_context. Wks 1-3 = weighted
# blend prior + current, Wk 4+ = pure current. User request 9/9 to stop
# stats-vs-ESPN mismatches on early-season NFL cards (Wk 2 = Sun 9/14).
NFL_BLEND_UNTIL_GAMES = 3

_NFL_NEVER_ZERO_FIELDS = {
    # Fields that CFBD/nflverse can legitimately be 0 on = counter-style
    # (interceptions, sacks, TDs). Fields that CANNOT be 0 across ≥1 game
    # = yardage, PPG. Same guard as ncaaf 0-guard.
    'pass_yards', 'rush_yards', 'penalty_yards',
    'def_ppg', 'def_pass_ypg', 'def_rush_ypg',
}


def _nfl_blend_pg(cur_val, cur_games: int, pri_val, pri_games: int,
                   field: str = '', per_game: bool = True) -> Optional[float]:
    """NFL weighted per-game blend of a stat field.

    weight_current = min(1.0, cur_games / 3)
    per_game=True: cur_val/pri_val are season totals — divide by games first
    per_game=False: cur_val/pri_val are already per-game rates — blend direct

    0-guard: CFBD/nflverse can report 0.0 for defense yields when the season
    aggregation lags — treat 0 as unpopulated for yardage/PPG fields.
    """
    if cur_val == 0 and field in _NFL_NEVER_ZERO_FIELDS:
        cur_val = None

    if per_game:
        cur_pg = (cur_val / cur_games) if (cur_games and cur_val is not None) else None
        pri_pg = (pri_val / pri_games) if (pri_games and pri_val is not None) else None
    else:
        cur_pg = float(cur_val) if cur_val is not None else None
        pri_pg = float(pri_val) if pri_val is not None else None

    if cur_pg is None and pri_pg is None: return None
    if cur_pg is None:  return round(pri_pg, 2)
    if pri_pg is None:  return round(cur_pg, 2)
    if cur_games >= NFL_BLEND_UNTIL_GAMES:
        return round(cur_pg, 2)
    w = cur_games / float(NFL_BLEND_UNTIL_GAMES)
    return round(w * cur_pg + (1 - w) * pri_pg, 2)



def _reread_primary_play(game_id):
    """The CURRENT primary_play for one game, read at write time.

    The caller's `existing_opens` snapshot is taken before a long build, so it
    cannot see a pick written during the run. Anything that reverts a flip or
    an override is almost always this staleness rather than a missing guard,
    so the fix is a fresh read rather than another protective branch.

    Returns {} on any failure, which makes the caller fall back to the
    snapshot -- strictly no worse than the old behaviour.
    """
    if not game_id:
        return {}
    try:
        r = requests.get(f'{SB}/rest/v1/nfl_game_context',
                         headers=H_READ, timeout=15,
                         params={'select': 'game_id,primary_play',
                                 'game_id': f'eq.{game_id}', 'limit': '1'})
        if r.status_code != 200:
            return {}
        rows = r.json() or []
        return rows[0] if rows else {}
    except Exception:                                      # noqa: BLE001
        return {}


def _nfl_blend_label(cur_games: int, current_season: int, prior_season: int) -> str:
    """Per-team caption describing which season(s) the displayed NFL stats
    reflect. Matches ncaaf_game_context._blend_label convention.
    """
    if cur_games == 0:
        return f'{prior_season} season'
    if cur_games >= NFL_BLEND_UNTIL_GAMES:
        return f'{current_season} season · {cur_games} games'
    plural = 's' if cur_games != 1 else ''
    return f'blended · {cur_games} game{plural} this season + {prior_season} season'


# Minimum games/team avg before we trust current-season stats over prior year.
# Under this threshold we fall back to prior season (regressed to league mean).
#
# ══ 2026-10-02 · WAS 4.0, AND BYES MEANT IT NEVER OPENED ══
# The old comment read "4 games ≈ Week 5 — matches the point where cohort
# samples are meaningful". That reasons about the WEEK NUMBER but the code
# measures GAMES PLAYED, and those diverge the moment byes start. Measured
# today, Week 5 of the 2026 season:
#
#     avg_games/team = 3.062   (30 teams on 3 games, 2 on 4)
#
# so `avg >= 4.0` failed and every NFL game fell back to 2025 stats regressed
# to the mean. Confirmed live in the build log: "current season 2026 thin —
# falling back to 2025 regressed to mean". That is last season's power ratings
# picking this season's games in Week 5, and it is the root of the
# heavy-favourite-ML bias on this path: 44 PRIME/STRONG picks, every PRIME a
# favourite ML between -205 and -290.
#
# It also contradicted this file's OWN blend design directly above:
# NFL_BLEND_UNTIL_GAMES = 3 means "weeks 1-3 blend, week 4+ pure current".
# One constant said switch at 3 games, the other refused below 4.
#
# Set to 3.0 so the two agree. 2026 stats at this threshold are real and sane
# (BUF 786 pass / 465 rush over 3 games; PHI pass_epa -6.48), and
# _regress_to_mean plus _nfl_blend_pg already damp small-sample noise — the
# fallback was never the only protection.
MIN_GAMES_PER_TEAM_AVG = 3.0


def _avg_games(stats_dict: dict) -> float:
    if not stats_dict: return 0.0
    games = [(row.get('games') or 0) for row in stats_dict.values()]
    return sum(games) / max(1, len(games))


def _league_mean_per_game(stats_dict: dict) -> dict:
    """Compute league-mean per-game rates for regression-to-mean blending."""
    if not stats_dict: return {}
    totals = {'pass_epa': 0.0, 'rush_epa': 0.0, 'pass_cpoe': 0.0, 'games': 0.0}
    n_cpoe = 0
    for row in stats_dict.values():
        g = row.get('games') or 0
        if g < 1: continue
        totals['pass_epa'] += (row.get('pass_epa') or 0) / g
        totals['rush_epa'] += (row.get('rush_epa') or 0) / g
        totals['games']    += 1
        cp = row.get('pass_cpoe')
        if cp is not None:
            totals['pass_cpoe'] += cp
            n_cpoe += 1
    n = totals['games'] or 1
    return {
        'pass_epa_per_g': totals['pass_epa'] / n,
        'rush_epa_per_g': totals['rush_epa'] / n,
        'pass_cpoe':      totals['pass_cpoe'] / max(1, n_cpoe),
    }


def _regress_to_mean(stats_dict: dict, shrink: float = 0.4) -> dict:
    """Blend prior-season stats toward league mean.
    shrink=0.4 means 60% prior-season signal, 40% pulled toward mean.
    Handles roster turnover (new QB, coach change) without discarding
    the prior-year signal entirely. Preserves the 'games' count so the
    downstream per-game divides still work.
    """
    if not stats_dict: return {}
    mean = _league_mean_per_game(stats_dict)
    out = {}
    for team, row in stats_dict.items():
        g = row.get('games') or 0
        if g < 1:
            out[team] = row
            continue
        new = dict(row)
        # Blend per-game rates, then re-scale back to season totals via games count
        team_pe_pg = (row.get('pass_epa') or 0) / g
        team_re_pg = (row.get('rush_epa') or 0) / g
        blend_pe_pg = (1 - shrink) * team_pe_pg + shrink * mean.get('pass_epa_per_g', 0)
        blend_re_pg = (1 - shrink) * team_re_pg + shrink * mean.get('rush_epa_per_g', 0)
        new['pass_epa'] = blend_pe_pg * g
        new['rush_epa'] = blend_re_pg * g
        cp = row.get('pass_cpoe')
        if cp is not None:
            new['pass_cpoe'] = (1 - shrink) * cp + shrink * mean.get('pass_cpoe', 0)
        out[team] = new
    return out


# 2026-09-14 AUTHORITATIVE QB1 MAP (verified 2026 Week 2 depth charts).
# Loaded from nfl_current_depth_chart.json at import time (produced by
# nfl_live_depth_scrape.py, refreshed daily via nfl_pipeline.yml). Falls
# back to the hardcoded snapshot if the file is missing or malformed —
# that snapshot is still authoritative for the moment (verified by Andy
# 2026-09-14 with only ATL differing from nflverse — Tua+Penix both hurt,
# Cooper Rush starting; the scrape file honors this override via the
# scrape script's ATL fallback).

_NFL_QB1_MAP_FALLBACK: dict[str, str] = {
    # AFC East
    'BUF': 'Josh Allen',       'MIA': 'Malik Willis',    'NE':  'Drake Maye',        'NYJ': 'Geno Smith',
    # AFC North
    'BAL': 'Lamar Jackson',    'CIN': 'Joe Burrow',      'CLE': 'Deshaun Watson',    'PIT': 'Aaron Rodgers',
    # AFC South
    'HOU': 'C.J. Stroud',      'IND': 'Daniel Jones',    'JAX': 'Trevor Lawrence',   'TEN': 'Cam Ward',
    # AFC West
    'DEN': 'Bo Nix',           'KC':  'Patrick Mahomes', 'LV':  'Kirk Cousins',      'LAC': 'Justin Herbert',
    # NFC East
    # 2026-10-25: NYG + PHI corrected. Both were stale in the direction that
    # names a player now on RESERVE: Dart is RES (McCarthy ACT), Hurts is RES
    # (McKee ACT), per nfl_rosters_current refreshed the same day, and the
    # live depth scrape agrees on both. This map went 39 days without a
    # correction because the scrape that was supposed to overlay it had been
    # crashing before its own write since the day it was wired in.
    'DAL': 'Dak Prescott',     'NYG': 'J.J. McCarthy',   'PHI': 'Tanner McKee',      'WAS': 'Jayden Daniels',
    # NFC North
    'CHI': 'Caleb Williams',   'DET': 'Jared Goff',      'GB':  'Jordan Love',       'MIN': 'Kyler Murray',
    # NFC South
    # ATL: was pinned to Cooper Rush for a Wk 2 Penix injury. That has
    # REVERSED — as of 2026-10-25 nfl_rosters_current has Penix ACT and Rush
    # INA, and the live scrape names Penix. The pin outlived its injury by
    # weeks because nothing re-checked it.
    'ATL': 'Michael Penix Jr.', 'CAR': 'Bryce Young',    'NO':  'Tyler Shough',      'TB':  'Baker Mayfield',
    # NFC West
    'ARI': 'Jacoby Brissett',  'LA':  'Matthew Stafford','SF':  'Brock Purdy',       'SEA': 'Sam Darnold',
}

# Load the live depth-chart scrape at module import.
# nfl_current_depth_chart.json schema:
#   {source, freshness, scraped_at_utc, per_team: {TEAM: {QB1, RB1, WR1, WR2, TE1}}}
_NFL_DEPTH_CHART: dict[str, dict[str, str]] = {}
_NFL_QB1_MAP: dict[str, str] = dict(_NFL_QB1_MAP_FALLBACK)
try:
    import json as _json
    from pathlib import Path as _Path
    _dc_path = _Path(__file__).parent / 'nfl_current_depth_chart.json'
    if _dc_path.exists():
        _dc = _json.loads(_dc_path.read_text(encoding='utf-8'))
        _per_team = _dc.get('per_team') or {}
        if isinstance(_per_team, dict) and _per_team:
            _NFL_DEPTH_CHART = _per_team
            # Overlay QB1 from the scrape on top of the fallback map.
            # Scrape can only ADD/OVERRIDE — never remove — so hardcoded
            # emergency overrides (e.g. ATL Cooper Rush for the Penix
            # injury) survive if the scrape hasn't caught up.
            for _team, _slots in _per_team.items():
                if isinstance(_slots, dict) and _slots.get('QB1'):
                    # 2026-10-25: there was a hardcoded branch here that
                    # dropped the scrape whenever it named Penix on ATL,
                    # protecting a Wk 2 "Penix is hurt" pin. The injury
                    # reversed (Penix ACT, Rush INA) and the branch then did
                    # the opposite of its purpose: it reinstated an INACTIVE
                    # QB over a correct live feed, and would have done so on
                    # every context rebuild. A team-specific exception with
                    # an injury's lifetime does not belong in import-time
                    # code -- nfl_starter_overrides.json is the mechanism
                    # for a manual starter call, it is dated, and it prints
                    # on every run so a stale entry is loud. See B161.
                    _NFL_QB1_MAP[_team] = _slots['QB1']
            print(f'  [nfl_game_context] loaded depth chart for {len(_NFL_DEPTH_CHART)} teams '
                  f'(freshness={_dc.get("freshness","?")} source={_dc.get("source","?")})')
except Exception as _e:
    print(f'  [nfl_game_context] depth-chart JSON load failed ({_e}) — using hardcoded fallback')

# ── Manual starter overrides BEAT the scrape ────────────────────────────────
# 2026-10-25. The scrape above overwrites QB1 unconditionally, so a stale row
# in the feed outranks everything -- and the feed IS stale in places. Measured
# on TB the same day: the depth chart names Baker Mayfield, but Jalon Daniels
# actually started weeks 4, 5 and 6 (27/25/43 attempts, box_score_actual), so
# trusting the scrape would have put the wrong QB in TB's game read with a
# published pick live in that game.
#
# nfl_starter_overrides.json already exists for exactly this, is dated, and is
# documented as "consulted BEFORE any resolver path" -- but only
# nfl_weekly_starters.py was reading it. Reading it here too means there is ONE
# override mechanism instead of a second set of hardcoded team branches, which
# is what the ATL/Penix pin was and how it outlived its own injury.
#
# Overrides are keyed by week, so an entry cannot leak backwards into a week it
# was not set for.
_NFL_STARTER_OVERRIDES: list = []
try:
    import datetime as _dt
    import json as _json
    from pathlib import Path as _Path
    _ov_path = _Path(__file__).parent / 'nfl_starter_overrides.json'
    if _ov_path.exists():
        _ov = _json.loads(_ov_path.read_text(encoding='utf-8'))
        _NFL_STARTER_OVERRIDES = list(_ov.get('overrides') or [])
        # week 1 Monday anchor, same as pull_madden27_ratings.current_nfl_week
        _wk = min(18, max(1, ((_dt.date.today() - _dt.date(2026, 9, 9)).days // 7) + 1))
        for _o in _NFL_STARTER_OVERRIDES:
            if str(_o.get('position') or '').upper() not in ('QB', 'QB1'):
                continue
            _fw, _tw = _o.get('from_week'), _o.get('through_week')
            if _fw is not None and _wk < int(_fw):
                continue
            if _tw is not None and _wk > int(_tw):
                continue
            _t, _p = _o.get('team'), _o.get('player_name')
            if _t and _p:
                # print every applied override so a stale one is loud
                print(f'  [nfl_game_context] starter override wk{_wk}: '
                      f'{_t} QB1 = {_p} (set {_o.get("set_on")} by '
                      f'{_o.get("set_by")}) — was {_NFL_QB1_MAP.get(_t)!r}')
                _NFL_QB1_MAP[str(_t).upper()] = _p
                _NFL_DEPTH_CHART.setdefault(str(_t).upper(), {})['QB1'] = _p
except Exception as _e:
    print(f'  [nfl_game_context] starter-override load failed ({_e}) — '
          f'scrape/fallback stand')


def get_current_starter_by_position(team_abbr: str, position: str) -> str | None:
    """Return the current authoritative starter name for `team_abbr` at
    `position` (QB1/RB1/WR1/WR2/TE1). Reads from the live depth-chart
    scrape (nfl_current_depth_chart.json) with fallback to the hardcoded
    QB1 map. Consumers: generate_nfl_game_reads.fetch_key_players_rolling,
    prop generators, watchdog checks. Position is case-sensitive: pass
    'QB1' / 'RB1' / 'WR1' / 'WR2' / 'TE1' — NOT lowercase.
    """
    if not team_abbr: return None
    key = str(team_abbr).upper()
    slots = _NFL_DEPTH_CHART.get(key) or {}
    val = slots.get(position)
    if val: return val
    # Fallback: only QB1 covered by hardcoded map.
    if position == 'QB1':
        return _NFL_QB1_MAP_FALLBACK.get(key)
    return None


def get_qb_vs_team_stats(team_abbr: str, opponent_abbr: str) -> dict:
    """Look up starting QB for `team_abbr` and their career+recent stats vs
    `opponent_abbr` defense from nfl_qb_vs_team table.

    Strategy: query nfl_qb_vs_team for opponent_team = opp, filter to QBs
    whose recent games (via nfl_player_stats or last_faced_date) indicate
    they're the current starter for `team_abbr`. Simplification: pick QB
    with highest career_starts vs this opp among those recently active
    (most-recent last_faced_date within 2 seasons).

    Returns dict of qb_vs_team fields (empty if no data).

    2026-08-21: shipped with nfl_qb_vs_team backfill (1425 rows).
    """
    if not team_abbr or not opponent_abbr:
        return {}
    # 2026-09-14 AUTHORITATIVE MAP PATH. Andy corrected the heuristic
    # multiple times ("Cousins on ATL", "Rivers retired", "Mariota is
    # a backup somewhere") — the underlying nfl_player_stats join
    # cannot handle offseason team swaps because it reflects last
    # season's team assignments. Map the QB1 by team first; only fall
    # through to the heuristic when the team isn't in the map (e.g.,
    # mid-season injury swap where the map hasn't been updated yet).
    mapped_qb = _NFL_QB1_MAP.get(team_abbr.upper())
    if mapped_qb:
        # Try to bind a player_id + career-vs-opponent stats to the mapped
        # QB name. If nfl_qb_vs_team has a row for this player against opp,
        # attach it; otherwise return the name-only skeleton so downstream
        # reads still get the right QB even without career splits.
        try:
            # Look up player_id via nfl_player_stats (any season, any team)
            # for the mapped name — the QB may have played for a prior team
            # so team filter is intentionally OMITTED here.
            _pr = requests.get(
                f'{SB}/rest/v1/nfl_player_stats',
                headers=H_READ,
                params={
                    'player_name': f'eq.{mapped_qb}',
                    'position': 'eq.QB',
                    'select': 'player_id,player_name',
                    'order': 'season.desc,week.desc',
                    'limit': '1',
                }, timeout=10,
            )
            pid_rows = _pr.json() if _pr.status_code == 200 else []
            qb_pid = pid_rows[0].get('player_id') if pid_rows else None
        except Exception:
            qb_pid = None
        if qb_pid:
            try:
                _vs = requests.get(
                    f'{SB}/rest/v1/nfl_qb_vs_team',
                    headers=H_READ,
                    params={
                        'qb_id': f'eq.{qb_pid}',
                        'opponent_team': f'eq.{opponent_abbr}',
                        'select': 'career_starts,career_qb_rating,career_yds_per_att,career_cmp_pct,career_td_int_ratio,recent_n_starts,recent_pass_yds_avg,recent_pass_td_avg,recent_int_avg,recent_qb_rating',
                    }, timeout=10,
                )
                vs_rows = _vs.json() if _vs.status_code == 200 else []
            except Exception:
                vs_rows = []
            if vs_rows:
                row = vs_rows[0]
                return {'qb_id': qb_pid, 'qb_name': mapped_qb, **{k: row.get(k) for k in row}}
            return {'qb_id': qb_pid, 'qb_name': mapped_qb}
        # No player_id resolved — still return the name so game card is correct.
        return {'qb_name': mapped_qb}
    # Fall-through heuristic — only reached for teams not in the map above.
    try:
        # 2026-09-14 STARTER PICKER REWRITE. Prior version ordered by
        # (season desc, week desc, limit 10, attempts >= 15) which put
        # Week 17/18 rest-game backups (Chris Oladokun at KC 2025 W18,
        # Jarrett Stidham at DEN 2025 POST) ahead of the actual season-
        # long starters (Mahomes, Bo Nix). Result on the MNF DEN@KC
        # game card 9/15: "Chris Oladokun / Jarrett Stidham" instead of
        # "Mahomes / Nix". Same root cause as the Kirk-Cousins-on-ATL
        # bug from 9/12 — data-lookup heuristic didn't distinguish real
        # starters from garbage-time cameos.
        #
        # New strategy (in order):
        #   1. THIS season regular-season starts w/ attempts >= 20 → most
        #      recent. Once Week 1-2 land, this alone answers correctly.
        #   2. Prior season regular-season starts w/ attempts >= 25 (skips
        #      rest games) — most-frequent QB by count in the LAST 8 games.
        #      "Most frequent in recent bulk" beats "most recent single
        #      game" for identifying THE starter.
        #   3. Empty {} if no signal.
        # season_type filter excludes POST games entirely (playoff blowout
        # backups don't count as regular starters).
        from datetime import datetime as _dt, timezone as _tz
        _current_season = _dt.now(_tz.utc).year
        starters_rows: list = []
        def _fetch(season, min_att):
            resp = requests.get(
                f'{SB}/rest/v1/nfl_player_stats',
                headers=H_READ,
                params={
                    'team': f'eq.{team_abbr}',
                    'position': 'eq.QB',
                    'season': f'eq.{season}',
                    'season_type': 'eq.REG',
                    'select': 'player_id,player_name,season,week,attempts',
                    'order': 'week.desc',
                    'limit': '18',
                }, timeout=10,
            )
            rows = resp.json() if resp.status_code == 200 else []
            if not isinstance(rows, list): return []
            return [r for r in rows if isinstance(r, dict)
                    and (r.get('attempts') or 0) >= min_att
                    and r.get('player_id')]
        # 1. Current season regular starts (attempts >= 20 is a real start).
        cur = _fetch(_current_season, 20)
        if cur:
            starters_rows = cur
        else:
            # 2. Fall back to prior season with attempts>=25 to filter out
            # rest-week backups. Then pick MOST FREQUENT QB by starts count
            # in the last 8 games — not just the most-recent single row.
            prior = _fetch(_current_season - 1, 25)
            if prior:
                counts: dict = {}
                names: dict = {}
                for r in prior[:8]:  # last 8 games w/ real starts
                    pid = r['player_id']
                    counts[pid] = counts.get(pid, 0) + 1
                    names[pid] = r.get('player_name')
                # Sort by (count desc, most-recent-week among ties)
                top_pid = max(counts, key=lambda p: counts[p])
                starters_rows = [{'player_id': top_pid, 'player_name': names[top_pid]}]
        if not starters_rows:
            return {}
        qb_id = starters_rows[0].get('player_id')
        qb_name = starters_rows[0].get('player_name')
        if not qb_id:
            return {}

        # Now fetch this QB's stats vs the specific opponent
        vs = requests.get(
            f'{SB}/rest/v1/nfl_qb_vs_team',
            headers=H_READ,
            params={
                'qb_id': f'eq.{qb_id}',
                'opponent_team': f'eq.{opponent_abbr}',
                'select': 'career_starts,career_qb_rating,career_yds_per_att,career_cmp_pct,career_td_int_ratio,recent_n_starts,recent_pass_yds_avg,recent_pass_td_avg,recent_int_avg,recent_qb_rating,qb_name',
            }, timeout=10,
        )
        rows = vs.json() if vs.status_code == 200 else []
        if not rows:
            # QB has never faced this opponent — return name only
            return {'qb_id': qb_id, 'qb_name': qb_name}
        row = rows[0]
        return {
            'qb_id': qb_id,
            'qb_name': qb_name or row.get('qb_name'),
            'career_starts': row.get('career_starts'),
            'career_qb_rating': row.get('career_qb_rating'),
            'career_yds_per_att': row.get('career_yds_per_att'),
            'career_cmp_pct': row.get('career_cmp_pct'),
            'career_td_int_ratio': row.get('career_td_int_ratio'),
            'recent_n_starts': row.get('recent_n_starts'),
            'recent_pass_yds_avg': row.get('recent_pass_yds_avg'),
            'recent_pass_td_avg': row.get('recent_pass_td_avg'),
            'recent_int_avg': row.get('recent_int_avg'),
            'recent_qb_rating': row.get('recent_qb_rating'),
        }
    except Exception as e:
        print(f'  ⚠ get_qb_vs_team_stats({team_abbr} vs {opponent_abbr}) failed: {e}')
        return {}


_RANK_CACHE: dict = {}

def _rank_teams_by(field: str, team_stats: dict, is_defense: bool = False,
                   per_game: bool = True, higher_is_better: bool = True) -> dict:
    """Return {team_abbrev → 1-based rank} across all teams by field.
    Cached across calls in a run (2×32 teams sorted once)."""
    key = (field, id(team_stats), higher_is_better)
    if key in _RANK_CACHE: return _RANK_CACHE[key]
    scores = []
    for team, s in team_stats.items():
        if not s: continue
        raw = s.get(field)
        if raw is None: continue
        try:
            v = float(raw)
            if per_game:
                g = float(s.get('games') or 0)
                if g <= 0: continue
                v = v / g
            scores.append((team, v))
        except (TypeError, ValueError):
            continue
    scores.sort(key=lambda x: -x[1] if higher_is_better else x[1])
    ranks = {team: i + 1 for i, (team, _) in enumerate(scores)}
    _RANK_CACHE[key] = ranks
    return ranks


def _build_team_summary(team: str, off_stats: dict, def_stats: dict,
                        all_off: dict, all_def: dict) -> dict:
    """Casual-friendly per-team summary for game-card render.

    Blob shape (all values nullable when sample missing):
      { pts_pg, pts_allowed_pg,
        rush_yds_pg, rush_yds_allowed_pg,
        pass_yds_pg, pass_yds_allowed_pg,
        sacks_pg, turnovers_forced_pg,
        rank_rush_off, rank_rush_def, rank_pass_off, rank_pass_def,
        rank_scoring_off, rank_scoring_def,
        season_source, games_sample }

    Offense fields come from nfl_team_stats (season totals ÷ games).
    Defense fields come from nfl_team_defense_stats (already per-game).
    Ranks computed across all 32 teams. Lower rank = better (1st = best).
    """
    if not off_stats:
        return {'error': 'no offense stats for team'}
    games = off_stats.get('games') or 0
    def _pg(field):
        v = off_stats.get(field)
        if v is None or not games: return None
        try: return round(float(v) / float(games), 1)
        except (TypeError, ValueError): return None

    # Scoring: pass_tds + rush_tds + ~1.05 XP each = rough proxy. Uses
    # actual scored fields when available; falls back to TD*6.9 estimate.
    pts_pg = None
    total_tds = ((off_stats.get('pass_tds') or 0)
                 + (off_stats.get('rush_tds') or 0))
    fg_made = off_stats.get('fg_made') or 0
    if games and (total_tds or fg_made):
        pts_pg = round((total_tds * 6.9 + fg_made * 3) / games, 1)

    summary = {
        'pts_pg':               pts_pg,
        'pts_allowed_pg':       def_stats.get('def_ppg') if def_stats else None,
        'rush_yds_pg':          _pg('rush_yards'),
        'rush_yds_allowed_pg':  def_stats.get('def_rush_ypg') if def_stats else None,
        'pass_yds_pg':          _pg('pass_yards'),
        'pass_yds_allowed_pg':  def_stats.get('def_pass_ypg') if def_stats else None,
        'sacks_pg':             _pg('def_sacks'),
        'turnovers_forced_pg':  round(((_pg('def_ints') or 0)
                                       + (_pg('def_fumbles_forced') or 0)), 1),
        'season_source':        off_stats.get('season'),
        'games_sample':         games,
    }

    # Ranks (1-based, lower = better). Skip when field missing.
    off_yds_ranks = _rank_teams_by('rush_yards', all_off, higher_is_better=True)
    if team in off_yds_ranks: summary['rank_rush_off'] = off_yds_ranks[team]
    pass_ranks = _rank_teams_by('pass_yards', all_off, higher_is_better=True)
    if team in pass_ranks: summary['rank_pass_off'] = pass_ranks[team]
    # Defense: lower yds allowed = better rank
    if all_def:
        def_rush_ranks = _rank_teams_by('def_rush_ypg', all_def,
                                        per_game=False, higher_is_better=False)
        if team in def_rush_ranks: summary['rank_rush_def'] = def_rush_ranks[team]
        def_pass_ranks = _rank_teams_by('def_pass_ypg', all_def,
                                        per_game=False, higher_is_better=False)
        if team in def_pass_ranks: summary['rank_pass_def'] = def_pass_ranks[team]
        def_scoring_ranks = _rank_teams_by('def_ppg', all_def,
                                           per_game=False, higher_is_better=False)
        if team in def_scoring_ranks: summary['rank_scoring_def'] = def_scoring_ranks[team]
    scoring_ranks = _rank_teams_by('pass_tds', all_off, higher_is_better=True)
    if team in scoring_ranks: summary['rank_scoring_off'] = scoring_ranks[team]

    return summary


def load_team_stats_with_fallback(current_season: int) -> tuple:
    """Return (stats_dict, source_label). Falls back to prior-season
    regressed-to-mean when current-year sample is too thin (Weeks 1-3).
    """
    current = load_team_stats(current_season)
    if _avg_games(current) >= MIN_GAMES_PER_TEAM_AVG:
        return current, 'current'
    prior = load_team_stats(current_season - 1)
    if _avg_games(prior) >= MIN_GAMES_PER_TEAM_AVG:
        return _regress_to_mean(prior, shrink=0.4), 'prior_season_regressed'
    # Neither season is populated — return whatever we have but flag it
    return current or prior, 'none'


def compute_off_rating(stats: dict) -> Optional[float]:
    """EPA per game (pass + rush). Higher = better offense.
    League-avg ≈ 0 by definition of EPA; strong teams 30-50, weak -20 to -40.
    """
    if not stats: return None
    games = stats.get('games') or 0
    if games < 1: return None
    pe = stats.get('pass_epa') or 0
    re = stats.get('rush_epa') or 0
    return round(float(pe + re) / float(games), 3)


def compute_projections(home_stats: dict, away_stats: dict, roof: str,
                        temp: Optional[int], wind: Optional[int],
                        home_def: Optional[dict] = None,
                        away_def: Optional[dict] = None) -> dict:
    """EPA-based projected spread + total with venue + matchup adjustments.

    2026-08-09 Phase 2: added home_def/away_def params. When defensive
    stats are available, project total per-matchup instead of flat
    BASE_TOTAL for every game. Each team's projected points is:

        team_pts = LEAGUE_AVG_PPG × (own_off_index) × (opp_def_index)

    where indices normalize to 1.0 at league average. A top offense
    (index 1.15) vs a bottom defense (index 1.12) projects ~29 points
    (25 × 1.15 × 1.12 × pace_adj). Falls back to legacy flat model when
    defensive stats are missing (preserves behavior for missing seasons).
    """
    h_rate = compute_off_rating(home_stats)
    a_rate = compute_off_rating(away_stats)

    out = {
        'home_off_rating': h_rate,
        'away_off_rating': a_rate,
        'power_diff': None,
        'projected_spread': None,
        'projected_total': None,
        'model_pred_home_points': None,
        'model_pred_away_points': None,
    }
    if h_rate is None or a_rate is None:
        return out

    power_diff = round(h_rate - a_rate, 2)
    projected_spread = round(power_diff * K_PTS + HOME_FIELD_PTS, 2)

    # Venue adjustments (weather/dome apply to both sides equally)
    venue_adj = 0.0
    if _roof.is_indoor(roof): venue_adj += DOME_ADJ
    if temp is not None and int(temp) <= 35: venue_adj += COLD_ADJ
    if wind is not None and int(wind) >= 15: venue_adj += WIND_ADJ

    # Matchup-adjusted per-team projection (when defense data available)
    LEAGUE_AVG_PPG = 22.25   # BASE_TOTAL/2 = each team gets half of the 44.5
    LEAGUE_AVG_PASS_EPA = 0.10   # rough NFL average pass_epa per play
    LEAGUE_AVG_RUSH_EPA = -0.05  # rush is slightly negative EPA on average
    LEAGUE_AVG_DEF_PPG = 22.25   # points allowed on average

    if home_def and away_def:
        # Build off-index (1.0 = league avg, >1 = above avg)
        # Tightened 2026-08-09 evening: ±0.15 max (not ±0.5) so extreme teams
        # don't compound to absurd totals (DET@CIN was projecting 85).
        def _off_idx(stats):
            g = float(stats.get('games') or 0) or 1
            pe = float(stats.get('pass_epa') or 0) / g
            re = float(stats.get('rush_epa') or 0) / g
            combined = pe + re
            # ±0.15 max deviation from 1.0
            raw = 1.0 + 1.5 * (combined - (LEAGUE_AVG_PASS_EPA + LEAGUE_AVG_RUSH_EPA))
            return max(0.85, min(1.15, raw))
        def _def_idx(def_stats):
            # Def index: >1 means bad defense (allows more). Tighter cap 0.88-1.12
            ppg = float(def_stats.get('def_ppg') or LEAGUE_AVG_DEF_PPG)
            raw = ppg / LEAGUE_AVG_DEF_PPG
            return max(0.88, min(1.12, raw))

        h_off = _off_idx(home_stats); a_off = _off_idx(away_stats)
        h_def = _def_idx(home_def);   a_def = _def_idx(away_def)

        # 70% matchup-driven, 30% anchored to BASE_TOTAL — prevents runaway
        # projections while still preserving matchup information
        raw_home = LEAGUE_AVG_PPG * h_off * a_def
        raw_away = LEAGUE_AVG_PPG * a_off * h_def
        anchor_home = LEAGUE_AVG_PPG
        anchor_away = LEAGUE_AVG_PPG
        home_pts = 0.7 * raw_home + 0.3 * anchor_home
        away_pts = 0.7 * raw_away + 0.3 * anchor_away

        total = home_pts + away_pts + venue_adj
        # HFA bump on home side only
        home_pts += HOME_FIELD_PTS * 0.5   # ~1.1 pts to home
        away_pts -= HOME_FIELD_PTS * 0.5
    else:
        # Legacy fallback: flat BASE_TOTAL + venue
        total = BASE_TOTAL + venue_adj
        fav_share = 0.50 + min(0.10, abs(power_diff) * 0.005)
        if power_diff >= 0:
            home_pts = total * fav_share
            away_pts = total * (1 - fav_share)
        else:
            away_pts = total * fav_share
            home_pts = total * (1 - fav_share)

    # 2026-09-16 · SWAP · project_nfl_k_pts_calibration_bug_912 resolved.
    # Prior line 681 stored `projected_spread = power_diff × K_PTS + HFA`
    # with K_PTS=0.15. The v1 formula collapsed to HFA±0.15 across the
    # entire slate (all games projected between 0.95 and 3.23 on the
    # 2026-09-18 slate — verified). Market anchor was masking this by
    # pulling large-delta games toward market, so v3 lens looked
    # populated but was really just Vegas-with-noise.
    #
    # The v2 formula uses per-team matchup-adjusted points
    # (LEAGUE_AVG_PPG × off_idx × opp_def_idx) which HAS true offense/
    # defense signal, then regresses that delta → market on 315 graded
    # games (slope 0.80, intercept 0.90). Correlation 0.51 vs 0.46 for
    # off_rating_diff. Documented at commit 2026-09-15.
    #
    # SWAP: projected_spread now = v2 (real model signal). Legacy v1
    # kept as projected_spread_legacy for grading continuity — grading
    # can still compute the old picks going forward if we ever need to
    # backtest v1 vs v2 in-flight. `projected_spread_raw` (pre-anchor,
    # legacy formula) is still written by the projection_anchor caller.
    #
    # Ensemble reads `projected_spread` unchanged — but it now sees a
    # real spread projection instead of Vegas-with-noise. The anchor
    # continues to fire on top; when model and market disagree by >6pts
    # it still pulls partway toward market. Difference: on smaller
    # disagreements (≤3pts), the model now gets to be its own voice
    # instead of collapsing back to HFA.
    pred_delta_home = round(home_pts, 1) - round(away_pts, 1)
    projected_spread_v2 = round(0.80 * pred_delta_home + 0.90, 2)

    # 2026-09-16 storage strategy note: no projected_spread_legacy column
    # in schema. Old v1 predictions live in already-graded historical
    # ctx rows (frozen at write time). Going forward projected_spread
    # is v2. projected_spread_raw is set by the projection_anchor caller
    # to whatever compute_projections returns (now = v2 pre-anchor).
    out.update({
        'power_diff': power_diff,
        'projected_spread': projected_spread_v2,   # SWAP: v2 now default
        'projected_spread_v2': projected_spread_v2,    # explicit v2 alias (kept for legibility)
        'projected_total': round(total, 2),
        'model_pred_home_points': round(home_pts, 1),
        'model_pred_away_points': round(away_pts, 1),
    })
    return out


def compute_confluence(home_stats: dict, away_stats: dict,
                       roof: str, temp: Optional[int], wind: Optional[int]) -> tuple:
    """Count signals leaning home vs away. Returns (net, breakdown_dict).
    Positive = home lean."""
    breakdown = {}

    # 1. Offensive EPA rating
    h_off = compute_off_rating(home_stats)
    a_off = compute_off_rating(away_stats)
    if h_off is not None and a_off is not None:
        if h_off - a_off >= 5:
            breakdown['off_epa'] = 'home'
        elif a_off - h_off >= 5:
            breakdown['off_epa'] = 'away'

    # 2. Defensive splash plays (sacks + INTs — signal for pressure defense)
    for stats, side in [(home_stats, 'home'), (away_stats, 'away')]:
        splash = (stats.get('def_sacks') or 0) + (stats.get('def_ints') or 0) * 1.5
        stats['_splash_score'] = splash
    if home_stats and away_stats:
        h_splash = home_stats.get('_splash_score') or 0
        a_splash = away_stats.get('_splash_score') or 0
        if h_splash - a_splash >= 10:
            breakdown['def_splash'] = 'home'
        elif a_splash - h_splash >= 10:
            breakdown['def_splash'] = 'away'

    # 3. CPOE — passing efficiency (home QB)
    h_cpoe = _f((home_stats or {}).get('pass_cpoe'))
    a_cpoe = _f((away_stats or {}).get('pass_cpoe'))
    if h_cpoe is not None and a_cpoe is not None:
        if h_cpoe - a_cpoe >= 2:
            breakdown['cpoe'] = 'home'
        elif a_cpoe - h_cpoe >= 2:
            breakdown['cpoe'] = 'away'

    # 4. Rush EPA (some teams win with ground game)
    h_re = _f((home_stats or {}).get('rush_epa'))
    a_re = _f((away_stats or {}).get('rush_epa'))
    if h_re is not None and a_re is not None:
        # normalize by games — otherwise late-season teams overweight
        hg = (home_stats or {}).get('games') or 1
        ag = (away_stats or {}).get('games') or 1
        h_rpg = h_re / hg
        a_rpg = a_re / ag
        if h_rpg - a_rpg >= 3:
            breakdown['rush_epa'] = 'home'
        elif a_rpg - h_rpg >= 3:
            breakdown['rush_epa'] = 'away'

    # 5. Home-field default (always +1 for home in NFL, cohort-audited)
    breakdown['hfa'] = 'home'

    h = sum(1 for v in breakdown.values() if v == 'home')
    a = sum(1 for v in breakdown.values() if v == 'away')
    return h - a, breakdown


def compute_cohort_tags(row: dict) -> list:
    """Mirror nfl_cohort_backfill.compute_cohorts_for_game but for pre-game."""
    tags = []
    home = row.get('home_team'); away = row.get('away_team')
    spread = _f(row.get('close_spread'))
    total = _f(row.get('close_total'))
    roof = (row.get('roof') or '').lower()
    temp = _i(row.get('temp'))
    wind = _i(row.get('wind'))

    if spread is not None and spread <= -7.0:
        tags.append('nfl_heavy_home_dog')
    # nfl_weather_pull writes 'outdoor' into THIS table while the literal
    # set here only knew the nflverse 'outdoors' -- so this tag fired on
    # 0 of 316 rows, ever, and the one validated NFL weather lens was
    # unreachable. One definition now, in nfl_roof (2026-11-12).
    if _roof.outdoor_under_qualifies(roof, temp, wind):
        tags.append('nfl_outdoor_under')
    if home and away and NFL_DIVISION.get(home) == NFL_DIVISION.get(away) and NFL_DIVISION.get(home):
        tags.append('nfl_div_home_cover')
    if _roof.is_indoor(roof) and total is not None and total >= 47:
        tags.append('nfl_dome_over')
    if spread is not None and spread > 0:
        tags.append('nfl_home_fav')
    return tags


def compute_sweat_score(proj_spread, close_spread, conf_net, proj_total, close_total) -> int:
    """Universal 0-100 sweat score. Matches MLB/NCAAB banding
    (PRIME 80+, STRONG 65+, LIGHT 50+, PASS <50)."""
    score = 45  # base
    if proj_spread is not None and close_spread is not None:
        edge = abs(proj_spread - close_spread)   # both nflverse convention, so subtract
        if edge >= 5.0: score += 25
        elif edge >= 3.5: score += 18
        elif edge >= 2.0: score += 12
        elif edge >= 1.0: score += 6

    abs_conf = abs(conf_net)
    if abs_conf >= 4: score += 15
    elif abs_conf >= 3: score += 10
    elif abs_conf >= 2: score += 5

    if proj_total is not None and close_total is not None:
        te = abs(proj_total - close_total)
        if te >= 6: score += 8
        elif te >= 4: score += 5
        elif te >= 2.5: score += 3

    return min(100, max(0, score))


def sweat_tier(score):
    if score >= 80: return 'PRIME'
    if score >= 65: return 'STRONG'
    if score >= 50: return 'LIGHT_LEAN'
    return 'PASS'


def compute_primary_play(ctx: dict) -> Optional[dict]:
    """Analog of ncaab_game_context.compute_primary_play. Spread/total/ML only.
    Tier gates align with audit (nfl_heavy_home_dog is the only pre-Week-1
    audit-validated PRIME cohort).

    Early-season discipline: when stats_source='prior_season_regressed',
    non-cohort plays cap at LEAN. The heavy_home_dog cohort is exempt
    because it's Vegas-driven, not EPA-driven (audit-validated on
    2022-2025 data using only close_spread + home/away).
    """
    stats_source = ctx.get('stats_source') or 'current'
    # Preseason = no primary_play at all. Starters play limited series;
    # historical hit rates on preseason picks are pure noise.
    if stats_source == 'preseason':
        return None
    stats_stale  = stats_source != 'current'
    conf = ctx.get('signal_confluence_net') or 0
    proj_spread = ctx.get('projected_spread')
    close_spread = ctx.get('close_spread')
    home_team = ctx.get('home_team') or 'Home'
    away_team = ctx.get('away_team') or 'Away'
    proj_total = ctx.get('projected_total')
    close_total = ctx.get('close_total')

    spread_edge = None
    if proj_spread is not None and close_spread is not None:
        spread_edge = round(float(proj_spread) - float(close_spread), 2)
    abs_edge = abs(spread_edge) if spread_edge is not None else 0.0
    fav = home_team if (proj_spread is not None and float(proj_spread) > 0) else away_team

    total_edge = None
    if proj_total is not None and close_total is not None:
        total_edge = round(float(proj_total) - float(close_total), 2)

    # 2026-08-09 Phase 2: Panel projection as second lens.
    # panel_pred_total from nfl_panel_projection (fantasy-aggregated).
    # If Panel + EPA-matchup agree on direction, we boost. If disagree, we
    # downgrade or fade. Same pattern as MLB Jerry + V4 + Panel.
    panel_total = ctx.get('panel_pred_total')
    panel_total_edge = None
    if panel_total is not None and close_total is not None:
        panel_total_edge = round(float(panel_total) - float(close_total), 2)
    panel_home_pts = ctx.get('panel_pred_home_pts')
    panel_away_pts = ctx.get('panel_pred_away_pts')
    panel_spread = None
    if panel_home_pts is not None and panel_away_pts is not None:
        # Positive = home projected to win by X (nflverse convention)
        panel_spread = round(float(panel_home_pts) - float(panel_away_pts), 2)

    tags = ctx.get('cohort_tags') or []

    # 2026-08-13 · MC lens integration (5-model coverage rollout).
    # Read the Monte Carlo simulator output written by nfl_mc_simulator.py.
    # Same shape as MLB's mc_probabilities so downstream lens-count logic
    # can treat MC as the fifth NFL lens.
    mc_probs = ctx.get('mc_probabilities') or {}
    mc_p_home = mc_probs.get('mc_p_home') if isinstance(mc_probs, dict) else None
    mc_expected_margin = mc_probs.get('mc_expected_margin') if isinstance(mc_probs, dict) else None
    mc_confidence_high = mc_probs.get('mc_confidence_high') if isinstance(mc_probs, dict) else False

    # 2026-08-13 · V3 lens (situational-regression). Written by
    # nfl_v3_regression.py; represents rest/weather/division adjustments
    # to the base Matchup-EPA projection.
    v3_spread = ctx.get('v3_spread')
    v3_total = ctx.get('v3_total')

    # 2026-08-13 · V4 lens (XGBoost). Trained on 2020-2024 nflverse, inference
    # via nfl_v4_inference.py. Represents the data-driven "everything else"
    # signal — learns interactions Matchup-EPA/V3/MC don't model directly.
    # ⚠ 2026-09-27 · V4 IS NOT A LENS. Its vote is withheld here.
    #
    # v4_features_used, on every row that has one, contains ONLY:
    #   temp, week, wind, season, is_dome, away_bye, div_game, home_bye,
    #   away_rest, home_rest, is_playoff, away_short_week, home_short_week
    # There is not one team-strength feature — no EPA, no madden, no
    # power_diff, no team identity. So v4 cannot know who is playing, and
    # its output is a constant: across the 29 rows that carry a value,
    # v4_spread ranges +1.37..+1.99 (sd 0.197) and is ALWAYS positive,
    # while v3_spread on the same rows ranges -15.74..+11.43 (sd 4.795).
    # v4_confidence is 0.311 on every single row. CHI@CAR closed -21.5,
    # v3 said -15.74, v4 said +1.44.
    #
    # +1.5-always-HOME is just league-average home-field advantage, which
    # is the only signal those inputs carry. The model file itself is fine
    # (models/nfl_v4_spread.pkl); the FEATURE BUILDER never passes team
    # stats. Until that is fixed, counting v4 as an agreeing lens adds a
    # guaranteed HOME vote to every consensus — it inflates the lens count
    # without adding information, which is how a 2/5 gate silently becomes
    # a 2/4 gate and how PRIME fires on less agreement than it claims.
    #
    # WHY NEUTRALISE HERE RATHER THAN AT EACH USE. Same reason the publish
    # lock guard lives in lock_publish: there are several consumers and
    # they drift. One place to re-enable when the features land.
    #
    # NOTE this changes no live number today — v4_spread has been NULL
    # since 2026-09-21 (populated on 29 of 316 rows, 5 dates only), so
    # every count below already runs without it. This makes the accident
    # intentional and stops it silently coming back if v4 starts writing
    # again while still feature-blind.
    v4_spread = None
    v4_total = None
    v4_confidence = None

    # 1a. MC HIGH-CONF headline — fires when MC sim shows a decisive edge
    # AND at least one other lens (EPA model or Panel) agrees on direction.
    # Analog of the MLB MC HIGH-CONF chip; NFL threshold set to 70% (vs
    # MLB's 80%) because NFL has more variance per game (16 vs 162 games
    # of season signal → wider prior).
    if mc_p_home is not None and mc_confidence_high:
        mc_side = 'HOME' if mc_p_home >= 0.5 else 'AWAY'
        mc_pct = mc_p_home if mc_side == 'HOME' else (1 - mc_p_home)
        if mc_pct >= 0.70:
            # 2026-08-13: with V3 + V4 both shipping tonight, NFL's spread-
            # producing lens count is now 5 (MC + Matchup-EPA + Panel + V3 + V4).
            # Jerry LLM is a 6th synthesis lens but doesn't produce a spread
            # projection directly; not counted in agreement.
            #
            # 2026-09-27: the real count is 4. V4 is withheld above (no team
            # features — see the note at its assignment), so the denominator
            # below is 4, not 5. PRIME still requires supporting >= 4, which
            # now means ALL FOUR lenses agree. That is deliberately left
            # as-is rather than relaxed to 3: loosening a tier threshold is a
            # calibration change and needs its own before/after measurement,
            # not a quiet ride-along on a bug fix. It is also already the
            # live behaviour, because v4 has been NULL since 09-21.
            supporting = 1  # MC counts itself
            if proj_spread is not None:
                model_side = 'HOME' if float(proj_spread) > 0 else 'AWAY'
                if model_side == mc_side: supporting += 1
            if panel_spread is not None:
                panel_side = 'HOME' if panel_spread > 0 else 'AWAY'
                if panel_side == mc_side: supporting += 1
            if v3_spread is not None:
                v3_side = 'HOME' if float(v3_spread) > 0 else 'AWAY'
                if v3_side == mc_side: supporting += 1
            if v4_spread is not None:
                v4_side = 'HOME' if float(v4_spread) > 0 else 'AWAY'
                if v4_side == mc_side: supporting += 1
            # Only fire if AT LEAST ONE other lens agrees (2/5 minimum).
            # Lone-MC picks were 4-6 (40%) historical per MLB audit — same
            # caution applies here.
            if supporting >= 2:
                team = home_team if mc_side == 'HOME' else away_team
                # PRIME needs 4+ lens agreement (of 5 spread-producing lens),
                # STRONG at 2-3. Stale stats caps at STRONG regardless.
                tier = 'PRIME' if (supporting >= 4 and not stats_stale) else 'STRONG'
                return {
                    'type': 'ml',
                    'tier': tier,
                    'label': f'{team} ML',
                    'sub': f'MC HIGH-CONF: {mc_pct*100:.0f}% win prob (10k sim) · '
                           f'{supporting}/4 lens confirm · margin {mc_expected_margin:+.1f}',
                    'signal_floor': 85 if tier == 'PRIME' else 75,
                    'audit_note': 'MC HIGH-CONF chip · NFL 4-lens (V4 withheld '
                                  '2026-09-27: no team features)',
                }

        # 2026-08-13 · ANTI-CONSENSUS FADE (NFL) — analog of MLB's rule.
        # 2026-08-14 · GATED THROUGH Session C's LOG-ONLY discipline.
        # Registry mode='shadow' → runner.fire() logs but returns False
        # so the caller (this function) skips returning the primary_play,
        # letting the downstream cohort/edge branches take over.
        # After ~15 shadow fires with graded outcomes, backtest_rules.py
        # auto-promotes to active if 30d hit_rate beats baseline+3pp.
        def _side_of(spread_val: Optional[float]) -> Optional[str]:
            if spread_val is None: return None
            try: return 'H' if float(spread_val) > 0 else 'A'
            except (TypeError, ValueError): return None
        mc_side_char = 'H' if (mc_p_home or 0) >= 0.5 else 'A'
        lens_sides = {
            'mc':    mc_side_char,
            'epa':   _side_of(proj_spread),
            'panel': _side_of(panel_spread),
            'v3':    _side_of(v3_spread),
            'v4':    _side_of(v4_spread),
        }
        # Only run if ALL 5 lens produced a side.
        #
        # ⚠ 2026-09-27: this rule is therefore DORMANT, because v4 is now
        # withheld (see its assignment above) so lens_sides['v4'] is always
        # None. It was already dormant in practice — v4_spread has been NULL
        # since 09-21 — so nothing changes today.
        #
        # v4 is deliberately left IN this dict rather than dropped. Dropping
        # it would turn a 5-lens rule into a 4-lens rule, and the firing
        # condition below (most_common == 3, i.e. a 3-2 split) would then
        # mean a 3-1 split — a different, more lopsided trigger that would
        # start the rule firing again on thresholds nobody measured. Re-tune
        # it deliberately, with a before/after, when v4 gets real features.
        if all(v is not None for v in lens_sides.values()):
            from collections import Counter
            side_counts = Counter(lens_sides.values())
            # Fires only when 2-3 pattern (not 1-4 or 4-1; needs meaningful split)
            if side_counts.most_common(1)[0][1] == 3:
                minority_side = side_counts.most_common()[-1][0]
                majority_side = side_counts.most_common(1)[0][0]
                mc_in_minority = lens_sides['mc'] == minority_side
                # Pattern: MC in minority (2 lens) with 3 dissenting = fade signal
                if mc_in_minority:
                    fade_team = home_team if majority_side == 'H' else away_team
                    proposal = {
                        'type': 'ml',
                        'tier': 'LEAN',
                        'label': f'{fade_team} ML',
                        'sub': f'Anti-consensus: 3 of 5 lens on {fade_team}, MC in minority. '
                               f'Historical MLB pattern ~68-74% inverse (NFL calibration pending).',
                        'signal_floor': 62,
                        'audit_note': 'NFL anti-consensus fade · rule_registry-gated',
                    }
                    # Rule registry gate — see LOG-ONLY discipline (Session C)
                    try:
                        from rule_registry import RuleRunner
                        runner = RuleRunner('NFL_ANTI_CONSENSUS_FADE')
                        game_id = ctx.get('game_id')
                        if runner.fire(
                            sport='NFL',
                            game_date=str(ctx.get('game_date')) if ctx.get('game_date') else None,
                            game_id=game_id,
                            target_table='nfl_game_context',
                            target_id=str(game_id) if game_id else 'unknown',
                            proposed_action=f'primary_play=LEAN {fade_team} ML',
                            before_state={'primary_play': None},
                            after_state={'primary_play_type': 'ml', 'tier': 'LEAN',
                                         'label': proposal['label']},
                            context={'lens_sides': lens_sides,
                                     'majority': majority_side,
                                     'minority': minority_side},
                        ):
                            return proposal
                        # shadow mode → log logged, don't return; fall through
                    except Exception:
                        # if the registry client fails, preserve pre-Session-C
                        # behavior (return proposal) — fail-open
                        return proposal

    # 1. HEAVY HOME DOG cohort PRIME override — 63.1% audit hit rate
    if 'nfl_heavy_home_dog' in tags:
        return {
            'type': 'spread',
            'tier': 'PRIME',
            'label': f'{home_team} +{abs(float(close_spread)):.1f}',
            'sub': f'nfl_heavy_home_dog cohort — 63.1% lifetime (n=65)',
            'signal_floor': 85,
        }

    # 2. STRONG spread — big model-vs-market gap + confluence agrees
    if abs_edge >= 3.5 and abs(conf) >= 2:
        tier = 'LEAN' if stats_stale else 'STRONG'
        floor = 60 if stats_stale else 72
        sub = f'Model {proj_spread:+.1f} vs market {close_spread:+.1f} (edge {abs_edge:.1f}, conf {conf:+d})'
        # 2026-08-09 Phase 2: Panel spread confirmation
        if panel_spread is not None:
            panel_side = 'HOME' if panel_spread > 0 else 'AWAY'
            model_side = 'HOME' if proj_spread > 0 else 'AWAY'
            if panel_side == model_side:
                # Panel agrees — boost tier one notch
                if tier == 'STRONG': tier = 'PRIME'
                elif tier == 'LEAN': tier = 'STRONG'
                floor += 8
                sub += f' · Panel confirms ({panel_spread:+.1f})'
            else:
                # Panel disagrees — downgrade
                if tier == 'STRONG': tier = 'LEAN'
                floor -= 12
                sub += f' · Panel disagrees ({panel_spread:+.1f}) — downgrade'
        if stats_stale:
            sub += ' · prior-season data, LEAN cap'
        # 2026-09-10 humanize label: "GB spread cover" → "GB -3.5".
        # nflverse convention: close_spread positive = home fav, so fav line
        # from its own perspective flips sign for away.
        _side = 'HOME' if float(proj_spread) > 0 else 'AWAY'
        _fav_line = -float(close_spread) if _side == 'HOME' else float(close_spread)
        return {
            'type': 'spread',
            'tier': tier,
            'side': _side,
            'line': _fav_line,
            'label': f'{fav} {_fav_line:+g}',
            'sub': sub,
            'signal_floor': floor,
        }

    # 3. STRONG total — model disagreement ≥ 4
    if total_edge is not None and abs(total_edge) >= 4.0:
        side = 'Over' if total_edge > 0 else 'Under'
        tier = 'LEAN' if stats_stale else 'STRONG'
        floor = 58 if stats_stale else 70
        sub = f'Model projects {proj_total:.1f} vs market {close_total} ({total_edge:+.1f})'
        # Panel total confirmation
        if panel_total_edge is not None:
            panel_side = 'Over' if panel_total_edge > 0 else 'Under'
            if panel_side == side:
                if tier == 'STRONG': tier = 'PRIME'
                elif tier == 'LEAN': tier = 'STRONG'
                floor += 8
                sub += f' · Panel confirms ({panel_total:.1f})'
            else:
                if tier == 'STRONG': tier = 'LEAN'
                floor -= 12
                sub += f' · Panel disagrees ({panel_total:.1f}) — downgrade'
        if stats_stale:
            sub += ' · prior-season data, LEAN cap'
        return {
            'type': 'total',
            'tier': tier,
            'label': f'{side} {close_total}',
            'sub': sub,
            'signal_floor': floor,
        }

    # 3b. Panel-only STRONG total: if EPA-matchup edge is small but Panel
    # disagrees loudly with market (>=4 pt gap), publish Panel LEAN.
    # This surfaces games where fantasy-aggregated projections see
    # something EPA doesn't. Only when Panel confidence >=0.6 (enough
    # players contributing).
    panel_conf = ctx.get('panel_confidence') or 0
    if (panel_total_edge is not None
            and abs(panel_total_edge) >= 4.0
            and panel_conf >= 0.6
            and not stats_stale):
        side = 'Over' if panel_total_edge > 0 else 'Under'
        return {
            'type': 'total',
            'tier': 'LEAN',
            'label': f'{side} {close_total}',
            'sub': f'Panel-driven ({panel_total:.1f} vs {close_total}, conf {panel_conf:.2f}) — EPA model quiet',
            'signal_floor': 58,
        }

    # 3c. ML lane (2026-08-09 Phase 2). Emits ML when:
    #   - Model + Panel both agree on same side by >= 3-pt spread margin
    #   - Model ML side is a live dog (+100 to +200 range) OR light-fav (-140 to +100)
    #   - Skips heavy fav (worse than -200) — per feedback_heavy_fav_ml_trap_803
    home_ml = ctx.get('close_home_ml') or ctx.get('home_ml')
    away_ml = ctx.get('close_away_ml') or ctx.get('away_ml')
    model_side = None
    if proj_spread is not None:
        # nflverse convention: positive = home fav, so home wins ML if proj_spread > 0
        model_side = 'HOME' if proj_spread > 0 else 'AWAY'
    panel_side = None
    if panel_spread is not None:
        panel_side = 'HOME' if panel_spread > 0 else 'AWAY'
    if (model_side and panel_side and model_side == panel_side
            and abs(proj_spread or 0) >= 3.0
            and home_ml and away_ml and not stats_stale):
        ml_price = home_ml if model_side == 'HOME' else away_ml
        try:
            price = float(ml_price)
        except (TypeError, ValueError):
            price = None
        if price is not None and -200 <= price <= 200:
            # Fair-price zone — publish ML
            team = home_team if model_side == 'HOME' else away_team
            tier = 'LEAN'
            floor = 58
            if abs(proj_spread) >= 5.0 and abs(conf) >= 2:
                tier = 'STRONG'; floor = 68
            return {
                'type': 'ml',
                'tier': tier,
                'label': f'{team} ML ({price:+.0f})',
                'sub': f'Model spread {proj_spread:+.1f} + Panel spread {panel_spread:+.1f} both {model_side} · fair price {price:+.0f}',
                'signal_floor': floor,
            }
        elif price is not None and price < -200:
            # Heavy-fav trap zone — skip ML, no play
            pass

    # 4. LIGHT spread lean — but cap at LEAN when stale (case 2/3 already did;
    # otherwise a weaker signal could sneak into lock_of_week while the
    # stronger STRONG-tier signals got capped).
    if abs_edge >= 2.0:
        tier = 'LEAN' if stats_stale else 'LIGHT'
        # 2026-09-10 humanize label + populate side/line (see case 2 above)
        _side = 'HOME' if float(proj_spread) > 0 else 'AWAY'
        _fav_line = -float(close_spread) if _side == 'HOME' else float(close_spread)
        return {
            'type': 'spread',
            'tier': tier,
            'side': _side,
            'line': _fav_line,
            'label': f'{fav} {_fav_line:+g}',
            'sub': f'Edge {abs_edge:.1f}' + (' · prior-season data, LEAN cap' if stats_stale else ''),
            'signal_floor': 60,
        }

    return None


# ─── Odds API + row build ────────────────────────────────────────────────

def fetch_odds_events(sport_key: str = 'americanfootball_nfl') -> list:
    if not ODDS_KEY: return []
    url = (f'{ODDS_API_BASE}/{sport_key}/odds/'
           f'?apiKey={ODDS_KEY}&regions=us&markets=spreads,totals,h2h&oddsFormat=american')
    r = requests.get(url, timeout=20)
    if r.status_code != 200:
        print(f'  ⚠ Odds API {sport_key}: {r.status_code}')
        return []
    return r.json()


def _pick_book(event: dict, market_key: str) -> dict:
    for book in event.get('bookmakers', []):
        for m in book.get('markets', []):
            if m['key'] == market_key:
                return {'book': book['title'], 'outcomes': m['outcomes']}
    return {}


def _total_consensus(event: dict):
    """(line, books_at_line, books_quoting) for the Over across ALL books.

    Every book's posted total, not just the first one `_pick_book` finds.
    Fed to line_sanity.validate_total so a big move can be corroborated by
    the market instead of being judged against our own stored number.
    """
    pts = []
    for book in event.get('bookmakers', []) or []:
        for m in book.get('markets', []) or []:
            if m.get('key') != 'totals':
                continue
            for o in m.get('outcomes') or []:
                if o.get('name') == 'Over' and o.get('point') is not None:
                    pts.append(o.get('point'))
    try:
        from line_sanity import consensus_from_outcomes
        return consensus_from_outcomes(pts)
    except ImportError:
        return (None, 0, 0)


def build_row(event: dict, aliases: dict, team_stats: dict, stats_source: str = 'current',
               team_def_stats: Optional[dict] = None,
               blend_meta: Optional[dict] = None) -> Optional[dict]:
    home_raw = event.get('home_team'); away_raw = event.get('away_team')
    home = aliases.get(home_raw); away = aliases.get(away_raw)
    if not home or not away:
        return None

    commence = event.get('commence_time', '')
    try:
        dt = datetime.fromisoformat(commence.replace('Z', '+00:00'))
        # 2026-09-19 UTC-vs-ET DATE DRIFT FIX. This was dt.date() on the raw
        # UTC timestamp from the Odds API. NFL's marquee windows all cross
        # UTC midnight — TNF/SNF kick 8:15-8:20pm ET = 00:15-00:20 UTC the
        # NEXT day, and MNF likewise — so those games were filed one day
        # late, onto dates with no NFL games at all.
        #
        # Measured before the fix: nfl_game_context put SF@LA on 09-11,
        # DEN@KC on 09-15, DET@BUF on 09-18 — ESPN shows ZERO games on all
        # three. nfl_pipeline_props inherited the same drift (169 rows).
        #
        # Consequence: graders look for games on the stored date, find none,
        # and the picks never resolve. It also nearly produced four wrong
        # Voids on 2026-09-19 when a did-not-play check read "absent from
        # 09-14" as a DNP for players who had actually played 09-13.
        #
        # Same root cause as the NCAAF game_id drift (migration 20260919b).
        # Anchor to ET, matching ncaaf_odds_pull.py:121.
        game_date = (dt - timedelta(hours=4)).date().isoformat()
    except Exception:
        dt = _et_now()
        game_date = dt.date().isoformat()

    # 2026-08-09: derive NFL week from kickoff date. NFL Week 1 begins the
    # first Thursday of September. Preseason weeks 1-3 typically start
    # in mid-August. We compute both so Panel lookup works.
    def _nfl_week(kickoff_dt, season):
        # 2026-09-06 fix — hardcode Week 1 opener Thursday per season.
        # Prior logic used "first Thursday of September" which was off by
        # a week for 2026 (opener actually Sept 10, not Sept 3 first-Thu).
        # NFL schedules the season opener based on TV/venue constraints,
        # not calendar arithmetic — hardcoding matches published schedule.
        # Add new seasons as they land; unknown seasons fall back to
        # the old first-Thursday-of-September heuristic.
        from datetime import date as _date
        _WEEK1_OPENER = {
            2022: _date(2022, 9, 8),
            2023: _date(2023, 9, 7),
            2024: _date(2024, 9, 5),
            2025: _date(2025, 9, 4),
            2026: _date(2026, 9, 10),   # SF @ LA (verified via ESPN scoreboard)
        }
        wk1_start = _WEEK1_OPENER.get(season)
        if wk1_start is None:
            sept1 = _date(season, 9, 1)
            first_thu_offset = (3 - sept1.weekday()) % 7  # 3 = Thursday
            wk1_start = _date(season, 9, 1 + first_thu_offset)
        days_since_wk1 = (kickoff_dt.date() - wk1_start).days
        if days_since_wk1 < 0:
            # Preseason — approximate weeks (Aug is preseason wk 1-3)
            aug_days = (kickoff_dt.date() - _date(season, 8, 1)).days
            if aug_days < 0: return None
            return max(1, aug_days // 7 + 1)
        return max(1, min(18, days_since_wk1 // 7 + 1))

    # 2026-09-13 canonical season_week (final anchor): Sweat Shop 2026
    # season NFL Week 1 = 9/9-9/15 inclusive (Andy authority). Anchor is
    # 2026-09-09 (Tue). Prior attempts 9/4 (real-world) and 9/11 (Thu of
    # W1) both wrong. See feedback_nfl_2026_week1_anchor + migration
    # 20260913h for the definitive anchor.
    def _season_week(_dt, _season):
        from datetime import date as __date
        # 2026 anchor only for now — extend when 2027+ ship
        if _season != 2026: return None
        wk1_start = __date(2026, 9, 9)
        delta = (_dt.date() - wk1_start).days
        if delta < 0: return 0
        return delta // 7 + 1

    row = {
        'game_id': event.get('id'),
        'game_date': game_date,
        'season': dt.year,
        'season_type': 'PRE' if stats_source == 'preseason' else 'REG',
        'week': _nfl_week(dt, dt.year),
        'season_week': _season_week(dt, dt.year),
        'home_team': home,
        'away_team': away,
        'kickoff_utc': commence,
        'div_game': NFL_DIVISION.get(home) == NFL_DIVISION.get(away) and bool(NFL_DIVISION.get(home)),
    }

    # Odds API spreads (native negative-fav) → nflverse convention (positive-fav)
    sp = _pick_book(event, 'spreads')
    for o in sp.get('outcomes') or []:
        if o['name'] == home_raw:
            pt = _f(o.get('point'))
            row['close_spread'] = -pt if pt is not None else None
            # ══ 2026-12-17 · THE PRICE WAS PARSED AND THROWN AWAY ═════
            # Exactly the bug NBA fixed on 2026-10-21, never applied to
            # football: `price` sits in the same outcome dict as `point`
            # and was dropped, so every NFL spread and total ROI was
            # computed at an ASSUMED -110. Measured 2026-12-17: 314 NFL
            # context rows carry a close spread and ZERO carry its price.
            #
            # The comment that stood here said "Away spread price not in
            # nfl_game_context schema". That was true when it was written
            # and is now WRONG -- migration 20261021a added
            # close_spread_home_price / close_spread_away_price /
            # close_total_over_price / close_total_under_price to every
            # context table, and the NFL comment was never revisited.
            #
            # The PRICE does not flip with the sign. close_spread is
            # negated into the nflverse positive-favourite convention;
            # the price belongs to the TEAM, so the home outcome's price
            # is close_spread_home_price, un-negated.
            #
            # NULL when absent. A missing price must never read as -110.
            if o.get('price') is not None:
                row['close_spread_home_price'] = _i(o.get('price'))
        elif o['name'] == away_raw and o.get('price') is not None:
            row['close_spread_away_price'] = _i(o.get('price'))

    tot = _pick_book(event, 'totals')
    for o in tot.get('outcomes') or []:
        if o['name'] == 'Over':
            row['close_total'] = _f(o.get('point'))
            if o.get('price') is not None:
                row['close_total_over_price'] = _i(o.get('price'))
        elif o['name'] == 'Under' and o.get('price') is not None:
            row['close_total_under_price'] = _i(o.get('price'))

    # ══ 2026-11-05 · CARRY THE BOOK CONSENSUS TO THE SANITY GUARD ═════
    # `_pick_book` returns the FIRST book quoting the market, so close_total
    # is one book's number. That is fine as the stored line, but it leaves
    # the sanity guard below with nothing to check a big move against except
    # the value it stored last time - which is how it froze JAX@BAL at 48.5
    # through a real move to 39.5 (see line_sanity.validate_total). The
    # other books are already in hand here, so the consensus costs no query.
    row['_total_consensus'] = _total_consensus(event)

    ml = _pick_book(event, 'h2h')
    for o in ml.get('outcomes') or []:
        if o['name'] == home_raw:
            row['close_home_ml'] = _i(o.get('price'))
        elif o['name'] == away_raw:
            row['close_away_ml'] = _i(o.get('price'))

    # Mirror close → open on first pull
    # 2026-09-16: added open_home_ml / open_away_ml. Prior code only
    # mirrored spread + total, leaving ML open NULL forever. Andy
    # audit: NFL Line Movement box showed "ML (HOME) — → -218 · no
    # open" on every game. Schema columns added by 20260916e migration;
    # this ingest patch actually populates them on Wed-morning pulls
    # so the client can render open → close movement over the week.
    row.setdefault('open_spread', row.get('close_spread'))
    row.setdefault('open_total', row.get('close_total'))
    row.setdefault('open_home_ml', row.get('close_home_ml'))
    row.setdefault('open_away_ml', row.get('close_away_ml'))

    # Model
    home_stats = team_stats.get(home) or {}
    away_stats = team_stats.get(away) or {}
    # 2026-08-09 Phase 2: pull defense stats for matchup-adjusted projection
    tds = team_def_stats or {}
    home_def = tds.get(home) or {}
    away_def = tds.get(away) or {}
    proj = compute_projections(
        home_stats, away_stats,
        roof=row.get('roof'), temp=row.get('temp'), wind=row.get('wind'),
        home_def=home_def, away_def=away_def,
    )
    row.update(proj)

    # 2026-08-09 Phase 2: Panel projection (aggregate fantasy → team pts).
    # Independent of EPA model_pred — treated as second lens for confluence.
    # Silently no-ops if projections table empty / player projections not
    # yet pulled for this season+week. season+week come from the event.
    try:
        from nfl_panel_projection import compute_panel_projection
        # Derive week from kickoff_utc or fall back to row's week
        season = row.get('season')
        week = row.get('week')
        if season and week:
            panel = compute_panel_projection(
                home, away, int(season), int(week),
                season_type='reg' if row.get('season_type','REG').lower() in ('reg','regular') else 'pre',
                is_division_game=bool(row.get('div_game')),
            )
            if not panel.get('error'):
                row['panel_pred_home_pts'] = panel.get('home_pts')
                row['panel_pred_away_pts'] = panel.get('away_pts')
                row['panel_pred_total'] = panel.get('total')
                row['panel_confidence'] = panel.get('confidence')
                row['panel_source'] = 'sleeper'
                row['panel_players_used'] = (panel.get('home_players_used', 0)
                                              + panel.get('away_players_used', 0))
                row['panel_injury_outs'] = (panel.get('home_injury_outs', 0)
                                              + panel.get('away_injury_outs', 0))
    except Exception as e:
        # Never block context build on Panel failure
        print(f'  ⚠ panel projection failed for {away}@{home}: {e}')

    conf_net, breakdown = compute_confluence(
        home_stats, away_stats,
        row.get('roof'), row.get('temp'), row.get('wind'),
    )
    row['signal_confluence_net'] = conf_net
    row['signal_confluence_breakdown'] = breakdown

    # 2026-08-28: expose per-team defense stats on the row so downstream
    # signals (nfl_def_matchup_pass_top, _bottom, _rush_top, _ppg_extreme_low)
    # can read ctx.home_def_pass_ypg / ctx.away_def_rush_ypg / etc.
    # home_def / away_def already loaded above for compute_projections.
    row['home_def_ppg']              = home_def.get('def_ppg')
    row['home_def_ypg']              = home_def.get('def_ypg')
    row['home_def_pass_ypg']         = home_def.get('def_pass_ypg')
    row['home_def_rush_ypg']         = home_def.get('def_rush_ypg')
    row['home_def_pass_epa_allowed'] = home_def.get('def_pass_epa_allowed')
    row['home_def_rush_epa_allowed'] = home_def.get('def_rush_epa_allowed')
    row['away_def_ppg']              = away_def.get('def_ppg')
    row['away_def_ypg']              = away_def.get('def_ypg')
    row['away_def_pass_ypg']         = away_def.get('def_pass_ypg')
    row['away_def_rush_ypg']         = away_def.get('def_rush_ypg')
    row['away_def_pass_epa_allowed'] = away_def.get('def_pass_epa_allowed')
    row['away_def_rush_epa_allowed'] = away_def.get('def_rush_epa_allowed')

    # 2026-08-28: expose full offense + defense + discipline stats on
    # the row for the game-detail team-stats section. All derived from
    # already-populated nfl_team_stats (nflverse pull). Per-game math.
    #
    # 2026-09-09 BLEND: prior _per_game used team_stats (already regressed to
    # league mean when current sample thin) which was correct for tier gating
    # but wrong for display (users spot-check ESPN's current-only view and
    # see mismatch). Now uses _nfl_blend_pg — weighted mix per team based on
    # actual games played this season (from nfl_game_results). Wks 1-3 blend,
    # Wk 4+ pure current. Preserves the existing team_stats-based tier gates
    # by leaving row['stats_source'] as-is; only the DISPLAY fields flip
    # to blended values.
    _bm = blend_meta or {}
    _cur_off = _bm.get('_cur_off') or {}
    _pri_off = _bm.get('_pri_off') or {}
    _cur_def = _bm.get('_cur_def') or {}
    _pri_def = _bm.get('_pri_def') or {}
    _gp = _bm.get('_games_played') or {}
    _cur_season = _bm.get('_cur_season')
    _pri_season = _bm.get('_pri_season')

    def _blend_off(team: str, field: str, per_game: bool = True):
        cur_row = _cur_off.get(team) or {}
        pri_row = _pri_off.get(team) or {}
        cur_games = _gp.get(team, cur_row.get('games') or 0)
        pri_games = pri_row.get('games') or 0
        return _nfl_blend_pg(cur_row.get(field), cur_games,
                              pri_row.get(field), pri_games,
                              field=field, per_game=per_game)

    def _blend_def(team: str, field: str):
        cur_row = _cur_def.get(team) or {}
        pri_row = _pri_def.get(team) or {}
        cur_games = _gp.get(team, 0)
        pri_games = pri_row.get('games') or 0
        # Defense stats in nfl_team_defense_stats are pre-averaged per-game
        return _nfl_blend_pg(cur_row.get(field), cur_games,
                              pri_row.get(field), pri_games,
                              field=field, per_game=False)

    # Penalty tendencies
    row['home_penalties_pg']       = _blend_off(home, 'penalties')
    row['home_penalty_yds_pg']     = _blend_off(home, 'penalty_yards')
    row['away_penalties_pg']       = _blend_off(away, 'penalties')
    row['away_penalty_yds_pg']     = _blend_off(away, 'penalty_yards')
    # Offense passing volume + efficiency
    row['home_pass_yds_pg']        = _blend_off(home, 'pass_yards')
    row['home_pass_tds_pg']        = _blend_off(home, 'pass_tds')
    row['home_pass_ints_pg']       = _blend_off(home, 'pass_ints')
    row['home_pass_cpoe']          = home_stats.get('pass_cpoe')
    row['home_pass_epa_pg']        = _blend_off(home, 'pass_epa')
    row['away_pass_yds_pg']        = _blend_off(away, 'pass_yards')
    row['away_pass_tds_pg']        = _blend_off(away, 'pass_tds')
    row['away_pass_ints_pg']       = _blend_off(away, 'pass_ints')
    row['away_pass_cpoe']          = away_stats.get('pass_cpoe')
    row['away_pass_epa_pg']        = _blend_off(away, 'pass_epa')
    # Offense rushing volume + efficiency
    row['home_rush_yds_pg']        = _blend_off(home, 'rush_yards')
    row['home_rush_tds_pg']        = _blend_off(home, 'rush_tds')
    row['home_rush_epa_pg']        = _blend_off(home, 'rush_epa')
    row['home_rush_first_downs_pg'] = _blend_off(home, 'rush_first_downs')
    row['away_rush_yds_pg']        = _blend_off(away, 'rush_yards')
    row['away_rush_tds_pg']        = _blend_off(away, 'rush_tds')
    row['away_rush_epa_pg']        = _blend_off(away, 'rush_epa')
    row['away_rush_first_downs_pg'] = _blend_off(away, 'rush_first_downs')
    # Defense event counts per game (from own-team nfl_team_stats def_* fields)
    row['home_def_sacks_pg']       = _blend_off(home, 'def_sacks')
    row['home_def_ints_pg']        = _blend_off(home, 'def_ints')
    row['home_def_fumbles_pg']     = _blend_off(home, 'def_fumbles_forced')
    row['home_def_tds_pg']         = _blend_off(home, 'def_tds')
    row['away_def_sacks_pg']       = _blend_off(away, 'def_sacks')
    row['away_def_ints_pg']        = _blend_off(away, 'def_ints')
    row['away_def_fumbles_pg']     = _blend_off(away, 'def_fumbles_forced')
    row['away_def_tds_pg']         = _blend_off(away, 'def_tds')
    # QB pressure allowed (own O-line)
    row['home_sacks_suffered_pg']  = _blend_off(home, 'sacks_suffered')
    row['away_sacks_suffered_pg']  = _blend_off(away, 'sacks_suffered')

    # 2026-09-09: also re-blend the top-level defense yields that were set
    # earlier from team_def_stats.get() so display + tier gates share the
    # same blended source. Silent no-op if blend_meta missing.
    if _bm:
        for team, prefix in ((home, 'home'), (away, 'away')):
            for f in ('def_ppg', 'def_pass_ypg', 'def_rush_ypg',
                      'def_pass_epa_allowed', 'def_rush_epa_allowed'):
                blended = _blend_def(team, f)
                if blended is not None:
                    row[f'{prefix}_{f}'] = blended

    # 2026-09-09: per-team blend label + games-played counters for the app to
    # render "blended · 2 games this season + 2025 season" caption below the
    # team stats block. Same convention as ncaaf_game_context.
    if _bm and _cur_season and _pri_season:
        row['home_games_played']       = _gp.get(home, 0)
        row['away_games_played']       = _gp.get(away, 0)
        row['home_stats_blend_label']  = _nfl_blend_label(_gp.get(home, 0), _cur_season, _pri_season)
        row['away_stats_blend_label']  = _nfl_blend_label(_gp.get(away, 0), _cur_season, _pri_season)

    # 2026-08-31: Casual-friendly team-stats summary for game-card render.
    # Aggregates the flat per-game fields above into a compact JSONB with
    # league ranks — so app can render "Iowa State averages 189 rush yds/g
    # (14th)" without hitting nfl_team_stats a second time. team_stats +
    # team_def_stats already in scope; ranks computed across all teams
    # once and cached on the closure so we don't re-sort per game.
    # 2026-09-09: inject blend label + games count into the summary blob so
    # the app can read either the top-level field or via team_stats_summary.
    home_summary = _build_team_summary(home, home_stats, home_def, team_stats, tds)
    away_summary = _build_team_summary(away, away_stats, away_def, team_stats, tds)
    if _bm and _cur_season and _pri_season:
        if isinstance(home_summary, dict):
            home_summary['blend_label']    = _nfl_blend_label(_gp.get(home, 0), _cur_season, _pri_season)
            home_summary['games_current']  = _gp.get(home, 0)
        if isinstance(away_summary, dict):
            away_summary['blend_label']    = _nfl_blend_label(_gp.get(away, 0), _cur_season, _pri_season)
            away_summary['games_current']  = _gp.get(away, 0)
    row['home_team_stats_summary'] = home_summary
    row['away_team_stats_summary'] = away_summary

    # 2026-08-21: Join qb_vs_team stats from nfl_qb_vs_team backfill (1425 rows
    # 2021-2025 seasons). Powers nfl_qb_owns_defense_career + related signals.
    # Fields nullable if no career data or migration not yet applied.
    try:
        home_qb = get_qb_vs_team_stats(home, away)
        if home_qb:
            row['home_qb_id'] = home_qb.get('qb_id')
            row['home_qb_name'] = home_qb.get('qb_name')
            row['home_qb_vs_team_career_starts'] = home_qb.get('career_starts')
            row['home_qb_vs_team_career_qb_rating'] = home_qb.get('career_qb_rating')
            row['home_qb_vs_team_career_yds_per_att'] = home_qb.get('career_yds_per_att')
            row['home_qb_vs_team_career_cmp_pct'] = home_qb.get('career_cmp_pct')
            row['home_qb_vs_team_career_td_int_ratio'] = home_qb.get('career_td_int_ratio')
            row['home_qb_vs_team_recent_n_starts'] = home_qb.get('recent_n_starts')
            row['home_qb_vs_team_recent_pass_yds_avg'] = home_qb.get('recent_pass_yds_avg')
            row['home_qb_vs_team_recent_pass_td_avg'] = home_qb.get('recent_pass_td_avg')
            row['home_qb_vs_team_recent_int_avg'] = home_qb.get('recent_int_avg')
            row['home_qb_vs_team_recent_qb_rating'] = home_qb.get('recent_qb_rating')
        away_qb = get_qb_vs_team_stats(away, home)
        if away_qb:
            row['away_qb_id'] = away_qb.get('qb_id')
            row['away_qb_name'] = away_qb.get('qb_name')
            row['away_qb_vs_team_career_starts'] = away_qb.get('career_starts')
            row['away_qb_vs_team_career_qb_rating'] = away_qb.get('career_qb_rating')
            row['away_qb_vs_team_career_yds_per_att'] = away_qb.get('career_yds_per_att')
            row['away_qb_vs_team_career_cmp_pct'] = away_qb.get('career_cmp_pct')
            row['away_qb_vs_team_career_td_int_ratio'] = away_qb.get('career_td_int_ratio')
            row['away_qb_vs_team_recent_n_starts'] = away_qb.get('recent_n_starts')
            row['away_qb_vs_team_recent_pass_yds_avg'] = away_qb.get('recent_pass_yds_avg')
            row['away_qb_vs_team_recent_pass_td_avg'] = away_qb.get('recent_pass_td_avg')
            row['away_qb_vs_team_recent_int_avg'] = away_qb.get('recent_int_avg')
            row['away_qb_vs_team_recent_qb_rating'] = away_qb.get('recent_qb_rating')
        # 2026-10-12: the home/road split columns four signals read. These
        # are keyed on the QB NAME already resolved above, so they inherit
        # whatever starter the depth chart named — including a backup when
        # the starter is out, which is the correct behaviour.
        _hr = load_qb_home_road_splits(season)
        _hn, _an = row.get('home_qb_name'), row.get('away_qb_name')
        _h = _hr.get(_hn) if _hn else None
        _a = _hr.get(_an) if _an else None
        if _h:
            row['home_qb_career_home_starts'] = _h['career_home_starts']
            row['home_qb_career_h_r_delta_pp'] = _h['career_h_r_delta_pp']
            row['home_qb_recent_home_starts'] = _h['recent_home_starts']
            row['home_qb_recent_home_win_pct'] = _h['recent_home_win_pct']
        if _a:
            row['away_qb_career_road_starts'] = _a['career_road_starts']
            row['away_qb_career_h_r_delta_pp'] = _a['career_h_r_delta_pp']
    except Exception as e:
        print(f'  ⚠ QB vs team join failed for {away} @ {home}: {e}')

    row['cohort_tags'] = compute_cohort_tags(row)
    row['stats_source'] = stats_source

    # 2026-09-13 Market-anchor pass. See ncaaf_game_context.build_context_row
    # + projection_anchor.py for full contract. Anchor fires only when
    # stats_source='prior_season_regressed' (Wks 1-3), so the model gets
    # full authority back once real 2026 data is populated. Andy Wk 1
    # audit: ARI +2 vs LAC hallucination gets clamped to LAC -8ish under
    # the tiered anchor (delta ≥ 6 → w=0.75).
    try:
        from projection_anchor import anchor_projected_spread
        _raw = row.get('projected_spread')
        # 2026-09-16: pass sport='NFL' explicitly. NFL close_spread already
        # uses pos=home fav (matches projected_spread convention) so no
        # normalization happens — same result as before. Explicit for
        # future readers vs relying on the default.
        _anchored, _w, _reason = anchor_projected_spread(
            row.get('close_spread'), _raw, stats_source, sport='NFL',
        )
        row['projected_spread_raw']    = _raw
        row['spread_anchor_weight']    = _w
        row['spread_anchor_reason']    = _reason
        row['projected_spread']        = _anchored
    except Exception as _e:
        row['spread_anchor_reason']    = f'anchor_error:{type(_e).__name__}'

    score = compute_sweat_score(
        row.get('projected_spread'), row.get('close_spread'), conf_net,
        row.get('projected_total'), row.get('close_total'),
    )
    # 2026-08-14 PRESEASON DISCIPLINE: primary_play is already gated to
    # None for preseason (compute_primary_play line 446), but the sweat
    # SCORE + TIER were still being emitted using the normal formula.
    # Result: PRIME 90 badges on preseason games with no actionable play,
    # which is confusing UX. Cap preseason at LIGHT_LEAN tier + 60 score
    # to match the "read but don't act" discipline this phase requires.
    if stats_source == 'preseason':
        score = min(score, 60)
    row['sweat_score'] = score
    row['sweat_tier'] = sweat_tier(score)

    # 2026-08-16 CUTOVER: ensemble_scorer v2 authority (per-sport, NFL).
    # Same pattern as mlb_game_context — ensemble first, legacy fallback.
    ensemble_pp = None
    try:
        from ensemble_scorer import score_game as _ensemble_score
        from game_context import _compose_ensemble_sub
        from defensive_gates import apply_all_defensive_gates, reroute_ml_if_trapped
        decision = _ensemble_score('NFL', row)
        if decision is not None:
            # 2026-09-01: juice-trap ML reroute BEFORE picking top. Same
            # pattern as NCAAF (ncaaf_game_context.py). NFL Week 1 has
            # heavy chalk games (BAL -14 → ML -700+) that never should
            # ship as ML picks — swap to spread/total when either has a
            # real score. Threshold: -300 heavy_fav, +400 long_dog per
            # _JUICE_TRAP_*_BY_SPORT['NFL'].
            decision = reroute_ml_if_trapped(decision, row, sport='NFL')
            top = decision.top()
            if top.pick is not None:
                # 2026-08-31: recommended_stake for unified sizing across sports.
                # See game_context.compute_recommended_stake for rule.
                from game_context import compute_recommended_stake as _rs
                _rec_stake = _rs(top, mc_dissented=False)
                _reroute = getattr(top, '_ml_reroute', None)
                _audit = (f'ensemble_scorer v2 · NFL · {len(top.contributions)} sources · '
                          f'score={top.score:.2f} margin={top.margin:+.2f}')
                if _reroute:
                    _audit += f' · ML-reroute({_reroute["orig_market"]}→{top.market} @ {_reroute["orig_ml_price"]})'
                ensemble_pp = {
                    'type': top.market,
                    'tier': top.tier,
                    'label': top.display_label,
                    'side': top.side,
                    'line': top.line,
                    'conviction': top.conviction,
                    'score': round(top.score, 2),
                    'sub': _compose_ensemble_sub(top),
                    'recommended_stake': _rec_stake,
                    'audit_note': _audit,
                    '_engine': 'ensemble_v2',
                    '_ensemble_sources': [
                        {'signal_key': c.signal_key, 'class': c.signal_class,
                         'side': c.side, 'weight': round(c.weight, 2),
                         'n': c.n, 'contribution': round(c.contribution, 2),
                         'hit_rate': (round(c.hit_rate, 3) if c.hit_rate is not None else None),
                         'prose': c.display_prose}
                        for c in top.contributions[:8]
                    ],
                    # 2026-10-08 · PERSIST THE LOSING SIDE TOO.
                    # B66 measured the registry hit_rate at r=+0.20 against
                    # each signal's real performance (11pp mean error), so the
                    # weights are close to noise and reweighting is the obvious
                    # fix. It could not be EVALUATED: of 408 graded NCAAF picks,
                    # 0 stored contributions for more than one side, and there
                    # is no runner-up field — so "would the pick have flipped
                    # under different weights" was unanswerable. Re-running the
                    # scorer historically is not a substitute: team_stats_rolling
                    # is current-only and leaks
                    # (project_rolling_stats_leak_trap_929).
                    # top.runner_up_contributions is already computed on every
                    # decision and was thrown away. Same precedent as
                    # _ensemble_all_markets below, which exists so the
                    # "what if we'd played spread instead of ML" question stays
                    # answerable. A shadow becomes measurable once this has a
                    # few weeks of slates behind it.
                    '_ensemble_runner_up': {
                        'side': getattr(top, 'runner_up_side', None),
                        'sources': [
                            {'signal_key': c.signal_key,
                             'class': c.signal_class,
                             'side': c.side,
                             'weight': round(c.weight, 2),
                             'n': c.n,
                             'contribution': round(c.contribution, 2),
                             'hit_rate': (round(c.hit_rate, 3)
                                          if c.hit_rate is not None else None)}
                            for c in getattr(top, 'runner_up_contributions',
                                             [])[:8]
                        ],
                    },
                    '_ensemble_all_markets': {
                        'ml':    {'pick': decision.ml.pick, 'label': decision.ml.display_label,
                                  'tier': decision.ml.tier, 'conviction': decision.ml.conviction},
                        'rl':    {'pick': decision.rl.pick, 'label': decision.rl.display_label,
                                  'tier': decision.rl.tier, 'conviction': decision.rl.conviction},
                        'total': {'pick': decision.total.pick, 'label': decision.total.display_label,
                                  'tier': decision.total.tier, 'conviction': decision.total.conviction},
                    },
                }
                if _reroute:
                    ensemble_pp['_ml_reroute'] = _reroute
                # 2026-09-01: apply defensive gates (OC flip → MC dissent →
                # juice-trap demote → publish gate). Juice-trap floor is
                # -300 for NFL. Reroute already handled ML→spread swap;
                # gate catches leftover cases where reroute couldn't find
                # a clearing alt and ML still shipped.
                ensemble_pp = apply_all_defensive_gates(ensemble_pp, row, sport='NFL')
    except Exception:
        pass

    if ensemble_pp is not None:
        row['primary_play'] = ensemble_pp
    else:
        row['primary_play'] = compute_primary_play(row)
        if isinstance(row['primary_play'], dict):
            row['primary_play']['_engine'] = 'legacy_nfl_compute_primary_play'

    # 2026-09-27 · edge ceiling. Placed after BOTH branches so the legacy
    # compute_primary_play path is covered too, not just the ensemble one.
    # One definition in model_edge.py; the full reasoning is at the NHL call
    # site. The gate first shipped inside defensive_gates' LR override,
    # which reaches only lr_v1 — 56 of 319 recent picks; ensemble_v2 and
    # the legacy path made the rest with no comparison to price.
    try:
        from model_edge import apply_to_pick
        row['primary_play'] = apply_to_pick(row.get('primary_play'), row)
    except ImportError:
        pass

    # 2026-09-28 · starting-QB injury ceiling. Andy's PHI @ CHI QA: the card
    # shipped model numbers built on Caleb Williams while nfl_injuries had
    # carried 'Out (Hamstring Strain)' since the 27th. The data was right and
    # nothing read it — panel_injury_outs was 0 because it counts a team
    # aggregate that is never populated, and no consumer looked at the
    # per-player table. nfl_prop_injury_filter.py fixed exactly this for
    # PROPS on 09-10; the sides/totals path never got the same treatment.
    # Placed last so it can cap whatever the edge gate left standing.
    try:
        from nfl_qb_injury_gate import apply_to_pick as _qb_gate
        row['primary_play'] = _qb_gate(row.get('primary_play'), row, SB, H_READ)
    except ImportError:
        pass

    return row


def upsert_context(rows: list, dry_run: bool = False) -> int:
    if not rows: return 0
    if dry_run:
        for r in rows:
            pp = r.get('primary_play') or {}
            print(f"  [DRY] {r['game_id'][:12]}... {r['away_team']} @ {r['home_team']}  "
                  f"sp={r.get('close_spread'):+.1f} proj={r.get('projected_spread'):+.1f}  "
                  f"conf={r.get('signal_confluence_net'):+d}  ss={r['sweat_score']} {r['sweat_tier']}"
                  + (f"  → {pp.get('tier')} {pp.get('label')}" if pp else ''))
        return len(rows)

    # 2026-09-16: preserve existing OPEN values so subsequent daily pulls
    # don't overwrite the true week-open. build_row mirrors close→open
    # on first pull (row is freshly assembled from live event data each
    # run), which would replace the real week-open with today's close on
    # every re-run. Fetch existing open_* per game_id and prefer that
    # over the newly-mirrored value. Applies to spread/total/ML opens.
    gids = [r['game_id'] for r in rows if r.get('game_id')]
    existing_opens = {}
    if gids:
        try:
            ids_csv = ','.join(f'"{g}"' for g in gids)
            _r = requests.get(
                f'{SB}/rest/v1/nfl_game_context',
                params={'game_id': f'in.({ids_csv})',
                        'select': 'game_id,open_spread,open_total,open_home_ml,'
                                  'open_away_ml,close_total,primary_play,'
                                  'kickoff_utc,close_spread,close_home_ml,'
                                  'close_away_ml,close_spread_home_price,'
                                  'close_spread_away_price,'
                                  'close_total_over_price,'
                                  'close_total_under_price'},
                headers=H_READ, timeout=15)
            if _r.status_code == 200:
                for existing in _r.json():
                    existing_opens[existing['game_id']] = existing
        except Exception as _e:
            print(f'  ⚠ open-preserve lookup failed ({_e}) — proceeding with fresh mirror')

    # ══ 2026-12-17 · A STARTED GAME HAS NO CLOSING LINE ═══════════════
    #
    # `is_pregame()` was written 2026-09-21 for exactly this hazard and
    # its docstring says it outright: "a live line would be written
    # straight into close_spread / close_total, which is the number
    # grading compares against - so we would silently corrupt the closing
    # line". Four PULLERS call it (nfl_odds_pull, ncaaf_odds_pull,
    # ncaab_odds_pull, odds_pull_core). The three CONTEXT BUILDERS that
    # write the same columns - this file, nba_game_context,
    # nhl_game_context - never did. The guard was put on one of the two
    # doors.
    #
    # It bit on 2026-12-17: the slate filter above deliberately keeps
    # games that kicked off up to 6 HOURS ago (`_now_utc - 6h <= _ko`),
    # so a build run at 04:09Z picked up SF @ LAC (kickoff 01:16Z) and
    # wrote its IN-GAME line over the close: spread -9.5 -> -23.5 at
    # +324/-478, total 50.5 -> 38.5 at +168/-226. The last pre-kickoff
    # capture in line_history (00:56Z, 20 min out) had spread -9.5 -110
    # and total 50.5 -109 on 4-6 books.
    #
    # Dropping started games from the slate would be the wrong fix - the
    # -6h window is there so an in-progress game keeps its enrichment
    # refreshed. Only the MARKET columns must freeze. So: for a started
    # game, every close_* value is replaced by whatever is already
    # stored, which is by construction the last pre-kickoff pull.
    #
    # The key is kept and set to the stored value rather than popped,
    # even when that value is None: PostgREST batches a single INSERT
    # from these dicts, so a row missing a key its siblings have is a
    # schema mismatch for the whole batch. Writing None where None is
    # already stored is a no-op; popping could 400 the slate.
    _CLOSE_COLS = ('close_spread', 'close_total', 'close_home_ml',
                   'close_away_ml', 'close_spread_home_price',
                   'close_spread_away_price', 'close_total_over_price',
                   'close_total_under_price')
    try:
        from odds_pull_core import is_pregame
        _frozen = 0
        for _rk in rows:
            if is_pregame({'commence_time': _rk.get('kickoff_utc')}):
                continue
            _stored = existing_opens.get(_rk.get('game_id'))
            if _stored is None:
                # Never seen before AND already started: there is no close
                # to preserve and the live line must not become one.
                for _c in _CLOSE_COLS:
                    if _c in _rk:
                        _rk[_c] = None
            else:
                for _c in _CLOSE_COLS:
                    if _c in _rk:
                        _rk[_c] = _stored.get(_c)
            _frozen += 1
            print(f"  🔒 {_rk.get('away_team')}@{_rk.get('home_team')} has "
                  f"started — close_* frozen at the last pre-kickoff pull")
        if _frozen:
            print(f'  🔒 froze market columns on {_frozen} started game(s)')
    except ImportError:
        print('  ⚠ is_pregame unavailable — close_* NOT guarded this run')

    # ══ 2026-09-27 · REFUSE A TOTAL THAT CANNOT BE REAL ══
    #
    # Andy, on BAL @ DAL: "Total moved 51.5 -> 62.5. An 11-point move in an
    # NFL total is almost certainly a bad feed, such as an alt line or the
    # wrong game. The UNDER call and the 'lenses split 10.9 pts' note both
    # inherit that error."
    #
    # And it did more than mislabel the line. Every lens on that game sat
    # at 48-57, so the card computed midpoint 57.0 against 62.5 and printed
    # UNDER; against the real opening 51.5 the same midpoint says OVER. The
    # bad feed inverted the call.
    #
    # Thresholds and the reasoning behind them live in line_sanity.py —
    # briefly: NFL totals move a median of 0.0 and a p95 of 3.0 points
    # across this season's 316 rows, so a >6 point jump is not a market
    # move. The previous good value is kept rather than blanking the
    # column, because a missing total hides the market from every lens
    # while a stale one is wrong by the real drift, which is ~0.
    #
    # Not a one-off: the same window holds JAX@DEN 45.5->35.5,
    # GB@NYJ 44.5->37.5, TEN@NYG 44.5->37.5, CLE@TB 41.5->48.5.
    try:
        from line_sanity import validate_total
        for _r2 in rows:
            _prior = (existing_opens.get(_r2.get('game_id')) or {}).get('close_total')
            _cons = _r2.pop('_total_consensus', None)
            _kept, _why = validate_total('NFL', _r2.get('close_total'), _prior,
                                         consensus=_cons)
            if _why:
                # The reason is printed whether the move was kept or
                # overruled - an ACCEPTED 9-point move is exactly as worth
                # seeing in the log as a refused one.
                print(f"  ⚠ close_total {_r2.get('away_team')}@"
                      f"{_r2.get('home_team')}: {_why}")
                _r2['close_total'] = _kept
    except ImportError:
        pass        # validator absent — ingest unchanged rather than blocked
    finally:
        # Never let the private key reach the upsert: an unknown column is
        # a PostgREST 400 for the whole batch.
        for _r3 in rows:
            _r3.pop('_total_consensus', None)

    # ── 2026-09-19 THURSDAY PICK LOCK ───────────────────────────────────
    # Andy: "we lock it Thursday and no changes unless something
    # significant happens."
    #
    # That lock already existed in two places — generate_nfl_game_reads
    # (nfl_week_write_locked) freezes the WRITE-UP Thu 8am ET through Mon
    # night, and recompute_nfl_primary_play honours the same gate. But
    # THIS builder rebuilds primary_play from scratch on every Odds-API
    # pull and upserts it unconditionally, so the pick kept moving under
    # a frozen write-up.
    #
    # That is the mechanism behind the 2026-09-20 contradictions Andy
    # spotted: reads generated Wed 09-17 argued "Chicago -4.5 holds
    # value" and "Cincinnati +2.5" while the cards by Sunday read
    # MIN +4.5 and HOU ML. The prose was not wrong when written — the
    # pick changed afterwards.
    #
    # Same fix shape as the MLB noon lock: preserve the published pick,
    # let everything else in the row refresh (lines, weather, injuries).
    # A game with no pick yet is still writable — a gap is not a change.
    _locked = False
    try:
        from generate_nfl_game_reads import nfl_week_write_locked
        _locked = nfl_week_write_locked()
    except Exception as _e:
        print(f'  ⚠ NFL week-lock check failed ({_e}) — picks writable')
    if _locked:
        print('  🔒 NFL WEEK LOCKED (post Thu 8am ET) — published picks '
              'preserved; NFL_UNLOCK_WEEK=1 to override')

    _kept = 0
    for row in rows:
        prev = existing_opens.get(row.get('game_id'))
        if not prev: continue
        for open_key in ('open_spread', 'open_total', 'open_home_ml', 'open_away_ml'):
            if prev.get(open_key) is not None:
                row[open_key] = prev[open_key]
        # ══ RE-READ AT WRITE TIME, AND HONOUR RECORDED DECISIONS ══════
        # 2026-10-24. Two defects lived in the one line this replaces.
        #
        # 1. THE RACE. `prev` comes from a snapshot taken at the START of the
        #    run. The builder then works for minutes and writes that stale
        #    copy back, so anything written to primary_play DURING the run is
        #    silently reverted. Four NCAAF flips and both NFL flips were lost
        #    this way on 10-24, twice -- the second time within an hour of
        #    being restored, with receipts already published on the flipped
        #    side. Same shape as the read-then-write race in
        #    jerry_reads_dual_write.
        #
        # 2. IT ONLY FIRED WHEN LOCKED. Outside the Thu-Mon window the fresh
        #    pick overwrote everything, including a hand-set override and a
        #    recorded flip. manual_pick_override.preserve() exists exactly
        #    for that and was never wired into this writer -- it covers
        #    recompute_*_primary_play, which this builder does not go
        #    through.
        _fresh_prev = _reread_primary_play(row.get('game_id')) or prev
        if _locked and _fresh_prev.get('primary_play'):
            row['primary_play'] = _fresh_prev['primary_play']
            _kept += 1
        else:
            try:
                from manual_pick_override import preserve as _mp_preserve
                row['primary_play'], _note = _mp_preserve(
                    _fresh_prev.get('primary_play') or {},
                    row.get('primary_play'))
                if _note:
                    print(f"     {row.get('game_id')}: {_note}")
            except Exception as _pe:                       # noqa: BLE001
                print(f'     ! override-preserve skipped ({_pe})')
    if _kept:
        print(f'     kept {_kept} locked pick(s) from the Thursday slate')

    # ── 2026-09-28 · THE LOCK'S OWN EXCEPTION, FINALLY IMPLEMENTED ──────
    # Andy's rule above is "no changes unless something significant
    # happens." A starting quarterback ruled out is the canonical
    # significant thing, and the block above says it lets "injuries"
    # refresh — but it restores primary_play wholesale, so an injury could
    # never reach the pick.
    #
    # THIS IS THE ACTUAL ROOT CAUSE of Andy's PHI @ CHI complaint. The gate
    # wired into build_row fired correctly and was then thrown away here:
    # the pick was locked Thursday 8am ET, Williams was ruled out on the
    # 27th, and the lock faithfully restored the Williams-era pick. Verified
    # by read-back — 0 of 17 rows carried the gate's stamp, and PHI @ CHI
    # still read 'Over 41.5' at conviction 79. Injury news breaks Friday
    # through Sunday, which is precisely the window the lock covers, so
    # without this the gate would never fire on a game that mattered.
    #
    # WHAT IT MAY AND MAY NOT TOUCH. The published play is a receipt, so
    # side, label and market are left exactly as published — the gate only
    # caps tier and conviction and attaches the disclosure. So the receipt
    # still grades against what we actually said, while the card stops
    # presenting it with confidence it no longer deserves. Disclosure, not
    # revision.
    try:
        from nfl_qb_injury_gate import apply_to_pick as _qb_gate
        _qbn = 0
        for row in rows:
            pp = row.get('primary_play')
            if not isinstance(pp, dict):
                continue
            before = (pp.get('tier'), pp.get('conviction'))
            _qb_gate(pp, row, SB, H_READ)
            if pp.get('_qb_injury'):
                _qbn += 1
                inj = pp['_qb_injury']
                after = (pp.get('tier'), pp.get('conviction'))
                chg = f'{before[0]}/{before[1]} -> {after[0]}/{after[1]}' \
                    if before != after else 'no cap needed'
                print(f"  🏈 QB OUT · {row['away_team']}@{row['home_team']}: "
                      f"{inj['team']} {inj['qb']} {inj['status']} — {chg}")
        if _qbn:
            print(f'     {_qbn} game(s) flagged for starting-QB availability')
    except ImportError:
        pass

    # 2026-08-28: normalize batch keys — PostgREST returns
    # PGRST102 "All object keys must match" when different rows in
    # the same batch have different key sets. This happens naturally
    # here: preseason rows have some enrichment fields regular-season
    # rows don't (or vice versa depending on ESPN/pull availability).
    # Union keys, fill missing with None.
    all_keys = set()
    for row in rows: all_keys.update(row.keys())
    for row in rows:
        for k in all_keys:
            if k not in row: row[k] = None

    # ══ 2026-10-07 · updated_at WAS NEVER WRITTEN, SO IT MEANT INSERT ══
    # Nothing in this file ever set it, so the column held the time the row
    # was first created and freshness was unknowable. Chasing a suspected
    # stale-features bug on 10-06 I read it as a staleness signal and raised a
    # false CRITICAL on nine games that were fine: rows stamped 2026-07-22
    # carried penalty figures matching nfl_team_stats exactly, because the
    # CONTENT had been refreshed and only the timestamp had not.
    #
    # The other candidates are no better: computed_at is also insert-time,
    # team_tendencies_updated_at is NULL on every row (written once by an old
    # backfill), and team_form_enriched_at covers a different enrichment block
    # so it reads fresh on rows whose features are months old.
    #
    # With this set, "when were these features computed" becomes a lookup
    # instead of forensics, and watchdogs.check_context_features_preseason can
    # test a timestamp rather than reverse-engineering freshness from values.
    _now_iso = datetime.now(timezone.utc).isoformat()
    for row in rows:
        row['updated_at'] = _now_iso
        # ══ 2026-10-12 · updated_at BECAME "LAST TOUCHED BY ANYBODY" ══
        # The note above set updated_at here so freshness would be a
        # lookup. It stopped working because six other writers also stamp
        # this row — recompute_nfl_primary_play has stamped updated_at
        # since 2026-09-30 to mean "pick recomputed", plus the MC, LR, v3,
        # v4 and QB refreshers. Each is defensible alone; together they
        # make the column mean nothing, which is how rows stamped
        # 2026-10-07 and 2026-10-08 still carried July team stats (B79,
        # 364 of 388 team-slots on last season's numbers).
        #
        # features_computed_at is written ONLY here, by the full
        # enrichment, on every row it recomputes. A narrow PATCHer must
        # never set it or it degrades into updated_at again.
        row['features_computed_at'] = _now_iso

    r = requests.post(
        f'{SB}/rest/v1/nfl_game_context?on_conflict=game_id',
        headers=H_WRITE, json=rows, timeout=30,
    )
    # 2026-09-03 PGRST204 STRIP-RETRY: mirrors game_context.py MLB
    # pattern. If DB schema is missing a column we're writing (e.g.
    # away_def_fumbles_pg discovered 9/3 blocking ALL NFL writes),
    # parse the error, strip the column, retry. Loop up to 8x so a
    # migration lag doesn't kill the whole pipeline. Prior behavior:
    # single missing column silently zeroed the entire NFL context
    # slate, LR override never fired, users saw stale Week 1 picks.
    if r.status_code == 400:
        import re as _re
        stripped = []
        # 2026-09-03 raised from 8 → 60. Initial 8 was mirrored from
        # game_context.py MLB pattern but NFL has 44 missing columns
        # (schema catchup migration 20260903a pending user apply). 8
        # iterations left 36 columns still blocking. 60 gives headroom.
        for _attempt in range(60):
            try:
                err = r.json(); msg = err.get('message', '') if isinstance(err, dict) else ''
            except (ValueError, AttributeError):
                msg = r.text
            m = _re.search(r"'([a-z_0-9]+)'", msg)
            if not m or r.status_code != 400: break
            col = m.group(1)
            if not any(col in row for row in rows): break
            for row in rows:
                row.pop(col, None)
            stripped.append(col)
            r = requests.post(
                f'{SB}/rest/v1/nfl_game_context?on_conflict=game_id',
                headers=H_WRITE, json=rows, timeout=30,
            )
            if r.status_code in (200, 201, 204): break
        if stripped and r.status_code in (200, 201, 204):
            print(f"  ⚠ nfl_game_context: stripped missing cols ({', '.join(stripped[:5])}) — schema lag, apply pending migrations")
    if r.status_code not in (200, 201, 204):
        print(f'  ⚠ upsert failed {r.status_code}: {r.text[:200]}')
        return 0
    # 2026-08-23 Wave 1b (multi-sport): snapshot primary_play per successful
    # publish. Prior state: only MLB snapshotted (see mlb_pipeline/snapshot_
    # writer.py). NFL/NCAAF/NCAAB/NBA silently never populated the append-
    # only audit trail — as their seasons open, users would get zero snapshot
    # history for signal-impact audits. Best-effort — never blocks the upsert.
    try:
        from snapshot_writer import write_primary_play_snapshot
        for row in rows:
            write_primary_play_snapshot(SB, H_WRITE, 'NFL', row)
    except Exception:
        pass
    return len(rows)


def _enrich_nfl_qb_home_away_splits(rows: list) -> None:
    """Attach per-QB career + recent home/road splits to ctx.

    2026-09-11: reads from nfl_qb_home_away_splits (materialized weekly by
    compute_nfl_qb_home_away_splits.py) and joins on home_qb_id +
    away_qb_id. Feeds new signal_sources that fire on extreme deltas
    (Tua +34pp home-vs-road; Bo Nix +27pp; Josh Allen +21pp; Davis Mills
    inverse -20pp). No-ops safely if the table doesn't exist yet
    (pre-migration installs) — try/except swallows the 404.
    """
    qb_ids: set = set()
    for r in rows:
        for k in ('home_qb_id', 'away_qb_id'):
            v = r.get(k)
            if v: qb_ids.add(v)
    if not qb_ids:
        return
    try:
        r = requests.get(
            f'{SB}/rest/v1/nfl_qb_home_away_splits',
            # Same undefined-name bug as the rest-days lookback: SB_READ
            # does not exist in this module. This enrichment has also never
            # run. It is superseded in practice by
            # load_qb_home_road_splits(), which derives the same splits from
            # nfl_game_results and does work — and nfl_qb_home_away_splits
            # holds 0 rows — but a call that always raises should not look
            # like a call that found nothing.
            headers=H_READ,
            params={
                'qb_id': f'in.({",".join(qb_ids)})',
                'select': 'qb_id,home_starts,home_wins,road_starts,road_wins,'
                          'home_win_pct,road_win_pct,career_h_r_delta_pp,'
                          'recent_home_starts,recent_home_wins,'
                          'recent_road_starts,recent_road_wins,'
                          'recent_home_win_pct,recent_road_win_pct,'
                          'recent_h_r_delta_pp',
            },
            timeout=15,
        )
        if r.status_code != 200:
            return  # table missing or query failed — silent no-op
        by_qb = {row['qb_id']: row for row in (r.json() or [])}
    except Exception:
        return

    for r in rows:
        hqb = r.get('home_qb_id')
        aqb = r.get('away_qb_id')
        if hqb and hqb in by_qb:
            s = by_qb[hqb]
            r['home_qb_career_home_starts']    = s.get('home_starts')
            r['home_qb_career_home_win_pct']   = s.get('home_win_pct')
            r['home_qb_career_road_starts']    = s.get('road_starts')
            r['home_qb_career_road_win_pct']   = s.get('road_win_pct')
            r['home_qb_career_h_r_delta_pp']   = s.get('career_h_r_delta_pp')
            r['home_qb_recent_home_starts']    = s.get('recent_home_starts')
            r['home_qb_recent_home_win_pct']   = s.get('recent_home_win_pct')
            r['home_qb_recent_h_r_delta_pp']   = s.get('recent_h_r_delta_pp')
        if aqb and aqb in by_qb:
            s = by_qb[aqb]
            r['away_qb_career_home_starts']    = s.get('home_starts')
            r['away_qb_career_home_win_pct']   = s.get('home_win_pct')
            r['away_qb_career_road_starts']    = s.get('road_starts')
            r['away_qb_career_road_win_pct']   = s.get('road_win_pct')
            r['away_qb_career_h_r_delta_pp']   = s.get('career_h_r_delta_pp')
            r['away_qb_recent_road_starts']    = s.get('recent_road_starts')
            r['away_qb_recent_road_win_pct']   = s.get('recent_road_win_pct')
            r['away_qb_recent_h_r_delta_pp']   = s.get('recent_h_r_delta_pp')


def _enrich_nfl_rest_days(rows: list) -> None:
    """Populate ctx.home_rest / ctx.away_rest per game (days since last game).
    2026-08-22: closes 5 dead signals (nfl_rest_advantage_home, _away,
    nfl_home_rest_edge_2plus, _away, nfl_short_week_thursday_fade).
    Also sets ctx.dome / ctx.roof from event weather field (finding #18)."""
    from datetime import date, timedelta
    # Build team -> [game_date] map from THIS slate's rows + a lookback query
    # against nfl_game_results for prior weeks (last 30 days).
    team_dates: dict = {}
    for r in rows:
        d = r.get('game_date')
        if isinstance(d, str):
            try: d = date.fromisoformat(d)
            except ValueError: d = None
        if not d: continue
        for team in (r.get('home_team'), r.get('away_team')):
            if team:
                team_dates.setdefault(team, set()).add(d)

    # Pull last 30 days of NFL results for prior-game dates
    try:
        earliest = min((min(v) for v in team_dates.values() if v), default=None)
        if earliest:
            lookback = (earliest - timedelta(days=30)).isoformat()
            # ══ 2026-10-12 · THIS LINE NEVER RAN ══
            # It read SB_READ, which does not exist in this module (the
            # header dict is H_READ). Every call raised NameError straight
            # into the bare `except Exception: pass` below, so the lookback
            # never happened, team_dates held only THIS slate's dates, and
            # every `prior` list came back empty — home_rest/away_rest None
            # on every row, on every run, since 2026-08-22.
            #
            # The five signals this function's docstring claims to close
            # (nfl_rest_advantage_home/_away, nfl_home_rest_edge_2plus,
            # nfl_away_rest_edge_2plus, nfl_short_week_thursday_fade) have
            # therefore never had data. The 180 rows that DO carry home_rest
            # were written by the one-off backfill_nfl_result_weather.py,
            # which is not in any workflow — so the column looked 92.8%
            # healthy while the code that maintains it was inert.
            r = requests.get(f'{SB}/rest/v1/nfl_game_results', headers=H_READ,
                             params={'game_date': f'gte.{lookback}',
                                     'select': 'game_date,home_team,away_team',
                                     # No limit here meant PostgREST's default
                                     # cap silently truncated the lookback.
                                     'limit': '5000'}, timeout=30)
            if r.status_code == 200:
                for h in r.json() or []:
                    d = h.get('game_date')
                    if isinstance(d, str):
                        try: d = date.fromisoformat(d)
                        except ValueError: continue
                    for team in (h.get('home_team'), h.get('away_team')):
                        if team:
                            team_dates.setdefault(team, set()).add(d)
    except Exception as _e:                                    # noqa: BLE001
        # Non-fatal, but NOT silent. A bare `pass` here is what hid the
        # SB_READ NameError above for seven weeks: the enrichment reported
        # success, wrote None, and five signals sat enabled with no data.
        print(f'  ⚠ rest-days lookback failed ({type(_e).__name__}: {_e}) — '
              f'rest will be None on this slate')

    for r in rows:
        d = r.get('game_date')
        if isinstance(d, str):
            try: d = date.fromisoformat(d)
            except ValueError: continue
        for prefix, team in (('home', r.get('home_team')),
                              ('away', r.get('away_team'))):
            if not team or not d: continue
            prior = sorted(x for x in team_dates.get(team, set()) if x < d)
            r[f'{prefix}_rest'] = (d - prior[-1]).days if prior else None
        # ctx.roof / ctx.dome — signal #18 reads ctx.roof; keep both
        # populated so old + new signals work.
        if r.get('dome') is True:
            r['roof'] = 'dome'


def run(dry_run: bool = False) -> None:
    print(f'=== NFL game context · {_et_now().date()} ===')
    if not ODDS_KEY:
        print('  ✗ ODDS_API_KEY missing — abort')
        return

    aliases = load_alias_map()
    if not aliases:
        print('  ✗ nfl_team_aliases empty — run nfl_seed_aliases.py')
        return

    season = _et_now().year if _et_now().month >= 9 else _et_now().year - 1
    team_stats, stats_source = load_team_stats_with_fallback(season)
    if stats_source == 'prior_season_regressed':
        print(f'  ⚠ current season {season} thin — falling back to {season-1} regressed to mean (LEAN cap on non-cohort plays)')
    elif stats_source == 'none':
        print(f'  ⚠ neither {season} nor {season-1} has usable team stats — cohort/market signal only')
    print(f'  aliases={len(aliases)}  team_stats={len(team_stats)} teams  source={stats_source}')

    # 2026-08-09 Phase 2: also load defensive stats for matchup adjustment.
    team_def_stats = load_team_def_stats(season)
    print(f'  team_def_stats={len(team_def_stats)} teams')

    # 2026-09-09 BLEND SUPPORT: load raw current + prior season stats and
    # per-team games-played count so build_row can compute weighted per-game
    # blend Wks 1-3 (100% current Wk 4+). Passed via team_stats.__meta__ to
    # avoid a signature churn.
    prior_off  = load_team_stats(season - 1)
    prior_def  = load_team_def_stats(season - 1)
    current_off = load_team_stats(season)
    current_def_raw = {}
    _r = requests.get(f'{SB}/rest/v1/nfl_team_defense_stats?season=eq.{season}&season_type=eq.REG&select=*',
                      headers=H_READ, timeout=15)
    if _r.status_code == 200:
        current_def_raw = {x['team']: x for x in (_r.json() or [])}
    games_played = load_team_games_played(season)
    _blend_meta = {
        '_cur_off': current_off, '_pri_off': prior_off,
        '_cur_def': current_def_raw, '_pri_def': prior_def,
        '_games_played': games_played,
        '_cur_season': season, '_pri_season': season - 1,
    }
    print(f'  blend meta: {len(current_off)}/{len(prior_off)} off, '
          f'{len(current_def_raw)}/{len(prior_def)} def, '
          f'{len(games_played)} teams with games this season')

    events = []
    for sk in ('americanfootball_nfl', 'americanfootball_nfl_preseason'):
        e = fetch_odds_events(sk)
        # Tag each event with its phase so build_row can flag preseason.
        # Preseason gets stats_source='preseason' — no primary_play emitted
        # (starters play limited series; picks are noise).
        phase = 'preseason' if 'preseason' in sk else 'regular'
        for ev in e:
            ev['_sweat_phase'] = phase
        events.extend(e)
    print(f'  Odds API events: {len(events)}')

    # 2026-09-13 UPCOMING-WINDOW FILTER. Prior to this the run iterated
    # every event returned by the Odds API — which included the ENTIRE
    # season (~272 regular + preseason events). Each build_row call fires
    # a per-game Panel Sleeper API request and other per-game work, so at
    # 1-2s per event the whole regen took 10-15 min and often hung /
    # timed out silently under `python | head` pipes. Filter to just the
    # next ~8 days (this-week + Thu/Mon of next week) — matches NCAAF
    # load_upcoming pattern. Andy audit 9/12: NFL ctx rows last updated
    # 8/29 because the run wasn't finishing.
    _now_utc = datetime.now(timezone.utc)
    _window_end = _now_utc + timedelta(days=8)
    _pre_filter = len(events)
    def _parse_ko(s):
        try: return datetime.fromisoformat(str(s).replace('Z', '+00:00'))
        except (ValueError, TypeError): return None
    events = [
        ev for ev in events
        if (_ko := _parse_ko(ev.get('commence_time'))) is not None
           and _now_utc - timedelta(hours=6) <= _ko <= _window_end
    ]
    print(f'  filtered to {len(events)} upcoming events '
          f'(dropped {_pre_filter - len(events)} outside 8d window)')

    rows = []
    skipped = 0
    for e in events:
        row_source = 'preseason' if e.get('_sweat_phase') == 'preseason' else stats_source
        r = build_row(e, aliases, team_stats, stats_source=row_source,
                      team_def_stats=team_def_stats, blend_meta=_blend_meta)
        if r is None:
            skipped += 1
            continue
        rows.append(r)
    if skipped:
        print(f'  ⚠ skipped {skipped} events with unmapped teams')

    # 2026-08-22 REST-DAYS ENRICHMENT (silent-bug audit finding #17):
    # 5 signals were reading ctx.home_rest / ctx.away_rest / ctx.roof / etc.
    # that nfl_game_context never wrote. Adds home_rest / away_rest computed
    # from prior game_date per team + roof/dome tag (mirror of nhl pattern
    # in nhl_game_context.py:242-262). Non-fatal — historical query miss
    # leaves rest_days = None (existing behavior).
    try:
        _enrich_nfl_rest_days(rows)
    except Exception as _e:
        print(f'  ⚠ rest-days enrichment failed (non-fatal): {_e}')

    # 2026-09-11 QB HOME/AWAY SPLITS ENRICHMENT.
    # Attaches per-QB career + recent home/road W-L splits to ctx so
    # nfl_qb_home_dominant / nfl_away_qb_road_struggles signals have
    # data to fire on. No-ops if nfl_qb_home_away_splits table hasn't
    # been migrated yet.
    try:
        _enrich_nfl_qb_home_away_splits(rows)
    except Exception as _e:
        print(f'  ⚠ QB home/away splits enrichment failed (non-fatal): {_e}')

    written = upsert_context(rows, dry_run=dry_run)
    prefix = '[DRY] ' if dry_run else '✓ '
    print(f'\n{prefix}wrote {written} rows to nfl_game_context')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    run(dry_run=args.dry_run)


if __name__ == '__main__':
    # 2026-08-22: season gate. Matches the same gate on generate_nfl_game_reads.py
    # (ee4b69e2). Was previously only guarded there but the context builder
    # was still running year-round — 9 rows from prior preseason runs sitting
    # in nfl_game_context confirm the drift. Off-season top-exit avoids Odds
    # API calls + player/stats pulls that produce zero-value rows.
    try:
        from season_gate import season_gate_or_exit
        season_gate_or_exit('NFL')
    except ImportError:
        pass
    main()
