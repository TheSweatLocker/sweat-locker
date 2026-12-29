"""
NFL game reads — server-side Jerry. Lighter struct than MLB/NBA because
NFL Phase 2 (per-game picks pipeline) hasn't shipped yet — driven by Odds API
markets + `nfl_team_stats` season-long EPA/efficiency only. Will get richer
when Phase 2 lands (just extend build_struct).

For each NFL game in the next 8 days, assembles market context (spread, total,
ML) and per-team EPA/efficiency, feeds it to Claude with the NFL prompt
template, writes {narrative, struct} to jerry_cache keyed
game_read_<odds-api-id>_<ET date>, sport='nfl'.

Usage: python generate_nfl_game_reads.py [--force] [--limit N] [--force-offseason]

Season gate (2026-08-22): exits 0 immediately if NFL is off-season (March-
August) unless --force-offseason is passed. Removes the every-cron waste
where this script fetched preseason odds + iterated preseason games only
to skip them via panel_pred null checks downstream.
"""
import os
import sys
import json
from datetime import datetime, timedelta, timezone

import requests
import matchup_story
from anthropic_guard import call as _guarded_call  # noqa: F401
from dotenv import load_dotenv
from flip_markers import flip_record, was_flipped
from sweat_dates import et_shift   # DST-correct ET offset (never hardcode -4)

load_dotenv()

# Season gate — must come before any imports/setup that hit APIs.
try:
    from season_gate import season_gate_or_exit
    season_gate_or_exit('NFL')
except ImportError:
    pass  # helper is new — if missing, fall through to legacy behavior
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
ODDS_API_KEY = os.environ.get("ODDS_API_KEY")

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

SB_READ = {"apikey": SUPABASE_KEY, "Authorization": f"Bearer {SUPABASE_KEY}"}
SB_WRITE = {**SB_READ, "Content-Type": "application/json", "Prefer": "resolution=merge-duplicates,return=minimal"}
MODEL = "claude-haiku-4-5-20251001"


def today_et():
    return (datetime.now(timezone.utc) - et_shift()).strftime("%Y-%m-%d")


def _et_date_from_utc(ts) -> str | None:
    """UTC timestamp -> the ET calendar date the game is played on.

    Uses the same fixed -4 offset the rest of this file already uses for
    today_et(). That is EDT, correct through early November; a real
    timezone would be better but introducing a second convention here is
    how the duplicate arose in the first place. One offset, used
    everywhere, beats two that are individually more correct.
    """
    if not ts:
        return None
    try:
        return (datetime.fromisoformat(str(ts).replace('Z', '+00:00'))
                .astimezone(timezone.utc) - et_shift()).strftime('%Y-%m-%d')
    except (TypeError, ValueError):
        # Malformed timestamp — fall back to the raw date slice rather
        # than writing nothing, but say so.
        print(f'  ⚠ could not parse commence_time {ts!r} — using UTC date')
        return str(ts)[:10] or None


def ncaaf_week_write_locked():
    """NCAAF equivalent of nfl_week_write_locked.

    Andy 2026-09-19: "lock college as well before the weekend."

    College plays Thu/Fri/Sat with the bulk on Saturday, so the week is
    frozen from Thu 8am ET through Sunday night — the same shape as the
    NFL rule, one day shorter on the back end because there is no Monday
    college slate. Mon/Tue/Wed write freely, preparing the next week.

    Override: NCAAF_UNLOCK_WEEK=1 (distinct env from the NFL one so an
    emergency unlock on one sport never silently unlocks the other).
    """
    if os.environ.get('NCAAF_UNLOCK_WEEK') == '1':
        return False
    now_et = datetime.now(timezone.utc) - et_shift()
    dow = now_et.weekday()          # Mon=0 … Sun=6
    if dow in (0, 1, 2):            # Mon/Tue/Wed — next week's prep
        return False
    if dow == 3 and now_et.hour < 8:   # Thu pre-8am — final write window
        return False
    return True                     # Thu 8am → Sun 11:59pm — LOCKED


def nfl_week_write_locked():
    """True during the game-play window (Thu 8am ET → Mon 11:59pm ET),
    False otherwise (Tue / Wed / Thu-before-8am).

    Semantics: NFL Wk N reads + primary_play freeze at Thu 8am ET
    (matches the existing jerry_cache Thu-lock key). Tue is the dead
    day; Wed is generation prep for the upcoming week; Thu 8am is the
    lock cutover. Between Thu 8am and Mon night, no writes should
    overwrite the frozen slate — cron regens, ensemble drift, scrub
    reruns all no-op. Tue/Wed writes freely (preparing next week).

    Override: NFL_UNLOCK_WEEK=1 env bypasses (emergency injury regen
    or QB1 swap scenarios).

    2026-09-16: added per Andy directive "make sure aren't overwritten,
    want model / LR / primary play ready to go and not overwritable".
    """
    if os.environ.get('NFL_UNLOCK_WEEK') == '1':
        return False
    now_et = datetime.now(timezone.utc) - et_shift()
    dow = now_et.weekday()  # Mon=0 Tue=1 Wed=2 Thu=3 Fri=4 Sat=5 Sun=6
    # Tue / Wed — free to generate next week
    if dow in (1, 2):
        return False
    # Thu before 8am ET — final generation window
    if dow == 3 and now_et.hour < 8:
        return False
    # Thu 8am+ through Mon 11:59pm — LOCKED (games in play)
    return True


def nfl_week_start_thu():
    """Return the Thursday of the current NFL week as YYYY-MM-DD.

    NFL Week 1 Thursday 2026 = 2026-09-04. NFL week runs Thu -> Wed for
    Jerry-lock purposes (Thu-lock keeps reads stable across the entire
    weekly slate incl. TNF, SNF, MNF, and the Wed-night SEASON OPENER
    which anchors to that same week).

    Day-of-week handling:
      Wed: roll FORWARD to tomorrow (Thu). Wed-night opener belongs
           to the upcoming Thursday's week, not last week's. This
           makes the Wed 8am ET cron generate reads that Thu-lock
           preserves for the rest of the week.
      Thu: today (same-day generation baseline).
      Fri-Tue: roll BACK to the most recent Thursday.

    2026-09-02: introduced with Thu-lock. Cache keys switch from
    per-day to per-week so subsequent-day cron runs no-op.
    2026-09-02 v2: Wed rolls forward per NFL Week 1 opener (Wed 9/3).
    """
    now_et = datetime.now(timezone.utc) - et_shift()
    dow = now_et.weekday()  # Mon=0, Tue=1, Wed=2, Thu=3, Fri=4, Sat=5, Sun=6
    if dow == 2:  # Wednesday — roll forward to tomorrow (Thursday)
        thu = now_et + timedelta(days=1)
    else:
        days_since_thu = (dow - 3) % 7
        thu = now_et - timedelta(days=days_since_thu)
    return thu.strftime("%Y-%m-%d")


def now_et_human():
    d = datetime.now(timezone.utc) - et_shift()
    return f"{d.strftime('%A, %B')} {d.day}, {d.year}"


def _f(v):
    try:
        return float(v)
    except Exception:
        return None


def sb_get(path, params=None):
    qs = "&".join(f"{k}={v}" for k, v in (params or {}).items())
    url = f"{SUPABASE_URL}/rest/v1/{path}{'?' if qs else ''}{qs}"
    r = requests.get(url, headers=SB_READ, timeout=20)
    return r.json() if r.status_code == 200 else []


def load_templates():
    # 2026-09-16: also fetch game_read_rules_analyst_v1 for the analyst-
    # writeup feature flag path. render_prompt() swaps rules → rules_analyst
    # when analyst_facts.analyst_gate() returns True for the game.
    rows = sb_get("prompt_templates", {
        "name": "in.(game_read_wrapper,game_read_universal,game_read_rules,game_read_rules_analyst_v1)",
        "is_active": "is.true",
        "select": "name,sport,template",
    })
    out = {(r["name"], r["sport"]): r["template"] for r in rows}
    wrapper = out.get(("game_read_wrapper", "ALL"))
    universal = out.get(("game_read_universal", "ALL"))
    rules = out.get(("game_read_rules", "NFL")) or out.get(("game_read_rules", "NHL"))  # NFL falls back to market template until Phase 2
    rules_analyst = out.get(("game_read_rules_analyst_v1", "NFL"))
    if not (wrapper and universal and rules):
        print(f"  ⚠️ missing template rows — have: {list(out.keys())}")
        return None
    return {"wrapper": wrapper, "universal": universal, "rules": rules,
            "rules_analyst": rules_analyst}


def fetch_odds_games():
    if not ODDS_API_KEY:
        print("  No ODDS_API_KEY — can't fetch NFL slate")
        return []
    # 2026-08-22: preseason merge REMOVED. The 8/13 change fetched preseason
    # odds and iterated preseason games only to skip them via panel_pred null
    # checks — pure waste. Betting edge on preseason games (starters play a
    # quarter) is near-zero and not worth Claude tokens.
    # Regular season only. Playoffs use the same 'americanfootball_nfl' key.
    sport_keys = ["americanfootball_nfl"]

    games: list = []
    for sk in sport_keys:
        r = requests.get(
            f"https://api.the-odds-api.com/v4/sports/{sk}/odds",
            params={"apiKey": ODDS_API_KEY, "regions": "us",
                    "markets": "h2h,spreads,totals", "oddsFormat": "american"},
            timeout=20,
        )
        if r.status_code != 200:
            print(f"  Odds API error for {sk}: {r.status_code}")
            continue
        games.extend(r.json() or [])
    print(f"  fetched {len(games)} NFL games across {len(sport_keys)} sport key(s)")
    return games


def fetch_team_stats():
    rows = sb_get("nfl_team_stats", {"select": "*"})
    return {r.get("team"): r for r in rows}


def fetch_key_players_rolling(teams_needed: set | None = None) -> dict:
    """2026-09-13 Phase 2 read enrichment: build per-team key-players roster
    with L3/L5/season rolling stats from nfl_player_stats.

    For each team in `teams_needed` (or all teams if None), identifies:
      - QB1 by cumulative L5 pass attempts
      - RB1 by cumulative L5 carries
      - WR1 by cumulative L5 targets (among WRs)
      - TE1 by cumulative L5 targets (among TEs)

    Returns per-team dict with L3, L5, and season aggregates for each
    key player. Consumed by build_struct to attach `struct['key_players']`
    so Jerry has concrete per-position stats to cite (attempts,
    completions %, YPA, TD, INT for QB; carries, YPC, rush yds for RB;
    targets, receptions, yds for WR/TE).

    Loads at most 2 seasons (current + prior) filtered to skill positions.
    Total data is ~20K rows so in-memory grouping is cheap. Runs once per
    generate_nfl_game_reads invocation.
    """
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    from collections import defaultdict as _dd
    now_et = _dt.now(_tz.utc) - _td(hours=4)
    cur_season = now_et.year if now_et.month >= 6 else now_et.year - 1
    prior_season = cur_season - 1

    rows: list = []
    for _page in range(30):
        _lo = _page * 1000
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/nfl_player_stats",
            headers={**SB_READ, 'Range-Unit': 'items', 'Range': f'{_lo}-{_lo+999}'},
            params={
                "season": f"in.({prior_season},{cur_season})",
                "position": "in.(QB,RB,WR,TE)",
                "season_type": "eq.REG",
                "select": (
                    "player_name,position,team,season,week,attempts,completions,"
                    "passing_yards,passing_tds,interceptions,sacks,carries,"
                    "rushing_yards,rushing_tds,receptions,targets,receiving_yards,"
                    "receiving_tds"
                ),
            },
            timeout=25,
        )
        if r.status_code not in (200, 206): break
        page = r.json() or []
        if not isinstance(page, list): break
        rows.extend(page)
        if len(page) < 1000: break

    # Group by (team, position, player_name) — sorted (season, week) desc
    by_key = _dd(list)
    for row in rows:
        if not isinstance(row, dict): continue
        team = row.get('team')
        pos = row.get('position')
        pn = row.get('player_name')
        if not (team and pos and pn): continue
        if teams_needed and team not in teams_needed: continue
        by_key[(team, pos, pn)].append(row)

    # Sort each player's rows by season/week desc
    for k in by_key:
        by_key[k].sort(key=lambda r: (r.get('season') or 0, r.get('week') or 0),
                       reverse=True)

    # Aggregate helpers
    def _avg(games, field, default=0.0):
        vals = [g.get(field) for g in games if g.get(field) is not None]
        return round(sum(vals) / len(vals), 2) if vals else default

    def _agg_qb(games):
        if not games: return None
        att = _avg(games, 'attempts')
        cmp_ = _avg(games, 'completions')
        cmp_pct = round((cmp_ / att) * 100, 1) if att else 0.0
        yds = _avg(games, 'passing_yards')
        ypa = round(yds / att, 2) if att else 0.0
        return {
            'att': att, 'cmp_pct': cmp_pct, 'yds': yds, 'ypa': ypa,
            'td': _avg(games, 'passing_tds'), 'int': _avg(games, 'interceptions'),
            'sacks': _avg(games, 'sacks'), 'games': len(games),
        }

    def _agg_rb(games):
        if not games: return None
        car = _avg(games, 'carries')
        yds = _avg(games, 'rushing_yards')
        ypc = round(yds / car, 2) if car else 0.0
        return {
            'car': car, 'ypc': ypc, 'yds': yds,
            'rush_td': _avg(games, 'rushing_tds'),
            'tgt': _avg(games, 'targets'), 'rec': _avg(games, 'receptions'),
            'rec_yds': _avg(games, 'receiving_yards'), 'games': len(games),
        }

    def _agg_rec(games):
        if not games: return None
        return {
            'tgt': _avg(games, 'targets'), 'rec': _avg(games, 'receptions'),
            'yds': _avg(games, 'receiving_yards'),
            'td': _avg(games, 'receiving_tds'), 'games': len(games),
        }

    # 2026-09-13 v3 (Andy 9/13 escalation): Consult nfl_rosters_current
    # as authoritative source for player→team mapping. nflverse rosters
    # CSV is refreshed weekly and reflects actual offseason moves
    # regardless of games-played data. Cousins ATL→LV, Rodgers → PIT,
    # DK Metcalf → PIT all correctly reflected there.
    #
    # Populated by mlb_pipeline/nfl_rosters_pull.py.
    # If the roster table is empty (script not yet run), fall back to
    # "team of most-recent game" heuristic — still filters some ghosts
    # but is imperfect. Log the fallback so we know when to run the pull.
    player_current_team: dict = {}
    try:
        _rc_rows: list = []
        for _p in range(5):
            _lo = _p * 1000
            _r = requests.get(
                f"{SUPABASE_URL}/rest/v1/nfl_rosters_current",
                headers={**SB_READ, 'Range-Unit': 'items', 'Range': f'{_lo}-{_lo+999}'},
                params={
                    "season": f"eq.{cur_season}",
                    "select": "team,player_name,position,status,depth_chart_position",
                },
                timeout=20,
            )
            if _r.status_code not in (200, 206): break
            _page = _r.json() or []
            if not isinstance(_page, list) or not _page: break
            _rc_rows.extend(_page)
            if len(_page) < 1000: break
        if _rc_rows:
            for _r in _rc_rows:
                if not isinstance(_r, dict): continue
                _n = (_r.get('player_name') or '').strip()
                _p_ = (_r.get('position') or '').strip()
                _t = (_r.get('team') or '').strip()
                if not (_n and _p_ and _t): continue
                # Roster-derived current-team, keyed by (position, name)
                player_current_team[(_p_, _n)] = (cur_season, 99, _t)
            print(f'  key-players: consulted nfl_rosters_current '
                  f'({len(_rc_rows)} rows) for team mapping')
        else:
            print(f'  ⚠ nfl_rosters_current EMPTY — falling back to '
                  f'most-recent-game heuristic. Run nfl_rosters_pull.py.')
            for (team, position, player_name), games in by_key.items():
                if games:
                    most_recent = games[0]
                    key = (position, player_name)
                    existing = player_current_team.get(key)
                    candidate = (most_recent.get('season') or 0,
                                 most_recent.get('week') or 0, team)
                    if not existing or candidate[:2] > existing[:2]:
                        player_current_team[key] = candidate
    except Exception as _e:
        print(f'  ⚠ nfl_rosters_current fetch failed ({_e}) — using heuristic')
        for (team, position, player_name), games in by_key.items():
            if games:
                most_recent = games[0]
                key = (position, player_name)
                existing = player_current_team.get(key)
                candidate = (most_recent.get('season') or 0,
                             most_recent.get('week') or 0, team)
                if not existing or candidate[:2] > existing[:2]:
                    player_current_team[key] = candidate

    # Stale-data flag: if a team has ZERO current-season games at a position,
    # any leader we surface is prior-season only — flag it so the prompt
    # can note "using {prior_season} form".
    def _has_current_season_data(games):
        return any((g.get('season') == cur_season) for g in games)

    def _stale_flag(games):
        return not _has_current_season_data(games)

    # ══ 2026-09-27 · A ROLLING WINDOW CAN CROSS THE SEASON BOUNDARY ══
    #
    # Andy, on BAL @ DAL: "Jerry uses 'last three' games when the schedule
    # says only 2 have been logged. He's likely pulling last season's data
    # without saying so. The '8.04 YPA season vs 6.36 last three'
    # comparison can't both be 2026 numbers."
    #
    # Correct. The L3/L5 windows are `games[:3]` / `games[:5]` over a list
    # that runs straight back into the prior season, and `stale` above is
    # an ANY test — it only fires when NOTHING in the window is current.
    # A player with 2 games in 2026 and 1 in 2025 is therefore not stale,
    # and his "last three" quietly mixes seasons with no marker at all.
    # In week 3 that is nearly every skill player in the league.
    #
    # This returns the split so the fact line can state it. Jerry cannot
    # avoid a contradiction it is not told about, and telling it "3 games:
    # 2 in 2026, 1 prior" is cheaper and far more reliable than hoping the
    # model infers the boundary from a season game count elsewhere in the
    # prompt.
    def _win_note(window, label):
        n = len(window or [])
        if not n:
            return f'{label} n/a'
        cur = sum(1 for g in window if g.get('season') == cur_season)
        if cur == n:
            return f'{label} ({n}g, all {cur_season})'
        if cur == 0:
            return f'{label} ({n}g, ALL PRIOR SEASON)'
        return f'{label} ({n}g: {cur} in {cur_season} + {n - cur} prior)'

    # 2026-09-13 v4 (post-roster-load): filter is now driven by the
    # nfl_rosters_current mapping alone. If nflverse says Herbert is on
    # LAC, we use his stats regardless of what season/team they were
    # logged under (they'll be his LAC stats since he's been there).
    # If nflverse says Cousins is on LV, we surface him for LV only,
    # not ATL — his stats will still show 2025 ATL context (the `stale`
    # flag warns Jerry that stats predate the current team). Better to
    # have prior-season baseline than nothing.
    #
    # This assumes fetch_key_players_rolling ran AFTER nfl_rosters_pull.
    # If nfl_rosters_current is empty, player_current_team was populated
    # from the most-recent-game heuristic above and this filter still
    # works but with less accuracy.
    teams_seen = set(k[0] for k in by_key) | {t for (_, _, t) in player_current_team.values() if t}
    per_team: dict = {}
    for team in teams_seen:
        # Filter: roster says this player is on this team.
        entries = {
            (p, n): games
            for (t, p, n), games in by_key.items()
            if player_current_team.get((p, n), (0, 0, None))[2] == team
        }
        result = {}
        # 2026-09-14: authoritative depth-chart override for every skill
        # position. fetch_key_players_rolling was picking QB1/RB1/WR1/WR2/TE1
        # by cumulative rolling stats — which surfaces stale results when
        # players change teams (Cousins ATL→LV, Waddle MIA→DEN, Etienne
        # JAX→NO). Cross-reference with get_current_starter_by_position
        # (reads nfl_current_depth_chart.json, refreshed daily) so the
        # picks reflect current roster reality. Rolling stats still
        # aggregate from whatever team the player was on at stat-time
        # (fine for L5/season splits — the player is the same). Falls
        # through to attempts-/carries-/targets-count picker for any
        # position the depth chart file doesn't cover.
        _authoritative: dict[str, str | None] = {'QB1': None, 'RB1': None,
                                                 'WR1': None, 'WR2': None, 'TE1': None}
        try:
            from nfl_game_context import get_current_starter_by_position as _get_starter
            for _slot in ('QB1','RB1','WR1','WR2','TE1'):
                _authoritative[_slot] = _get_starter(team, _slot)
        except Exception:
            pass
        _qb_name_authoritative = _authoritative.get('QB1')
        qbs = [((p, n), games) for (p, n), games in entries.items() if p == 'QB']
        if _qb_name_authoritative:
            # First look for the authoritative QB in this team's roster-gated
            # entries. If not present (backup with no rows this year), still
            # surface the name — the rest of the read handles stale gracefully.
            matched = [((p, n), games) for (p, n), games in qbs if n == _qb_name_authoritative]
            if matched:
                (p, n), games = matched[0]
                result['qb'] = {
                    'name': n, 'l3': _agg_qb(games[:3]),
                    'l5': _agg_qb(games[:5]), 'season': _agg_qb(games),
                    'stale': _stale_flag(games),
                    'l3w': _win_note(games[:3], 'L3'), 'l5w': _win_note(games[:5], 'L5'),
                }
            else:
                # Name-only skeleton — Jerry read gets the right QB even if
                # stats aren't attached yet (backup called into service, no
                # prior team data on file).
                result['qb'] = {
                    'name': _qb_name_authoritative,
                    'l3': None, 'l5': None, 'season': None,
                    'stale': True,
                }
        elif qbs:
            # Fall-through: no map entry, use attempts-count picker.
            (p, n), games = max(qbs, key=lambda x: sum((g.get('attempts') or 0) for g in x[1][:5]))
            result['qb'] = {
                'name': n, 'l3': _agg_qb(games[:3]),
                'l5': _agg_qb(games[:5]), 'season': _agg_qb(games),
                'stale': _stale_flag(games),
                    'l3w': _win_note(games[:3], 'L3'), 'l5w': _win_note(games[:5], 'L5'),
            }
        # 2026-09-14: for RB1/WR1/WR2/TE1, prefer the authoritative name
        # from the depth-chart scrape (fetched into _authoritative above).
        # If the mapped name exists among entries (roster-gated player-game
        # rows), aggregate stats off that specific player. If not (e.g. a
        # new addition without prior-team stats yet), emit a name-only
        # skeleton with stale=True so Jerry writes the right player even
        # without prior data. Falls through to the rolling-stats picker
        # only when the depth chart has no entry for that slot.
        def _pick_via_authoritative(slot: str, pool_pos: str, stat_agg_fn,
                                     stat_field: str):
            """Return dict for the position slot using authoritative name
            when available, else rolling-stats picker on `pool_pos` rows."""
            mapped = _authoritative.get(slot)
            pool = [((pp, nn), games) for (pp, nn), games in entries.items()
                    if pp == pool_pos]
            if mapped:
                matched = [((pp, nn), games) for (pp, nn), games in pool if nn == mapped]
                if matched:
                    (_, n_), games = matched[0]
                    return {'name': n_, 'l3': stat_agg_fn(games[:3]),
                            'l5': stat_agg_fn(games[:5]), 'season': stat_agg_fn(games),
                            'stale': _stale_flag(games),
                             'l3w': _win_note(games[:3], 'L3'), 'l5w': _win_note(games[:5], 'L5')}
                # Authoritative name but no stat rows (player just joined team).
                return {'name': mapped, 'l3': None, 'l5': None, 'season': None,
                        'stale': True}
            if not pool: return None
            (_, n_), games = max(pool,
                                  key=lambda x: sum((g.get(stat_field) or 0) for g in x[1][:5]))
            return {'name': n_, 'l3': stat_agg_fn(games[:3]),
                    'l5': stat_agg_fn(games[:5]), 'season': stat_agg_fn(games),
                    'stale': _stale_flag(games),
                             'l3w': _win_note(games[:3], 'L3'), 'l5w': _win_note(games[:5], 'L5')}

        _rb1 = _pick_via_authoritative('RB1', 'RB', _agg_rb, 'carries')
        if _rb1: result['rb1'] = _rb1

        # WR1 + WR2 need a paired pick — if authoritative has WR1 and WR2,
        # use both; else fall back to rolling-stats top-2 (excluding the
        # authoritative WR1 if it was picked, to avoid duplicate).
        _picked_wrs: list[str] = []
        _wr1_map = _authoritative.get('WR1')
        _wr2_map = _authoritative.get('WR2')
        wr_pool = [((pp, nn), games) for (pp, nn), games in entries.items() if pp == 'WR']
        wr_pool_sorted = sorted(wr_pool,
                                 key=lambda x: sum((g.get('targets') or 0) for g in x[1][:5]),
                                 reverse=True)
        def _wr_entry(mapped_name: str) -> dict:
            matched = [((pp, nn), games) for (pp, nn), games in wr_pool if nn == mapped_name]
            if matched:
                (_, n_), games = matched[0]
                return {'name': n_, 'l3': _agg_rec(games[:3]),
                        'l5': _agg_rec(games[:5]), 'season': _agg_rec(games),
                        'stale': _stale_flag(games),
                             'l3w': _win_note(games[:3], 'L3'), 'l5w': _win_note(games[:5], 'L5')}
            return {'name': mapped_name, 'l3': None, 'l5': None,
                    'season': None, 'stale': True}
        if _wr1_map:
            result['wr1'] = _wr_entry(_wr1_map)
            _picked_wrs.append(_wr1_map)
        elif wr_pool_sorted:
            (_, n_), games = wr_pool_sorted[0]
            result['wr1'] = {'name': n_, 'l3': _agg_rec(games[:3]),
                             'l5': _agg_rec(games[:5]), 'season': _agg_rec(games),
                             'stale': _stale_flag(games),
                             'l3w': _win_note(games[:3], 'L3'), 'l5w': _win_note(games[:5], 'L5')}
            _picked_wrs.append(n_)
        if _wr2_map and _wr2_map not in _picked_wrs:
            result['wr2'] = _wr_entry(_wr2_map)
        elif not _wr2_map:
            # Fall back to rolling top-2 excluding already-picked WR1.
            for (_, n_), games in wr_pool_sorted:
                if n_ in _picked_wrs: continue
                result['wr2'] = {'name': n_, 'l3': _agg_rec(games[:3]),
                                 'l5': _agg_rec(games[:5]),
                                 'season': _agg_rec(games),
                                 'stale': _stale_flag(games),
                             'l3w': _win_note(games[:3], 'L3'), 'l5w': _win_note(games[:5], 'L5')}
                break

        _te1 = _pick_via_authoritative('TE1', 'TE', _agg_rec, 'targets')
        if _te1: result['te1'] = _te1
        if result:
            per_team[team] = result

    print(f"  fetched key players: {len(per_team)} teams · rolling stats loaded from "
          f"{len(rows)} player-game rows ({prior_season}+{cur_season} seasons) "
          f"· current-team-gated")
    return per_team


