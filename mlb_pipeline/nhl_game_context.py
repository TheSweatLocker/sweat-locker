"""NHL game context enrichment cron (2026-08-16).

Daily pipeline: pulls the next 7 days of NHL schedule + enriches each
game with team stats + team analytics (MoneyPuck) + goalie stats +
market odds + rest/back-to-back computation. Writes to nhl_game_context.

MVP scope (v1):
  * Schedule from NHL API
  * Team analytics from MoneyPuck (xGF/60, xGA/60, PP%, PK%)
  * Team season stats from NHL API
  * Odds API for ML + puckline + total
  * Rest days + back-to-back computed from schedule history
  * Goalie enrichment ATTEMPTED — falls back to None when starters
    unconfirmed (~1h before puck drop for most games)
  * NO public splits yet (those need scraper extensions — Phase 2)
  * NO ensemble scoring on write — that's a separate pass called by
    upsert_context (mirrors mlb_game_context pattern)

CLI:
  python nhl_game_context.py --date 2026-10-07     # single day
  python nhl_game_context.py --days 7              # today + next 7
  python nhl_game_context.py --dry-run             # print only
"""
from __future__ import annotations
import argparse, os, re, sys, unicodedata
from datetime import date, datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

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
ODDS_KEY = os.environ.get('ODDS_API_KEY')
H_READ  = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_WRITE = {**H_READ, 'Content-Type': 'application/json',
           'Prefer': 'resolution=merge-duplicates,return=minimal'}

# Import our NHL data client
sys.path.insert(0, str(Path(__file__).parent))
from nhl_data_client import (
    get_schedule, get_gamecenter, get_team_stats,
    get_goalie_stats, get_team_analytics_mp,
    get_goalie_stats_fb, get_team_analytics_fb, get_team_stats_fb,
)

ODDS_BASE = 'https://api.the-odds-api.com/v4/sports'
SPORT_KEY = 'icehockey_nhl'
# During preseason use icehockey_nhl_preseason if it exists.

#: Franchise RENAMES, keyed on the normalised form (lowercase, accents folded,
#: punctuation stripped). Normalisation already reconciles punctuation and
#: accents — 'St. Louis Blues'/'St Louis Blues' and 'Montréal'/'Montreal' both
#: fold to one key — so this map is only for teams whose NAME actually changed
#: and which therefore appear under two different words across our history.
#:
#: Utah: 83 rows in nhl_game_results from 2024-10 to 2025-04 are
#: 'Utah Hockey Club'; 106 rows are the post-rebrand 'Utah Mammoth'. Anything
#: computing a team's history by name sees two separate franchises without this.
NHL_NAME_ALIASES = {
    'utahhockeyclub': 'utahmammoth',
}


def nkey(s) -> str:
    """Normalised team key: fold accents, strip punctuation, apply renames.

    2026-10-14: hoisted to module level. It was defined inside the odds-join
    function, so the L10 scoring loader could not reach it and joined on RAW
    names -- which is the same defect that cost St Louis all its odds and all
    its tendencies on 10-13. nhl_game_results spells it 'St Louis Blues' and
    nhl_game_context spells it 'St. Louis Blues'. One normaliser, one place.
    """
    s = unicodedata.normalize('NFKD', str(s or ''))
    s = ''.join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r'[^a-z0-9]', '', s.lower())
    return NHL_NAME_ALIASES.get(s, s)


# ═══════════════════════════════════════════════════════════════════════
# Elo model apply (2026-08-17)
# ═══════════════════════════════════════════════════════════════════════

_NHL_ELO_CACHE = None


def _load_nhl_elo():
    """Train NHL Elo from nhl_game_results (cached per run)."""
    global _NHL_ELO_CACHE
    if _NHL_ELO_CACHE is not None: return _NHL_ELO_CACHE
    try:
        from nhl_elo import train
        _NHL_ELO_CACHE = train()
    except Exception as e:
        print(f'  ⚠ NHL Elo training failed: {e}')
        _NHL_ELO_CACHE = {}
    return _NHL_ELO_CACHE


def enrich_nhl_elo(rows: list[dict]) -> None:
    """Attach projected_home_wp + projected_total from Elo to each ctx row."""
    ratings = _load_nhl_elo()
    if not ratings: return
    from nhl_elo import predict as elo_predict
    for row in rows:
        home = row.get('home_team',''); away = row.get('away_team','')
        pred = elo_predict(home, away, ratings)
        row['projected_home_wp'] = pred['projected_home_wp']
        row['projected_total'] = pred['projected_total']
        row['projected_home_ml'] = pred['projected_home_ml']
        row['elo_home'] = pred['home_elo']
        row['elo_away'] = pred['away_elo']


def enrich_nhl_projection(rows: list[dict]) -> None:
    """Rolling-stats goal projection + Monte Carlo — two more model takes.

    Andy 2026-09-27: "I would love score predictions based on rolling live
    stats ... we should have 5 models at least for each sport, each having
    a take." NHL had three (Elo, LR, ensemble) and mc_probabilities was
    populated on 0 of 59 games. This adds the fourth and fifth.

    DELIBERATELY SEPARATE FROM ELO. Elo keeps projected_home_wp — its take
    is team STRENGTH from results. This model's take is the MATCHUP: each
    side's attack rate against the other's defence and goaltending, from
    the 32-team MoneyPuck ratings. Two independent reads that can and
    should disagree; collapsing them into one column would be the
    "sp_plus_pred_total is byte-identical to projected_total" mistake
    (20260920) where one opinion got counted twice.

    It DOES take over projected_total from Elo, because Elo's total is a
    rating-difference heuristic while this one is calibrated to the league
    scoring rate (mean 6.10 across all 992 matchups, verified). One total,
    from the model that computes it properly.

    Everything lives in nhl_projection.py with its calibration reasoning;
    the short version is that all three league invariants check out —
    mean total 6.10, OT rate 22.7% against a real 23%, and p(home) 0.546
    for two identical teams against a real 0.545.
    """
    if not rows:
        return
    try:
        from nhl_projection import load_team_ratings, project_and_simulate
    except ImportError:
        return
    season = None
    for r in rows:
        season = r.get('season') or season
    season = season or _et_now().year
    ratings = load_team_ratings(SB, H_READ, int(season))
    if not ratings:
        print('  ⚠ no NHL team ratings — projection skipped '
              '(run nhl_team_stats_pull.py)')
        return
    done = 0
    for row in rows:
        out = project_and_simulate(
            row.get('home_team'), row.get('away_team'), ratings,
            close_total=row.get('close_total'))
        if not out:
            continue
        p, mc = out['projection'], out['mc']
        row['projected_home_goals'] = p['home_goals']
        row['projected_away_goals'] = p['away_goals']
        row['projected_total'] = p['total']
        # nflverse convention, matching every other sport on this field:
        # POSITIVE means the HOME side is favoured.
        row['projected_spread'] = p['margin']
        row['mc_probabilities'] = mc
        done += 1
    print(f'  projection+MC: {done}/{len(rows)} games')


def _et_now() -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=4)


def _season_for_date(d: date) -> int:
    """NHL season key: starts in Oct, so games in Oct-Dec belong to
    that year's season; games Jan-June belong to the season that
    started prior October."""
    return d.year if d.month >= 9 else d.year - 1


# ═══════════════════════════════════════════════════════════════════════
# Enrichment stages
# ═══════════════════════════════════════════════════════════════════════

