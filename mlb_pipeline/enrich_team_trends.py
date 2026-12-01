"""Universal team_season_trends → game_context enrichment (2026-08-17).

For today's games in a given sport, joins team_season_trends onto
per-game ctx rows so playbook signals can read via ctx.home_season_cover_pct etc.

Sport-universal: MLB / NFL / NCAAF / NCAAB / NBA.

Runs AFTER pull_teamrankings_trends.py (source data current) and AFTER
<sport>_game_context.py (rows exist to patch).

CLI:
  python enrich_team_trends.py --sport NCAAF
  python enrich_team_trends.py --sport NFL --date 2026-09-08
  python enrich_team_trends.py --all
  python enrich_team_trends.py --sport MLB --dry-run
"""
from __future__ import annotations
import argparse, os, re, sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

SB = os.environ['SUPABASE_URL']; KEY = os.environ['SUPABASE_KEY']
H_READ  = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json', 'Prefer': 'return=minimal'}

CTX_TABLE = {
    'MLB':   'mlb_game_context',
    'NFL':   'nfl_game_context',
    'NCAAF': 'ncaaf_game_context',
    'NCAAB': 'ncaab_game_context',
    'NBA':   'nba_game_context',
}

#: Where a finished game's score lives, per sport. Used only to refuse
#: enriching a game that is already over -- see run_for_sport.
RESULTS_TABLE = {
    'MLB':   'mlb_game_results',
    'NFL':   'nfl_game_results',
    'NCAAF': 'ncaaf_game_results',
    'NCAAB': 'ncaab_game_results',
    'NBA':   'nba_game_results',
    'NHL':   'nhl_game_results',
}