def fetch_team_pace_rolling(teams_needed: set | None = None) -> dict:
    """2026-09-13 Phase 4 read enrichment: per-team L3/L5/season pace + yards
    rolling stats derived from nfl_player_stats.

    For each team, sums player-level stats per (season, week) to get team
    totals, then averages across L3/L5 recent games + season:
      - plays_pg  = sum(attempts + carries) / games
      - pass_yds_pg
      - rush_yds_pg
      - total_yds_pg
      - pass_att_pg
      - rush_att_pg
      - sacks_taken_pg (QB sacks stat)

    Returns per-team dict — consumed by build_struct to attach a
    `team_rolling` section next to `team_snapshot`. Jerry can then cite
    "LAC averaging 64 plays/gm L3, 335 total yds/gm" instead of the
    current generic "efficient offense" phrasing.

    Loads current + prior season, in-process aggregation. Same fetch
    scope as fetch_key_players_rolling but doesn't restrict position.
    """
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    from collections import defaultdict as _dd
    now_et = _dt.now(_tz.utc) - _td(hours=4)
    cur_season = now_et.year if now_et.month >= 6 else now_et.year - 1
    prior_season = cur_season - 1

    rows: list = []
    for _page in range(40):
        _lo = _page * 1000
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/nfl_player_stats",
            headers={**SB_READ, 'Range-Unit': 'items', 'Range': f'{_lo}-{_lo+999}'},
            params={
                "season": f"in.({prior_season},{cur_season})",
                "season_type": "eq.REG",
                "select": (
                    "team,season,week,position,attempts,carries,"
                    "passing_yards,rushing_yards,sacks"
                ),
            },
            timeout=30,
        )
        if r.status_code not in (200, 206): break
        page = r.json() or []
        if not isinstance(page, list): break
        rows.extend(page)
        if len(page) < 1000: break

    # Sum player rows into (team, season, week) buckets
    by_game = _dd(lambda: {
        'plays': 0, 'pass_att': 0, 'rush_att': 0,
        'pass_yds': 0, 'rush_yds': 0, 'sacks_taken': 0,
    })
    for row in rows:
        if not isinstance(row, dict): continue
        team = row.get('team')
        season = row.get('season')
        week = row.get('week')
        if not (team and season and week): continue
        if teams_needed and team not in teams_needed: continue
        b = by_game[(team, season, week)]
        att = row.get('attempts') or 0
        car = row.get('carries') or 0
        b['plays'] += att + car
        b['pass_att'] += att
        b['rush_att'] += car
        b['pass_yds'] += row.get('passing_yards') or 0
        b['rush_yds'] += row.get('rushing_yards') or 0
        # sacks stat comes from QB row (sacks TAKEN by the offense)
        if row.get('position') == 'QB':
            b['sacks_taken'] += row.get('sacks') or 0

    # Group by team, sorted (season, week) desc
    by_team = _dd(list)
    for (team, season, week), bucket in by_game.items():
        by_team[team].append({'season': season, 'week': week, **bucket})
    for team in by_team:
        by_team[team].sort(key=lambda g: (g.get('season') or 0, g.get('week') or 0),
                           reverse=True)

    def _agg(games):
        if not games: return None
        n = len(games)
        return {
            'games': n,
            'plays_pg': round(sum(g['plays'] for g in games) / n, 1),
            'pass_att_pg': round(sum(g['pass_att'] for g in games) / n, 1),
            'rush_att_pg': round(sum(g['rush_att'] for g in games) / n, 1),
            'pass_yds_pg': round(sum(g['pass_yds'] for g in games) / n, 1),
            'rush_yds_pg': round(sum(g['rush_yds'] for g in games) / n, 1),
            'total_yds_pg': round(sum(g['pass_yds'] + g['rush_yds'] for g in games) / n, 1),
            'sacks_taken_pg': round(sum(g['sacks_taken'] for g in games) / n, 2),
        }

    per_team: dict = {}
    for team, games in by_team.items():
        per_team[team] = {
            'l3': _agg(games[:3]),
            'l5': _agg(games[:5]),
            'season': _agg(games),
        }

    print(f"  fetched team pace: {len(per_team)} teams · {len(by_game)} team-game buckets "
          f"from {len(rows)} player-game rows ({prior_season}+{cur_season} seasons)")
    return per_team


def fetch_team_defensive_splits(teams_needed: set | None = None) -> dict:
    """2026-09-13 Phase 5 read enrichment: per-team L3/L5/season defensive
    splits derived from opponent-perspective aggregation of nfl_player_stats.

    For each defense, sums the stats they ALLOWED (opponent's stats when
    facing this team). Because nfl_player_stats has opponent_team on
    every player row, we can invert:
      - QB rows with opponent_team=X give us what X's PASS defense allowed
      - RB rows with opponent_team=X give us what X's RUN defense allowed

    Aggregates per (team, season, week):
      pass_ypa_allowed  = sum(pass_yds) / sum(attempts) faced
      pass_yds_pg_allowed
      pass_td_pg_allowed
      sacks_pg          (from opposing QB's sacks column)
      rush_ypc_allowed
      rush_yds_pg_allowed
      rush_td_pg_allowed

    Returns per-team L3/L5/season dict. Consumed by build_struct to
    attach `team_defense` block. Jerry can then write "Jaguars defense
    allowing 6.2 YPA and 4.3 YPC L3" — real analyst context.
    """
    from datetime import datetime as _dt, timezone as _tz, timedelta as _td
    from collections import defaultdict as _dd
    now_et = _dt.now(_tz.utc) - _td(hours=4)
    cur_season = now_et.year if now_et.month >= 6 else now_et.year - 1
    prior_season = cur_season - 1

    rows: list = []
    for _page in range(40):
        _lo = _page * 1000
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/nfl_player_stats",
            headers={**SB_READ, 'Range-Unit': 'items', 'Range': f'{_lo}-{_lo+999}'},
            params={
                "season": f"in.({prior_season},{cur_season})",
                "season_type": "eq.REG",
                "position": "in.(QB,RB)",  # QB for pass defense, RB for run defense
                "select": (
                    "opponent_team,season,week,position,attempts,carries,"
                    "passing_yards,rushing_yards,passing_tds,rushing_tds,sacks"
                ),
            },
            timeout=25,
        )
        if r.status_code not in (200, 206): break
        page = r.json() or []
        if not isinstance(page, list): break
        rows.extend(page)
        if len(page) < 1000: break

    # Bucket by (defensive_team = opponent_team, season, week)
    by_game = _dd(lambda: {
        'pass_att_faced': 0, 'pass_yds_allowed': 0, 'pass_td_allowed': 0,
        'sacks_gained': 0,  # sum of opposing QB sacks = sacks THIS defense generated
        'rush_car_faced': 0, 'rush_yds_allowed': 0, 'rush_td_allowed': 0,
    })
    for row in rows:
        if not isinstance(row, dict): continue
        opp = row.get('opponent_team')
        season = row.get('season')
        week = row.get('week')
        pos = row.get('position')
        if not (opp and season and week): continue
        if teams_needed and opp not in teams_needed: continue
        b = by_game[(opp, season, week)]
        if pos == 'QB':
            b['pass_att_faced'] += row.get('attempts') or 0
            b['pass_yds_allowed'] += row.get('passing_yards') or 0
            b['pass_td_allowed'] += row.get('passing_tds') or 0
            b['sacks_gained'] += row.get('sacks') or 0
        elif pos == 'RB':
            b['rush_car_faced'] += row.get('carries') or 0
            b['rush_yds_allowed'] += row.get('rushing_yards') or 0
            b['rush_td_allowed'] += row.get('rushing_tds') or 0

    # Group by team, sorted (season, week) desc
    by_team = _dd(list)
    for (team, season, week), bucket in by_game.items():
        by_team[team].append({'season': season, 'week': week, **bucket})
    for team in by_team:
        by_team[team].sort(key=lambda g: (g.get('season') or 0, g.get('week') or 0),
                           reverse=True)

    def _agg(games):
        if not games: return None
        n = len(games)
        pass_att = sum(g['pass_att_faced'] for g in games)
        pass_yds = sum(g['pass_yds_allowed'] for g in games)
        rush_car = sum(g['rush_car_faced'] for g in games)
        rush_yds = sum(g['rush_yds_allowed'] for g in games)
        return {
            'games': n,
            'pass_ypa_allowed': round(pass_yds / pass_att, 2) if pass_att else 0.0,
            'pass_yds_pg_allowed': round(pass_yds / n, 1),
            'pass_td_pg_allowed': round(sum(g['pass_td_allowed'] for g in games) / n, 2),
            'sacks_pg': round(sum(g['sacks_gained'] for g in games) / n, 2),
            'rush_ypc_allowed': round(rush_yds / rush_car, 2) if rush_car else 0.0,
            'rush_yds_pg_allowed': round(rush_yds / n, 1),
            'rush_td_pg_allowed': round(sum(g['rush_td_allowed'] for g in games) / n, 2),
        }

    per_team: dict = {}
    for team, games in by_team.items():
        per_team[team] = {
            'l3': _agg(games[:3]),
            'l5': _agg(games[:5]),
            'season': _agg(games),
        }

    print(f"  fetched team defense: {len(per_team)} teams · {len(by_game)} game buckets "
          f"from {len(rows)} opponent-perspective rows")
    return per_team