def enrich_team_stats(rows: list[dict], season: int) -> None:
    """In-place: add home/away team season stats from NHL API + MoneyPuck.
    2026-08-22 (silent-bug audit finding #9): also compute L10 goals/game
    from nhl_game_results so ctx.home_l10_goals_per_game / _away fires
    (4 dead signals: nhl_home_offense_hot / _away / _cold / _away_cold)."""
    # Cache per-team so we don't refetch
    team_stats_cache: dict = {}
    team_analytics_cache: dict = {}
    l10_gpg_cache: dict = _load_l10_gpg_per_team()
    for row in rows:
        for prefix, abbrev in (('home', row.get('home_team_abbrev')),
                                ('away', row.get('away_team_abbrev'))):
            if not abbrev: continue
            # NHL API season stats
            if abbrev not in team_stats_cache:
                # 2026-09-21: fallback variant, and get_team_stats itself was
                # rewritten — it had been hitting api-web/club-stats, which
                # returns player rows and no team totals, so pp_pct/pk_pct
                # were None for every team since this table was built.
                team_stats_cache[abbrev] = get_team_stats_fb(abbrev, season) or {}
            ts = team_stats_cache[abbrev]
            row[f'{prefix}_pp_pct'] = ts.get('pp_pct')
            row[f'{prefix}_pk_pct'] = ts.get('pk_pct')
            # MoneyPuck advanced analytics
            if abbrev not in team_analytics_cache:
                # 2026-09-21: use the season-fallback variant. MoneyPuck only
                # publishes a season once games are played, so on opening
                # night the current season returns None and every advanced
                # stat lands NULL — exactly when the model has least else
                # to go on. Prior season is a far better prior than nothing.
                team_analytics_cache[abbrev] = get_team_analytics_fb(abbrev, season) or {}
            ta = team_analytics_cache[abbrev]
            row[f'{prefix}_xgf_per60'] = ta.get('xgf_per60')
            row[f'{prefix}_xga_per60'] = ta.get('xga_per60')
            row[f'{prefix}_high_danger_for'] = ta.get('high_danger_for')
            row[f'{prefix}_high_danger_against'] = ta.get('high_danger_against')
            row[f'{prefix}_5v5_cf'] = ta.get('corsi_for_pct')
            # L10 scoring form. Keyed on the normalised FULL name, not the
            # abbrev: nhl_game_results has no abbrev column (which is why this
            # was NULL for two months) and raw names disagree on St Louis.
            _l10 = l10_gpg_cache.get(nkey(row.get(f'{prefix}_team'))) or {}
            if _l10:
                row[f'{prefix}_l10_goals_per_game'] = _l10.get('gf')
                row[f'{prefix}_l10_goals_against_per_game'] = _l10.get('ga')


def _load_l10_gpg_per_team() -> dict:
    """{nkey(team): {'gf': goals-for pg, 'ga': goals-against pg}} over that
    team's last 10 COMPLETED games.

    ══ 2026-10-14 · THIS HAS RETURNED {} SINCE IT WAS WRITTEN ══
    THE ACTUAL ROOT CAUSE WAS A TYPO: the request passed `headers=SB_READ`,
    and SB_READ IS NOT DEFINED ANYWHERE IN THIS MODULE -- the canonical name is
    H_READ, used five times elsewhere, and SB_READ appeared exactly once, here.
    So every call raised NameError, and the bare `except: return {}` below
    swallowed it. The wrong column names documented next were real too, but
    execution never reached them. A bare except around a whole function body
    turns a one-character typo into two months of silently NULL data.

    The 2026-08-22 note on enrich_team_stats says this was added so
    ctx.home_l10_goals_per_game would fire and revive four dead signals. It
    never fired: the select asked for home_team_abbrev / away_team_abbrev, and
    nhl_game_results HAS NO SUCH COLUMNS -- it carries full names in
    home_team / away_team. PostgREST answers an explicit select on a missing
    column with HTTP 400 ("column nhl_game_results.home_team_abbrev does not
    exist"), the `if r.status_code != 200: return {}` swallowed it, and every
    row got None for two months. The fix was written, shipped, and measured by
    nobody. feedback_explicit_select_silent_blanks, exactly.

    Three further defects fixed here:
      * GOALS AGAINST was never computed at all, only goals-for, so
        _tendency_bias's l10_goal_diff vote could never fire even with
        goals-for populated -- it needs all four values.
      * The join was on raw names. nhl_game_results spells it 'St Louis
        Blues'; nhl_game_context spells it 'St. Louis Blues'. That is the
        defect that cost St Louis all its odds and tendencies on 10-13, so
        this keys on nkey() instead.
      * `limit: 400` ordered by date desc covers roughly 25 nights of a
        32-team league, which is not 10 games for every team early in a
        season. Raised, and the per-team slice still takes the most recent 10.

    A failure is now LOUD. Returning {} silently is what hid this.
    """
    from collections import defaultdict
    try:
        rows = []
        off = 0
        while True:
            r = requests.get(
                f'{SB}/rest/v1/nhl_game_results', headers=H_READ,
                params={'select': 'home_team,away_team,home_score,'
                                  'away_score,game_date',
                        'order': 'game_date.desc',
                        'limit': '1000', 'offset': str(off)}, timeout=30)
            if r.status_code not in (200, 206):
                print(f'  ⚠⚠ L10 load FAILED HTTP {r.status_code}: '
                      f'{r.text[:180]} — l10_goals_* will be NULL and the '
                      f'l10_goal_diff tendency vote cannot fire')
                return {}
            b = r.json() or []
            rows += b
            if len(b) < 1000 or len(rows) >= 4000:
                break
            off += 1000

        per_team: dict = defaultdict(list)      # nkey -> [(gf, ga), ...]
        for g in rows:
            hs, as_ = g.get('home_score'), g.get('away_score')
            if hs is None or as_ is None:       # unplayed game
                continue
            h, a = nkey(g.get('home_team')), nkey(g.get('away_team'))
            if h:
                per_team[h].append((float(hs), float(as_)))
            if a:
                per_team[a].append((float(as_), float(hs)))

        out = {}
        for team, games in per_team.items():
            last10 = games[:10]                 # rows arrive date-desc
            if not last10:
                continue
            n = len(last10)
            out[team] = {
                'gf': round(sum(x[0] for x in last10) / n, 2),
                'ga': round(sum(x[1] for x in last10) / n, 2),
                'n': n,
            }
        thin = sum(1 for v in out.values() if v['n'] < 10)
        print(f'  L10 scoring form: {len(out)} teams from {len(rows)} result '
              f'rows ({thin} with fewer than 10 completed games)')
        return out
    except Exception as e:                                     # noqa: BLE001
        print(f'  ⚠⚠ L10 load raised {type(e).__name__}: {str(e)[:160]}')
        return {}