def _norm(name: str) -> str:
    if not name: return ''
    s = name.lower().strip()
    s = re.sub(r'\bstate\b', 'st', s)
    s = re.sub(r'\buniversity\b', '', s)
    s = re.sub(r'\bcollege\b', '', s)
    # 2026-08-20: MLB alias table added because teamrankings uses
    # short forms ("Chi Sox", "Chi Cubs") + city-only names ("Arizona",
    # "Boston") while game_context stores full names ("Chicago White Sox",
    # "Chicago Cubs", "Arizona Diamondbacks", "Boston Red Sox"). Zero
    # matches at MLB pre-fix. Explicit aliases override normalization.
    MLB_ALIASES = {
        'arizona diamondbacks': 'arizona', 'atlanta braves': 'atlanta',
        'baltimore orioles': 'baltimore', 'boston red sox': 'boston',
        'chicago cubs': 'chicubs', 'chicago white sox': 'chisox',
        'chi cubs': 'chicubs', 'chi sox': 'chisox', 'chi white sox': 'chisox',
        'cincinnati reds': 'cincinnati', 'cleveland guardians': 'cleveland',
        'colorado rockies': 'colorado', 'detroit tigers': 'detroit',
        'houston astros': 'houston', 'kansas city royals': 'kansascity',
        'los angeles angels': 'laangels', 'la angels': 'laangels',
        'los angeles dodgers': 'ladodgers', 'la dodgers': 'ladodgers',
        'miami marlins': 'miami', 'milwaukee brewers': 'milwaukee',
        'minnesota twins': 'minnesota', 'new york mets': 'nymets', 'ny mets': 'nymets',
        'new york yankees': 'nyyankees', 'ny yankees': 'nyyankees',
        'athletics': 'oakland', 'oakland athletics': 'oakland',
        'philadelphia phillies': 'philadelphia', 'pittsburgh pirates': 'pittsburgh',
        'san diego padres': 'sandiego', 'san francisco giants': 'sanfrancisco',
        'seattle mariners': 'seattle', 'st. louis cardinals': 'stlouis',
        'st louis cardinals': 'stlouis', 'tampa bay rays': 'tampabay',
        'texas rangers': 'texas', 'toronto blue jays': 'toronto',
        'washington nationals': 'washington',
    }
    if s in MLB_ALIASES:
        return MLB_ALIASES[s]
    # 2026-10-12: NBA needed the same treatment, and for the same reason —
    # teamrankings stores city-only or abbreviated names ("Boston",
    # "LA Lakers", "Okla City", "Golden State") while nba_game_context
    # stores full names ("Boston Celtics", "Los Angeles Lakers",
    # "Oklahoma City Thunder"). Measured before this: 0 of 31 NBA context
    # names matched, so the enrichment reported "5/5 patched · home match
    # 0/5" — it wrote the timestamp and nothing else, every run.
    #
    # Mapped by CITY on both sides so one entry covers both spellings; the
    # two-team cities are the reason this cannot be a plain suffix strip.
    NBA_ALIASES = {
        'atlanta hawks': 'atlanta', 'boston celtics': 'boston',
        'brooklyn nets': 'brooklyn', 'charlotte hornets': 'charlotte',
        'chicago bulls': 'chicago', 'cleveland cavaliers': 'cleveland',
        'dallas mavericks': 'dallas', 'denver nuggets': 'denver',
        'detroit pistons': 'detroit',
        'golden state warriors': 'goldenstate', 'golden state': 'goldenstate',
        'houston rockets': 'houston', 'indiana pacers': 'indiana',
        'los angeles clippers': 'laclippers', 'la clippers': 'laclippers',
        'los angeles lakers': 'lalakers', 'la lakers': 'lalakers',
        'memphis grizzlies': 'memphis', 'miami heat': 'miami',
        'milwaukee bucks': 'milwaukee', 'minnesota timberwolves': 'minnesota',
        'new orleans pelicans': 'neworleans', 'new orleans': 'neworleans',
        'new york knicks': 'newyork', 'new york': 'newyork',
        'oklahoma city thunder': 'oklacity', 'okla city': 'oklacity',
        'oklahoma city': 'oklacity',
        'orlando magic': 'orlando', 'philadelphia 76ers': 'philadelphia',
        'phoenix suns': 'phoenix', 'portland trail blazers': 'portland',
        'portland trailblazers': 'portland',
        'sacramento kings': 'sacramento', 'san antonio spurs': 'sanantonio',
        'san antonio': 'sanantonio',
        'toronto raptors': 'toronto', 'utah jazz': 'utah',
        'washington wizards': 'washington',
    }
    if s in NBA_ALIASES:
        return NBA_ALIASES[s]
    # Common mascot suffixes teamrankings drops (NCAAF/NCAAB heavy)
    for suffix in [' wildcats', ' bulldogs', ' tigers', ' bears', ' eagles',
                   ' cardinals', ' hurricanes', ' longhorns', ' sooners',
                   ' aggies', ' cougars', ' rebels', ' spartans', ' hawkeyes',
                   ' badgers', ' terrapins', ' wolverines', ' cavaliers',
                   ' seminoles', ' commodores', ' bruins', ' huskies',
                   ' gators', ' rams', ' knights', ' panthers']:
        if s.endswith(suffix): s = s[:-len(suffix)]
    s = re.sub(r'[^a-z0-9]+', '', s)
    return s


def _et_today() -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=4)).date().isoformat()


#: Results table per sport, for the stale-trends guard above. A sport absent
#: here keeps the pre-2026-11-29 behaviour (guard inactive) rather than
#: losing its trends.
RESULTS_TABLE = {
    'NCAAB': 'ncaab_game_results',
    'NBA':   'nba_game_results',
    'NHL':   'nhl_game_results',
    'NFL':   'nfl_game_results',
    'NCAAF': 'ncaaf_game_results',
    'MLB':   'mlb_game_results',
}


def _current_season(sport: str) -> str:
    now = datetime.now()
    if sport in ('NCAAB', 'NBA'):
        return f'{now.year}-{str(now.year+1)[-2:]}' if now.month >= 8 else f'{now.year-1}-{str(now.year)[-2:]}'
    if sport in ('NFL', 'NCAAF'):
        return str(now.year if now.month >= 7 else now.year - 1)
    return str(now.year)