def fetch_current_nfl_injuries():
    """2026-09-13 Phase 1 read enrichment: pull Q/D/OUT list for the
    current NFL week, grouped by team → list of {player_name, position,
    injury_status, body_part}.

    Wired into build_struct so Jerry has structured injury context per
    game. Prevents both hallucinated player names AND missed critical
    outages (e.g. ARI RB1 James Conner OUT foot Wk2 2026 — currently
    invisible to reads). Filters to skill positions (QB/RB/WR/TE) + a
    few defensive stars (EDGE/CB/S) so noise stays low.

    Season inference: current year from ET-today. Week inference: NFL
    Week N == (thu - 2026 kickoff) / 7 + 1, floored to reasonable range.
    """
    # 2026-09-13: read (season, week) DIRECTLY from nfl_game_context so we
    # stay in sync with whatever week convention that table uses (the DB
    # is off-by-one from the real NFL calendar in some cases — e.g. games
    # on 2026-09-13 are stored as week=1 in ctx even though real NFL calls
    # that Week 2). What matters is that nfl_injuries follows the same
    # convention as nfl_game_context, so pulling week from ctx guarantees
    # a matching join.
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    today_iso = (_dt.now(_tz.utc) - _td(hours=4)).strftime('%Y-%m-%d')
    _ctx_probe = requests.get(
        f"{SUPABASE_URL}/rest/v1/nfl_game_context",
        headers=SB_READ,
        params={
            "game_date": f"gte.{today_iso}",
            "select": "season,week",
            "order": "game_date.asc",
            "limit": "1",
        },
        timeout=10,
    )
    _seed = (_ctx_probe.json() or [{}])[0] if _ctx_probe.status_code == 200 else {}
    season = _seed.get('season') or (_dt.now(_tz.utc) - _td(hours=4)).year
    week = _seed.get('week') or 1

    KEEP_POS = {'QB', 'RB', 'WR', 'TE', 'FB', 'OL', 'OT', 'G', 'C',
                'EDGE', 'DE', 'DT', 'LB', 'ILB', 'OLB', 'CB', 'S', 'K'}
    IGNORE_STATUS = {'Full', 'DNP', None, ''}
    # 2026-09-13 v3 (Andy 9/13 "mahomes is starting"): DB has multiple
    # injury rows per player across weeks. Mahomes had:
    #   W0: Questionable (preseason ACL monitor)
    #   W1: Questionable (Wed injury report, ACL monitor)
    #   W2: injury_status=Full (9/13 game-day update — healthy)
    # Pulling ONLY the ctx-mapped week returned the stale W1 Q status.
    # Fix: pull ALL current-season rows and dedupe by (team,player) to
    # the MOST RECENT (week, report_date) — captures game-day updates
    # that supersede early-week reports.
    rows: list = []
    for _page in range(10):  # 10 * 1000 safety cap
        _lo = _page * 1000
        r = requests.get(
            f"{SUPABASE_URL}/rest/v1/nfl_injuries",
            headers={**SB_READ, 'Range-Unit': 'items', 'Range': f'{_lo}-{_lo+999}'},
            params={
                "season": f"eq.{season}",
                "select": "team,player_name,position,injury_status,practice_status,body_part,week,report_date,updated_at",
            },
            timeout=15,
        )
        if r.status_code not in (200, 206): break
        page = r.json() or []
        if not isinstance(page, list): break
        rows.extend(page)
        if len(page) < 1000: break
    # Dedupe: keep most recent row per (team, player) by (week, report_date, updated_at) desc
    _latest_per_player: dict = {}
    for row in rows:
        if not isinstance(row, dict): continue
        team = row.get('team')
        player = row.get('player_name')
        if not (team and player): continue
        key = (team, player)
        sort_key = (
            row.get('week') or 0,
            str(row.get('report_date') or ''),
            str(row.get('updated_at') or ''),
        )
        existing = _latest_per_player.get(key)
        if not existing or sort_key > existing[0]:
            _latest_per_player[key] = (sort_key, row)
    rows = [pair[1] for pair in _latest_per_player.values()]

    # 2026-09-13 v2 (Andy 9/13): filter out chronic-monitor Q tags.
    # Mahomes reported "Questionable · Knee - ACL (Surgery)" for weeks
    # while practicing full — the injury_status is a season-long
    # recovery flag, not a game-day risk. Same class hits any player
    # with a surgical rehab (Kyle Pitts foot, etc.). Rule: if
    # practice_status == 'Full' AND injury_status == 'Questionable',
    # drop from the injury list entirely — they're active, playing,
    # and shouldn't be featured. Only genuine game-day uncertainty
    # (limited or DNP practice → Q status) makes the list.
    #
    # Doubtful/Out entries pass regardless of practice_status —
    # those are real outages.
    by_team: dict = {}
    for row in rows:
        if not isinstance(row, dict): continue
        status = row.get('injury_status')
        if status in IGNORE_STATUS: continue
        pos = (row.get('position') or '').upper()
        if pos not in KEEP_POS: continue
        team = row.get('team')
        if not team: continue
        practice = (row.get('practice_status') or '').strip()
        # Chronic-monitor Q filter: Q + Full practice → drop
        if status == 'Questionable' and practice == 'Full':
            continue
        by_team.setdefault(team, []).append({
            'name': row.get('player_name'),
            'pos': pos,
            'status': status,
            'body_part': row.get('body_part'),
            'practice_status': practice or None,
        })
    # Sort each team's list: OUT first, then Doubtful, then Questionable
    _STATUS_ORDER = {'Out': 0, 'Doubtful': 1, 'Questionable': 2}
    for team, items in by_team.items():
        items.sort(key=lambda x: (_STATUS_ORDER.get(x.get('status'), 9),
                                    0 if x.get('pos') in ('QB', 'RB', 'WR', 'TE') else 1,
                                    x.get('name') or ''))
    print(f"  fetched injuries: {sum(len(v) for v in by_team.values())} "
          f"Q/D/O across {len(by_team)} teams (season={season}, week={week})")
    return by_team


try:
    import factor_view as _FV_MOD
    _FV_COLS = _FV_MOD.ctx_columns("NFL")
except Exception as _e:   # a broken view must not kill the read
    print(f"factor_view columns unavailable: {_e}")
    _FV_COLS = []


def fetch_nfl_contexts():
    """2026-08-09 Phase 2: pull nfl_game_context rows with model/panel
    predictions + primary_play. Keyed by (home_team, away_team) for
    lookup during struct build."""
    from datetime import timedelta as _td
    today = today_et()
    # 2026-09-06: bumped 10→12 days. Week 1 MNF at 9/15 8pm ET fell just
    # past the 10-day-minus-4h horizon on Sat morning runs. 12 days safely
    # covers Thu opener → next-week's Thursday early lookahead.
    # 2026-09-29: third of four hand-tuned copies of the same window. Now
    # derived — this one has to be >= the odds cutoff above or a game gets a
    # read built with no context. Same source, so it always is.
    from season_calendar import read_horizon
    _today_et = (datetime.now(timezone.utc) - _td(hours=4)).date()
    horizon = read_horizon('NFL', on=_today_et).strftime('%Y-%m-%d')
    url = (f"{SUPABASE_URL}/rest/v1/nfl_game_context"
           f"?game_date=gte.{today}&game_date=lte.{horizon}"
           f"&select=game_id,home_team,away_team,game_date,close_total,close_spread,"
           f"projected_total,projected_spread,model_pred_home_points,model_pred_away_points,"
           f"panel_pred_home_pts,panel_pred_away_pts,panel_pred_total,panel_confidence,"
           f"panel_source,panel_players_used,panel_injury_outs,"
           # 2026-09-28 · week + QB identity feed nfl_qb_injury_gate. Without
           # these four the gate gets a ctx with no QB name and no week,
           # returns None, and silently declines to flag a ruled-out starter —
           # the explicit-SELECT silent-blank trap, in the exact place where
           # it would cost the most.
           f"week,home_qb_name,away_qb_name,home_qb_madden_ovr,away_qb_madden_ovr,"
           f"signal_confluence_net,cohort_tags,sweat_score,sweat_tier,primary_play,"
           # 2026-12-29 - factor_view's own columns, DERIVED from the spec
           # rather than hand-copied. A hand copy drifts and the drift is
           # silent: the key is simply absent, .get returns None, and every
           # row of the section renders blank with no error raised anywhere.
           + ",".join(_FV_COLS))
    r = requests.get(url, headers=SB_READ, timeout=20)
    if r.status_code != 200: return {}
    ctxs = r.json()
    # Key by (home, away) using team abbreviations from the context
    return {(c.get('home_team'), c.get('away_team')): c for c in ctxs if c.get('home_team')}