def enrich_goalies(rows: list[dict], season: int) -> None:
    """Attempt goalie enrichment via gamecenter (works when starters
    confirmed ~1h before puck drop).

    ══ 2026-09-28 · CONFIRMING A STARTER USED TO DESTROY HIS STATS ══
    Andy, opening the first NHL card: two of five games said the model had no
    goalie numbers. It had them eight hours earlier. Measured on the 9/29+
    board: rows last fetched at 02:2x carried GSAA on 21 of 21, rows re-fetched
    at 19:35 carried it on 14 of 39. One run destroyed 25 games of the single
    most predictive input in hockey.

    The lookup itself was never broken — get_goalie_stats_fb('J. Swayman',
    2026) returns sv_pct .9071 / gsaa 28.78 via its prior-season fallback, and
    the same holds for every goalie that came back empty. So this was a
    TRANSIENT upstream failure across ~78 lookups in one run, and the writer
    turned it into permanent loss by assigning gs.get(...) unconditionally:
    `get_goalie_stats_fb(...) or {}` yields {}, {}.get('gsaa') is None, and
    None was written straight over a good value. Worse, the name and the
    confirmed flag were still set from gamecenter, so the card showed a
    confirmed starter with no stats — the one combination that reads as "we
    have nothing on him" rather than "we could not reach the source".

    Same defect as the season-ATS overwrite: a writer patching None over good
    values. Fixed the same way — a null NEVER overwrites. Anything the lookup
    cannot supply is filled from what is already in the table, so a failed
    fetch is a no-op instead of a regression.
    """
    # Prior values, so a failed lookup preserves instead of erasing. Same
    # shape as the open-line preservation below: read what is there, prefer it
    # over a null.
    prior: dict = {}
    try:
        ids = [r.get('game_id') for r in rows if r.get('game_id')]
        if ids:
            q = ','.join(f'"{g}"' for g in ids)
            pr = requests.get(f'{SB}/rest/v1/nhl_game_context', headers=H_READ,
                              params={'game_id': f'in.({q})',
                                      'select': 'game_id,home_goalie,away_goalie,'
                                                'home_goalie_sv_pct,away_goalie_sv_pct,'
                                                'home_goalie_gsaa,away_goalie_gsaa,'
                                                'home_goalie_last5_sv_pct,'
                                                'away_goalie_last5_sv_pct'},
                              timeout=20)
            if pr.status_code == 200 and isinstance(pr.json(), list):
                prior = {x['game_id']: x for x in pr.json()}
    except Exception:
        prior = {}          # no prior available — behave as before

    def _put(row: dict, col: str, val, same_goalie: bool) -> None:
        """Write val, or keep the stored value when val is null.

        same_goalie guards the one case where preserving would be WRONG: if
        the confirmed starter changed, the old goalie's numbers must not be
        left attached to the new name. A different name with no stats is
        honestly blank.
        """
        if val is not None:
            row[col] = val
            return
        prev = (prior.get(row.get('game_id')) or {}).get(col)
        row[col] = prev if (same_goalie and prev is not None) else None

    goalie_cache: dict = {}
    for row in rows:
        gid = row.get('game_id')
        if not gid: continue
        gc = get_gamecenter(gid)
        if not gc: continue
        # NHL API structure varies; try both known paths
        matchup = gc.get('matchup', {})
        starters = matchup.get('goalieComparison', {})
        home_g = None; away_g = None
        try:
            home_g = starters.get('homeTeam', {}).get('leaders', [])[0].get('name', {}).get('default')
            away_g = starters.get('awayTeam', {}).get('leaders', [])[0].get('name', {}).get('default')
        except (IndexError, TypeError, AttributeError):
            pass
        if home_g:
            row['home_goalie'] = home_g
            row['home_goalie_confirmed'] = True
            if home_g not in goalie_cache:
                goalie_cache[home_g] = get_goalie_stats_fb(home_g, season) or {}
            gs = goalie_cache[home_g]
            _same = (prior.get(row.get('game_id')) or {}).get('home_goalie') == home_g
            _put(row, 'home_goalie_sv_pct', gs.get('sv_pct'), _same)
            _put(row, 'home_goalie_gsaa', gs.get('gsaa'), _same)
            # 2026-08-22 (silent-bug audit #10): L5 SV% for goalie heater signal
            _put(row, 'home_goalie_last5_sv_pct', gs.get('last5_sv_pct'), _same)
        if away_g:
            row['away_goalie'] = away_g
            row['away_goalie_confirmed'] = True
            if away_g not in goalie_cache:
                goalie_cache[away_g] = get_goalie_stats_fb(away_g, season) or {}
            gs = goalie_cache[away_g]
            _same = (prior.get(row.get('game_id')) or {}).get('away_goalie') == away_g
            _put(row, 'away_goalie_sv_pct', gs.get('sv_pct'), _same)
            _put(row, 'away_goalie_gsaa', gs.get('gsaa'), _same)
            _put(row, 'away_goalie_last5_sv_pct', gs.get('last5_sv_pct'), _same)