def _games_played(sport: str, season: str) -> dict:
    """{normalised team: games with a final score this season}, or {}.

    Counted from the sport's results table, which is the only unambiguous
    record that a game happened. Returns {} rather than raising when the
    table or its columns are absent, so a sport without one simply keeps
    the old behaviour instead of losing all its trends.
    """
    tbl = RESULTS_TABLE.get(sport)
    if not tbl:
        return {}
    out: dict = {}
    off = 0
    while True:
        r = requests.get(
            f'{SB}/rest/v1/{tbl}', headers=H_READ, timeout=30,
            params={'season': f'eq.{season}',
                    'select': 'home_team,away_team,home_score,away_score',
                    'limit': 1000, 'offset': off})
        if r.status_code != 200:
            # Named loudly: silently returning {} here would switch the
            # guard off and look identical to "nothing was stale".
            print(f'  [{sport}] ⚠ games-played read HTTP {r.status_code} on '
                  f'{tbl} — the stale-trends guard is OFF this run: '
                  f'{r.text[:140]}')
            return {}
        chunk = r.json() or []
        if not isinstance(chunk, list):
            return {}
        for g in chunk:
            if g.get('home_score') is None or g.get('away_score') is None:
                continue
            for side in ('home_team', 'away_team'):
                k = _norm(g.get(side))
                if k:
                    out[k] = out.get(k, 0) + 1
        if len(chunk) < 1000:
            break
        off += len(chunk)
    return out