def median(arr):
    return sorted(arr)[len(arr) // 2] if arr else None


def extract_market(game):
    spreads, totals, hmls, amls = [], [], [], []
    for bm in game.get("bookmakers", []):
        for mkt in bm.get("markets", []):
            if mkt["key"] == "spreads":
                home = next((o for o in mkt["outcomes"] if o.get("name") == game.get("home_team")), None)
                if home and home.get("point") is not None:
                    spreads.append(home["point"])
            elif mkt["key"] == "totals":
                t = (mkt.get("outcomes") or [None])[0]
                if t and t.get("point") is not None:
                    totals.append(t["point"])
            elif mkt["key"] == "h2h":
                for o in mkt.get("outcomes") or []:
                    if o.get("name") == game.get("home_team"):
                        hmls.append(o.get("price"))
                    elif o.get("name") == game.get("away_team"):
                        amls.append(o.get("price"))
    return median(spreads), median(totals), median(hmls), median(amls)


def _team(stats, name):
    if not name:
        return {}
    if name in stats:
        return stats[name]
    last = name.split()[-1]
    return next((v for k, v in stats.items() if (k or "").split()[-1] == last), {}) or {}


def _build_casual_summary(struct):
    """NFL casual summary — lean since Phase 2 (per-game picks) hasn't shipped.
    Mostly market context + season EPA snapshot until then."""
    headlines = []
    m = struct.get("market") or {}
    eh = (struct.get("efficiency") or {}).get("home") or {}
    ea = (struct.get("efficiency") or {}).get("away") or {}
    away, home = (struct.get("matchup") or " @ ").split(" @ ")[0], (struct.get("matchup") or " @ ").split(" @ ")[-1]

    headlines.append((1, "ℹ Working from season EPA only — per-game model coming Phase 2"))

    # Pass EPA gap
    for label, val_h, val_a in [
        ("pass offense", eh.get("pass_epa"), ea.get("pass_epa")),
        ("rush offense", eh.get("rush_epa"), ea.get("rush_epa")),
    ]:
        if val_h is not None and val_a is not None:
            gap = float(val_h) - float(val_a)
            if abs(gap) >= 0.10:
                team = home if gap > 0 else away
                headlines.append((6, f"✓ {team} has the edge in {label} (EPA gap {abs(gap):.2f})"))

    # Defensive sacks / INTs
    for label, side, t in [("home", eh, home), ("away", ea, away)]:
        if side.get("def_ints") and int(side["def_ints"]) >= 12:
            headlines.append((4, f"✓ {t} defense forces turnovers ({side['def_ints']} INTs)"))

    # Market snapshot
    if m.get("spread") is not None:
        headlines.append((3, f"📊 Market: {home} {'+' if m['spread']>0 else ''}{m['spread']}, total {m.get('total','N/A')}"))

    headlines.sort(key=lambda x: -x[0])
    top = [h[1] for h in headlines[:4]]

    bottom = "Phase 2 NFL game model not active — market + season EPA only"
    return {"headlines": top, "bottom_line": bottom}



# 2026-09-26: raw cohort keys must never reach the model. NCAAF leaked
# "heavy_home_dog_7_13" straight into a published read; NFL feeds the same
# field to the same model, so it gets the same guard rather than waiting to
# be caught in a screenshot.
def _humanize_cohort_tag(key) -> str:
    if not key or not isinstance(key, str):
        return str(key or '')
    s = key
    for pfx in ('nfl_', 'ncaaf_', 'mlb_', 'nba_', 'nhl_', 'ncaab_', 'ufc_'):
        if s.lower().startswith(pfx):
            s = s[len(pfx):]
            break
    s = s.replace('heavy_home_dog_7_13', 'heavy home underdog (7-13 pts)')
    s = s.replace('heavy_home_dog_14plus', 'heavy home underdog (14+ pts)')
    s = s.replace('heavy_home_dog_14', 'heavy home underdog (14+ pts)')
    s = s.replace('heavy_home_dog', 'heavy home underdog')
    s = s.replace('_', ' ').strip()
    return s[0].upper() + s[1:] if s and s[0].isalpha() else s


_FORMS_CACHE: dict = {}


def _forms_for(date: str) -> dict:
    """Team form for `date`, rebuilt from FINAL SCORES, as the doc does it.

    See factor_forms: several of the doc's rows are not columns at all --
    the home/road scoring splits, the records, the ATS-in-tonight's-role
    line and the over/under line are rebuilt from results already played,
    which is also what keeps them walk-forward safe. Fails open.
    """
    if date in _FORMS_CACHE:
        return _FORMS_CACHE[date]
    try:
        import factor_forms as _FF
        forms = _FF.forms_for('NFL', date)
        print(f'  team form rebuilt from results: {len(forms)} team(s)')
    except Exception as e:
        print(f'  team form unavailable ({type(e).__name__}: {e}); '
              f'factor_view will omit the form-fed sections')
        forms = {}
    _FORMS_CACHE[date] = forms
    return forms


def build_struct(game, stats, contexts=None, injuries=None, key_players=None, team_pace=None, team_defense=None):
    home, away = game.get("home_team"), game.get("away_team")
    h, a = _team(stats, home), _team(stats, away)
    spread, total, hml, aml = extract_market(game)

    # 2026-09-26 · THE READ MUST QUOTE THE SAME EPA THE CARD SHOWS.
    #
    # Andy: "The read and the stat table give different values for the
    # same stat. Jerry's read: 1st, 12.973. Team stats table: 0.194
    # (97th %ile). The EPA fix landed in one surface and not the other,
    # and the two now contradict each other within a single card."
    #
    # Right. recompute_nfl_epa_units.py put team_stats_rolling on a
    # per-play footing to match NCAAF, but this generator reads
    # nfl_team_stats directly and got the untouched season TOTAL. So the
    # same card carried 12.973 in the prose and 0.194 in the table.
    #
    # Divided here by the same denominators the stats fix used, so both
    # surfaces derive from one definition. The attempts floor mirrors
    # that script: below ~25 attempts a per-play rate is one series of
    # noise, and the raw total is not a usable substitute either, so the
    # field goes None and the prose simply omits it.
    _MIN_ATT = 25

    def _per_play(total, attempts):
        tv, av = _f(total), _f(attempts)
        if tv is None or not av or av < _MIN_ATT:
            return None
        return round(tv / av, 3)

    def eff(t):
        return {
            "games": t.get("games"),
            "pass_epa": _per_play(t.get("pass_epa"), t.get("pass_attempts")),
            "rush_epa": _per_play(t.get("rush_epa"), t.get("rush_attempts")),
            "pass_cpoe": _f(t.get("pass_cpoe")),
            "sacks_suffered": t.get("sacks_suffered"),
            "def_sacks": t.get("def_sacks"),
            "def_ints": t.get("def_ints"),
            "fg_pct": _f(t.get("fg_pct")),
        }

    struct = {
        "matchup": f"{away} @ {home}",
        "game_id": game.get("id"),
        "commence_time": game.get("commence_time"),
        "market": {"spread": spread, "total": total, "home_ml": hml, "away_ml": aml},
        "efficiency": {"home": eff(h), "away": eff(a)},
        "meta": {
            "game_date": today_et(),
            "game_has_not_been_played": True,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "phase": "Phase 2 LIVE — EPA-matchup model + fantasy-aggregated Panel model",
        },
    }

    # 2026-08-09 Phase 2: merge in nfl_game_context predictions if available
    ctx = None
    if contexts:
        ctx = (contexts.get((home, away))
               or contexts.get((_short_team(home), _short_team(away)))
               or None)
    if ctx:
        struct["models"] = {
            # EPA-matchup model (per-game total using offense × opp defense)
            "matchup": {
                "projected_total": ctx.get('projected_total'),
                "projected_spread": ctx.get('projected_spread'),
                "home_pts": ctx.get('model_pred_home_points'),
                "away_pts": ctx.get('model_pred_away_points'),
            },
            # Panel model (fantasy-aggregated per-player projections)
            "panel": {
                "total": ctx.get('panel_pred_total'),
                "home_pts": ctx.get('panel_pred_home_pts'),
                "away_pts": ctx.get('panel_pred_away_pts'),
                "confidence": ctx.get('panel_confidence'),
                "source": ctx.get('panel_source'),
                "players_used": ctx.get('panel_players_used'),
                "injury_outs": ctx.get('panel_injury_outs'),
            },
        }
        struct["confluence"] = {
            "net": ctx.get('signal_confluence_net'),
            "cohort_tags": [_humanize_cohort_tag(t) for t in (ctx.get('cohort_tags') or [])],
        }
        struct["sweat"] = {
            "score": ctx.get('sweat_score'),
            "tier": ctx.get('sweat_tier'),
        }
        pp = ctx.get('primary_play')
        if pp:
            struct["primary_play"] = pp

        # 2026-09-12 DEPTH: also pass through select ctx fields so
        # input_snapshot serialization in upsert_jerry_read_nfl can
        # surface align_status chips, cohort tags, and a slim
        # team_snapshot on the NFL card. Without this the input_snapshot
        # fields were None because struct never included them —
        # Andy audit found 3 non-null keys vs MLB's 28. Now the card
        # can render alignment/cohort/team blocks whenever ctx has them.
        _align = ctx.get('align_status')
        if _align: struct['align_status'] = _align
        # Slim signals blob — pull only useful non-personal fields
        _sig = {
            'confluence_net': ctx.get('signal_confluence_net'),
            'cohort_tags': [_humanize_cohort_tag(t) for t in (ctx.get('cohort_tags') or [])],
            'sweat_score': ctx.get('sweat_score'),
            'sweat_tier': ctx.get('sweat_tier'),
            'panel_confidence': ctx.get('panel_confidence'),
            'close_total': ctx.get('close_total'),
            'close_spread': ctx.get('close_spread'),
        }
        # Only include if at least one value is real
        if any(v is not None for v in _sig.values()):
            struct['signals'] = {k: v for k, v in _sig.items() if v is not None}
        # Slim team_snapshot — Madden ratings, off/def rating, EPA/pg
        _KEEP_TEAM_FIELDS = (
            'madden_ovr','madden_off','madden_def','qb_madden_ovr','qb_top10_flag',
            'off_rating','pass_epa_pg','rush_epa_pg','pass_yds_pg','pass_tds_pg',
            'def_pass_ypg','def_rush_ypg','def_ppg','def_sacks_pg','def_ints_pg',
        )
        _team_snap = {}
        for side_ in ('away','home'):
            fields = {f: ctx.get(f'{side_}_{f}') for f in _KEEP_TEAM_FIELDS}
            fields = {k: v for k, v in fields.items() if v is not None}
            if fields: _team_snap[side_] = fields
        if _team_snap:
            struct['team_snapshot'] = _team_snap

        # 2026-09-07 ANTI-HALLUCINATION PRE-PARSE.
        # Before this block, Jerry got raw fields (`projected_spread: 2.38`,
        # `close_home_ml: 145`, `close_away_ml: -175`) and had to infer sign
        # conventions on his own. Result on 9/7 BAL @ IND:
        #   - "The model's pulling Baltimore ahead by 2.38 points" (WRONG —
        #     projected_spread is H+/A- so IND was actually favored by 2.38)
        #   - "money line odds (-180 Ravens, +150 Colts)" (WRONG — actual
        #     -175/+145; Jerry rounded/hallucinated)
        # Fix: pre-parse every directional value into an unambiguous English
        # string that Jerry MUST quote verbatim. No sign-convention math left
        # for the LLM. Passed as struct.pre_parsed_facts + surfaced at the
        # top of the model_context block so it's the FIRST thing Jerry sees.
        facts = {}
        # 2026-10-02 · sweat_score is PRICING DISTANCE, not confidence, and the
        # prompt hands over a key literally called `tier` — so the 10-02 Penn
        # State read wrote "Sweat Score of 60 reflects LIGHT_LEAN conviction"
        # on a pick whose conviction was 85. State the meaning as a hoisted
        # fact. See matchup_story.market_edge_fact.
        _mef = matchup_story.market_edge_fact(ctx.get('sweat_score'),
                                              ctx.get('sweat_tier'))
        if _mef:
            facts['market_edge_score'] = _mef
        # ── Starting-QB availability goes FIRST, ahead of the money line.
        # 2026-09-28, PHI @ CHI: nfl_injuries had carried 'Caleb Williams ·
        # Out · Hamstring (Strain)' since the 27th, and the read never
        # mentioned him — it argued the Over on Chicago offense built
        # entirely from Williams-era snaps. A ruled-out starting quarterback
        # is the largest single fact about a football game, so it is the
        # first thing Jerry sees and the note says outright that the model
        # numbers below it are stale.
        try:
            from nfl_qb_injury_gate import assess as _qb_assess
            _qbv = _qb_assess(ctx, SUPABASE_URL, SB_READ)
            if _qbv:
                facts["qb_injury_alert"] = _qbv['note']
                facts["qb_injury_status"] = (
                    f"{_qbv['team']} {_qbv['qb']} — {_qbv['status']}")
                # Machine-readable copy for the week-lock release check in
                # upsert_jerry_read_nfl, which has no `ctx` in scope. Same
                # verdict, one lookup, no second definition. Slimmed to the
                # two fields that check needs — the full verdict carries an
                # `all` list whose contents already appear in the note, and
                # dumping it into the prompt would just repeat itself.
                struct['_qb_injury'] = {'severity': _qbv['severity'],
                                        'qb': _qbv['qb']}
        except ImportError:
            pass
        # ── Money line — verbatim, no rounding. ML SIGN IS THE ONLY UNAMBIGUOUS
        # DIRECTION SIGNAL: negative = favorite (giving vig), positive = dog.
        # We derive fav/dog from ML, then attribute the spread number to the
        # correct team. Do NOT trust close_spread's sign to identify who's
        # favored — it varies by data source (some feeds store the away-team
        # line, some store the home-team line). ML is universal.
        aml = ctx.get('close_away_ml'); hml = ctx.get('close_home_ml')
        _fav_team = _dog_team = None
        _fav_ml = _dog_ml = None
        if aml is not None and hml is not None:
            aml_i, hml_i = int(aml), int(hml)
            if aml_i < 0 and hml_i > 0:
                _fav_team, _dog_team = away, home
                _fav_ml, _dog_ml = aml_i, hml_i
            elif hml_i < 0 and aml_i > 0:
                _fav_team, _dog_team = home, away
                _fav_ml, _dog_ml = hml_i, aml_i
            # If both ML same sign or both zero (rare), leave fav/dog null
            facts["moneyline_verbatim"] = f"{away} {aml_i:+d} / {home} {hml_i:+d}"
            if _fav_team:
                facts["moneyline_favorite"] = f"{_fav_team} at {_fav_ml:+d}"
                facts["moneyline_dog"]      = f"{_dog_team} at {_dog_ml:+d}"
        # ── Spread — attribute the spread MAGNITUDE to the ML-identified fav ──
        sp = ctx.get('close_spread')
        if sp is not None and _fav_team is not None:
            mag = abs(float(sp))
            facts["market_spread_verbatim"] = f"{_fav_team} {-mag:+.1f} / {_dog_team} {+mag:+.1f}"
            facts["market_favors"] = f"{_fav_team} by {mag:.1f} points"
        elif sp is not None:
            # No ML to disambiguate — report raw with WARNING
            facts["market_spread_verbatim"] = f"spread {float(sp):+.1f} (raw — ML not available to identify favorite)"
        # ── Model direction — model_pred_*_points is SOURCE OF TRUTH ──
        # projected_spread comes from a different lens in the pipeline (v3-era
        # signed number) and doesn't always match model_pred_home - model_pred_away.
        # BAL @ IND example: projected_spread=2.38 but model_pred=26.6/25.1
        # (margin 1.5). Don't feed Jerry the projected_spread number alone —
        # the derived-from-scores string is unambiguous and Jerry can quote it.
        hp = ctx.get('model_pred_home_points')
        ap = ctx.get('model_pred_away_points')
        if hp is not None and ap is not None:
            hp_f, ap_f = float(hp), float(ap)
            model_winner = home if hp_f > ap_f else away
            model_loser  = away if hp_f > ap_f else home
            margin = abs(hp_f - ap_f)
            facts["model_favors"] = (
                f"{model_winner} by {margin:.1f} points "
                f"({home} {hp_f:.1f} vs {away} {ap_f:.1f})"
            )
            # Edge vs market — how much more/less does the model favor the fav?
            if _fav_team:
                # market margin for fav (positive)
                mkt_margin = abs(float(sp)) if sp is not None else None
                # model margin for fav (positive if model agrees, negative if model likes dog)
                model_margin_for_fav = (hp_f - ap_f) if _fav_team == home else (ap_f - hp_f)
                if mkt_margin is not None:
                    edge_pts = model_margin_for_fav - mkt_margin
                    _edge_team = None
                    if edge_pts >= 0.5:
                        _edge_team = _fav_team
                        facts["edge_side"] = f"{_fav_team} — model favors them by {abs(edge_pts):.1f} MORE points than market"
                    elif edge_pts <= -0.5:
                        _edge_team = _dog_team
                        facts["edge_side"] = f"{_dog_team} — model has {_fav_team} winning by less than market ({abs(edge_pts):.1f} pt gap → take {_dog_team} with points)"
                    else:
                        facts["edge_side"] = f"none — model and market within {abs(edge_pts):.1f} pt"
                    # 2026-10-02 · see matchup_story.reconcile_edge_side.
                    # edge_side is model-vs-market SPREAD; the call can come
                    # from an LR override or the signal ensemble. When they
                    # name different teams, the "→ take X with points" text
                    # — hoisted into the VERBATIM-quote contract ABOVE the
                    # ENGINE PICK block — made the read argue the losing side
                    # of its own pick. Measured 64.7% of comparable NCAAF
                    # games (145/224); same code path here.
                    _edge_fix = matchup_story.reconcile_edge_side(
                        ctx, home, away, _edge_team, facts.get("edge_side"))
                    if _edge_fix:
                        facts["edge_side"] = _edge_fix
        elif ctx.get('projected_spread') is not None:
            # 2026-09-24. This branch used to hand over a bare
            # projected_spread plus a "DO NOT interpret" warning. A number
            # in the prompt gets used, and the warning is not a lock:
            #
            #   KC @ MIA   projected_spread -8.83, market -10.5
            #              read published "the model projects an 8.83-point
            #              edge"   — the edge is 1.67
            #   SEA @ WAS  projected_spread -5.45, market -7.0
            #              read published "a 5.45-point edge"
            #              — the edge is 1.55
            #
            # Both numbers were real; both were relabelled from *projected
            # spread* into *edge*, overstating our advantage 5x and 3.5x on
            # live plays. A stub looks unfinished; this looks authoritative
            # and is wrong.
            #
            # So compute the edge here rather than leaving subtraction to
            # the writer. Both numbers come from the same pipeline
            # convention, so their difference is meaningful even without
            # the points split, and naming the wrong reading explicitly is
            # what keeps it out of the prose.
            ps_f = float(ctx.get('projected_spread'))
            if sp is not None:
                edge_pts = abs(ps_f - float(sp))
                toward = (_dog_team if abs(ps_f) < abs(float(sp)) else _fav_team) or 'the model side'
                facts["model_vs_market"] = (
                    f"model line {ps_f:+.2f} vs market {float(sp):+.2f} → "
                    f"{edge_pts:.1f}-point edge toward {toward}. "
                    f"THE EDGE IS {edge_pts:.1f}. {abs(ps_f):.2f} is the model's "
                    f"projected spread and must never be called an edge."
                )
            else:
                facts["model_coverage_thin"] = (
                    "no market line to compare against — do not quote a model "
                    "number or describe any edge for this game."
                )
        # ── Total — resolve ONE canonical projection to cite; label others clearly ──
        # Panel and projected_total are DIFFERENT lenses. Jerry was double-citing
        # them as if they were one number (9/13 ARI @ LAC: "42.48 vs 46.5" AND
        # "39.95 combined score" in same read). Give him one canonical.
        pt = ctx.get('projected_total'); panel = ctx.get('panel_pred_total')
        if pt is not None or panel is not None:
            # Canonical: prefer projected_total (EPA-matchup, the primary lens).
            canonical = pt if pt is not None else panel
            canonical_source = "EPA-matchup model" if pt is not None else "Panel model"
            facts["total_canonical"] = f"{float(canonical):.2f} (per {canonical_source})"
            if pt is not None and panel is not None and abs(float(pt) - float(panel)) > 0.5:
                facts["total_secondary_lens"] = (
                    f"Panel model separately projects {float(panel):.2f}. "
                    f"If citing both, label them: EPA-matchup {float(pt):.2f} · Panel {float(panel):.2f}. "
                    "DO NOT quote them as the same projection."
                )
            # Market delta
            if ctx.get('close_total') is not None:
                delta = float(canonical) - float(ctx['close_total'])
                facts["total_market_delta"] = (
                    f"Model {float(canonical):.2f} vs market {float(ctx['close_total']):.1f} — "
                    f"{'OVER lean' if delta > 0 else 'UNDER lean'} of {abs(delta):.2f} pts"
                )
        # ── Sweat score vs pick tier disambiguation ──
        sw_score = ctx.get('sweat_score'); sw_tier = ctx.get('sweat_tier')
        pp_tier = (pp or {}).get('tier') if pp else None
        if sw_score is not None and pp_tier:
            if sw_tier != pp_tier:
                facts["tier_note"] = (
                    f"GAME sweat score is {sw_score} ({sw_tier}) but PICK tier is {pp_tier}. "
                    "These are different — sweat = game-level signal density, "
                    "pick tier = per-market conviction after juice caps. "
                    "Do NOT conflate. If citing sweat, add 'the specific pick is [pp_tier] tier'."
                )
        # ══ 2026-09-27 · NAME THE TEAM YOU ARE ACTUALLY DESCRIBING ══
        #
        # Andy, on BAL @ DAL: "Jerry's second paragraph is headed
        # 'Baltimore's pass D,' then describes Dallas's pass defense."
        # It opened "Defensively, Baltimore's pass D ranks 14th in EPA
        # allowed" and then cited "Dallas allows 6.36 yards per attempt
        # over its last three" as if continuing about Baltimore.
        #
        # The facts block interleaves both teams, so a sentence that opens
        # on one team and continues with the other's numbers reads as
        # fluent and is completely wrong. That is the most dangerous kind
        # of error here: the prose is the part users trust most and the
        # part no downstream check validates.
        # ══ 2026-09-28 · QUOTE THE NUMBER THE CARD IS SHOWING ══
        #
        # QA on PHI @ CHI: "Jerry's stats don't match the table. Jerry says
        # rush EPA 9.773 (2nd); the table shows 0.140 (3rd). Jerry says PHI
        # allows 126 rush yards per game (30th); the table shows 111 (29th)."
        #
        # Correct, and the cause is not a data bug — it is two legitimately
        # different numbers presented as one. nfl_game_context runs every
        # team stat through _nfl_blend_pg, which BLENDS the current season
        # with the prior one, weighted by games played:
        #
        #     w = cur_games / NFL_BLEND_UNTIL_GAMES
        #     CHI rush yds:  0.667 * 212.5 (2026) + 0.333 * ~144.5 (2025)
        #                    = 189.82
        #
        # That blend is the RIGHT input for a model in week 3 — it stops a
        # two-game sample swinging a projection. It is the WRONG number to
        # put in prose, because a reader comparing it to the Team Stats
        # table sees 189.82 against 212.5 and concludes one of them is
        # broken.
        #
        # nfl_game_context.py already computes a _nfl_blend_label to
        # disclose this, and writes it to home_stats_blend_label — a column
        # that DOES NOT EXIST in the schema. So the disclosure is built and
        # silently discarded on every run.
        #
        # Rather than add a caption nobody reads, Jerry is now handed the
        # SAME current-season values the table renders, straight from
        # team_stats_rolling, with rank and league size. Prose and table can
        # no longer disagree because they read one store.
        #
        # GAMES PLAYED is included for a second reason: the same card said
        # "PHI games OVER 100.0% this season" off a two-game sample. A rate
        # with no denominator is how that happens.
        try:
            _tsr = {}
            _r = requests.get(
                f'{SUPABASE_URL}/rest/v1/team_stats_rolling',
                params={'select': 'team,stat_key,raw_value,rank,league_size',
                        'sport': 'eq.NFL',
                        'team': f'in.({home},{away})',
                        'limit': '400'},
                headers=SB_READ, timeout=20)
            if _r.status_code == 200 and isinstance(_r.json(), list):
                for _x in _r.json():
                    _tsr.setdefault(_x['team'], {})[_x['stat_key']] = {
                        'value': _x.get('raw_value'),
                        'rank': _x.get('rank'),
                        'of': _x.get('league_size'),
                    }
            if _tsr:
                facts["displayed_team_stats"] = _tsr
                facts["stat_source_rule"] = (
                    "displayed_team_stats holds the EXACT values and ranks "
                    "the Team Stats table on this card is showing, for the "
                    "current season only. Quote THESE when citing a team "
                    "stat. Other numbers in this payload are blended with "
                    "last season to stabilise the model early in the year, "
                    "so they will not match the table and must not be "
                    "quoted as this season's figure. Every rank is 'n of "
                    "league_size' — use that form, never a bare ordinal."
                )
        except Exception:
            pass

        # Games played, so no rate gets quoted without its denominator.
        try:
            _gp_h = (int(ctx.get('home_season_ats_wins') or 0)
                     + int(ctx.get('home_season_ats_losses') or 0)
                     + int(ctx.get('home_season_ats_pushes') or 0))
            _gp_a = (int(ctx.get('away_season_ats_wins') or 0)
                     + int(ctx.get('away_season_ats_losses') or 0)
                     + int(ctx.get('away_season_ats_pushes') or 0))
            if _gp_h or _gp_a:
                facts["games_played"] = {home: _gp_h, away: _gp_a}
                facts["small_sample_rule"] = (
                    f"{home} has played {_gp_h} game(s) and {away} "
                    f"{_gp_a} this season. NEVER state a season rate as a "
                    f"percentage off a sample this small — '100% of games "
                    f"went OVER' on two games is not a trend. Give the raw "
                    f"count ('both games went over') or omit it."
                )
        except Exception:
            pass

        facts["team_attribution_rule"] = (
            f"EVERY stat belongs to exactly one team: {away} (away) or "
            f"{home} (home). Name the team in the SAME sentence as its "
            f"number. Never open a sentence or paragraph about one team "
            f"and then cite the other's figures inside it. If a paragraph "
            f"compares both, name each team at each number. Re-read each "
            f"sentence and confirm the team named owns the stat quoted."
        )
        # Companion to the L3/L5 window notes attached per player. Windows
        # of three or five games run back into the prior season this early,
        # so "last three" is not automatically "this season".
        facts["rolling_window_rule"] = (
            "L3/L5 labels carry their own composition, e.g. "
            "'L3 (3g: 2 in 2026 + 1 prior)'. Describe the window exactly as "
            "labelled. Do NOT call a window 'this season' unless the label "
            "says all its games are current-season, and never compare a "
            "season figure against a cross-season window without saying so."
        )
        if facts:
            struct["pre_parsed_facts"] = facts

    _home_abbrev = _short_team(home) or home
    _away_abbrev = _short_team(away) or away

    # 2026-09-13 Phase 2 read enrichment: attach QB1/RB1/WR1/WR2/TE1 with
    # L3/L5/season stats per team. Names come from volume-leader detection
    # in nfl_player_stats (fetch_key_players_rolling). Jerry can now cite
    # specific numbers per position ("Herbert 265 pass yds/game L5, 65%
    # completion; Hampton 12 carries/game L3") instead of the current
    # generic prose. Skip block if either team has no rolling data
    # (rookie-heavy squad, early Week 1) — better to omit than fabricate.
    # NOTE: attached BEFORE injuries so injury-tagging can cross-reference.
    _kp_home = _kp_away = None
    if key_players:
        _kp = {}
        _kp_home = key_players.get(_home_abbrev) or key_players.get(home)
        _kp_away = key_players.get(_away_abbrev) or key_players.get(away)
        if _kp_home: _kp['home'] = _kp_home
        if _kp_away: _kp['away'] = _kp_away
        if _kp:
            struct['key_players'] = _kp

    # 2026-09-13 Phase 1 read enrichment: attach current-week Q/D/OUT
    # injuries per team. Team codes match nfl_injuries.team column (32
    # standard NFL abbrevs). Away/home team names from the Odds API can
    # be full ("Cleveland Browns"), so map via _short_team for lookup.
    # Includes only skill positions and key defense — see KEEP_POS in
    # fetch_current_nfl_injuries.
    #
    # 2026-09-13 STARTER TAGGING (v2 refinement — Andy 9/13):
    # A 3rd-string QB going OUT (Dillon Gabriel CLE) is not a
    # read-worthy fact. Cross-reference against KEY PLAYERS block:
    # if injured player's name matches QB1/RB1/WR1/WR2/TE1 slot for
    # THEIR team, tag as `role='STARTER'` so the prompt knows to
    # feature them. Otherwise mark `role='DEPTH'` — still listed for
    # completeness but Jerry is instructed NOT to lead with them.
    def _starter_names_for(kp_side: dict | None) -> set:
        if not isinstance(kp_side, dict): return set()
        out = set()
        for slot in ('qb', 'rb1', 'wr1', 'wr2', 'te1'):
            entry = kp_side.get(slot)
            if isinstance(entry, dict) and entry.get('name'):
                out.add(entry['name'].strip().lower())
        return out

    def _tag_injury_list(injury_list: list, starter_names: set) -> list:
        tagged: list = []
        for item in injury_list or []:
            if not isinstance(item, dict): continue
            nm = (item.get('name') or '').strip().lower()
            role = 'STARTER' if nm in starter_names else 'DEPTH'
            tagged.append({**item, 'role': role})
        # Sort STARTER first, then by existing status ordering
        tagged.sort(key=lambda x: (0 if x.get('role') == 'STARTER' else 1,
                                    x.get('name') or ''))
        return tagged

    if injuries:
        _inj = {}
        _home_list = injuries.get(_home_abbrev) or injuries.get(home) or []
        _away_list = injuries.get(_away_abbrev) or injuries.get(away) or []
        _home_starters = _starter_names_for(_kp_home)
        _away_starters = _starter_names_for(_kp_away)
        _home_tagged = _tag_injury_list(_home_list, _home_starters)
        _away_tagged = _tag_injury_list(_away_list, _away_starters)
        # Trim: keep ALL starters + first N depth entries so noise stays down
        DEPTH_CAP = 8
        _home_final = ([x for x in _home_tagged if x.get('role') == 'STARTER']
                       + [x for x in _home_tagged if x.get('role') == 'DEPTH'][:DEPTH_CAP])
        _away_final = ([x for x in _away_tagged if x.get('role') == 'STARTER']
                       + [x for x in _away_tagged if x.get('role') == 'DEPTH'][:DEPTH_CAP])
        if _home_final: _inj['home'] = _home_final
        if _away_final: _inj['away'] = _away_final
        if _inj:
            struct['injuries'] = _inj

    # 2026-09-13 Phase 4 read enrichment: attach team-level pace + yards
    # rolling stats per side. Jerry can cite "LAC 64 plays/gm L3, 335 total
    # yds/gm" — the team unit context the current reads lack.
    if team_pace:
        _tp = {}
        _home_tp = team_pace.get(_home_abbrev) or team_pace.get(home)
        _away_tp = team_pace.get(_away_abbrev) or team_pace.get(away)
        if _home_tp: _tp['home'] = _home_tp
        if _away_tp: _tp['away'] = _away_tp
        if _tp:
            struct['team_rolling'] = _tp

    # 2026-09-13 Phase 5 read enrichment: attach team defensive splits.
    # YPA/YPC allowed, sacks/gm, pass+rush TD allowed per team L3/L5/season.
    # Jerry can now cite matchup edges from BOTH sides: "JAX offense
    # averaging 360 yds/gm vs CLE defense allowing 340 yds/gm" — full
    # analyst context.
    if team_defense:
        _td_ = {}
        _home_td = team_defense.get(_home_abbrev) or team_defense.get(home)
        _away_td = team_defense.get(_away_abbrev) or team_defense.get(away)
        if _home_td: _td_['home'] = _home_td
        if _away_td: _td_['away'] = _away_td
        if _td_:
            struct['team_defense'] = _td_

    # 2026-09-13 Phase 5b: surface weather from ctx as a first-class
    # section. temp + wind exist on nfl_game_context (from nfl_weather_pull)
    # but were buried inside the JSON dump. Materiality flags (wind
    # >=15mph or temp <=32F) flag when weather actually shifts the game.
    if ctx:
        _temp = ctx.get('temp')
        _wind = ctx.get('wind')
        if _temp is not None or _wind is not None:
            _w = {'temp_f': _temp, 'wind_mph': _wind}
            _material_reasons = []
            try:
                if _wind is not None and float(_wind) >= 15:
                    _material_reasons.append(f"wind {float(_wind):.0f}mph")
                if _temp is not None and float(_temp) <= 32:
                    _material_reasons.append(f"temp {float(_temp):.0f}F")
            except (TypeError, ValueError):
                pass
            _w['material'] = bool(_material_reasons)
            _w['material_reasons'] = _material_reasons
            struct['weather'] = _w

    # 2026-12-29 - THE DOC'S PRESENTATION, AS DATA ---------------------
    # One renderer in the app consumes this for every sport, so all five
    # look alike by construction. Guarded on `ctx` because NFL resolves it
    # by (home, away) name lookup, which can miss.
    if ctx:
        try:
            import factor_view as _FV
            import factor_forms as _FF
            _forms = _forms_for(str(ctx.get('game_date') or ''))
            _fa = _forms.get(ctx.get('away_team'), _FF.Form())
            _fh = _forms.get(ctx.get('home_team'), _FF.Form())
            struct['factor_view'] = _FV.build_view('NFL', ctx, _fa, _fh)
        except Exception as e:
            print(f'  factor_view not built for {ctx.get("game_id")}: '
                  f'{type(e).__name__}: {e}')

    struct["casual_summary"] = _build_casual_summary(struct)
    return struct


def _short_team(name):
    """Full team name -> the abbreviation every NFL table here stores.

    2026-12-29 · Delegates to `nfl_teams.canon` instead of keeping a fourth
    hand-copy of the map. The copy that used to live here spelled the Rams
    'LAR', which **exists in no table in this pipeline** (nfl_game_context
    19 'LA' vs 0 'LAR'; player_stats 28 vs 0; injuries 25 vs 0; team_stats
    8 vs 0), so the context, models, key-player and injury lookups all
    missed on all 19 Rams games this season -- silently, since a missed
    `.get` just returns None and the keys are simply absent.

    `nfl_teams.py` was written on 2026-10-04 and its docstring names THIS
    function and THIS bug by name. The note sat there for nearly three
    months because the copy here was never deleted. `nfl_weekly_starters`
    had the identical bug and fixed it on 2026-10-01. A fifth copy would
    rot the same way, so there is now one map and four readers of it.

    Returns the name unchanged when unknown, as the old copy did -- the
    call sites below rely on a truthy return.
    """
    if not name:
        return None
    try:
        from nfl_teams import canon
    except Exception:
        return name
    return canon(name) or name


def _build_model_lean(m_total, p_total, struct):
    """2026-08-25: replaces the prior hardcoded 'no game model active —
    market-based' string that misled Jerry into writing market-only prose
    on NFL games where Panel + EPA-matchup models were actually populated.
    Cites whichever models are present so Jerry can reason across them."""
    parts = []
    try:
        if p_total is not None:
            parts.append(f'Panel projects {float(p_total):.1f} total')
    except (TypeError, ValueError):
        pass
    try:
        if m_total is not None:
            parts.append(f'EPA-matchup {float(m_total):.1f}')
    except (TypeError, ValueError):
        pass
    conf_net = (struct.get('confluence') or {}).get('net')
    if conf_net is not None:
        parts.append(f'confluence net {conf_net}')
    if parts:
        return ' · '.join(parts)
    return 'market-based (Panel + EPA models pending for this game)'


def render_prompt(templates, struct):
    # 2026-08-09: Phase 2 confidence copy depends on whether per-game models
    # actually populated (models block present with real numbers).
    models = struct.get('models') or {}
    m_total = (models.get('matchup') or {}).get('projected_total')
    p_total = (models.get('panel') or {}).get('total')
    if m_total or p_total:
        confidence_tier = (
            f"PHASE 2 LIVE — EPA-matchup model total {m_total} · "
            f"Panel model total {p_total} · confluence {struct.get('confluence',{}).get('net')}. "
            "Reason across both models + market."
        )
    else:
        confidence_tier = "MARKET — model data not yet available for this game."
    # 2026-09-07 v3: hoist pre_parsed_facts OUT of the JSON dump and into a
    # plain-English "CONFIRMED FACTS" block at the TOP of the sport_context.
    # V2 still had a spread-attribution bug (BAL @ IND regen wrote
    # "Colts -3.5" when BAL was the ML favorite -175 → BAL -3.5). Root:
    # Jerry saw both `pre_parsed_facts` AND raw `market.spread` in the same
    # JSON dump and sometimes re-derived from the raw signed number instead
    # of consuming the pre-parsed English string. Fix: put the pre-parsed
    # facts BEFORE the JSON, in prose form, with strict "quote verbatim"
    # framing. Also strip market.spread + home_ml + away_ml from the JSON
    # dump so the only path to those numbers is via pre_parsed_facts.
    _struct_for_json = dict(struct)
    _pf = _struct_for_json.pop('pre_parsed_facts', None)
    if _pf:
        # Redact ambiguous raw fields — force Jerry through the parsed strings.
        if 'market' in _struct_for_json and isinstance(_struct_for_json['market'], dict):
            _mkt = dict(_struct_for_json['market'])
            for _k in ('spread', 'home_ml', 'away_ml'):
                _mkt.pop(_k, None)
            _struct_for_json['market'] = _mkt
    # 2026-09-13: away/home defined early so injury_block + key_players_block
    # can use them for team-name labels. Prior code assigned inside a later
    # scope which broke Phase 1 injury rendering when reached first.
    _matchup = struct.get("matchup") or " @ "
    if ' @ ' in _matchup:
        away, home = _matchup.split(" @ ", 1)
    else:
        away, home = '', ''
    facts_block = ""
    if _pf:
        _lines = ["CONFIRMED FACTS (source of truth — quote these VERBATIM in prose, do not re-derive from other fields):"]
        for _k in ['moneyline_verbatim', 'moneyline_favorite', 'moneyline_dog',
                   'market_spread_verbatim', 'market_favors',
                   'model_favors', 'model_favors_ambiguous',
                   'edge_side',
                   'total_canonical', 'total_secondary_lens', 'total_market_delta',
                   'market_edge_score',
                   'tier_note']:
            if _pf.get(_k):
                _lines.append(f"  - {_k}: {_pf[_k]}")
        # 2026-09-26 · the WRITING CONSTRAINTS the NCAAF reads already got,
        # ported after Andy found the identical failures on an NFL card.
        # Each line exists because a specific sentence shipped:
        #   #7  "Deshaun Watson's been locked in L3 ... That efficiency is
        #       real even on a two-game sample." The label claims three
        #       games and the next clause admits there are two — and the
        #       recent-schedule tab agrees: "Early season — 2 games logged".
        #   #12 "304.67 pass yards" — five significant figures on a
        #       two-game average.
        #   #20 "Away averages 8.53 penalties/game — undisciplined" is the
        #       LEAD argument for the pick, off two games, with no n, and
        #       the stats table shows penalty YARDS so the reader cannot
        #       cross-check it anywhere on the card.
        _lines.append("")
        _lines.append("WRITING CONSTRAINTS (each has shipped as a real "
                      "error on an NFL card):")
        _lines.append("  - Never write an L3 / L5 / last-N label when fewer "
                      "games than that have been played. State the real "
                      "number of games, or omit the window entirely.")
        _lines.append("  - Round to the precision the sample supports: one "
                      "decimal at most for a per-game average. '304.67 pass "
                      "yards' over two games is false precision.")
        _lines.append("  - Any rate you LEAD an argument with must carry its "
                      "sample size, e.g. '8.5 penalties a game (2 games)'. "
                      "Do not build the case for a pick on a two-game number.")
        _lines.append("  - Never invent a numeric threshold, hit rate or "
                      "cohort condition. Quote only figures given above.")
        _lines.append("  - Plain analyst register, and no model version "
                      "strings ('v3', 'v4') in user-facing prose.")
        facts_block = "\n".join(_lines) + "\n\n"
    # 2026-09-13 Phase 1 read enrichment: INJURY REPORT block hoisted above
    # the JSON. When a STARTER (QB1/RB1/WR1/WR2/TE1 per KEY PLAYERS) is
    # OUT or Doubtful, ESPN-caliber prose leads with that fact. Depth
    # injuries are still listed for completeness but Jerry is told NOT
    # to feature them in the read.
    #
    # 2026-09-13 STARTER TAGGING (v2 — Andy 9/13): each entry carries
    # role='STARTER' or role='DEPTH', cross-referenced against KEY
    # PLAYERS during build_struct. Fixes weird "Dillon Gabriel (3rd string
    # QB) OUT" surface. STARTER rows are grouped and rendered first with
    # explicit "[STARTER]" tag; DEPTH rows follow with "[depth]" tag and
    # explicit instruction NOT to lead with them.
    injury_block = ""
    _inj = struct.get('injuries') or {}
    if _inj:
        _away_short, _home_short = away, home
        _lines = [
            "INJURY REPORT (verified from official reports — cite STARTER injuries by name if relevant to the pick, lead with any [STARTER] OUT/Doubtful. Depth injuries listed for completeness — do NOT feature them in prose unless they materially change the depth chart):"
        ]
        for _label, _side in (('away', 'away'), ('home', 'home')):
            _team_inj = _inj.get(_side) or []
            if not _team_inj: continue
            _team_name = _away_short if _side == 'away' else _home_short
            _starters = [x for x in _team_inj if x.get('role') == 'STARTER']
            _depth = [x for x in _team_inj if x.get('role') != 'STARTER']
            _lines.append(f"  {_team_name}:")
            if _starters:
                for _item in _starters:
                    _n = _item.get('name'); _p = _item.get('pos')
                    _s = _item.get('status'); _b = _item.get('body_part') or 'undisclosed'
                    _lines.append(f"    [STARTER] {_n} ({_p}) — {_s} · {_b}")
            else:
                _lines.append("    [STARTER] (all starters healthy)")
            if _depth:
                _lines.append("    [depth — do NOT lead with these; only cite if they materially change the depth chart]:")
                for _item in _depth:
                    _n = _item.get('name'); _p = _item.get('pos')
                    _s = _item.get('status'); _b = _item.get('body_part') or 'undisclosed'
                    _lines.append(f"      - {_n} ({_p}) — {_s} · {_b}")
        injury_block = "\n".join(_lines) + "\n\n"

    # 2026-09-13 Phase 2 read enrichment: KEY PLAYERS block. Hoisted like
    # INJURY REPORT so Jerry always sees position-leader rolling stats
    # before diving into the JSON. Only prints positions actually present
    # (skip missing rb1/te1 quietly). L3 numbers are what matter for
    # "hot right now" language; season for baseline. Prose must cite
    # these numbers verbatim — NO invented stats.
    #
    # 2026-09-13 v4 STALE FLAG: each position may carry `stale=true`
    # meaning the leader has NO current-season data (stats reflect
    # prior team / prior season). Prompt marks these as [PRIOR-SEASON]
    # so Jerry frames citations as "averaged X in 2025" rather than
    # implying it's current form.
    key_players_block = ""
    _kp = struct.get('key_players') or {}
    if _kp:
        _lines = ["KEY PLAYERS (rolling stats — cite these VERBATIM when discussing skill players. Do not invent stats or player names not shown here. Entries tagged [PRIOR-SEASON] have no current-season data — frame stats as historical baseline, not current form):"]
        for _side_label, _side in ((away, 'away'), (home, 'home')):
            _team_kp = _kp.get(_side) or {}
            if not _team_kp: continue
            _lines.append(f"  {_side_label}:")
            def _stale_tag(entry):
                return ' [PRIOR-SEASON]' if entry.get('stale') else ''

            _qb = _team_kp.get('qb')
            if _qb:
                _n = _qb.get('name'); _l3 = _qb.get('l3') or {}; _l5 = _qb.get('l5') or {}; _sea = _qb.get('season') or {}
                _lines.append(
                    f"    QB1 {_n}{_stale_tag(_qb)}: {_qb.get('l3w','L3')} {_l3.get('cmp_pct')}% on {_l3.get('att')} att, "
                    f"{_l3.get('yds')} pass yds/g, {_l3.get('td')} TD / {_l3.get('int')} INT · "
                    f"L5 {_l5.get('cmp_pct')}% {_l5.get('yds')} yds/g · "
                    f"season {_sea.get('games')}g {_sea.get('cmp_pct')}% {_sea.get('yds')} yds/g {_sea.get('td')} TD/g"
                )
            _rb1 = _team_kp.get('rb1')
            if _rb1:
                _n = _rb1.get('name'); _l3 = _rb1.get('l3') or {}; _l5 = _rb1.get('l5') or {}; _sea = _rb1.get('season') or {}
                _lines.append(
                    f"    RB1 {_n}{_stale_tag(_rb1)}: {_rb1.get('l3w','L3')} {_l3.get('car')} car/g at {_l3.get('ypc')} YPC, {_l3.get('yds')} rush yds/g, "
                    f"{_l3.get('rec')}/{_l3.get('tgt')} rec on targets · "
                    f"L5 {_l5.get('car')} car/g {_l5.get('yds')} yds/g · "
                    f"season {_sea.get('games')}g {_sea.get('yds')} yds/g {_sea.get('rush_td')} rush TD/g"
                )
            for _key, _label in (('wr1', 'WR1'), ('wr2', 'WR2'), ('te1', 'TE1')):
                _wr = _team_kp.get(_key)
                if not _wr: continue
                _n = _wr.get('name'); _l3 = _wr.get('l3') or {}; _l5 = _wr.get('l5') or {}; _sea = _wr.get('season') or {}
                _lines.append(
                    f"    {_label} {_n}{_stale_tag(_wr)}: {_wr.get('l3w','L3')} {_l3.get('rec')}/{_l3.get('tgt')} for {_l3.get('yds')} yds/g, {_l3.get('td')} TD/g · "
                    f"L5 {_l5.get('rec')}/{_l5.get('tgt')} for {_l5.get('yds')} yds/g · "
                    f"season {_sea.get('games')}g {_sea.get('yds')} yds/g"
                )
        key_players_block = "\n".join(_lines) + "\n\n"

    # 2026-09-13 Phase 4 read enrichment: TEAM PACE block. Team-level
    # rolling averages (plays/gm, pass/rush yds/gm, sacks taken/gm).
    # Gives Jerry team-unit context to complement per-player KEY PLAYERS.
    team_pace_block = ""
    _tp = struct.get('team_rolling') or {}
    if _tp:
        _lines = ["TEAM PACE (rolling — cite verbatim when discussing team-level offense/defense pressure):"]
        for _side_label, _side in ((away, 'away'), (home, 'home')):
            _team_tp = _tp.get(_side) or {}
            _l3 = _team_tp.get('l3') or {}
            _l5 = _team_tp.get('l5') or {}
            _sea = _team_tp.get('season') or {}
            if not _l3 and not _sea: continue
            _lines.append(f"  {_side_label}:")
            if _l3:
                _lines.append(
                    f"    L3: {_l3.get('plays_pg')} plays/g "
                    f"({_l3.get('pass_att_pg')} pass att, {_l3.get('rush_att_pg')} rush att) · "
                    f"{_l3.get('total_yds_pg')} tot yds/g "
                    f"({_l3.get('pass_yds_pg')} pass + {_l3.get('rush_yds_pg')} rush) · "
                    f"{_l3.get('sacks_taken_pg')} sacks taken/g"
                )
            if _l5:
                _lines.append(
                    f"    L5: {_l5.get('plays_pg')} plays/g · "
                    f"{_l5.get('total_yds_pg')} tot yds/g"
                )
            if _sea:
                _lines.append(
                    f"    Season ({_sea.get('games')}g): {_sea.get('plays_pg')} plays/g · "
                    f"{_sea.get('total_yds_pg')} tot yds/g · "
                    f"{_sea.get('sacks_taken_pg')} sacks taken/g"
                )
        team_pace_block = "\n".join(_lines) + "\n\n"

    # 2026-09-13 Phase 5 read enrichment: TEAM DEFENSE block. Per-team
    # opponent-perspective aggregates (YPA/YPC allowed, sacks/g, TD
    # allowed). Complements TEAM PACE (offense) with defense.
    team_defense_block = ""
    _tdf = struct.get('team_defense') or {}
    if _tdf:
        _lines = ["TEAM DEFENSE (opponent-perspective rolling — cite verbatim for matchup edges. YPA/YPC allowed = per-attempt vs this defense):"]
        for _side_label, _side in ((away, 'away'), (home, 'home')):
            _tside = _tdf.get(_side) or {}
            _l3 = _tside.get('l3') or {}
            _sea = _tside.get('season') or {}
            if not _l3 and not _sea: continue
            _lines.append(f"  {_side_label} defense:")
            if _l3:
                _lines.append(
                    f"    L3: {_l3.get('pass_ypa_allowed')} YPA allowed, "
                    f"{_l3.get('pass_yds_pg_allowed')} pass yds/g allowed, "
                    f"{_l3.get('pass_td_pg_allowed')} pass TD/g · "
                    f"{_l3.get('rush_ypc_allowed')} YPC allowed, "
                    f"{_l3.get('rush_yds_pg_allowed')} rush yds/g allowed, "
                    f"{_l3.get('rush_td_pg_allowed')} rush TD/g · "
                    f"{_l3.get('sacks_pg')} sacks/g generated"
                )
            if _sea:
                _lines.append(
                    f"    Season ({_sea.get('games')}g): {_sea.get('pass_ypa_allowed')} YPA · "
                    f"{_sea.get('rush_ypc_allowed')} YPC · "
                    f"{_sea.get('sacks_pg')} sacks/g"
                )
        team_defense_block = "\n".join(_lines) + "\n\n"

    # 2026-09-13 Phase 6: ENGINE PICK + LR SHADOW block. The single
    # most-important addition. Prior state: Jerry saw primary_play
    # buried inside the JSON dump, wrote prose from his own analysis,
    # then defer_call_to_ensemble_nfl overwrote the CALL fields at
    # write time. Result: prose could argue for one side while the
    # badge showed another (Andy 9/13 concern: "how is prose matching
    # to primary play?"). Fix: hoist the engine pick to the TOP of the
    # context so Jerry knows the pick BEFORE writing, and instruct him
    # to defend that side rather than derive his own. LR shadow shown
    # alongside so agreement/disagreement is explicit.
    engine_block = ""
    pp = struct.get('primary_play') if isinstance(struct.get('primary_play'), dict) else None
    if pp:
        _e_tier = str(pp.get('tier') or '').upper()
        _e_market = pp.get('type')
        _e_side = pp.get('side')
        _e_label = pp.get('label')
        _e_conv = pp.get('conviction')
        _e_sub = pp.get('sub')
        # LR shadow within primary_play
        _lr_ml = pp.get('_lr_ml_shadow') or {}
        _lr_total = pp.get('_lr_total_shadow') or {}
        _lr_ml_p = _lr_ml.get('p_home_win') if isinstance(_lr_ml, dict) else None
        _lr_tot_p = _lr_total.get('p_over') if isinstance(_lr_total, dict) else None
        # Mirror defer_call_to_ensemble_nfl COVERAGE→LEAN promotion:
        # COVERAGE with conv>=60 + valid market/side/label is a real pick
        # displayed as LEAN, NOT a PASS. Without this, borderline picks
        # would render as PASS in the engine block while the defer
        # promoted them to LEAN on the card — badge/prose mismatch again.
        _COVERAGE_LEAN_FLOOR = 60
        _valid_pick_shape = (_e_market in ('ml', 'spread', 'rl', 'total')
                             and _e_side and _e_label)
        _cov_promotable = (_e_tier == 'COVERAGE'
                           and isinstance(_e_conv, (int, float))
                           and int(_e_conv) >= _COVERAGE_LEAN_FLOOR
                           and _valid_pick_shape)
        if _cov_promotable:
            _e_tier = 'LEAN'  # display as LEAN, same as defer_call_to_ensemble
        _is_pass = (_e_tier in ('COVERAGE', 'PASS', 'SKIP')) or not _valid_pick_shape
        if _is_pass:
            _pass_reason = _e_sub or 'no publishable edge'
            engine_block = (
                f"ENGINE PICK: PASS (tier={_e_tier}, conv={_e_conv}). "
                f"Reason: {_pass_reason}. "
                f"Your prose must explain the PASS — do NOT argue for a side. "
                f"The card will show 'Pass' and the read is the explanation.\n\n"
            )
        else:
            _lines = [
                f"ENGINE PICK (source of truth — your prose MUST argue FOR this side; do not derive a different pick):",
                f"  {_e_label} · market={_e_market} · side={_e_side} · tier={_e_tier} · conv={_e_conv}",
            ]
            if _e_sub:
                _lines.append(f"  Engine reason: {_e_sub}")
            # ══ A FLIPPED PICK MUST BE ARGUED AS A FADE OF OUR OWN NUMBER ══
            # Andy: "if were flipping we need ot make sure jerry read matches".
            # flip_football_spreads.py rewrites primary_play; this block is
            # what the prose argues from. Without the disclosure Jerry sells
            # the flipped side as the engine's own call, and a user who saw
            # the original pick -- or reads the Receipts tab, where the
            # receipt is frozen on the original side -- gets a silent
            # reversal. The flip is defensible on the measurement; hiding it
            # is not.
            # 2026-11-14: any flip marker, not just this one (flip_markers.py).
            _flip = flip_record(pp)
            if isinstance(_flip, dict):
                _lines.append(
                    f"  *** THIS IS A DELIBERATE FADE OF OUR OWN ENGINE. The "
                    f"engine's original call was {_flip.get('label')} "
                    f"(tier={_flip.get('tier')}) and we are now on the "
                    f"OPPOSITE side. Basis: {_flip.get('basis')}. Your prose "
                    f"MUST say plainly, in one sentence, that we are fading "
                    f"our own earlier number on this game and why -- do not "
                    f"present the flipped side as the engine's own read.")
                if _flip.get('receipt_frozen_on_original'):
                    _lines.append(
                        "  Our published receipt for this game is frozen on "
                        "the ORIGINAL side and will grade there, so the "
                        "record scores our worse side. Do not claim a record "
                        "or a closing-line edge for this pick.")
            if _lr_ml_p is not None:
                try:
                    _pv = float(_lr_ml_p)
                    _lr_side = 'HOME' if _pv >= 0.55 else ('AWAY' if _pv < 0.45 else 'PASS')
                    _agrees = _lr_side == str(_e_side).upper()
                    _lines.append(
                        f"  LR shadow (ML): p_home_win={_pv:.2f} → {_lr_side} "
                        f"({'AGREES' if _agrees else 'DISAGREES' if _lr_side != 'PASS' else 'NEUTRAL'} with engine)"
                    )
                except (TypeError, ValueError):
                    pass
            if _lr_tot_p is not None:
                try:
                    _pv = float(_lr_tot_p)
                    _lr_tside = 'OVER' if _pv >= 0.55 else ('UNDER' if _pv < 0.45 else 'PASS')
                    _lines.append(f"  LR shadow (total): p_over={_pv:.2f} → {_lr_tside}")
                except (TypeError, ValueError):
                    pass
            engine_block = "\n".join(_lines) + "\n\n"

    # 2026-09-13 Phase 5b: WEATHER block. Small but distinct — Jerry
    # should cite weather ONLY when material (wind >=15mph or temp <=32F).
    # Non-material weather goes in the block as "not material — do not
    # cite" so Jerry doesn't reach for it to fabricate an angle on a
    # calm 65-degree game.
    weather_block = ""
    _w = struct.get('weather') or {}
    if _w:
        _temp = _w.get('temp_f')
        _wind = _w.get('wind_mph')
        if _w.get('material'):
            _reasons = ' + '.join(_w.get('material_reasons') or [])
            weather_block = (
                f"WEATHER (material — cite this): temp {_temp}F, wind {_wind}mph. "
                f"Triggers: {_reasons}. "
                f"Consider UNDER lean per LEAD SIGNAL HIERARCHY item 4.\n\n"
            )
        else:
            weather_block = (
                f"WEATHER (not material — do NOT cite unless dome vs outdoor matters): "
                f"temp {_temp}F, wind {_wind}mph.\n\n"
            )

    context_block = (
        facts_block
        + engine_block       # 2026-09-13 Phase 6: engine pick above all data
        + injury_block
        + key_players_block
        + team_pace_block
        + team_defense_block
        + weather_block
        + "NFL GAME CONTEXT (analytical — do not search for scores; when raw fields conflict with CONFIRMED FACTS above, the facts win):\n"
        + json.dumps(_struct_for_json, indent=2, default=str)
    )
    m = struct["market"]
    away, home = struct["matchup"].split(" @ ")

    # 2026-09-16 analyst-mode branch. When struct['_analyst_facts'] is set
    # (populated in the main loop when analyst_gate() is true for this
    # game), use the analyst rules template with {FACTS_JSON} injected.
    # Otherwise the current quant template renders as before.
    analyst_facts = struct.get('_analyst_facts')
    if analyst_facts and templates.get('rules_analyst'):
        rules_body = templates['rules_analyst'].replace(
            '{FACTS_JSON}', json.dumps(analyst_facts, indent=2, default=str))
    else:
        rules_body = templates['rules']

    return (
        templates["wrapper"]
        .replace("{today_et}", now_et_human())
        .replace("{away_team}", away)
        .replace("{home_team}", home)
        .replace("{commence_time_et}", struct.get("commence_time") or "soon")
        .replace("{sport}", "NFL")
        .replace("{sweat_score}", "—")
        .replace("{sweat_tier_label}", "")
        .replace("{spread_str}", str(m.get("spread") or "N/A"))
        .replace("{total_str}", str(m.get("total") or "N/A"))
        .replace("{model_lean}", _build_model_lean(m_total, p_total, struct))
        .replace("{confidence_tier}", confidence_tier)
        .replace("{tournament_floor_note}", "")
        .replace("{full_score_context}", "")
        .replace("{model_context}", "")
        .replace("{sport_context}", context_block)
        .replace("{sport_rules}", rules_body)
        .replace("{universal_rules}", templates["universal"])
        .replace("{data_quality_note}", "")
    )


def call_claude(prompt):
    """Delegates to anthropic_guard so a dead key stops the run.

    ── WHY (2026-09-29) ──
    anthropic_guard.py was written 2026-09-28 for precisely this and NOTHING
    imported it. Proven by running it: the local key is the revoked one, and
    this generator answered a 401 "API key is invalid" — the most fatal error
    the API has — by printing a warning, skipping the game, doing that six more
    times, and EXITING 0. A workflow step reports success having written zero
    reads.

    That is the guard's own docstring describing itself: "the run wrote 50
    reads, silently abandoned 15, and EXITED 0 ... the failure mode this repo
    keeps rediscovering." Writing the module did not fix anything; importing it
    does. A fatal error now raises FatalLLMError on the FIRST call and is
    deliberately not caught, so the run dies loudly instead of greenly.

    Transient failures (429/5xx/timeout) still return None after backoff, so
    every existing skip-and-continue path behaves exactly as before.
    """
    return _guarded_call(prompt, MODEL, max_tokens=800, timeout=30,
                         api_key=ANTHROPIC_API_KEY)

def parse_nfl_synthesis(raw: str) -> dict:
    """Parse NFL Jerry LLM output (2026-08-06). Mirrors MLB's parse_synthesis
    from generate_jerry_synthesis.py — same SHORT/LONG/CALL contract now
    that seed_nfl_game_read_prompt has been updated.

    Returns:
      {
        'short_read': str,
        'long_read': str,
        'call_market': str | None,      # ml/spread/total/pass
        'call_side': str | None,        # HOME/AWAY/OVER/UNDER
        'call_line': float | None,
        'call_text': str | None,
        'conviction': int | None,       # 0-100
      }

    Falls back gracefully on malformed output — missing CALL block just
    means we store prose only (like pre-Phase 2 behavior).
    """
    import re as _re
    # 2026-09-13 v2: accept both `---NAME---` and `**NAME**` delimiters.
    # Claude sometimes emits bold-markdown headers instead of the triple-
    # dash form the template asks for (verified on KC @ DEN generation
    # 9/13: full 300-word LONG section rendered under **LONG** with a `---`
    # separator between). Prior regex required `---NAME---` and silently
    # returned None on the bold form → entire prose lost. Broader delimiter
    # matches either variant, still stops at the next known section header.
    def _section(name):
        # 2026-09-16 FIX: lookahead only terminates on the REAL section
        # names (SHORT/LONG/CALL), not on any all-caps markdown block.
        # Analyst-writeup prompt uses **MATCHUP**, **FORM**, **CONTEXT**,
        # **READ** as sub-headers inside LONG — old regex treated them as
        # section terminators and returned empty long_read → upsert fell
        # back to raw narrative → Layer F saw truthy long_read that was
        # actually the whole raw dump. Explicit terminator list fixes it.
        _term = r"(?=---(?:SHORT|LONG|CALL)---|\*\*(?:SHORT|LONG|CALL)\*\*|$)"
        # Try triple-dash first (template canonical form)
        m = _re.search(rf"---{name}---\s*(.*?){_term}", raw, _re.S)
        if m: return m.group(1).strip()
        # Fallback: bold-markdown header (**NAME**)
        m = _re.search(rf"\*\*{name}\*\*\s*(.*?){_term}", raw, _re.S)
        return m.group(1).strip() if m else None

    short = _section("SHORT") or ""
    long_ = _section("LONG") or ""
    call_block = _section("CALL") or ""

    # Strip markdown for robust field extraction (Jerry sometimes writes **MARKET:** **ml**)
    call_block = _re.sub(r"\*+", "", call_block)
    call_block = _re.sub(r"_+", "", call_block)

    def _field(field):
        m = _re.search(rf"\**{field}\**\s*:\s*(.+?)(?=\n\**[A-Z_]+\**\s*:|$)",
                        call_block, _re.S)
        if not m: return None
        val = m.group(1).strip()
        val = _re.sub(r"^[*_\s]+|[*_\s]+$", "", val)
        return val or None

    market = (_field("MARKET") or "").lower() or None
    side = (_field("SIDE") or "").upper() or None
    if side == "NULL": side = None
    line_raw = _field("LINE")
    try:
        line = float(line_raw) if line_raw and line_raw.lower() != "null" else None
    except ValueError:
        line = None
    call_text = _field("CALL_TEXT")
    conv_raw = _field("CONVICTION")
    try:
        conviction = max(0, min(100, int(_re.sub(r"\D", "", conv_raw or "")))) if conv_raw else None
    except ValueError:
        conviction = None

    _VALID_MARKETS = {'ml', 'spread', 'rl', 'total', 'prop', 'lean', 'pass', None}
    if market not in _VALID_MARKETS:
        print(f"  ⚠ parser invalid NFL call_market {market!r} — nulling")
        market = None; side = None
    _VALID_SIDES = {'HOME', 'AWAY', 'OVER', 'UNDER', None}
    if side not in _VALID_SIDES:
        print(f"  ⚠ parser invalid NFL call_side {side!r} — nulling")
        side = None

    # 2026-09-16: smart-truncate short_read at last sentence boundary.
    # LLM occasionally writes multi-paragraph SHORT (ignoring the 40-60
    # word ask) → user sees text cut mid-word. Cap at 350ch respecting
    # sentence-end punctuation. Shared helper in jerry_reads_dual_write.
    try:
        from jerry_reads_dual_write import smart_truncate_short
        short = smart_truncate_short(short) if short else short
    except ImportError:
        pass
    return {
        "short_read": short,
        "long_read": long_,
        "call_market": market,
        "call_side": side,
        "call_line": line,
        "call_text": call_text,
        "conviction": conviction,
    }


_NFL_VALID_MARKETS = {'ml', 'rl', 'spread', 'total'}


def defer_call_to_ensemble_nfl(parsed: dict, struct: dict) -> dict:
    """Force NFL jerry_read.call_* to match primary_play at write time.

    2026-09-10 PERMANENT FIX for the chronic pick-vs-narrative mismatch bug.
    User pain (repeated across weeks): BAL@IND primary_play=BAL ML but
    Jerry narrative called OVER; BUF@HOU primary_play=BUF ML but Jerry
    called UNDER. Same class of bug MLB had in Aug — MLB fixed with
    defer_call_to_ensemble (generate_jerry_synthesis.py:609). NFL never
    got the same treatment so every soft-signal game shipped two
    different picks on the same card. This function ports the pattern.

    Rules:
    - Ensemble primary_play is the SOURCE OF TRUTH for the pick.
    - LLM's prose (short_read/long_read/conviction) is preserved as-is.
    - Only call_market/call_side/call_line/call_text are overwritten so
      the badge on the game card and the pick chip in the narrative
      always show the same thing.
    - When ensemble tier=COVERAGE/PASS/SKIP, force call_market='pass' +
      rewrite short_read to explain the pass ("Engine passed — no
      publishable edge") so we never surface a soft pick as a hero play.
    """
    pp = struct.get('primary_play') if isinstance(struct, dict) else None
    if not isinstance(pp, dict): return parsed
    market = str(pp.get('type') or '').lower()
    side = pp.get('side')
    label = pp.get('label')
    conviction = pp.get('conviction')
    line = pp.get('line')
    tier = str(pp.get('tier') or '').upper()
    # 2026-09-16: DROP the conv=60 floor on COVERAGE promotions. Andy
    # audited DET@BUF (COVERAGE conv=59): badge showed "Over 54.5"
    # (from primary_play.label) but Jerry chip showed "Pass" (because
    # the old floor demoted <60 COVERAGE to PASS). That's the exact
    # drift class we've been chasing all week. New rule: if
    # primary_play has a real label + side + valid market, jerry_reads
    # call_* mirrors it — badge and chip stay in sync regardless of
    # conviction. COVERAGE gets treated as LEAN for display; only true
    # PASS/SKIP tiers (no label) fall to the pass path.
    # 2026-09-23: widened from COVERAGE-only to ANY soft tier. MLB hit
    # the same wall on 09-23 — 8 of 16 games shipped "engine passed"
    # while carrying live picks, five of them PRIME, because a blind LR
    # model demoted them. The rule that matters is not which soft tier
    # was stamped, it is whether a pick EXISTS. If it does, show it and
    # let conviction carry the confidence.
    #
    # Safe because the record does not read this field: compute_surface
    # _records and aggregate_daily_records both filter on
    # primary_play.tier, so a soft-tier game stays out of the published
    # numbers regardless of what the read displays.
    _cov_promotable = (tier in ('COVERAGE', 'PASS', 'SKIP')
                       and market in _NFL_VALID_MARKETS and side and label)
    if _cov_promotable:
        # Treat as LEAN for display — the pick surfaces, badge/chip aligned
        tier = 'LEAN'
    # Engine PASS path — only when there's genuinely nothing to publish
    # (PASS/SKIP tier, or missing market/side/label). COVERAGE-with-label
    # now promotes above.
    if tier in ('PASS', 'SKIP') or market not in _NFL_VALID_MARKETS or not side or not label:
        engine_sub = str(pp.get('sub') or '').strip()
        new_short = (f'Engine passed — no publishable edge on this game. '
                     f'{engine_sub}' if engine_sub else 'Engine passed — no publishable edge on this game.')
        parsed['call_market'] = 'pass'
        parsed['call_side'] = None
        parsed['call_line'] = None
        parsed['call_text'] = 'Pass'
        parsed['conviction'] = 0
        # Preserve original short_read if it's genuinely analytical (long enough),
        # only replace when it's empty/short
        orig_short = (parsed.get('short_read') or '').strip()
        if len(orig_short) < 60:
            parsed['short_read'] = new_short[:2000]
        return parsed
    # Real pick — force the badge fields to match ensemble
    parsed['call_market'] = market
    parsed['call_side'] = str(side).upper()
    parsed['call_line'] = line
    parsed['call_text'] = label
    if isinstance(conviction, (int, float)):
        parsed['conviction'] = max(0, min(100, int(conviction)))
    return parsed


def _strip_markers(txt, fallback_key):
    """Shared marker + markdown stripper — imported so there is one copy.

    Local import (not module-scope) to match how this file already pulls
    smart_truncate_short, and so a missing helper degrades to unstripped text
    with a warning rather than failing the whole generator at import time.

    2026-09-24: also strips markdown emphasis. The app renders reads in a plain
    React Native <Text> with no markdown dependency, so "**MATCHUP:**" shows a
    subscriber four literal asterisks. Markers first, then emphasis — the
    marker strip re-parses the narrative and needs it in the parser's shape.
    """
    try:
        from jerry_reads_dual_write import (strip_section_markers,
                                            strip_markdown_emphasis)
    except Exception as _e:  # pragma: no cover
        print(f'  ⚠ read normalisers unavailable ({_e}) — '
              f'markers or markdown may reach the read')
        return txt
    return strip_markdown_emphasis(strip_section_markers(txt, fallback_key))


def upsert_jerry_read_nfl(game, struct, parsed, narrative,
                          _forced: bool = False):
    """Write structured NFL Jerry read to jerry_reads table (2026-08-06 Phase 2).
    Uses (sport, game_id, game_date) unique key. This is what the sweat card
    queries for game-side picks — parity with MLB path."""
    # 2026-09-10: enforce ensemble alignment BEFORE writing so badge + prose agree.
    parsed = defer_call_to_ensemble_nfl(parsed, struct)
    game_id = game.get('id')  # Odds API game id
    # 2026-09-24 DUPLICATE CARDS. The comment said "commence_time to
    # game_date ET" but the code just sliced the first ten characters of a
    # UTC timestamp, which is the UTC date. Every night game crosses
    # midnight UTC, so a Thursday 8:15pm ET kickoff is 00:15Z on Friday
    # and landed under the NEXT day:
    #
    #   ATL @ GB   kickoff 2026-09-25T00:15Z
    #              nfl_game_context says 2026-09-24 (ET, correct)
    #              jerry_reads got BOTH 09-24 and 09-25
    #
    # jerry_reads is keyed on (sport, game_id, game_date), so the two
    # dates are two rows for one game and the app shows the card twice.
    # Four games were duplicated this week — every Thursday, Sunday and
    # Monday night game.
    #
    # Convert to ET properly instead. ET is the date the context table and
    # the app both use, so this makes the key agree with everything else
    # rather than adding another reconciler.
    ct = _et_date_from_utc(game.get('commence_time')) or today_et()

    # 2026-09-16 WEEK-LOCK GUARD. Once we're past Thu 8am ET, existing
    # jerry_reads rows for the week are frozen. Skip write if a row
    # exists and week is locked. Override: NFL_UNLOCK_WEEK=1 env.
    # Skips are silent-safe — the row already in DB is what the app
    # renders. See nfl_week_write_locked() for the semantics.
    # ══ A FORCED REGEN MUST NOT MOVE THE PROSE AND LEAVE THE CALL ══
    # 2026-10-24. --force busts the jerry_cache Thu-lock above, so the prose
    # is rewritten; this guard then no-ops the structured write, so call_side
    # / call_line / call_text keep the OLD pick. The result is a read whose
    # paragraph argues one side under its own headline call naming the other
    # -- and it is silent, because "skips are silent-safe" is true only when
    # nothing else moved.
    #
    # Measured on 10-24: 4 NFL picks were flipped at source, --force
    # rewrote all 4 reads, and all 4 calls stayed on the abandoned side.
    #
    # A half-regeneration is worse than no regeneration. So a caller that
    # forced the prose for this game also writes the call. The lock still
    # holds for every unforced path, which is every cron.
    if nfl_week_write_locked() and not _forced:
        try:
            existing = sb_get('jerry_reads',
                              {'sport': 'eq.NFL',
                               'game_id': f'eq.{game_id}',
                               'game_date': f'eq.{ct}',
                               'select': 'id,short_read,long_read,'
                                         'prompt_version'})
            # ══ 2026-10-06 · A BRIDGE STUB IS NOT A READ ══
            # This test used to be "a non-empty short_read exists", and
            # sync_jerry_reads_from_ctx.py writes exactly that when the real
            # generator never covered a game: prompt_version
            # '<sport>_ctx_bridge_v1', a one-clause short_read built from
            # primary_play, no long_read, no input_snapshot.
            #
            # So the stub SATISFIED the lock and permanently blocked the real
            # read. Andy found it on CLE @ NYJ (2026-10-11), which renders as
            #   "CLE +2.5: CLE covering 66.70% ATS (2-1) · Away spread edge mc"
            # and nothing else. Week 5 traced exactly:
            #   11 full reads  2026-10-02 22:23-22:27  nfl_game_read_v2
            #    4 stubs       2026-10-06 20:14        nfl_ctx_bridge_v1
            #      (CLE@NYJ, BAL@ATL, IND@PIT, BUF@LA)
            # Those 4 games entered nfl_game_context after the 10-02 run; the
            # bridge swept them up, and from then on every real run skipped
            # them. 19 of 93 NFL reads since 09-01 are stubs, plus 53 NCAAF
            # and 14 NHL.
            #
            # The bridge is doing its job — something is better than a blank
            # card. The defect is that its output counted as the finished
            # article. A read now only locks the week if it has a long_read
            # AND did not come from the bridge, so the next run replaces a
            # stub with the real thing and still never churns a real read.
            _ex = existing[0] if existing else {}
            _is_stub = (not (_ex.get('long_read') or '').strip()
                        or str(_ex.get('prompt_version') or '')
                        .endswith('_ctx_bridge_v1'))
            if existing and (_ex.get('short_read') or '').strip() and _is_stub:
                print(f"  ♻️  bridge stub for {game_id} "
                      f"({_ex.get('prompt_version')}) — generating the real "
                      f"read over it")
            elif existing and (_ex.get('short_read') or '').strip():
                # 2026-09-28 · THE LOCK RELEASES ITSELF FOR A RULED-OUT QB.
                # nfl_week_write_locked's own docstring names the exception:
                # "NFL_UNLOCK_WEEK=1 env bypasses (emergency injury regen or
                # QB1 swap scenarios)". That hatch was designed and then left
                # as a manual env var, so it depended on somebody being at a
                # keyboard when the news broke. Nobody was on Saturday the
                # 27th, which is why the PHI @ CHI read argued the Over on
                # Chicago's offense without once naming Caleb Williams.
                #
                # Scope is deliberately narrow: release ONLY when a starting
                # QB is currently ruled out AND the frozen read does not
                # already say so. A read that already discloses it stays
                # frozen, so this cannot become a general-purpose unlock or
                # start churning reads every cron.
                _stale = False
                _v = (struct or {}).get('_qb_injury')
                if isinstance(_v, dict) and _v.get('severity') == 'out' and _v.get('qb'):
                    _surname = str(_v['qb']).split()[-1].lower()
                    if _surname not in (existing[0].get('short_read') or '').lower():
                        _stale = True
                if _stale:
                    print(f"  🔓 week-lock RELEASED for {game_id}: starting QB ruled "
                          f"out and the frozen read never mentions it — regenerating")
                else:
                    print(f"  🔒 week-locked: existing jerry_reads row for {game_id} — skip write "
                          f"(NFL_UNLOCK_WEEK=1 to override)")
                    return True
        except Exception:
            pass  # sb_get failure — let the write proceed (fail-safe)
    payload = {
        'sport': 'NFL',
        'game_id': game_id,
        'game_date': ct,
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'prompt_version': 'nfl_game_read_v2_2026-08-06',
        # 2026-09-12 DEPTH: was 2 keys (source, matchup) vs MLB's 28.
        # Andy complaint "NFL reads should be as deep as MLB". build_struct
        # now surfaces primary_play (LR shadow, ensemble sources, per-market
        # breakdown), align_status, signals (confluence/cohort/sweat/panel),
        # team_snapshot (Madden + EPA + defensive metrics), plus models
        # (matchup + panel projections) and pre_parsed_facts (Jerry's
        # anti-hallucination structured facts). App renders whatever keys
        # exist — additive/safe.
        'input_snapshot': {
            k: struct.get(k) for k in (
                'matchup', 'primary_play', 'align_status', 'signals',
                'team_snapshot', 'models', 'confluence', 'sweat',
                'pre_parsed_facts',
                # 2026-09-15 read enrichment: whitelist key_players + injuries.
                # Phase 2 code (9/13) attached these to struct via
                # fetch_key_players_rolling + fetch_current_nfl_injuries so
                # the LLM could cite QB1/RB1/WR1 stats + injury designations
                # by name — but this whitelist DROPPED them before write, so
                # 0/30 recent NFL reads had them in input_snapshot despite
                # the fetchers returning full data (32 teams of injuries,
                # per-team QB/RB1/WR1 with L3/L5/season aggregates). Adding
                # them here closes the loop; next generate_nfl_game_reads
                # run will persist the enriched snapshot and the LLM prompt
                # can reference them.
                'key_players', 'injuries',
                # 2026-09-24: the same whitelist trap, four more keys deep.
                # build_struct attaches team_rolling (team pace + yards
                # per game), team_defense, weather and _analyst_facts (the
                # PROVIDED_FACTS block analyst mode cites from) — none were
                # listed, so none reached input_snapshot.
                #
                # That is not a cosmetic gap. Grounding a published read
                # means checking its numbers against what the writer was
                # shown, and today 9 of 22 NFL reads carry a figure like
                # "122.5 rush yards per game" that appears nowhere in their
                # stored snapshot. Those are almost certainly real values
                # out of team_rolling, but with the snapshot incomplete
                # there is no way to tell a real citation from an invented
                # one — so every one of them has to be treated as suspect.
                #
                # A read we cannot audit is a read we cannot defend.
                'team_rolling', 'team_defense', 'weather', '_analyst_facts',
            ) if struct.get(k) is not None
        } | {'source': 'generate_nfl_game_reads'},
        # 2026-09-24 MARKER LEAK — fixed here, where it actually lives.
        #
        # These two fallbacks publish the RAW narrative when parse_synthesis
        # yields no section, and the raw narrative still carries its
        # ---SHORT--- / ---LONG--- markers. That is how three reads shipped
        # with short_read beginning "---SHORT---" followed by real prose.
        #
        # I had already "fixed" this once today by adding a guard inside
        # jerry_reads_dual_write.upsert_jerry_read and claiming it was the last
        # gate before the write. It was not: this function is a SEPARATE
        # writer that posts to jerry_reads directly and imports only
        # smart_truncate_short from that module. The guard never ran on the NFL
        # path, and the markers were back on the next generator run — the same
        # three reads, regenerated at 21:31 the same evening.
        #
        # strip_section_markers is now module-level in jerry_reads_dual_write
        # and both writers call the one implementation, rather than this file
        # getting a second copy that can drift from the first.
        'short_read': _strip_markers(
            parsed.get('short_read') or narrative[:500], 'short_read'),
        'long_read': _strip_markers(
            parsed.get('long_read') or narrative, 'long_read'),
        'call_text': parsed.get('call_text'),
        'call_market': parsed.get('call_market'),
        'call_side': parsed.get('call_side'),
        'call_line': parsed.get('call_line'),
        'call_odds_est': None,
        'conviction': parsed.get('conviction') or 0,
    }
    # == 2026-11-24 . THE PROSE MUST NOT SELL ANOTHER MARKET =============
    # Same guard as jerry_reads_dual_write.upsert_jerry_read, applied here
    # because THIS function is a separate writer -- exactly the trap the
    # 2026-09-24 marker-leak comment above records. NFL measured 0 of 199
    # side-market reads affected, so this is prevention, not a repair.
    try:
        from jerry_reads_dual_write import strip_other_market_directive
        _mkt = str(payload.get('call_market') or '').lower()
        _s, _cs = strip_other_market_directive(payload.get('short_read'), _mkt)
        _l, _cl = strip_other_market_directive(payload.get('long_read'), _mkt)
        if _cs or _cl:
            print(f'  * NFL {game_id}: prose asserted a bet the badge is not '
                  f'selling ({payload.get("call_text")!r}) -- cut '
                  f'{(_cs + _cl)!r}')
            payload['short_read'] = _s
            payload['long_read'] = _l
    except Exception as _og:                            # noqa: BLE001
        print(f'  ! other-market guard skipped ({_og})')
    r = requests.post(
        f'{SUPABASE_URL}/rest/v1/jerry_reads?on_conflict=sport,game_id,game_date',
        headers={**SB_WRITE, 'Prefer': 'resolution=merge-duplicates,return=minimal'},
        json=payload, timeout=15,
    )
    if r.status_code not in (200, 201, 204):
        print(f"  ⚠️ jerry_reads upsert failed {r.status_code}: {r.text[:200]}")
        return False
    return True


def upsert_read(game, struct, narrative, parsed=None, _forced=False):
    # 2026-09-02: Thu-lock cache key. Was per-day (game_read_<id>_<YYYY-MM-DD>)
    # which regenerated Jerry reads daily even on stable NFL slates. Now
    # per-week — key ties to the Thursday start of the NFL week. Subsequent
    # daily cron runs check the same key + skip. Fresh Thursday morning
    # generates the whole week; injury-triggered regen uses --force to
    # bust the specific game's cache.
    week_key = nfl_week_start_thu()
    key = f"game_read_{game.get('id')}_nfl_week_{week_key}"
    lock_iso = datetime.now(timezone.utc).isoformat()
    payload = {
        "game_id": key,
        "cache_key": key,
        "sport": "NFL",  # 2026-08-25 case fix — matches sport_registry convention
        "narrative": narrative,
        "data": json.dumps({**struct, "_locked_at": lock_iso, "_lock_week_thu": week_key}, default=str),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }
    # 2026-08-23: fixed on_conflict from cache_key to game_id,sport (matches
    # actual UNIQUE constraint on jerry_cache). Every re-run was silently
    # 409-ing after the first insert per game.
    r = requests.post(f"{SUPABASE_URL}/rest/v1/jerry_cache?on_conflict=game_id,sport", headers=SB_WRITE, json=payload, timeout=15)
    ok = r.status_code in (200, 201, 204)
    if not ok:
        print(f"  ⚠️ jerry_cache upsert failed {r.status_code}: {r.text[:300]}")

    # DUAL-WRITE (2026-08-06 Phase 2): also write structured pick to
    # jerry_reads so sweat card can rank it alongside MLB Jerry picks
    # by conviction. This is the missing piece that had NFL sitting at
    # "prose-only, no structured selection" until now.
    if parsed and parsed.get('short_read'):
        upsert_jerry_read_nfl(game, struct, parsed, narrative or '',
                              _forced=_forced)

    return ok


def run():
    force = "--force" in sys.argv
    limit = None
    if "--limit" in sys.argv:
        try:
            limit = int(sys.argv[sys.argv.index("--limit") + 1])
        except Exception:
            limit = None
    # 2026-09-02: --game-id filter for injury-triggered targeted regen.
    # nfl_injury_regen_check.py calls this with a specific game_id when
    # QB1 status changes post-Thu-lock. --force required alongside to
    # bust the existing week-lock for THAT game only.
    game_id_filter = None
    if "--game-id" in sys.argv:
        try:
            game_id_filter = sys.argv[sys.argv.index("--game-id") + 1]
        except Exception:
            game_id_filter = None

    print(f"=== NFL game reads {today_et()} ===")
    if game_id_filter:
        print(f"  --game-id filter: {game_id_filter} (targeted regen mode)")
    templates = load_templates()
    if not templates:
        sys.exit(1)

    games = fetch_odds_games()
    if not games:
        # ══ 2026-11-19 · A GREEN EXIT HID 26 BLANK CARDS FOR 18 DAYS ══════
        # This used to print and `return`, i.e. exit 0. The NFL read step in
        # nfl_pipeline.yml did not pass ODDS_API_KEY (the injury-regen step
        # calling this same script always did), so the fetch returned [] on
        # every cron, this branch fired, and run_step.sh recorded a 0-second
        # SUCCESS. sync_jerry_reads_from_ctx then wrote a bridge stub per
        # game -- short_read present, long_read EMPTY -- and game detail
        # renders long_read, so NFL cards were blank while
        # verify_read_coverage said 29/29 OK because it counts ROWS.
        #
        # season_gate_or_exit('NFL') already ran at import, so reaching here
        # IN SEASON is a wiring error, not an empty slate
        # (feedback_zero_rows_is_a_wiring_error,
        # feedback_green_step_that_writes_nothing). Name the likely cause and
        # fail, so the next occurrence is a red step instead of a quiet one.
        if not ODDS_API_KEY:
            print("  !! ODDS_API_KEY is not set — fetch_odds_games() cannot "
                  "return a slate. This is the 2026-11-19 defect: the step "
                  "is missing the key, NOT an empty slate.")
            sys.exit(2)
        print("  !! fetch_odds_games() returned NO games while the season "
              "gate says NFL is in season. Treating as a wiring error "
              "(odds feed down, key rejected, or sport key changed) rather "
              "than an empty slate.")
        sys.exit(2)
    # Filter to the window the app can actually display.
    # 2026-09-06: bumped 8→10 to reach Week 1 MNF (game 9/15 8pm ET was
    # 9+ days out on Sat morning runs — the fetch_nfl_contexts horizon
    # already extends to 12 days, this cutoff matched them).
    # 2026-09-29: 10 days was NOT enough and this is the bug that bit.
    # The app's "tomorrow" tab shows all of next play-week, which on a
    # WEDNESDAY reaches +13 days — next week's entire Sunday slate (14
    # games) sat past this cutoff with no read, every Wednesday, healing
    # itself by Friday. Now derived from season_calendar.read_horizon.
    from season_calendar import read_horizon
    _today_et = (datetime.now(timezone.utc) - et_shift()).date()
    _hz = read_horizon('NFL', on=_today_et)
    # End of the horizon DATE in ET = (date + 1 day) 00:00 ET = +04:00 UTC.
    cutoff = (datetime(_hz.year, _hz.month, _hz.day, tzinfo=timezone.utc)
              + timedelta(days=1, hours=4))
    games = [g for g in games if g.get("commence_time") and g["commence_time"] <= cutoff.isoformat()]
    # Apply game_id filter for targeted regen
    if game_id_filter:
        games = [g for g in games if g.get("id") == game_id_filter]
        if not games:
            print(f"  ⚠ game_id {game_id_filter} not in fetched odds list")
            return
    # ══ TARGETED REGEN AFTER A SOURCE FLIP ══
    # Same need as the NCAAF generator: a flipped primary_play leaves this
    # game's read arguing the side we just abandoned, and re-running the whole
    # Sunday slate through Claude to fix a handful of games is slow enough
    # that it does not happen. Reads the flip marker straight off the context
    # rows so the two scripts cannot disagree about which games moved.
    if "--flipped-only" in sys.argv:
        _flipped = set()
        for _c in (fetch_nfl_contexts() or {}).values():
            _pp = _c.get('primary_play') if isinstance(_c, dict) else None
            if isinstance(_pp, str):
                try:
                    _pp = json.loads(_pp)
                except ValueError:
                    _pp = None
            if was_flipped(_pp):   # any flip marker (flip_markers.py)
                _flipped.add(str(_c.get('game_id')))
        games = [g for g in games if str(g.get("id")) in _flipped]
        print(f"  --flipped-only: {len(_flipped)} flipped context row(s), "
              f"{len(games)} on the fetched slate")
        if not games:
            print("  nothing flipped in the read window — nothing to do.")
            return
    if not games:
        print("  No NFL games in the next 8 days.")
        return

    stats = fetch_team_stats()
    print(f"  {len(games)} game(s) | {len(stats)} team stat rows")

    # 2026-08-09 Phase 2: pull per-game context (model + Panel predictions)
    contexts = fetch_nfl_contexts()
    print(f"  Phase 2 contexts loaded: {len(contexts)}")

    # 2026-09-13 Phase 1 read enrichment: current-week injuries per team.
    # Wired into build_struct so every game read has structured Q/D/OUT
    # context. Grounds Jerry's prose to concrete injury facts (prevents
    # "Frank Thomas"-class hallucinated player names) AND surfaces
    # critical outages the current reads miss (e.g. ARI RB1 James Conner
    # OUT foot Wk2 2026 was invisible until this wiring).
    injuries_by_team = fetch_current_nfl_injuries()

    # 2026-09-13 Phase 2 read enrichment: key-players L3/L5/season roster.
    # QB1/RB1/WR1/WR2/TE1 identified by rolling volume + agg stats. Wired
    # into build_struct so Jerry cites concrete per-position numbers
    # instead of generic "the offense has been efficient" prose. Combined
    # with injuries block, gives ESPN-analyst caliber source material.
    key_players_by_team = fetch_key_players_rolling()

    # 2026-09-13 Phase 4 read enrichment: team-level L3/L5/season pace +
    # yards rolling stats derived from nfl_player_stats sums. Unlocks
    # concrete team-pace citations ("LAC 64 plays/gm L3, 335 total yds/gm")
    # so Jerry can talk about the offense as a unit, not just individual
    # position leaders.
    team_pace_by_team = fetch_team_pace_rolling()

    # 2026-09-13 Phase 5 read enrichment: team defensive splits (vs pass,
    # vs run) derived from opponent-perspective aggregation. Jerry can
    # now cite "JAX defense allowing 6.2 YPA and 4.3 YPC L3" — the
    # matchup context that separates ESPN-caliber analysis from generic
    # "solid defense" phrasing.
    team_defense_by_team = fetch_team_defensive_splits()

    # 2026-09-02: Thu-lock — cache key ties to NFL week's Thursday start.
    # Subsequent-day runs check same key, find it, skip. Only Thursday
    # morning cron generates fresh (or manual --force for injury regen).
    week_key = nfl_week_start_thu()
    print(f"  Thu-lock week: {week_key}")

    done = 0
    for g in games:
        struct = build_struct(g, stats, contexts=contexts, injuries=injuries_by_team,
                              key_players=key_players_by_team,
                              team_pace=team_pace_by_team,
                              team_defense=team_defense_by_team)
        away, home = struct["matchup"].split(" @ ")
        key = f"game_read_{g.get('id')}_nfl_week_{week_key}"
        if not force:
            if sb_get("jerry_cache", {"cache_key": f"eq.{key}", "select": "cache_key"}):
                # ══ 2026-09-28 · THE THU-LOCK RELEASES FOR A RULED-OUT QB ══
                # This is the lock that actually held PHI @ CHI. There are
                # TWO Thursday locks: this jerry_cache key check, which skips
                # the game before a prompt is ever built, and a second one
                # inside upsert_jerry_read_nfl that guards the write. The
                # write guard is unreachable for any game already generated,
                # because this one skips first — so a release belongs here.
                #
                # The comment above already names the intended escape hatch,
                # "or manual --force for injury regen", which is the same
                # manual-only pattern as NFL_UNLOCK_WEEK: correct in design,
                # dependent on somebody running it. Caleb Williams was ruled
                # out on Saturday the 27th and the Monday read still argued
                # the Over on Chicago's offense without naming him.
                #
                # Narrow on purpose, and self-limiting: release only when a
                # starting QB is CURRENTLY ruled out AND the frozen read does
                # not already name him. The regenerated read does name him,
                # so the next run finds nothing stale and the lock holds
                # again. No churn, and no general-purpose unlock.
                _rel = False
                _qbi = struct.get('_qb_injury') or {}
                if _qbi.get('severity') == 'out' and _qbi.get('qb'):
                    try:
                        _ex = sb_get('jerry_reads',
                                     {'sport': 'eq.NFL',
                                      'game_id': f"eq.{g.get('id')}",
                                      'select': 'short_read'})
                        _txt = ' '.join((e.get('short_read') or '') for e in (_ex or []))
                        if str(_qbi['qb']).split()[-1].lower() not in _txt.lower():
                            _rel = True
                    except Exception:
                        pass        # lookup failed — keep the lock, don't churn
                if _rel:
                    print(f"  🔓 {away} @ {home}: Thu-lock RELEASED — {_qbi['qb']} "
                          f"ruled out and the frozen read never mentions him")
                else:
                    print(f"  • {away} @ {home}: locked (Thu {week_key}), skip")
                    continue

        # 2026-09-16 analyst-writeup v1 gate. When enabled for this game,
        # build PROVIDED_FACTS from team_situational_records +
        # team_stats_rolling + nfl_injuries and stash in struct so
        # render_prompt swaps to the analyst rules template. Off = the
        # current quant path runs unchanged.
        analyst_mode = False
        try:
            from analyst_facts import analyst_gate, build_provided_facts
            gid_for_gate = str(g.get('id') or '')
            if analyst_gate('NFL', gid_for_gate):
                # Look up the persisted ctx row. build_struct() uses the
                # same (home,away) → (_short_team) fallback (line 972),
                # so try that first.
                ctx_for_facts = None
                if contexts:
                    ctx_for_facts = (contexts.get((home, away))
                                     or contexts.get((_short_team(home), _short_team(away))))
                    if not ctx_for_facts:
                        # Scan values for a matching home+away pair
                        for _c in contexts.values():
                            if not isinstance(_c, dict): continue
                            _ch = _c.get('home_team'); _ca = _c.get('away_team')
                            if _ch and _ca and (_ch == home or _short_team(_ch) == _short_team(home)) \
                               and (_ca == away or _short_team(_ca) == _short_team(away)):
                                ctx_for_facts = _c; break
                if not ctx_for_facts and gid_for_gate:
                    # 2026-09-16 last-resort: hit DB directly by game_id.
                    # Contexts dict misses when odds-API team name
                    # ("Los Angeles Rams") differs from ctx abbrev ("LA")
                    # in a way _short_team can't reconcile. game_id is
                    # the same across both sources, so a direct fetch
                    # always resolves.
                    try:
                        _r = requests.get(
                            f'{SUPABASE_URL}/rest/v1/nfl_game_context',
                            headers=SB_READ,
                            params={'game_id': f'eq.{gid_for_gate}',
                                    'select': 'game_id,home_team,away_team,'
                                              'close_spread,close_total,primary_play,'
                                              'projected_spread,projected_total,'
                                              'v4_spread,v4_total,'
                                              'home_rest,away_rest,div_game,'
                                              'roof,wind,temp,cohort_tags,'
                                              'season,week'},
                            timeout=10)
                        if _r.status_code == 200:
                            _rows = _r.json()
                            if isinstance(_rows, list) and _rows:
                                ctx_for_facts = _rows[0]
                    except Exception as _e:
                        print(f'  ⚠ direct ctx lookup failed: {_e}')
                if ctx_for_facts:
                    facts = build_provided_facts(ctx_for_facts, sport='NFL')
                    struct['_analyst_facts'] = facts
                    analyst_mode = True
                    print(f"  🧠 {away} @ {home}: analyst_writeup_v1 gate ON")
                else:
                    print(f"  ⚠ analyst gate on but no ctx row — falling back")
        except ImportError:
            pass

        prompt = render_prompt(templates, struct)
        narrative = call_claude(prompt)
        if not narrative:
            print(f"  • {away} @ {home}: no narrative — struct only")
        else:
            # 2026-09-12 cross-sport vocab scrub (see generate_ncaaf_game_reads
            # for full comment). Kills baseball/basketball/hockey terminology
            # leaked into NFL prose. Andy's "Texas bats last" catch in NCAAF
            # motivated this — same class LLM slip can hit NFL too.
            try:
                from generate_ncaaf_game_reads import _scrub_wrong_sport_vocab
                narrative, _redacted = _scrub_wrong_sport_vocab(narrative, sport='NFL')
                if _redacted > 3:
                    print(f"  ⚠ NFL vocab-scrub gutted {_redacted} sentences — skipping narrative")
                    narrative = None
            except Exception as _e:
                print(f"  ⚠ vocab-scrub import failed: {_e}")
        parsed = parse_nfl_synthesis(narrative) if narrative else {}

        # 2026-08-09: NFL number-hallucination hard-enforce (mirrors MLB
        # Jerry). Only checks numbers (sport-universal), not pitcher names.
        # If numbers hallucinated, retry once with corrective prompt; if
        # still bad, cap conviction to LEAN (55).
        if narrative and parsed.get('short_read') and parsed.get('long_read'):
            try:
                from validate_jerry_read import validate as _validate, build_corrective_prompt
                num_report = _validate(parsed.get('short_read'), parsed.get('long_read'), struct)
                if not num_report['is_valid']:
                    print(f"  ⚠ NFL num hallucination: {num_report.get('hallucinated_numbers',[])[:3]} — retry")
                    corrective = build_corrective_prompt(prompt, num_report, {'suspects': []})
                    narrative2 = call_claude(corrective)
                    if narrative2:
                        parsed2 = parse_nfl_synthesis(narrative2)
                        if parsed2.get('short_read') and parsed2.get('long_read'):
                            num2 = _validate(parsed2.get('short_read'), parsed2.get('long_read'), struct)
                            narrative = narrative2
                            parsed = parsed2
                            if num2['is_valid']:
                                print(f"  ✓ retry cleaned numbers")
                            elif (parsed.get('conviction') or 0) > 55:
                                parsed['conviction'] = 55
                                print(f"  🔒 conviction capped→55 (LEAN) due to unverified numbers: {num2.get('hallucinated_numbers',[])[:3]}")
            except ImportError:
                pass

        # 2026-09-16 LAYER F — analyst-mode strict cross-reference.
        # Runs AFTER number + retry above so we only Layer-F the surviving
        # prose. Confirmed mismatch = one corrective retry with the
        # mismatches spelled out. Still bad = fall back to quant template
        # (drop _analyst_facts + re-render + re-call), then RE-RUN the
        # number validator on the fallback so we never ship worse than
        # current behavior. Verified/unverifiable counts print for audit.
        if analyst_mode and narrative and parsed.get('short_read') and parsed.get('long_read'):
            try:
                from analyst_facts import scan_hallucinated_stats, auto_repair_epa_ambiguity
                # 2026-09-16 STEP 1 — deterministic auto-repair for the
                # bare-EPA ambiguity class. Beats LLM retry when the
                # fact resolves cleanly (rank matches off XOR def).
                short_before = parsed.get('short_read') or ''
                long_before = parsed.get('long_read') or ''
                short_after, s_repairs = auto_repair_epa_ambiguity(
                    short_before, struct['_analyst_facts'])
                long_after, l_repairs = auto_repair_epa_ambiguity(
                    long_before, struct['_analyst_facts'])
                if s_repairs or l_repairs:
                    parsed['short_read'] = short_after
                    parsed['long_read'] = long_after
                    n_reps = len(s_repairs) + len(l_repairs)
                    print(f"  🔧 Layer F auto-repaired {n_reps} EPA ambiguity/ies "
                          f"({', '.join(r[1] for r in (s_repairs + l_repairs))})")
                combined = f"{parsed.get('short_read')}\n\n{parsed.get('long_read')}"
                f_report = scan_hallucinated_stats(combined, struct['_analyst_facts'])
                cm = f_report['confirmed_mismatch']
                if cm:
                    _cm_short = [f"{c[0].strip()[:40]}→{c[1][:40]}" for c in cm[:3]]
                    print(f"  🚨 Layer F caught {len(cm)} stat mismatch(es): {_cm_short}")
                    # Corrective retry: append the specific mismatches to the
                    # prompt as an instruction to the LLM.
                    corrective_note = ("\n\n# CORRECTIVE — YOUR PREVIOUS ATTEMPT HAD STAT ERRORS\n"
                                       "You cited stats that don't match PROVIDED_FACTS. Fix them:\n"
                                       + "\n".join(f"  - {c[0].strip()} — {c[1]}"
                                                    for c in cm[:5])
                                       + "\nRe-write BOTH SHORT and LONG sections with only stats "
                                         "that appear in PROVIDED_FACTS. Return the same three-section format.")
                    retry_narr = call_claude(prompt + corrective_note)
                    if retry_narr:
                        retry_parsed = parse_nfl_synthesis(retry_narr)
                        if retry_parsed.get('short_read') and retry_parsed.get('long_read'):
                            retry_combined = f"{retry_parsed['short_read']}\n\n{retry_parsed['long_read']}"
                            retry_report = scan_hallucinated_stats(retry_combined, struct['_analyst_facts'])
                            if not retry_report['confirmed_mismatch']:
                                narrative = retry_narr; parsed = retry_parsed
                                print(f"  ✓ Layer F retry cleaned ({len(retry_report['verified'])} verified)")
                            else:
                                print(f"  🔻 Layer F retry still bad — fallback to quant template")
                                fallback_struct = dict(struct); fallback_struct.pop('_analyst_facts', None)
                                fallback_prompt = render_prompt(templates, fallback_struct)
                                fallback_narr = call_claude(fallback_prompt)
                                if fallback_narr:
                                    fallback_parsed = parse_nfl_synthesis(fallback_narr)
                                    if fallback_parsed.get('short_read'):
                                        narrative = fallback_narr; parsed = fallback_parsed
                                        print(f"  ↩︎ fell back to quant template")
                    else:
                        print(f"  ⚠ Layer F retry: claude returned nothing")
                else:
                    v = len(f_report.get('verified') or [])
                    uv = len(f_report.get('unverifiable') or [])
                    print(f"  ✓ Layer F clean · verified={v} unverifiable={uv}")
            except ImportError:
                pass

        # 2026-09-13 Phase 3 NFL name-hallucination validator. Scans
        # generated prose for Firstname Lastname patterns not in the
        # allowed whitelist (KEY PLAYERS + INJURY REPORT + QB name +
        # team roster from struct). Flags suspects, caps conviction to
        # LEAN (55) if any survive — hallucinated player names materially
        # damage trust and should never ride at STRONG+.
        if narrative and parsed.get('short_read') and parsed.get('long_read'):
            try:
                from validate_jerry_read import validate_nfl_player_names
                combined = f"{parsed.get('short_read')}\n\n{parsed.get('long_read')}"
                name_report = validate_nfl_player_names(combined, struct)
                if not name_report['valid'] and name_report['suspects']:
                    _susp = name_report['suspects'][:3]
                    print(f"  ⚠ NFL name hallucination: {_susp} "
                          f"(whitelist size={name_report['whitelist_size']})")
                    if (parsed.get('conviction') or 0) > 55:
                        parsed['conviction'] = 55
                        print(f"  🔒 conviction capped→55 (LEAN) due to unverified player names: {_susp}")
            except ImportError:
                pass  # validator not installed — skip gracefully

        if upsert_read(g, struct, narrative or "", parsed=parsed,
                       _forced=force):
            call_str = ''
            if parsed.get('call_market'):
                call_str = f" · {parsed.get('call_text') or parsed['call_market']} ({parsed.get('conviction') or '-'})"
            print(f"  ✓ {away} @ {home}{call_str}")
            done += 1
        if limit and done >= limit:
            break

    print(f"=== wrote {done} NFL game reads ===")


if __name__ == "__main__":
    run()