def enrich_market(rows: list[dict]) -> None:
    """Copy market prices from nhl_game_results onto the context rows.

    ══ 2026-09-27 · WHY THIS NO LONGER CALLS THE ODDS API ══

    Andy: "make sure NHL is equivalent to MLB/NFL ... full stack of data in
    each game detail." NHL had close_home_ml / close_away_ml populated on
    0 of 59 context rows, and the knock-on was severe: ALL 51 NHL picks were
    type=ml, side=HOME, tier=STRONG, conviction=60 — a constant, not a read.

    TWO BUGS, ONE SYMPTOM.

    (1) THE WRITER AND THE READER USED DIFFERENT COLUMNS. This function
        wrote `home_ml_close` / `away_ml_close` / `close_puckline`, while
        line ~588 of THIS SAME FILE reads `close_home_ml` — as does the
        card and every downstream consumer. The schema carries both spellings:

            home_ml_close        12/59 populated
            close_home_ml         0/59   <- what everything reads
            away_ml_close        12/59
            close_away_ml         0/59
            close_puckline       12/59
            close_puckline_home   0/59

        `close_total` was the one field whose name happened to agree, which
        is exactly why it was the only market field with any data.

        So `_implied_wp(row.get('close_home_ml'))` was always None, the
        market comparison never ran, and the pick fell through to a default.
        The all-home STRONG/60 board was that default.

    (2) THE MATCH WAS A SUBSTRING GUESS. `if home_c in h and away_c in a`
        against odds-API names, one book deep ("first book = quick MVP"),
        matched 12 of 59 even under the right column name.

    nhl_odds_pull.py already solves both. It runs earlier in the workflow,
    handles team naming properly, and writes close_home_ml / close_away_ml /
    close_total / close_puckline into nhl_game_results under the CANONICAL
    names — 923 of 1000 rows carry a price. Verified 2026-09-27: joining
    context to results on (game_date, home_team, away_team) matches 59/59.
    game_id CANNOT be used — the two tables share zero ids (context uses
    NHL API ids like 2026010031, results uses 2024021239-style), the same
    split documented for NFL in nfl_game_id_bridge.py.

    Reading the already-pulled prices instead of re-fetching also means one
    market snapshot per run rather than two that can disagree, and one less
    Odds API call.

    BOTH SPELLINGS ARE WRITTEN. The canonical ones are what consumers use;
    the legacy ones are kept in sync because this module is not the only
    thing that has ever read them and a half-migrated column is how this
    bug happened in the first place.
    """
    if not rows:
        return
    dates = sorted({str(r.get('game_date'))[:10] for r in rows if r.get('game_date')})
    if not dates:
        return
    try:
        r = requests.get(f'{SB}/rest/v1/nhl_game_results', headers=H_READ,
                         params={'select': 'game_date,home_team,away_team,'
                                           'close_home_ml,close_away_ml,'
                                           'close_total,close_puckline,'
                                           # 2026-10-03 · carry the PRICES
                                           # across too. See the block below.
                                           'close_puckline_home_price,'
                                           'close_puckline_away_price,'
                                           'close_total_over_price,'
                                           'close_total_under_price',
                                 'game_date': f'gte.{dates[0]}',
                                 'limit': '2000'}, timeout=20)
        if r.status_code != 200:
            print(f'  ⚠ nhl_game_results read {r.status_code}: {r.text[:150]}')
            return
        res = r.json()
        if not isinstance(res, list):
            print('  ⚠ nhl_game_results returned no list — skipping market enrich')
            return
    except Exception as e:
        print(f'  ⚠ market enrich read failed: {e}')
        return

    # ══ 2026-10-13 · THE EXACT-STRING NAME JOIN DROPPED ST. LOUIS ══
    # Andy: "St Louis Blues name not matching, some items are missing in game
    # detail regarding them and odds of game at top of game card detail."
    #
    # Both symptoms, one cause. This join keyed on the RAW team strings, and
    # the two tables are fed by two different APIs that spell one team
    # differently:
    #     nhl_game_context  ← NHL API      'St. Louis Blues'   (with period)
    #     nhl_game_results  ← The Odds API 'St Louis Blues'    (no period)
    # odds_pull_core._resolve stores `api_name` verbatim (it maps the name only
    # to validate it and grab the abbrev), so the odds feed's spelling is what
    # lands in results. The tuple never matched, `continue` fired, and the game
    # got no odds at all — silently, with no warning and no miss count.
    #
    # Measured on tonight's slate: 15 of 16 games carried odds, the 16th was
    # St. Louis @ Ottawa. Season to date, STL is the ONLY team with market data
    # missing on every one of its 10 played games — which is also why its
    # ats_last5 / ou_last5 / covers_as_fav_pct came back empty while all 31
    # other teams were populated (backfill_nhl_team_tendencies reads
    # spread_result / close_puckline straight off those rows).
    #
    # Normalise the key instead of trusting either feed's punctuation. The
    # fold also covers 'Montréal Canadiens' vs 'Montreal Canadiens' — note the
    # existing normaliser in odds_pull_core._canonical_id strips the accent
    # rather than folding it ('montralcanadiens'), so it would NOT have matched
    # the unaccented spelling. A rename ('Utah Hockey Club' → 'Utah Mammoth',
    # 83 historical rows) is a different word, not punctuation, so it needs the
    # alias map rather than normalisation.
    _nkey = nkey          # module-level since 2026-10-14; see nkey()

    by_key = {(str(x.get('game_date'))[:10], _nkey(x.get('home_team')),
               _nkey(x.get('away_team'))): x
              for x in res}
    hit = priced = 0
    missed = []
    for row in rows:
        k = (str(row.get('game_date'))[:10], _nkey(row.get('home_team')),
             _nkey(row.get('away_team')))
        m = by_key.get(k)
        if not m:
            # Loud. A silent `continue` here is what hid St. Louis for a season.
            missed.append(f"{row.get('away_team')} @ {row.get('home_team')} "
                          f"{str(row.get('game_date'))[:10]}")
            continue
        hit += 1
        hml, aml = m.get('close_home_ml'), m.get('close_away_ml')
        tot, pl = m.get('close_total'), m.get('close_puckline')
        # ══ 2026-09-28 · THE HEADER READS close_spread, NHL WRITES PUCK LINE ══
        # Andy: "The spread says '—' but the puck line exists. The header has
        # no spread, while the tiles and line movement both show CAR -1.5."
        #
        # Exactly right, and it is a naming split rather than missing data:
        # close_spread is populated on 0 of 40 NHL games while close_puckline
        # is populated on 25. Every shared surface that asks a game for "the
        # spread" — the MARKET strip, and anything else reading the common
        # column — therefore saw nothing for hockey.
        #
        # In hockey the puck line IS the spread, so the honest fix is to write
        # the same number into the shared column rather than teach each
        # consumer a sport-specific alias. Same value, one name the rest of
        # the app already understands. close_puckline stays as the
        # sport-native field so nothing that reads it has to change.
        if pl is not None:
            row['close_spread'] = float(pl)
        if hml is not None:
            row['close_home_ml'] = int(hml)
            row['home_ml_close'] = int(hml)          # legacy spelling, kept in sync
        if aml is not None:
            row['close_away_ml'] = int(aml)
            row['away_ml_close'] = int(aml)
        if tot is not None:
            row['close_total'] = float(tot)
        if pl is not None:
            row['close_puckline'] = float(pl)
            row['close_puckline_home'] = float(pl)
        # COPY THE PUCK-LINE AND TOTAL PRICES (2026-10-03).
        # 20261001a stores these on nhl_game_results and nhl_odds_pull fills
        # them — all 13 forward games on 10-03 carry a real puck-line price.
        # But nothing reads nhl_game_results at pick time: the scorer, the
        # defensive gates and both cards read THIS table, which had no price
        # columns at all. A number we already fetch and store was invisible
        # to every consumer that could act on it.
        #
        # That is the real blocker on the NHL rl market, and it was
        # misdiagnosed twice as "we don't store puck-line prices" — both
        # times by querying the context table and concluding the data did not
        # exist. rl holds the only VALIDATED weight-1.0 signals in the stack
        # (home_ats_cold_at_home 66.1% n=59, home_team_ats_cold 62.7% n=51)
        # and has produced essentially no picks, because a signal set cannot
        # be assessed against a price the scorer cannot see.
        for _pxcol in ('close_puckline_home_price', 'close_puckline_away_price',
                       'close_total_over_price', 'close_total_under_price'):
            _v = m.get(_pxcol)
            if _v is not None:
                try:
                    row[_pxcol] = int(_v)
                except (TypeError, ValueError):
                    pass
        if hml is not None or tot is not None:
            priced += 1
    print(f'  market: matched {hit}/{len(rows)} context rows to results, '
          f'{priced} carry a price')

    if missed:
        print(f'  ⚠ market enrich: {len(missed)} of {len(rows)} games found NO '
              f'nhl_game_results row — these get NO odds on the card:')
        for mg in missed[:12]:
            print(f'      {mg}')
        print('    A miss is a name or date mismatch between the NHL API '
              '(context) and the Odds API (results) — check NHL_NAME_ALIASES.')

    # ══ 2026-09-27 · CAPTURE THE OPENING LINE ══
    #
    # nhl_game_context has open_total / open_puckline / home_ml_open /
    # away_ml_open and NOTHING has ever written them — 0 of 65 rows. So
    # the Line Movement panel, which every other sport renders, had no
    # data for NHL and the market's move from open to close was invisible.
    #
    # THE ORDER MATTERS AND NFL GOT IT WRONG FIRST. Mirroring close->open
    # unconditionally means every re-run replaces the true opener with
    # today's close, so movement always reads flat — that was the NFL bug
    # fixed on 2026-09-16. The existing open is fetched and PREFERRED; the
    # mirror only fires the first time a game is seen.
    try:
        ids = [r.get('game_id') for r in rows if r.get('game_id')]
        existing = {}
        if ids:
            q = ','.join(f'"{g}"' for g in ids)
            er = requests.get(f'{SB}/rest/v1/nhl_game_context', headers=H_READ,
                              params={'game_id': f'in.({q})',
                                      'select': 'game_id,open_total,open_puckline,'
                                                'home_ml_open,away_ml_open'},
                              timeout=20)
            if er.status_code == 200 and isinstance(er.json(), list):
                existing = {x['game_id']: x for x in er.json()}
        opened = 0
        for row in rows:
            prev = existing.get(row.get('game_id')) or {}
            for open_col, close_col in (('open_total', 'close_total'),
                                        ('open_puckline', 'close_puckline'),
                                        ('home_ml_open', 'close_home_ml'),
                                        ('away_ml_open', 'close_away_ml')):
                if prev.get(open_col) is not None:
                    row[open_col] = prev[open_col]          # true opener wins
                elif row.get(close_col) is not None:
                    row[open_col] = row[close_col]          # first sighting
                    opened += 1
        if opened:
            print(f'  opening lines: captured {opened} first-sighting values')
    except Exception as e:
        print(f'  ⚠ opening-line capture skipped ({type(e).__name__})')