def run_for_sport(sport: str, game_date: str, season: str, dry_run: bool = False) -> tuple[int, int, int]:
    """Returns (games_patched, home_matched, away_matched)."""
    ctx_tbl = CTX_TABLE.get(sport)
    if not ctx_tbl:
        print(f'  [{sport}] no ctx table registered — skip')
        return 0, 0, 0

    # 1. Load trends for season
    r = requests.get(f'{SB}/rest/v1/team_season_trends'
                     f'?sport=eq.{sport}&season=eq.{season}&select=*&limit=500',
                     headers=H_READ, timeout=15)
    trends = r.json() if r.status_code == 200 else []
    if not trends:
        print(f'  [{sport}] no trends yet for {season} — run pull_teamrankings_trends.py --sport {sport} first')
        return 0, 0, 0

    # ══ 2026-11-30 · NCAAB HAS A REAL ALIAS TABLE; USE IT ═══════════════
    # MLB and NBA each got a hardcoded alias dict inside _norm when their
    # join came back 0%. NCAAB never did, so it ran on normalisation alone
    # and silently lost every team whose trends spelling is abbreviated:
    #
    #   context            team_season_trends     _norm match
    #   Connecticut        UConn                  no
    #   Fairleigh Dickinson F Dickinson           no
    #   Houston Christian  Hou Christian          no
    #   Southeast Missouri SE Missouri St         no
    #
    # Measured tonight: 7/10 home and 8/10 away on a 10-game slate, so the
    # ATS, O/U and cover-rate badges Andy compared against Action Network
    # were simply absent on those games.
    #
    # The fix is NOT a third hardcoded dict. ncaab_team_aliases is a
    # 365-row table and ncaab_team_resolver.resolve() already reads it --
    # it bridges 19 of these 20 names. Building another map beside it is
    # how we ended up with 27 separate indexes
    # ([[feedback_a_missing_column_forces_two_name_spaces_into_one]]).
    #
    # resolve() returns None rather than a near-miss, which matters here:
    # "Connecticut" is one fuzzy step from "C Connecticut" (Central
    # Connecticut), and a wrong match writes another team's record onto
    # the card. An unresolved name falls back to _norm, so a missing alias
    # degrades to the old behaviour instead of fabricating a row.
    _resolve = None
    if sport == 'NCAAB':
        try:
            from ncaab_team_resolver import resolve as _resolve
        except ImportError as _e:                              # noqa: BLE001
            print(f'  [{sport}] ⚠ ncaab_team_resolver unavailable ({_e}) — '
                  f'falling back to normalisation only; abbreviated '
                  f'spellings will not match')
    elif sport == 'NFL':
        # ══ 2026-12-01 · NFL JOINED ON NOTHING, SAME AS NCAAB ═══════════
        # Measured: `[NFL] 1/1 patched · home match 0/1 · away 0/1`. The
        # row was PATCHED and every trend field in it stayed null, because
        # nfl_game_context stores ABBREVIATIONS ("CHI", "DAL", "TB", "NE")
        # while team_season_trends stores CITIES ("Chicago", "Dallas",
        # "Tampa Bay", "New England"). _norm lowercases and strips
        # "university"/"college" — nothing that bridges those — so the
        # join was 0% and had been for as long as both tables existed.
        #
        # That is why 30 NFL columns read 0% today against a 93% norm:
        # away_ats_last4, home_covers_as_fav_pct, team_trends_updated_at
        # and the rest. The timestamp was written every run, which is
        # exactly what made it look healthy
        # ([[feedback_a_row_is_not_a_read]]).
        #
        # nfl_team_aliases already solves this: 32 rows carrying
        # canonical_name, city, full_name, odds_api_name, espn_name and
        # alt_names. Probed before use — it resolves 32 of 32 trends
        # spellings AND 32 of 32 context abbreviations. Built, not
        # hardcoded, so a fourth alias dict does not join the three
        # already inside _norm
        # ([[feedback_a_missing_column_forces_two_name_spaces_into_one]]).
        try:
            _r = requests.get(f'{SB}/rest/v1/nfl_team_aliases',
                              headers=H_READ, timeout=20,
                              params={'select': 'canonical_name,full_name,'
                                                'city,odds_api_name,'
                                                'espn_name,alt_names',
                                      'limit': 100})
            _rows = _r.json() if _r.status_code == 200 else []
            if not _rows:
                raise RuntimeError(f'nfl_team_aliases returned '
                                   f'{_r.status_code}, {len(_rows)} rows')
            _map = {}
            for _x in _rows:
                _canon = _x.get('canonical_name')
                if not _canon:
                    continue
                for _f in ('canonical_name', 'full_name', 'city',
                           'odds_api_name', 'espn_name'):
                    if _x.get(_f):
                        _map[str(_x[_f]).strip().lower()] = _canon
                for _a in (_x.get('alt_names') or []):
                    _map[str(_a).strip().lower()] = _canon

            def _resolve(_n, _m=_map):                         # noqa: E306
                return _m.get(str(_n or '').strip().lower())
            print(f'  [{sport}] nfl_team_aliases: {len(_rows)} teams, '
                  f'{len(_map)} spellings')
        except Exception as _e:                                # noqa: BLE001
            print(f'  [{sport}] ⚠ nfl_team_aliases unavailable ({_e}) — '
                  f'falling back to normalisation only, which matches 0%; '
                  f'trend columns will stay null')

    def _key(name):
        # A resolved canonical is ALREADY unique -- do not push it back
        # through _norm. _norm strips 'university' and 'college', so
        # 'Boston University' and 'Boston College' both became 'boston'
        # and one school's ATS record would have landed on the other.
        # Resolve first, and if it answers, trust its answer whole.
        if _resolve and name:
            r = _resolve(name)
            if r:
                return ('canon:' + r.strip().lower())
        return _norm(name)

    trends_by_key = {}
    for t in trends:
        k = _key(t['team'])
        if k in trends_by_key and trends_by_key[k].get('team') != t['team']:
            print(f'  [{sport}] ⚠ alias collision on {k!r}: '
                  f'{trends_by_key[k].get("team")!r} vs {t["team"]!r} — '
                  f'keeping the first, NOT last-write-wins')
            continue
        trends_by_key[k] = t

    # ══ 2026-11-29 · A SEASON RECORD CANNOT EXCEED GAMES PLAYED ══════════
    # The guards below already stop a POST-game aggregate landing on a
    # pre-game row. They do not stop a PRE-season one. team_season_trends
    # is upserted per team, so a team the scraper misses keeps whatever it
    # last held -- under the NEW season label.
    #
    # MEASURED 2026-11-29, NCAAB:
    #   New Orleans  ats 15-18 (n=33)  updated_at 2026-10-11  <- BEFORE the
    #                season started (first game 2026-11-01); 6 games played.
    #                Real 2026-27 record is 1-3.
    #   Connecticut  stored 35-3 on 6 games played
    #   New Mexico   stored 26-11 on 11-02, refreshed to 3-3 on 11-29
    # Across the season 380 team/field combinations held a record bigger
    # than the team's games played. New Orleans read 15-18 on EVERY ctx row
    # all year and that number was quoted in a published pick rationale.
    #
    # The scraper is the root cause, but this is the boundary every consumer
    # reads through, so the refusal belongs here too: a stale row is
    # indistinguishable from a fresh one by `updated_at` alone once the
    # scraper backfills, while "n > games played" is always impossible.
    #
    # +1 of slack: a game can be final without its results row written yet.
    # A refused team contributes NO KEYS, the same contract as a team with
    # no trends row at all -- absence is not a record of zero
    # ([[feedback_a_rolling_window_outlives_the_season]]).
    _played = _games_played(sport, season)
    if _played:
        _refused = []
        for _k, _t in list(trends_by_key.items()):
            _gp = _played.get(_norm(_t.get('team')))
            if _gp is None:
                continue          # unknown team -> cannot judge, leave it
            for _w, _l, _lbl in (('ats_wins', 'ats_losses', 'ATS'),
                                 ('ou_overs', 'ou_unders', 'O/U')):
                _n = (_t.get(_w) or 0) + (_t.get(_l) or 0)
                if _n > _gp + 1:
                    _refused.append((_t.get('team'), _lbl, _n, _gp,
                                     str(_t.get('updated_at'))[:10]))
                    trends_by_key.pop(_k, None)
                    break
        if _refused:
            print(f'  [{sport}] ⛔ REFUSED {len(_refused)} stale trends row(s) '
                  f'whose record exceeds games played:')
            for _nm, _lbl, _n, _gp, _up in _refused[:12]:
                print(f'       {str(_nm)[:26]:26s} {_lbl} n={_n:3d} but '
                      f'{_gp} game(s) played (row updated {_up})')
            if len(_refused) > 12:
                print(f'       ... and {len(_refused) - 12} more')

    # 2. Today's games
    # select='*' on purpose: the start-time column is named differently per
    # sport (commence_time / kickoff_utc) and naming a column a table lacks
    # answers 400, which would read as "no games today"
    # ([[feedback_select_star_before_concluding_absent]]).
    r = requests.get(f'{SB}/rest/v1/{ctx_tbl}'
                     f'?game_date=eq.{game_date}&select=*',
                     headers=H_READ, timeout=15)
    games = r.json() if r.status_code == 200 else []
    if not games:
        print(f'  [{sport}] no games on {game_date}')
        return 0, 0, 0

    # ══ 2026-11-26 · NEVER STAMP A POST-GAME AGGREGATE ON A PRE-GAME ROW ══
    # team_season_trends is the team's season record AS OF NOW. Writing it
    # onto a row whose game has already been played puts the game's OWN
    # result inside the feature that is supposed to predict it, and the
    # *_trend_season signals read exactly these columns.
    #
    # MEASURED 2026-11-26 on ncaab_game_context, comparing each stored O/U
    # sample against the games that had actually FINISHED before that date:
    # 1,030 of 1,583 team-rows (65.1%) were too large.
    #   * 853 rows over by 1-5 games -- the aggregate includes the game
    #     itself. Michigan St.'s 11-05 row reads overs+unders=1 with 0 games
    #     finished before it, team_trends_updated_at=2026-11-06.
    #   * ~177 rows over by 27-39 on 2026-11-02, i.e. LAST season's whole
    #     34-game aggregate stamped on opening week
    #     ([[feedback_a_rolling_window_outlives_the_season]]).
    #
    # That is what the four NCAAB *_trend_season signals were measured on,
    # at 56.2-60.1% and WEIGHT 1.0, while a walk-forward control rebuilt
    # from prior games only clears 2 SE in none of twelve variants and
    # inverts outright on the away side (56.5% -> 42.7%)
    # ([[feedback_walk_forward_misses_feature_leak]]).
    #
    # Two refusals, because one does not cover the other: a PAST date can
    # never be pre-game, and within today a game that has already tipped is
    # just as finished. The second is what bites, since this runs late in
    # the ET day while that day's games are ending.
    _today_et = _et_today()
    if str(game_date) < _today_et:
        print(f'  [{sport}] {game_date} is in the PAST (today is '
              f'{_today_et}) — refusing to enrich {len(games)} finished '
              f'game(s); a season aggregate taken now contains their own '
              f'results')
        return 0, 0, 0
    # Within today, the question is not what the clock says but whether the
    # game is OVER, and the results table answers that without any clock
    # arithmetic. ncaab_game_context stores `game_time_et` carrying a
    # +00:00 offset -- a name and an offset that disagree -- and reading it
    # wrong either skips the whole slate or none of it. A stored SCORE is
    # unambiguous ([[feedback_resolve_the_slate_not_the_clock]]).
    #
    # Matched on an UNORDERED team pair: 42 NCAAB neutral-site games this
    # season are stored in the opposite orientation to the context row, and
    # an ordered match would miss every one
    # ([[feedback_orientation_is_not_a_fact_at_a_neutral_site]]).
    _res_tbl = RESULTS_TABLE.get(sport)
    _done = set()
    if _res_tbl:
        try:
            _rr = requests.get(f'{SB}/rest/v1/{_res_tbl}'
                               f'?game_date=eq.{game_date}&select=*'
                               f'&limit=1000', headers=H_READ, timeout=20)
            if _rr.status_code == 200:
                for _row in (_rr.json() or []):
                    if _row.get('home_score') is None:
                        continue
                    _h, _a = _row.get('home_team'), _row.get('away_team')
                    if _h and _a:
                        _done.add(frozenset((_norm(_h), _norm(_a))))
            else:
                print(f'  [{sport}] results probe {_rr.status_code} — cannot '
                      f'tell which games are final; enriching none on '
                      f'{game_date} rather than risk stamping finals')
                return 0, 0, 0
        except Exception as _e:                                # noqa: BLE001
            print(f'  [{sport}] results probe failed ({_e}) — enriching none')
            return 0, 0, 0
    _live = [g for g in games
             if frozenset((_norm(g.get('home_team', '')),
                           _norm(g.get('away_team', '')))) not in _done]
    if len(_live) != len(games):
        print(f'  [{sport}] skipped {len(games) - len(_live)} game(s) already '
              f'FINAL — a season aggregate taken now contains their own '
              f'result')
    games = _live
    if not games:
        print(f'  [{sport}] no unplayed games left to enrich on {game_date}')
        return 0, 0, 0

    now_iso = datetime.now(timezone.utc).isoformat()
    matched_h = matched_a = written = 0
    for g in games:
        h_tr = trends_by_key.get(_key(g.get('home_team', '')))
        a_tr = trends_by_key.get(_key(g.get('away_team', '')))
        if h_tr: matched_h += 1
        if a_tr: matched_a += 1
        # ══ 2026-09-27 · NEVER WRITE None OVER A POPULATED FIELD ══
        #
        # Andy: "make sure ATS badges are just this season data now."
        # Measured the same day: 13 of 14 NFL games for 9/27 had NULL
        # home/away_season_ats_wins, so the Games-tab chip fell through to
        # ats_l10_at_venue — which is n=10 for EVERY team in week 3, i.e.
        # entirely LAST season. SEA rendered "9-1 ATS road" from 2025 on a
        # 2026 card, unlabelled.
        #
        # The mechanism is ordering plus a null overwrite, not a failing
        # step. nfl_pipeline.yml runs backfill_nfl_season_records_from_results
        # (line ~451), which correctly derives this season's record from
        # nfl_game_results, and THEN runs this script (line ~474). When
        # teamrankings has no 2026 aggregate yet — it lags 2-4 weeks into a
        # season, which is exactly why that backfill exists — h_tr/a_tr are
        # None here and every field was patched to None, erasing the good
        # values that had just been written.
        #
        # The 09-24 note in the workflow blamed a silent step failure for
        # the same symptom and switched the step to run_step so it would be
        # visible. It was visible; the step had succeeded. This is what was
        # undoing it.
        #
        # Absence of teamrankings data is not knowledge that a team has no
        # record. So a side with no trends row now contributes NO KEYS at
        # all rather than null ones, and whatever the earlier, better-
        # sourced writer put there survives.
        patch: dict = {'team_trends_updated_at': now_iso}
        _FIELDS = (('cover_pct', 'season_cover_pct'),
                   ('ats_wins', 'season_ats_wins'),
                   ('ats_losses', 'season_ats_losses'),
                   # 2026-09-22: a push is neither a win nor a loss, so
                   # without these the game vanishes from the chip instead
                   # of showing as a tie. team_season_trends has carried
                   # both all along.
                   ('ats_pushes', 'season_ats_pushes'),
                   ('ou_pushes', 'season_ou_pushes'),
                   ('over_pct', 'season_over_pct'),
                   ('ou_overs', 'season_ou_overs'),
                   ('ou_unders', 'season_ou_unders'))
        for _side, _tr in (('home', h_tr), ('away', a_tr)):
            if not _tr:
                continue        # no data != zero games
            for _src, _dst in _FIELDS:
                _v = _tr.get(_src)
                if _v is not None:
                    patch[f'{_side}_{_dst}'] = _v
        if dry_run:
            print(f'  [DRY] {g["away_team"][:20]:<20} @ {g["home_team"][:20]:<20}  '
                  # .get, not [...]: a side with no trends row now contributes
                  # no keys at all (see the patch note above), so subscripting
                  # would raise instead of printing "?".
                  f'H={patch.get("home_season_cover_pct") or "?"}%  '
                  f'A={patch.get("away_season_cover_pct") or "?"}%')
            written += 1; continue
        # ══ 2026-10-12 · PGRST204 STRIP-RETRY ══
        # A PATCH naming ONE column the table lacks is rejected whole — all
        # 12 trend fields are dropped, not just the missing one. Measured:
        # mlb_game_context and nba_game_context have no
        # *_season_ats_pushes (NFL and NCAAF do), so every MLB and NBA
        # patch 400'd and home_season_cover_pct / over_pct sat at 0%
        # populated. That is why 15 MLB signals and a slice of NBA's read
        # NULL while NFL's equivalents were fine — one absent column, two
        # sports, twelve dead fields.
        #
        # The --dry-run path never issues the PATCH, so the failure was
        # invisible in exactly the mode used to check this job.
        #
        # Mirrors the strip-retry already in nfl_game_context.upsert_context:
        # a missing column should cost that one column, not the write.
        pr = requests.patch(f'{SB}/rest/v1/{ctx_tbl}?game_id=eq.{g["game_id"]}',
                            headers=H_WRITE, json=patch, timeout=15)
        stripped: list = []
        for _ in range(len(patch)):
            if pr.status_code in (200, 204):
                break
            try:
                body = pr.json()
            except Exception:                                  # noqa: BLE001
                break
            if str(body.get('code')) != 'PGRST204':
                break
            m = re.search(r"'([^']+)' column", str(body.get('message') or ''))
            col = m.group(1) if m else None
            if not col or col not in patch:
                break
            patch.pop(col, None)
            stripped.append(col)
            if not patch:
                break
            pr = requests.patch(
                f'{SB}/rest/v1/{ctx_tbl}?game_id=eq.{g["game_id"]}',
                headers=H_WRITE, json=patch, timeout=15)
        if pr.status_code in (200, 204):
            written += 1
            if stripped:
                print(f'    ⚠ {g["game_id"][:12]}: wrote {len(patch)} fields '
                      f'after stripping absent column(s) {stripped} — add '
                      f'them to {ctx_tbl} to stop losing them')
        else:
            print(f'    ✗ patch {g["game_id"]}: {pr.status_code} {pr.text[:120]}')
    print(f'  [{sport}] {written}/{len(games)} patched · home match {matched_h}/{len(games)} · away {matched_a}/{len(games)}')
    return written, matched_h, matched_a


def run(sport: str | None, game_date: str | None = None,
        season: str | None = None, dry_run: bool = False):
    gd = game_date or _et_today()
    sports = list(CTX_TABLE.keys()) if sport == 'ALL' else [sport]
    for sp in sports:
        sn = season or _current_season(sp)
        print(f'\n=== enrich team trends · {sp} · {gd} · season {sn} ===')
        run_for_sport(sp, gd, sn, dry_run=dry_run)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--sport', help=f'One of {list(CTX_TABLE.keys())} or ALL')
    p.add_argument('--all', action='store_true')
    p.add_argument('--date', help='YYYY-MM-DD (default: today ET)')
    p.add_argument('--season', help='Season label (auto-detected)')
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()
    run(sport='ALL' if args.all else args.sport,
        game_date=args.date, season=args.season, dry_run=args.dry_run)


if __name__ == '__main__':
    main()