def enrich_rest_and_travel(rows: list[dict]) -> None:
    """Compute rest days, back-to-back, road-trip length from recent
    schedule history. Reads nhl_game_context for last 5 days per team."""
    if not rows: return
    # Bulk fetch last 7 days of schedule to compute rest per team
    cutoff = (min(row['game_date'] for row in rows if row.get('game_date')) - timedelta(days=7)).isoformat() \
        if any(isinstance(row.get('game_date'), date) for row in rows) else \
        (date.today() - timedelta(days=7)).isoformat()
    try:
        r = requests.get(f'{SB}/rest/v1/nhl_game_context'
                         f'?game_date=gte.{cutoff}'
                         '&select=game_date,home_team_abbrev,away_team_abbrev',
                         headers=H_READ, timeout=15)
        history = r.json() if r.status_code == 200 else []
    except Exception:
        history = []
    # Also include the rows we're about to write so multi-day pulls see each other
    # Build per-team ordered dates
    team_dates: dict = {}
    for h in history + rows:
        d = h.get('game_date')
        if isinstance(d, str): d = date.fromisoformat(d)
        if not d: continue
        for abbrev in (h.get('home_team_abbrev'), h.get('away_team_abbrev')):
            if abbrev:
                team_dates.setdefault(abbrev, set()).add(d)

    for row in rows:
        d = row.get('game_date')
        if isinstance(d, str): d = date.fromisoformat(d)
        for prefix, abbrev in (('home', row.get('home_team_abbrev')),
                                ('away', row.get('away_team_abbrev'))):
            if not abbrev or not d: continue
            prior_games = sorted(x for x in team_dates.get(abbrev, set()) if x < d)
            if prior_games:
                row[f'{prefix}_rest_days'] = (d - prior_games[-1]).days
                row[f'{prefix}_back_to_back'] = (d - prior_games[-1]).days == 1
            else:
                row[f'{prefix}_rest_days'] = None
                row[f'{prefix}_back_to_back'] = False
            # 2026-08-22 (silent-bug audit #11): compute consecutive road games
            # for the away team so nhl_away_long_road_trip signal fires. We
            # DO have h/a per historical entry (home_team_abbrev / away_team_abbrev
            # in the history query) — walk backwards through prior_games and
            # count how many were AWAY games for this team.
            if prefix == 'away':
                # Reconstruct h/a per prior game for this team
                consecutive_away = 0
                for prior_d in reversed(prior_games):
                    # Find the history entry for this team on prior_d
                    was_away = False
                    for h in history:
                        d_h = h.get('game_date')
                        if isinstance(d_h, str):
                            try: d_h = date.fromisoformat(d_h)
                            except ValueError: continue
                        if d_h == prior_d and h.get('away_team_abbrev') == abbrev:
                            was_away = True
                            break
                    if was_away:
                        consecutive_away += 1
                    else:
                        break  # streak broken by a home game
                row['away_consecutive_road_games'] = consecutive_away


# ═══════════════════════════════════════════════════════════════════════
# Upsert
# ═══════════════════════════════════════════════════════════════════════

def enrich_h2h_and_form(rows: list[dict]) -> None:
    """Fill the h2h + venue-form columns 13 NHL signals read.

    ══ 2026-10-12 · THESE COLUMNS HAVE NEVER HAD A WRITER ══
    Eight columns exist on nhl_game_context and are 0 or NULL on all 126
    rows of the current season, because nothing in this file ever wrote
    them. Thirteen enabled signals read them and have therefore never
    fired:

        h2h_last5_games_played   9 signals     home_ats_l10_at_home   2
        h2h_last5_home_wins      4             away_ats_l10_on_road   2
        h2h_last5_overs          4             home_ml_l10_at_home    1
        h2h_last5_home_covers    1             away_ml_l10_on_road    1

    Not a broken writer — no writer at all. The signals were authored
    against features nobody built, and then counted as NHL "depth".

    Everything needed is in nhl_game_results: game_date, both teams, both
    scores, spread_result and total_result back to 2024-10-04.

    BOUNDED BY EACH GAME'S OWN DATE, not by "today", so these stay prior
    information if the table is ever rebuilt — the L5-leak failure mode
    ([[project_prop_l5_leak_922]]) costs nothing to avoid at write time.

    Counts, not rates: every condition tests an integer count out of the
    window (e.g. `home_ats_l10_at_home >= 7`), so a rate would make all
    thirteen false in a new way.
    """
    if not rows:
        return
    hist, off = [], 0
    while True:
        r = requests.get(f'{SB}/rest/v1/nhl_game_results', headers=H_READ,
                         params={'select': 'game_date,home_team,away_team,'
                                           'home_score,away_score,'
                                           'spread_result,total_result',
                                 'home_score': 'not.is.null',
                                 'limit': '1000', 'offset': str(off)},
                         timeout=30)
        if r.status_code not in (200, 206):
            print(f'  ⚠ h2h/form: results fetch {r.status_code} — skipped')
            return
        b = r.json() or []
        hist += b
        if len(b) < 1000 or len(hist) >= 20000:
            break
        off += 1000
    hist.sort(key=lambda g: str(g.get('game_date') or ''))

    # team -> [(date, venue, won, covered, over)] and (A,B) -> [meetings]
    by_team: dict = {}
    by_pair: dict = {}
    for g in hist:
        gd = str(g.get('game_date') or '')[:10]
        h, a = g.get('home_team'), g.get('away_team')
        if not gd or not h or not a:
            continue
        try:
            hs, as_ = float(g['home_score']), float(g['away_score'])
        except (TypeError, ValueError, KeyError):
            continue
        sr = str(g.get('spread_result') or '').lower()
        tr = str(g.get('total_result') or '').lower()
        over = True if tr == 'over' else (False if tr == 'under' else None)
        by_team.setdefault(h, []).append(
            (gd, 'H', hs > as_, sr == 'home_covered', over))
        by_team.setdefault(a, []).append(
            (gd, 'A', as_ > hs, sr == 'away_covered', over))
        by_pair.setdefault(frozenset((h, a)), []).append(
            (gd, h, hs > as_, sr == 'home_covered', over))

    def _venue_counts(team, venue, before, n=10):
        """(wins, covers) in that team's last `n` games at that venue."""
        seq = [x for x in reversed(by_team.get(team) or ())
               if x[0] < before and x[1] == venue][:n]
        return sum(1 for x in seq if x[2]), sum(1 for x in seq if x[3])

    filled = 0
    for row in rows:
        gd = str(row.get('game_date') or '')[:10]
        h, a = row.get('home_team'), row.get('away_team')
        if not gd or not h or not a:
            continue
        hw, hc = _venue_counts(h, 'H', gd)
        aw, ac = _venue_counts(a, 'A', gd)
        row['home_ml_l10_at_home'] = hw
        row['home_ats_l10_at_home'] = hc
        row['away_ml_l10_on_road'] = aw
        row['away_ats_l10_on_road'] = ac
        meets = [x for x in reversed(by_pair.get(frozenset((h, a))) or ())
                 if x[0] < gd][:5]
        row['h2h_last5_games_played'] = len(meets)
        # "home" in an h2h row means the home team OF THAT MEETING, which
        # is not always this game's home team — count from this game's
        # home side or the signal reads the wrong team's record.
        row['h2h_last5_home_wins'] = sum(
            1 for m in meets if (m[2] if m[1] == h else not m[2]))
        row['h2h_last5_home_covers'] = sum(
            1 for m in meets if (m[3] if m[1] == h else not m[3]))
        row['h2h_last5_overs'] = sum(1 for m in meets if m[4] is True)
        if meets or hw or hc or aw or ac:
            filled += 1
    print(f'  h2h/form: {filled}/{len(rows)} rows filled from '
          f'{len(hist)} historical games')


def _apply_ensemble(row: dict) -> None:
    """Ensemble cutover (mirror of nfl_game_context / ncaaf_game_context).
    Runs ensemble_scorer.score_game('NHL', row) and writes result to
    row['primary_play'] in the same shape the app already reads. Legacy
    fallback: leaves primary_play None if ensemble returns nothing."""
    # 2026-09-26 · DO NOT PICK GAMES THE SEASON HAS NOT REACHED.
    #
    # Measured this date: every dated game in this table was
    # PRESEASON. NHL games ran before sport_registry's own
    # declared season_start, and picks were being generated on
    # them anyway — exhibition games where starters play a
    # fraction of the minutes and the model has no current-season
    # data. NHL's preseason picks had already been GRADED into the
    # public record (20-12 across 32 receipts, 3 of them on The
    # Sharp) before anyone noticed.
    #
    # sport_registry already carried state='preseason' and a
    # season_start for every sport, and auto_flip_sport_state keeps
    # it current — the pick path was simply the one component that
    # never read it. This is the existing declaration being
    # enforced, not a new competing source of truth.
    try:
        from sport_season_gate import assert_publishable
        if not assert_publishable('NHL', row.get('game_date')):
            return
    except ImportError:
        pass          # gate absent — fail open, never mute a live sport

    try:
        from ensemble_scorer import score_game as _ensemble_score
        from game_context import _compose_ensemble_sub
        decision = _ensemble_score('NHL', row)
        if decision is None: return
        top = decision.top()
        if top.pick is None: return
        row['primary_play'] = {
            'type': top.market, 'tier': top.tier, 'label': top.display_label,
            'side': top.side, 'line': top.line, 'conviction': top.conviction,
            'score': round(top.score, 2), 'sub': _compose_ensemble_sub(top),
            'audit_note': (f'ensemble_scorer v2 · NHL · {len(top.contributions)} sources · '
                           f'score={top.score:.2f} margin={top.margin:+.2f}'),
            '_engine': 'ensemble_v2',
            '_ensemble_sources': [
                {'signal_key': c.signal_key, 'class': c.signal_class,
                 'side': c.side, 'weight': round(c.weight, 2),
                 'n': c.n, 'contribution': round(c.contribution, 2),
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
        # 2026-09-08 wire defensive_gates for NHL parity with NFL/NCAAF/MLB.
        # OC-flip → MC-dissent → juice-trap (-400 default per NCAAB/NBA class)
        # → publish gate. LR override no-ops (no NHL LR model trained yet —
        # blocked on historical odds backfill, tracked in
        # project_v1_0_1_client_priorities).
        try:
            from defensive_gates import apply_all_defensive_gates
            row['primary_play'] = apply_all_defensive_gates(
                row['primary_play'], row, sport='NHL')
        except Exception as _ge:                               # noqa: BLE001
            # 2026-10-16: was `pass`. A bare swallow here means EVERY NHL
            # defensive gate silently vanishes on one error — the juice trap,
            # the MC dissent, the publish gate and the new ML confidence gate
            # all gone, with the raw ensemble output published as though it had
            # been checked. That is the same shape as the SB_READ typo that
            # left l10_goals NULL for two months behind `except: return {}`.
            # Still non-fatal, because a missing gate must not kill the slate —
            # but it SAYS SO now.
            print(f'  ⚠⚠ NHL defensive gates FAILED for '
                  f'{row.get("away_team")} @ {row.get("home_team")}: '
                  f'{type(_ge).__name__}: {str(_ge)[:160]} — raw ensemble '
                  f'output kept UNGATED')

        # 2026-09-27 · EDGE CHECK LAST, AS A CEILING.
        #
        # The edge gate first shipped inside defensive_gates' LR override,
        # which only covers the lr_v1 engine. ensemble_v2 produced 263 of
        # 319 past picks, so 82% of the board skipped it — visible on NHL's
        # 9/29 opener, where Toronto ML came through ensemble_v2 with no
        # edge computed while the four LR picks all had one.
        #
        # Runs AFTER the defensive gates deliberately: those encode reasons
        # to demote that have nothing to do with price (OC flip, MC dissent,
        # juice traps), and the edge cap should only ever lower a tier
        # further, never argue with them. It also never suppresses — Andy:
        # "i just dont want to tread the line of engine passing on
        # everything."
        try:
            from model_edge import apply_to_pick
            row['primary_play'] = apply_to_pick(row['primary_play'], row)
        except ImportError:
            pass
    except Exception:
        pass  # ensemble unavailable — leave primary_play alone


def upsert_context(rows: list[dict], dry_run: bool = False) -> int:
    if not rows: return 0
    # Ensemble scoring pass (writes primary_play in-place)
    for row in rows:
        _apply_ensemble(row)
    # ══ 2026-12-17 · A SILENT ROW IS NOT A READ ════════════════════════
    # ANDY: "I can't stress enough of training the engine/jerry reads to
    # have a take on every game ... something has to give".
    # Measured since 12-01: 7 of 165 NHL rows had no side, 2 of them with a market.
    #
    # PLACED HERE, AT THE CALL SITE, NOT INSIDE _apply_ensemble. That
    # function returns EARLY in three places -- the preseason gate,
    # `decision is None` and `top.pick is None` -- and the last two are
    # exactly the paths that leave primary_play empty. A floor read added
    # after them inside the function would never run on the rows it was
    # written for, which is the same shape as a gate placed after a return.
    #
    # Rows with BOTH a projection and a market number get the engine's own
    # thin direction; rows with no market number stay silent, because a
    # read there would be invented. Preseason stays silent either way --
    # _apply_ensemble returns before writing anything and floor_read has no
    # number to work from. Tier COVERAGE with `_unactionable`, so it is
    # visible and graded and never bettable: both card builders read
    # posted_market_gate.refuses_card_placement. See floor_read.py for the
    # per-sport sign measurements, and for why NCAAB's de-meaning is NOT
    # applied here.
    _n_floor = 0
    for row in rows:
        if (isinstance(row.get('primary_play'), dict)
                and row['primary_play'].get('side')):
            continue
        try:
            import floor_read as _FR
            _fl = _FR.build('NHL', row)
        except Exception as _e:                                # noqa: BLE001
            print(f'    floor read raised {type(_e).__name__}: {_e} '
                  f'-- row stays silent')
            continue
        if _fl:
            row['primary_play'] = _fl
            _n_floor += 1
    if _n_floor:
        print(f'  {_n_floor} floor read(s): a direction where the engine '
              f'had none, COVERAGE and not bettable')
    # Normalize date to string
    for row in rows:
        d = row.get('game_date')
        if isinstance(d, date): row['game_date'] = d.isoformat()
        row['fetched_at'] = datetime.now(timezone.utc).isoformat()
        row['updated_at'] = row['fetched_at']

    if dry_run:
        for r in rows:
            print(f'  [DRY] {r.get("game_date")} {r.get("away_team")} @ {r.get("home_team"):<15} '
                  f'ml={r.get("home_ml_close")}/{r.get("away_ml_close")} '
                  f'pl={r.get("close_puckline")} tot={r.get("close_total")} '
                  f'goalies={r.get("home_goalie") or "?"} / {r.get("away_goalie") or "?"} '
                  f'rest={r.get("home_rest_days")}/{r.get("away_rest_days")}')
        return len(rows)

    # ── 2026-09-21 PUBLISH LOCK ──────────────────────────────────────
    # NHL had no write lock. MLB and NFL each got one on Andy's directive
    # ("whatever comes out in the morning stays" / "make sure aren't
    # overwritten"), and the other four sports were never covered — so any
    # later cron run silently rewrote a pick that had already been
    # published, while the receipt kept the original. Card and receipt then
    # disagree, with no record of the change.
    #
    # MUST run before `normalized` is built: that list is the payload, so a
    # lock applied after it would mutate `rows` and write the pre-lock copy
    # anyway — which is exactly what my first pass at this did.
    #
    # Preserves the published primary_play only; every other column still
    # refreshes. A game with no published pick is untouched — a gap is not
    # a change.
    try:
        from pick_lock import preserve_published
        _locked = sum(1 for _r in rows
                      if preserve_published('NHL', 'nhl_game_context', _r, SB, H_WRITE))
        if _locked:
            print(f'  [LOCK] NHL publish lock: preserved {_locked} published pick(s)')
    except Exception as _e:
        print(f'  [WARN] NHL publish lock unavailable ({type(_e).__name__}) - writing unlocked')

    # Union keys for batch upsert (PostgREST)
    all_keys = set()
    for row in rows: all_keys.update(row.keys())
    normalized = [{k: r.get(k) for k in all_keys} for r in rows]

    from pgrst_strip_retry import post_with_strip_retry
    written = 0
    for i in range(0, len(normalized), 100):
        chunk = normalized[i:i+100]
        pr, stripped = post_with_strip_retry(
            f'{SB}/rest/v1/nhl_game_context?on_conflict=game_id',
            H_WRITE, chunk)
        if stripped and pr.status_code in (200, 201, 204):
            print(f"  ⚠ nhl_game_context: stripped missing cols ({', '.join(stripped[:5])}) — schema lag, apply pending migrations")
        if pr.status_code in (200, 201, 204): written += len(chunk)
        else: print(f'  ✗ upsert failed: {pr.status_code} {pr.text[:200]}')
    return written


# ═══════════════════════════════════════════════════════════════════════
# Top-level run
# ═══════════════════════════════════════════════════════════════════════

def compute_confluence(row: dict) -> tuple:
    """Count home-leaning vs away-leaning hockey signals. -> (net, breakdown).

    2026-09-21. nhl_game_context has carried sweat_score / sweat_tier /
    signal_confluence_net columns since it was built and NOTHING EVER
    WROTE THEM — the columns existed, the values were always NULL. Same
    state NBA was in, except NBA did not even have the columns.

    Signals are the hockey-specific fields NHL context already enriches,
    so this needs no new pull. Goalie first, because in hockey it is the
    single largest swing and we carry confirmed-starter data most sports
    would envy.

    Each dimension votes at most once so one input cannot manufacture a
    score, and thresholds are real gaps rather than noise.
    """
    b = {}

    def _f(v):
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    # Goalie — only when BOTH starters are confirmed. An unconfirmed
    # starter is a guess, and a guess should not cast a vote.
    if row.get('home_goalie_confirmed') and row.get('away_goalie_confirmed'):
        hg, ag = _f(row.get('home_goalie_sv_pct')), _f(row.get('away_goalie_sv_pct'))
        if hg is not None and ag is not None and abs(hg - ag) >= 0.015:
            b['goalie_sv'] = 'home' if hg > ag else 'away'
        hgs, ags = _f(row.get('home_goalie_gsaa')), _f(row.get('away_goalie_gsaa'))
        if hgs is not None and ags is not None and abs(hgs - ags) >= 3.0:
            b['goalie_gsaa'] = 'home' if hgs > ags else 'away'

    # Expected goals differential per 60.
    hx = _f(row.get('home_xgf_per60'))
    hxa = _f(row.get('home_xga_per60'))
    ax = _f(row.get('away_xgf_per60'))
    axa = _f(row.get('away_xga_per60'))
    if None not in (hx, hxa, ax, axa):
        hd, ad = hx - hxa, ax - axa
        if abs(hd - ad) >= 0.35:
            b['xg_diff'] = 'home' if hd > ad else 'away'

    # High-danger chance differential.
    hhf, hha = _f(row.get('home_high_danger_for')), _f(row.get('home_high_danger_against'))
    ahf, aha = _f(row.get('away_high_danger_for')), _f(row.get('away_high_danger_against'))
    if None not in (hhf, hha, ahf, aha):
        hd2, ad2 = hhf - hha, ahf - aha
        if abs(hd2 - ad2) >= 2.0:
            b['high_danger'] = 'home' if hd2 > ad2 else 'away'

    # 5v5 Corsi — possession.
    hc, ac = _f(row.get('home_5v5_cf')), _f(row.get('away_5v5_cf'))
    if hc is not None and ac is not None and abs(hc - ac) >= 2.0:
        b['corsi_5v5'] = 'home' if hc > ac else 'away'

    # Recent scoring form, L10.
    hgf, hga = _f(row.get('home_l10_goals_per_game')), _f(row.get('home_l10_goals_against_per_game'))
    agf, aga = _f(row.get('away_l10_goals_per_game')), _f(row.get('away_l10_goals_against_per_game'))
    if None not in (hgf, hga, agf, aga):
        if abs((hgf - hga) - (agf - aga)) >= 0.5:
            b['l10_goal_diff'] = 'home' if (hgf - hga) > (agf - aga) else 'away'

    # Back-to-back penalises the team on it, and only when the opponent
    # is not also on one.
    hb, ab = bool(row.get('home_back_to_back')), bool(row.get('away_back_to_back'))
    if hb != ab:
        b['back_to_back'] = 'away' if hb else 'home'

    he, ae = _f(row.get('elo_home')), _f(row.get('elo_away'))
    if he is not None and ae is not None and abs(he - ae) >= 40:
        b['elo'] = 'home' if he > ae else 'away'

    h = sum(1 for v in b.values() if v == 'home')
    a = sum(1 for v in b.values() if v == 'away')
    return h - a, b


def _implied_wp(ml) -> Optional[float]:
    """American moneyline -> implied win probability (with vig)."""
    try:
        m = float(ml)
    except (TypeError, ValueError):
        return None
    if m == 0:
        return None
    return (-m / (-m + 100.0)) if m < 0 else (100.0 / (m + 100.0))


def compute_ml_edge(row: dict) -> Optional[float]:
    """Model win probability vs the market's implied probability.

    2026-09-21. This is hockey's real edge and the reason the NHL score
    could not work off a spread: enrich_nhl_elo never writes
    projected_spread, and the puckline is ±1.5 on essentially every game,
    so a "model vs market spread" term has nothing to measure. Elo gives
    projected_home_wp; the market gives a moneyline. The gap between them
    is the disagreement that matters.

    Vig is NOT removed. It inflates the market side by roughly 2-3 points
    on both teams, so a small edge reads slightly smaller than it is —
    which errs toward under-confidence, the safe direction.
    """
    try:
        wp = float(row.get('projected_home_wp'))
    except (TypeError, ValueError):
        return None
    mkt = _implied_wp(row.get('home_ml_close'))
    if mkt is None:
        mkt = _implied_wp(row.get('close_home_ml'))
    if mkt is None:
        return None
    return abs(wp - mkt)


def compute_sweat_score(projected_spread, close_line, confluence_net,
                        projected_total, close_total,
                        ml_edge: Optional[float] = None) -> int:
    """0-100 composite, same shape as every other sport.

    Hockey tightens the spread bands: the puckline is almost always 1.5,
    so a 4-goal model-vs-market gap is not a thing. Bands are scaled to
    what actually varies in NHL. Totals also tighten — a 1.5-goal total
    disagreement is large in a 6-goal sport, where 8 points of total edge
    would be the NBA equivalent.
    """
    score = 45
    # Moneyline edge carries the spread slot for hockey. Bands are in
    # win-probability points: an 8pp disagreement with the market is a
    # large NHL edge, the way 4 points is in basketball.
    if ml_edge is not None:
        if ml_edge >= 0.08:
            score += 25
        elif ml_edge >= 0.055:
            score += 18
        elif ml_edge >= 0.035:
            score += 12
        elif ml_edge >= 0.02:
            score += 6
    elif projected_spread is not None and close_line is not None:
        # ══ 2026-10-21 · VERIFIED CORRECT — DO NOT MAKE THIS A SUBTRACTION ══
        # NBA carried this same `abs(ps + cs)` shape and it was WRONG there,
        # scoring market AGREEMENT as maximum edge on 46% of rows (fixed in
        # b356569b). NHL was checked the same day by the same method and is
        # RIGHT, because its two columns use OPPOSITE conventions:
        #
        #   projected_spread  POSITIVE = home favoured.
        #                     nhl_projection.py:253 computes margin = hg - ag,
        #                     and 187 of 187 stored rows satisfy
        #                     projected_spread == projected_home_goals -
        #                     projected_away_goals.
        #   close_puckline    NEGATIVE = home favoured (a handicap).
        #                     Home win rate 64.7% when < 0 (n=102) against
        #                     41.7% when > 0 (n=48).
        #
        # Opposite conventions, so the SUM cancels on agreement, which is what
        # an edge measure has to do. Worked example: puckline -1.5 with the
        # model at +0.5 gives |0.5 - 1.5| = 1.0, i.e. the model is a goal
        # short of the line it is being asked to cover.
        #
        # The lesson from the NBA bug is NOT "sums are wrong" — it is that the
        # convention belongs to whoever WRITES each column, and the two columns
        # in a pair can differ. Check both writers before changing this.
        edge = abs(float(projected_spread) + float(close_line))
        if edge >= 1.5:
            score += 25
        elif edge >= 1.0:
            score += 18
        elif edge >= 0.6:
            score += 12
        elif edge >= 0.3:
            score += 6
    ac = abs(int(confluence_net or 0))
    if ac >= 5:
        score += 18
    elif ac >= 4:
        score += 12
    elif ac >= 3:
        score += 8
    elif ac >= 2:
        score += 4
    if projected_total is not None and close_total is not None:
        te = abs(float(projected_total) - float(close_total))
        if te >= 1.5:
            score += 8
        elif te >= 1.0:
            score += 5
        elif te >= 0.6:
            score += 3
    return min(100, max(0, score))


def sweat_tier(score) -> str:
    s = int(score or 0)
    if s >= 80:
        return 'PRIME'
    if s >= 65:
        return 'STRONG'
    if s >= 50:
        return 'LIGHT_LEAN'
    return 'PASS'


def enrich_sweat(rows: list) -> None:
    """Write the server-owned score. Must run after market + elo + team
    stats + goalies, or it scores against nulls."""
    capped = 0
    for row in rows:
        net, bd = compute_confluence(row)
        row['signal_confluence_net'] = net
        row['signal_confluence_breakdown'] = bd
        close_line = row.get('close_puckline')
        if close_line is None:
            close_line = row.get('close_spread')
        score = compute_sweat_score(row.get('projected_spread'), close_line,
                                    net, row.get('projected_total'),
                                    row.get('close_total'),
                                    ml_edge=compute_ml_edge(row))
        # Same no-corroboration cap as NBA: a score resting on one
        # dimension is not confluence. NBA's first scored slate came out
        # 9-of-14 STRONG on empty breakdowns; this stops the same thing
        # happening here before anyone sees it.
        if not bd:
            if score >= 65:
                capped += 1
            score = min(score, 64)
        row['sweat_score'] = score
        row['sweat_tier'] = sweat_tier(score)
        row['sweat_tier_current'] = row['sweat_tier']
    if capped:
        print(f'    ⚠ {capped} game(s) capped to LIGHT_LEAN — no corroborating signals')


def run_for_date(game_date: date, dry_run: bool = False) -> int:
    print(f'  {game_date}')
    games = get_schedule(game_date.isoformat())
    if not games:
        print('    no games')
        return 0
    # Add game_date + season stamps
    for g in games:
        g['game_date'] = game_date
        g['season'] = _season_for_date(game_date)
    season = _season_for_date(game_date)

    print(f'    fetched {len(games)} games — enriching...')
    enrich_market(games)
    enrich_nhl_elo(games)  # 2026-08-17: Elo-driven projected_home_wp + total
    # 2026-09-27: runs AFTER Elo on purpose — it takes over projected_total
    # with a league-calibrated number while leaving Elo's projected_home_wp
    # intact as its own separate lens. See enrich_nhl_projection.
    enrich_nhl_projection(games)
    enrich_team_stats(games, season)
    enrich_goalies(games, season)
    enrich_rest_and_travel(games)
    # 2026-10-12: h2h + venue-form counts. Must run BEFORE the ensemble
    # scores the row, since 13 signals read these columns.
    enrich_h2h_and_form(games)
    # Last — it scores the disagreement between market and model, so it
    # needs both sides already attached.
    enrich_sweat(games)

    written = upsert_context(games, dry_run=dry_run)
    print(f'    {"[DRY] " if dry_run else ""}wrote {written} contexts')
    return written


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--date', help='YYYY-MM-DD (default: today ET)')
    p.add_argument('--days', type=int, default=1,
                   help='number of days including start date (default: 1)')
    p.add_argument('--dry-run', action='store_true')
    # season_gate reads this off sys.argv, but strict argparse rejects
    # the unknown arg first — so the documented bypass could not be
    # passed. Declared here only so argparse allows it through.
    p.add_argument('--force-offseason', action='store_true',
                   help='build context even when the sport is out of season')
    args = p.parse_args()

    start = date.fromisoformat(args.date) if args.date else _et_now().date()
    print(f'=== NHL context enrichment · {start} + {args.days-1} days ===')
    total = 0
    for i in range(args.days):
        d = start + timedelta(days=i)
        total += run_for_date(d, dry_run=args.dry_run)
    print(f'\n{"[DRY] " if args.dry_run else ""}total written: {total}')


if __name__ == '__main__':
    try:
        from season_gate import season_gate_or_exit
        season_gate_or_exit('NHL')
    except ImportError:
        pass
    main()
