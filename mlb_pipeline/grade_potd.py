"""grade_potd — grade Pick of the Day (best_bet_YYYY-MM-DD) rows.

Written 2026-09-08 to fill the gap where POTD narratives were being
generated + cached in jerry_cache but never graded post-game. Users
saw ungraded POTD entries every morning ("POTD: MIN ML — PENDING")
even for games that had finished the day before.

Reads:
  jerry_cache.game_id = 'best_bet_YYYY-MM-DD'
  jerry_cache.data → { sport, game (matchup + id), pick side/market, ...}

Looks up the game result:
  MLB → mlb_game_context.away_score, home_score
  NCAAF → ncaaf_game_results.home_score, away_score
  (extensible per SPORT_RESULT_TABLE map)

Computes W/L based on:
  ML: winner matches pick
  SPREAD / RL: adjusted margin vs line
  TOTAL: sum vs line
  Push handled explicitly.

Writes back to jerry_cache.data:
  result: 'Win' | 'Loss' | 'Push' | 'Void'
  graded_at: ISO timestamp

Idempotent — safe to re-run.

USAGE:
    python grade_potd.py                       # yesterday ET
    python grade_potd.py --date 2026-09-06     # specific date
    python grade_potd.py --backfill 7          # last 7 days
    python grade_potd.py --dry-run
"""
from __future__ import annotations
import argparse, os, re, sys, json
import datetime as dt
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try: sys.stdout.reconfigure(encoding='utf-8')
    except Exception: pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1); os.environ.setdefault(k.strip(), v.strip())

import requests


def _et_shift_dst():
    """UTC->ET offset, DST-correct: 4h in EDT, 5h in EST.

    2026-11-03. This file derived its own day as
    `(now_utc - _et_shift_dst()).date()`. Sweeping every UTC hour of 2026
    shows that disagrees with the true ET date in exactly one hour --
    04:00-04:59 UTC, on 127 days a year (the EST half) -- where it is a DAY
    AHEAD. Outside that hour this change is byte-identical.

    That hour is not idle: mlb_grade_overnight fires at 04:10 UTC and
    mlb_prop_calibration at 04:30 UTC, and the nightly chain the first runs
    includes the graders and the void sweep. A day-ahead date on a grader is
    feedback_window_from_runner_clock_is_a_day_ahead.

    Falls back to the old constant if sweat_dates or tzdata is unavailable,
    so this can never be the reason a job fails.
    """
    try:
        from sweat_dates import et_shift
        return et_shift()
    except Exception:                                        # noqa: BLE001
        import datetime as _d
        return _d.timedelta(hours=4)

SB  = os.environ['SUPABASE_URL']
KEY = os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or os.environ['SUPABASE_KEY']
H_R = {'apikey': KEY, 'Authorization': f'Bearer {KEY}'}
H_W = {**H_R, 'Content-Type': 'application/json', 'Prefer': 'return=minimal'}


SPORT_CTX_TABLE = {
    # sport → (results_table, home_score_col, away_score_col)
    # NB: results tables not context tables — grade_jerry_reads uses these.
    'MLB':   ('mlb_game_results',   'home_score', 'away_score'),
    'NFL':   ('nfl_game_results',   'home_score', 'away_score'),
    'NCAAF': ('ncaaf_game_results', 'home_score', 'away_score'),
    'NCAAB': ('ncaab_game_results', 'home_score', 'away_score'),
    'NBA':   ('nba_game_results',   'home_score', 'away_score'),
    'NHL':   ('nhl_game_results',   'home_score', 'away_score'),
}

# Sport → prop-pipeline table (used only when POTD is a player prop —
# e.g. "Jared Jones Under 15.5 Outs"). Grader looks up the pre-graded
# row by (game_id, player_name, prop_type, direction) and mirrors its
# result. Falls back to Void if the row exists but hasn't been graded.
PROP_TABLE_BY_SPORT = {
    'MLB': 'mlb_pipeline_props',
    'NFL': 'nfl_pipeline_props',
}

# Trailing-word → prop_type key. Order matters: check the longer
# multi-word phrases before single-word ones so "hits allowed"
# resolves as `ha_*` before "hits" alone matches `hits_*`.
# 2026-09-14: NFL entries added after Caleb Williams pass_attempts POTD
# (9/13) failed to parse and was marked "no-pick" instead of "Loss". NFL
# stat names must appear before MLB ones ONLY if they'd cross-match
# ("interceptions" is unique to NFL so order doesn't matter here).
_PROP_STAT_ALIASES = [
    # NFL passing
    ('pass attempts',      'pass_attempts'),
    ('pass completions',   'pass_completions'),
    ('passing yards',      'pass_yds'),
    ('pass yards',         'pass_yds'),
    ('pass yds',           'pass_yds'),
    ('pass touchdowns',    'pass_tds'),
    ('pass tds',           'pass_tds'),
    ('pass interceptions', 'pass_interceptions'),
    ('interceptions',      'pass_interceptions'),
    # NFL rushing
    ('rushing yards',      'rush_yds'),
    ('rush yards',         'rush_yds'),
    ('rush yds',           'rush_yds'),
    ('rush touchdowns',    'rush_tds'),
    ('rush tds',           'rush_tds'),
    ('rush attempts',      'rush_attempts'),
    ('carries',            'rush_attempts'),
    # NFL receiving
    ('receiving yards',    'rec_yds'),
    ('rec yards',          'rec_yds'),
    ('rec yds',            'rec_yds'),
    ('receiving tds',      'rec_tds'),
    ('rec tds',            'rec_tds'),
    ('receptions',         'receptions'),
    # MLB (unchanged)
    ('hits allowed',   'ha'),
    ('earned runs',    'er'),
    ('total bases',    'total_bases'),
    ('rbis',           'rbis'),
    ('strikeouts',     'ks'),
    ('walks',          'bb'),
    ('outs recorded',  'outs'),
    ('outs',           'outs'),
    ('ks',             'ks'),
    ('bb',             'bb'),
    ('home runs',      'hr'),
    ('runs',           'runs'),
    ('hits',           'hits'),
]


def _parse_prop_from_lean(lean: str) -> dict | None:
    """Return {player_name, direction, line, prop_type} if `lean` looks
    like a player-prop POTD (e.g. "Jared Jones Under 15.5 Outs"),
    else None.

    Handles:
      "Player Name Over 5.5 Hits Allowed"
      "Player Name Under 15.5 Outs"
      "Player Name Over 3.5 KS"
      "Player Name Under 2.5 Earned Runs"
    Ignores the "(Jerry NN/100)" parenthetical suffix.
    """
    if not lean or not isinstance(lean, str):
        return None
    # Strip trailing parenthetical (Jerry 80/100), (Model 74%), etc.
    txt = re.sub(r'\([^)]*\)\s*$', '', lean).strip()
    m = re.match(r'^(.+?)\s+(Over|Under)\s+(\d+(?:\.\d+)?)\s+(.+)$',
                 txt, re.IGNORECASE)
    if not m:
        return None
    player = m.group(1).strip()
    direction = m.group(2).lower()  # 'over' | 'under'
    line = float(m.group(3))
    stat_raw = m.group(4).strip().lower()
    prop_key = None
    for alias, key in _PROP_STAT_ALIASES:
        if stat_raw == alias or stat_raw.startswith(alias + ' '):
            prop_key = key; break
    if not prop_key:
        return None
    prop_type = f'{prop_key}_{direction}'  # e.g. 'outs_under', 'ha_over'
    return {
        'player_name': player,
        'direction': direction,
        'line': line,
        'prop_type': prop_type,
    }


def _grade_prop_via_pipeline(sport: str, game_id: str, date_str: str,
                             prop: dict) -> str | None:
    """Read the already-graded prop row from the sport's prop-pipeline
    table and return its result. Returns None (caller treats as Pending)
    if the row exists but hasn't been graded yet, or the row is missing.

    Match keys are (game_date, game_id, player_name, prop_type, direction)
    — same tuple `apply_prop_refit` writes the graded `result` to.

    2026-09-14: game_id is DROPPED from the match for NFL (and any sport
    where the ctx MD5 id differs from the results-side date+abbrev id).
    `_lookup_game_id_by_teams` returns the results-table id, but
    `nfl_pipeline_props.game_id` uses the ctx hash — the two never match
    → filter returns 0 rows → POTD grader returned no-pick. Since
    (game_date, player_name, prop_type, direction) is unique per POTD,
    dropping game_id is safe.
    """
    tbl = PROP_TABLE_BY_SPORT.get(sport)
    if not tbl or not prop:
        return None
    # Sports whose game_id in the prop table matches game_id in results.
    # MLB uses shared ids; NFL has the mismatch; NCAAF has no props table.
    _use_game_id = sport == 'MLB' and bool(game_id)
    try:
        params = {
            'game_date': f'eq.{date_str}',
            'player_name': f'eq.{prop["player_name"]}',
            'prop_type': f'eq.{prop["prop_type"]}',
            'direction': f'eq.{prop["direction"]}',
            'select': 'result,final_value,prop_line',
            'limit': '1',
        }
        if _use_game_id:
            params['game_id'] = f'eq.{game_id}'
        r = requests.get(f'{SB}/rest/v1/{tbl}',
                         headers=H_R,
                         params=params, timeout=15)
        if r.status_code != 200 or not r.json():
            return None
        row = r.json()[0]
        res = (row.get('result') or '').strip()
        # Prop grader writes 'Win'|'Loss'|'Push'|None (Pending)
        if res in ('Win', 'Loss', 'Push'):
            return res
        # Fallback: compute from final_value when the grader hasn't
        # stamped result yet (rare — prop grader runs before POTD grader,
        # but keep the belt-and-suspenders path for late-arriving stats).
        fv = row.get('final_value')
        pl = row.get('prop_line') or prop.get('line')
        if fv is not None and pl is not None:
            try:
                fv = float(fv); pl = float(pl)
                if abs(fv - pl) < 0.001:
                    return 'Push'
                went_over = fv > pl
                if prop['direction'] == 'over':
                    return 'Win' if went_over else 'Loss'
                return 'Loss' if went_over else 'Win'
            except (TypeError, ValueError):
                pass
        return None
    except Exception:
        return None


def _today_et() -> str:
    return (dt.datetime.now(dt.timezone.utc) - _et_shift_dst()).strftime('%Y-%m-%d')


def _fetch_potd(date_str: str) -> dict | None:
    r = requests.get(f'{SB}/rest/v1/jerry_cache',
                     headers=H_R,
                     params={'game_id': f'eq.best_bet_{date_str}',
                             'select': 'game_id,data,narrative,fetched_at'},
                     timeout=15)
    if r.status_code != 200 or not r.json():
        return None
    return r.json()[0]


def _fetch_game_result(sport: str, game_id: str, matchup=None,
                       date_str=None) -> dict | None:
    cfg = SPORT_CTX_TABLE.get(sport)
    if not cfg: return None
    tbl, home_col, away_col = cfg
    _sel = (f'{home_col},{away_col},home_team,away_team,game_date')
    r = requests.get(f'{SB}/rest/v1/{tbl}',
                     headers=H_R,
                     params={'game_id': f'eq.{game_id}',
                             'select': _sel},
                     timeout=15)
    rows = r.json() if r.status_code == 200 else []
    if not isinstance(rows, list):
        rows = []
    if not rows:
        # ══ 2026-12-08 · THE POTD'S game_id IS IN A THIRD KEY SPACE ═══════
        # The 12-07 POTD (Indiana +1.5) sat on 'Pending' while the game had
        # finished 91-71 -- an outright WIN, unrecorded. This lookup found
        # nothing and returned None before reaching the moved-game logic
        # below, so the pick could never settle.
        #
        # NCAAB carries THREE id spaces for one fixture: the POTD's own
        # 16-hex id, ncaab_game_context's 32-char md5, and
        # ncaab_game_results' `ncaab_YYYYMMDD_Away_Home`. On 12-07 the
        # context and results sets were 14 and 14 with an intersection of
        # ZERO. Every grader in this repo joins on game_id, so every one of
        # them is exposed to this; the receipt grader was fixed the same
        # day for the same reason.
        #
        # The team PAIR is the join that crosses all three. Measured over
        # 2026-12-03..12-07, 203 NCAAB fixtures resolved to 203 unique
        # results rows, 0 ambiguous, 0 missing. A pair claimed by more than
        # one game in the window is REFUSED rather than guessed -- grading
        # the wrong fixture turns a loss into a win
        # ([[feedback_two_tables_two_key_spaces]]).
        parts = [t.strip() for t in str(matchup or '').split('@') if t.strip()]
        if len(parts) != 2 or not date_str:
            return None
        try:
            _d = dt.date.fromisoformat(str(date_str)[:10])
        except (TypeError, ValueError):
            return None
        _lo, _hi = (_d - dt.timedelta(days=1)), (_d + dt.timedelta(days=5))
        r2 = requests.get(f'{SB}/rest/v1/{tbl}', headers=H_R, timeout=30,
                          params={'select': _sel,
                                  'and': f'(game_date.gte.{_lo.isoformat()},'
                                         f'game_date.lte.{_hi.isoformat()})',
                                  'limit': '2000'})
        cand = r2.json() if r2.status_code == 200 else []
        if not isinstance(cand, list):
            return None
        want = frozenset(_nk_team(t) for t in parts)
        hits = [x for x in cand
                if frozenset((_nk_team(x.get('home_team')),
                              _nk_team(x.get('away_team')))) == want
                and x.get(home_col) is not None
                and x.get(away_col) is not None]
        if len(hits) != 1:
            print(f'    game_id {str(game_id)[:16]} not in {tbl}; team pair '
                  f'{sorted(parts)} matched {len(hits)} played game(s) in '
                  f'{_lo}..{_hi} — refusing to guess')
            return None
        print(f'    game_id {str(game_id)[:16]} not in {tbl}; resolved by '
              f'team pair to {hits[0].get("away_team")} @ '
              f'{hits[0].get("home_team")} on {hits[0].get("game_date")}')
        rows = hits
    row = rows[0]
    hs = row.get(home_col); as_ = row.get(away_col)
    if hs is None or as_ is None:
        # ══ 2026-11-15 · A POTD WHOSE GAME MOVED COULD NEVER SETTLE ═════════
        # game_id is date-stamped in every sport here (ncaaf_20261114_O...),
        # so a postponed or mis-dated game mints a NEW id and the pick's own
        # id points at a row that will never carry a score. This returned
        # None, the caller printed "cannot grade yet", and the row stayed
        # Pending for good — which is how the 2026-11-14 POTD (Ole Miss ML
        # +120, Jerry 79) ended up on a phantom 11-14 schedule row while the
        # real game was on 11-15.
        #
        # void_orphaned_picks used to "resolve" exactly this by writing Void,
        # settling a live pick as a returned stake. That path is now gated on
        # the successor having actually been played, which leaves this gap to
        # close properly: follow the matchup forward to the row that has a
        # score. Bounded to +WINDOW days so a pick cannot be graded against
        # the next meeting of the same two teams weeks later — Washington @
        # Utah is listed on 11-14, 11-15 AND 12-05, and only the December
        # game is real.
        _WINDOW = 5
        d0 = str(row.get('game_date') or '')[:10]
        ht, at = row.get('home_team'), row.get('away_team')
        if not (d0 and ht and at):
            return None
        try:
            _lo = dt.date.fromisoformat(d0)
        except ValueError:
            return None
        _hi = (_lo + dt.timedelta(days=_WINDOW)).isoformat()
        r2 = requests.get(f'{SB}/rest/v1/{tbl}', headers=H_R,
                          params={'home_team': f'eq.{ht}',
                                  'away_team': f'eq.{at}',
                                  'game_date': f'gt.{d0}',
                                  f'{home_col}': 'not.is.null',
                                  'select': f'{home_col},{away_col},home_team,'
                                            f'away_team,game_date',
                                  'order': 'game_date.asc', 'limit': '1'},
                          timeout=15)
        if r2.status_code != 200 or not r2.json():
            return None
        row2 = r2.json()[0]
        d2 = str(row2.get('game_date') or '')[:10]
        if not d2 or d2 > _hi:
            print(f'    (same matchup found on {d2}, beyond the {_WINDOW}d '
                  f're-date window from {d0} — not grading against it)')
            return None
        hs = row2.get(home_col); as_ = row2.get(away_col)
        if hs is None or as_ is None:
            return None
        print(f'    re-dated: {at} @ {ht} had no score on {d0}, grading '
              f'against the {d2} result')
        row = row2
    return {
        'home_score': float(hs), 'away_score': float(as_),
        'home_team': row.get('home_team'), 'away_team': row.get('away_team'),
    }


def _grade_pick(sport: str, market: str, side: str, line, home_score: float,
                away_score: float) -> str:
    """Return 'Win' | 'Loss' | 'Push' | 'Void' given a graded final."""
    market = (market or '').lower()
    side = (side or '').upper()
    try:
        line = float(line) if line not in (None, '') else None
    except (TypeError, ValueError):
        line = None
    if market in ('ml', 'moneyline', 'fight'):
        if home_score == away_score: return 'Push'
        winner = 'HOME' if home_score > away_score else 'AWAY'
        return 'Win' if side == winner else 'Loss'
    if market in ('total',):
        if line is None: return 'Void'
        total = home_score + away_score
        if abs(total - line) < 0.001: return 'Push'
        went_over = total > line
        if side in ('OVER', 'O'):  return 'Win' if went_over else 'Loss'
        if side in ('UNDER', 'U'): return 'Loss' if went_over else 'Win'
        return 'Void'
    if market in ('rl', 'spread', 'runline'):
        if line is None: return 'Void'
        # `line` is the pick's own side line (e.g. HOME -1.5 → line = -1.5)
        margin = (home_score - away_score) if side == 'HOME' else (away_score - home_score)
        adj = margin + line  # line is signed relative to the side taken
        if abs(adj) < 0.001: return 'Push'
        return 'Win' if adj > 0 else 'Loss'
    return 'Void'


def _lookup_game_id_by_teams(sport: str, date_str: str, away: str, home: str) -> str | None:
    """POTD stores home/away team names but not game_id. Look it up."""
    cfg = SPORT_CTX_TABLE.get(sport)
    if not cfg or not away or not home: return None
    tbl = cfg[0]
    date_col = 'game_date'
    r = requests.get(f'{SB}/rest/v1/{tbl}',
                     headers=H_R,
                     params={date_col: f'eq.{date_str}',
                             'home_team': f'eq.{home}',
                             'away_team': f'eq.{away}',
                             'select': 'game_id'},
                     timeout=15)
    if r.status_code == 200 and r.json():
        return r.json()[0].get('game_id')
    return None


# Market words that mean "this is a spread / run-line / puck-line pick".
# Word-bounded so a team name containing the letters cannot trip it.
_SPREAD_WORD_RE = re.compile(r'\b(rl|ats|spread|puck\s*line|run\s*line)\b', re.I)


def _extract_pick_from_potd(data: dict, date_str: str) -> dict:
    """Best-effort extraction of pick side/market/line from the POTD data blob."""
    game = data.get('game') or {}
    sport = data.get('sport') or 'MLB'
    game_id = (data.get('game_id') or game.get('id') or game.get('game_id')
               or _lookup_game_id_by_teams(sport, date_str,
                                           game.get('away_team'), game.get('home_team')))
    # Pick side / market are stored in a few places depending on how POTD was
    # composed. Try each key in order.
    pick_side_raw = (data.get('leanDisplay') or data.get('pick') or
                     data.get('call_text') or data.get('call_side') or '')

    # ══ 2026-10-08 · THE CACHE BLOB DOES NOT CONTAIN THE PICK ══
    # Andy, two mornings running: "yesterday POTD is graded incorrectly in
    # sweat card recap, second day in a row".
    #
    # jerry_cache.best_bet_<date>.data holds exactly six keys —
    # matchup, narrative, pipelineGenerated, result, score, sport. There is
    # NO leanDisplay, pick, call_text, call_side, game_id or prop_line. So
    # every lookup above returns '' and this grader has been deciding Win or
    # Loss WITHOUT EVER SEEING THE PICK. It is right only when the POTD
    # happens to be a plain side and the game-level fallback agrees.
    #
    # It is wrong whenever the POTD is a player prop, which is most days:
    #     10-06  Yamamoto Over 17.5 Outs   threw 21  -> graded Loss
    #     10-07  Mahle    Over 13.5 Outs   threw 19  -> graded Loss
    # Both are wins. The prop rows in mlb_pipeline_props had it right the
    # whole time (outs_over, final_value 21 and 19, result Win) and so did
    # public_receipts; only this path, which feeds the app's recap, was wrong.
    #
    # The pick text DOES exist — daily_best_bet_history.lean carries it
    # verbatim ("Yoshinobu Yamamoto Over 17.5 Outs (Jerry 85/100)"), and this
    # file already reads that table elsewhere. Use it when the blob is bare.
    if not str(pick_side_raw).strip():
        try:
            _h = requests.get(f'{SB}/rest/v1/daily_best_bet_history',
                              headers=H_R,
                              params={'bet_date': f'eq.{date_str}',
                                      'select': 'lean,game', 'limit': '1'},
                              timeout=15)
            if _h.status_code == 200 and _h.json():
                _row = _h.json()[0] or {}
                pick_side_raw = _row.get('lean') or ''
                if pick_side_raw:
                    print(f'  {date_str}: pick recovered from '
                          f'daily_best_bet_history.lean -> {pick_side_raw!r}')
                # the blob has no teams either; the history row does
                if not game and _row.get('game'):
                    _g = str(_row['game'])
                    if ' @ ' in _g:
                        _a, _hm = _g.split(' @ ', 1)
                        game = {'away_team': _a.strip(), 'home_team': _hm.strip()}
                        if not game_id:
                            game_id = _lookup_game_id_by_teams(
                                sport, date_str, game['away_team'],
                                game['home_team'])
        except Exception as _e:                              # noqa: BLE001
            print(f'  {date_str}: lean recovery failed ({_e})')
    call_market = (data.get('call_market') or data.get('market') or '').lower()
    call_side = data.get('call_side') or ''
    call_line = data.get('call_line') or data.get('prop_line') or data.get('line')
    call_side_team = None
    prop_info = None
    # If we only have leanDisplay text like "Toronto Blue Jays ML",
    # "Over 8.5", "Texas Rangers RL +1.5", or "Jared Jones Under 15.5 Outs",
    # parse it.
    if not call_side and pick_side_raw:
        s = str(pick_side_raw).strip()
        # 2026-09-11: strip any trailing parenthetical suffix ONCE up front
        # ("(Jerry 80/100)" etc.) so every branch below sees clean text.
        s = re.sub(r'\s*\([^)]*\)\s*$', '', s).strip()
        low = s.lower()
        # 1. Player prop pattern ("Player Name Over/Under N.N StatName")
        #    Must be checked BEFORE the totals branch or "Under 15.5" in the
        #    middle of the string never wins vs the totals startswith check.
        prop_info = _parse_prop_from_lean(s)
        if prop_info:
            call_market = 'prop'
            call_side = prop_info['direction'].upper()
            call_line = prop_info['line']
        elif ' ml' in low or low.endswith('ml'):
            call_market = call_market or 'ml'
            # Team side determined via game_id lookup — leave call_side blank
            # and let the grader look up which side won
            call_side = '__PARSE_TEAM__'
            call_side_team = s[:-3].strip() if low.endswith(' ml') else s.replace(' ML', '').strip()
        elif _SPREAD_WORD_RE.search(low):
            # 2026-09-11: "Team Name RL +1.5" / "Team Name -1.5 Spread"
            # → market=rl, team + signed line; grader resolves side later.
            #
            # 2026-10-04: this only knew 'rl' and 'spread', so the NFL POTD
            # "BUF ATS -7 (Jerry 70/100)" matched NO branch, left call_market
            # empty, and the function below would have stamped the date
            # 'no-pick' — erasing a real published play that LOST (BUF won by
            # 3) from the Receipts calendar. Football POTDs are written as ATS
            # and hockey as puckline, so all three vocabularies belong here.
            call_market = call_market or 'rl'
            m_line = re.search(r'([+-]\s*\d+(?:\.\d+)?)', s)
            if m_line:
                try: call_line = float(m_line.group(1).replace(' ', ''))
                except (TypeError, ValueError): call_line = None
            # Team name is everything before the market word or the signed line
            call_side = '__PARSE_TEAM__'
            _team = re.split(r'\s+(?:rl|ats|spread|puck\s*line|run\s*line)\b'
                             r'|\s+[+-]\d', s, maxsplit=1,
                             flags=re.IGNORECASE)[0].strip()
            call_side_team = _team or None
        elif re.match(r'^.+?\s[+-]\s*\d+(?:\.\d+)?$', s):
            # ══ 2026-10-21 · THE THIRD PATCH TO THIS BRANCH, FIRST ON SHAPE ══
            # Andy: "Raptors POTD hit today promising start to NBA season."
            # It did. The stored result is 'no-pick'.
            #
            # Today's POTD was 'Toronto Raptors -8.5' - 60 conviction, a real
            # published play with a narrative. _SPREAD_WORD_RE above needs a
            # WORD (rl / ats / spread / puck line / run line) and a basketball
            # spread is written without one, so it matched nothing, left
            # call_market empty, and the branch below stamped the date
            # 'no-pick': the app records that we made no play on a day we made
            # one and won it.
            #
            # That branch has now been widened twice by adding vocabulary -
            # 'rl' and 'spread' in September, 'ats' and 'puck line' on 10-04
            # after 'BUF ATS -7' hit exactly this hole. Adding a fourth word
            # would fail again on the fifth. The SHAPE is what identifies a
            # spread: a team name followed by a signed number at the end of
            # the string. Props are matched before this (they carry
            # Over/Under plus a stat name) and totals after (they START with
            # over/under and so have no leading team), so this is reachable
            # only by a side with a line.
            call_market = call_market or 'rl'
            m_line = re.search(r'([+-]\s*\d+(?:\.\d+)?)\s*$', s)
            if m_line:
                try: call_line = float(m_line.group(1).replace(' ', ''))
                except (TypeError, ValueError): call_line = None
            call_side = '__PARSE_TEAM__'
            _team = re.split(r'\s+[+-]\s*\d', s, maxsplit=1)[0].strip()
            call_side_team = _team or None
        elif low.startswith('over'):
            call_market = call_market or 'total'
            call_side = 'OVER'
            try: call_line = float(low.replace('over','').split('(')[0].strip().split()[0])
            except (ValueError, IndexError): pass
        elif low.startswith('under'):
            call_market = call_market or 'total'
            call_side = 'UNDER'
            try: call_line = float(low.replace('under','').split('(')[0].strip().split()[0])
            except (ValueError, IndexError): pass
    return {
        'sport': sport, 'game_id': game_id, 'call_market': call_market,
        'call_side': call_side, 'call_line': call_line,
        'call_side_team': call_side_team,
        'prop_info': prop_info,
    }


def _existing_calendar_result(date_str: str):
    """Result already on the Receipts calendar for this date, or None.

    Added 2026-09-29 so a parse failure can check whether it is about to
    overwrite a real grade. Reads daily_best_bet_history because THAT is what
    the calendar renders and what the published record counts — jerry_cache
    disagreed with it on both dates they differed (08-22, 09-19) and was wrong
    both times.
    """
    try:
        r = requests.get(f'{SB}/rest/v1/daily_best_bet_history', headers=H_R,
                         params={'select': 'result',
                                 'bet_date': f'eq.{date_str}'}, timeout=15)
        if r.status_code == 200 and isinstance(r.json(), list) and r.json():
            return r.json()[0].get('result')
    except Exception:
        pass
    return None


class _SkipMirror(Exception):
    """Raised to abandon the history mirror without failing the run."""


def _nk_team(s) -> str:
    """Normalised team/matchup key: accents folded, punctuation stripped."""
    import unicodedata as _u
    s = _u.normalize('NFKD', str(s or ''))
    s = ''.join(c for c in s if not _u.combining(c))
    return re.sub(r'[^a-z0-9]', '', s.lower())


def _num(*vals):
    """The first value that is really a number, else None.

    2026-11-02: `sweat_score` was filled with `data.get('confidence')` as a
    fallback, and on a hand-set POTD that field holds a WORD ('lean'). A
    string into a numeric column 400s the whole upsert, so one unusable
    fallback would have silently cost the grade.
    """
    for v in vals:
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            return v
        if isinstance(v, str):
            try:
                return float(v)
            except ValueError:
                continue
    return None


def _history_identity_ok(date_str: str, graded_matchup) -> tuple[bool, str]:
    """May a grade be mirrored onto the history row for this date?

    ══ 2026-10-15 · THE PARTIAL MIRROR THAT FAKED A WIN ══
    ANDY: "could of swore i saw Guardians earlier and now i see dodgers" ...
    "LAD game ahsnt pkayed yet". Both true, and one defect.

    The mirror below builds {result, game, lean, narrative, ...} from
    jerry_cache and then drops every None:

        mirror = {k: v for k, v in mirror.items() if v is not None}

    That line exists for a good reason -- "never overwrite a good existing
    value with None" -- but it makes the write PARTIAL. On 2026-10-15
    leanDisplay and matchup were both None, so `result` and `narrative` were
    written while `game` and `lean` were dropped. The history row kept
    play_of_day's resolver pick (Los Angeles Dodgers ML) and received a
    Guardians narrative plus a Win -- for a Dodgers game that had not been
    played. mlb_game_results had Brewers @ Dodgers None-None while
    Rays @ Guardians finished 2-3, and resolved_at was stamped 17:10 ET,
    before first pitch.

    _fetch_game_result already refuses a game with no score, so the scores
    guard was never the gap. The gap was IDENTITY: nothing checked that the
    game being graded is the game the row published. Matching on bet_date
    alone is not matching on the bet.

    Same lesson as the 2026-10-08 odds fix at play_of_day.py:4866 -- the side
    there now comes from the pick's own label, "the only field that cannot
    describe a different bet than the one published". This applies that to the
    grade.

    Returns (ok, why). ok=False means skip the result/narrative mirror.
    """
    if not graded_matchup:
        return True, 'grader named no matchup — nothing to contradict'
    try:
        r = requests.get(f'{SB}/rest/v1/daily_best_bet_history', headers=H_R,
                         params={'select': 'game,lean,result',
                                 'bet_date': f'eq.{date_str}',
                                 'limit': '1'}, timeout=15)
        if r.status_code != 200 or not r.json():
            return True, 'no history row yet'
        existing = r.json()[0] or {}
    except Exception as e:                                     # noqa: BLE001
        return True, f'history read failed ({type(e).__name__}) — not blocking'
    pub = str(existing.get('game') or '')
    if not pub:
        return True, 'history row has no game to contradict'
    gk, pk = _nk_team(graded_matchup), _nk_team(pub)
    if gk == pk or gk in pk or pk in gk:
        return True, 'same game'
    # A team named in the published LEAN but absent from the graded matchup is
    # the clearest form of the mismatch.
    return False, (f'IDENTITY MISMATCH — grading {graded_matchup!r} but the '
                   f'published row is {pub!r} (lean {existing.get("lean")!r})')


def grade_potd(date_str: str, dry_run: bool = False) -> str:
    row = _fetch_potd(date_str)
    if not row:
        print(f'  {date_str}: no best_bet row'); return 'no-row'
    data = row.get('data') or {}
    if isinstance(data, str):
        try: data = json.loads(data)
        except (json.JSONDecodeError, TypeError): data = {}
    # 2026-12-10: 'Pending' IS NOT A GRADE, and treating it as one made every
    # owner-declared POTD permanently ungradeable. apply_owner_card_to_blob.py
    # (added 12-09, a203efa6) writes result='Pending' into the potd blob as a
    # display sentinel. 'Pending' is truthy and is not 'no-pick', so it entered
    # the already-graded branch below, then failed the Win/Loss/Push/Void test
    # and returned 'already' without ever grading. Measured: 12-09 Kennesaw St.
    # -1.5 WON and sat at Pending for a day, and the Sweat Card recap carried
    # potd=Pending with it, while 11-01/11-04/12-07/12-08 owner POTDs graded
    # fine because they predate that writer. Same class as a NULL that never
    # reaches a gate: the sentinel has to be excluded explicitly.
    _r = data.get('result')
    if _r and _r not in ('no-pick', 'Pending', 'pending'):
        # 'no-pick' is a parser-failure marker (e.g. an old grade that
        # couldn't decode a prop-type POTD before this file learned the
        # prop pattern). Re-grade those rows instead of treating them as
        # settled — that's how the 9/10 Jared Jones POTD gets its result.
        # 2026-09-09 dual-write reconciliation for already-graded rows:
        # older grades wrote only to jerry_cache. Backfill daily_best_bet_history
        # if it's stale (still 'Pending'). Non-fatal.
        _existing = data.get('result')
        if _existing in ('Win', 'Loss', 'Push', 'Void'):
            try:
                hc = requests.get(f'{SB}/rest/v1/daily_best_bet_history',
                                  headers=H_R,
                                  params={'bet_date': f'eq.{date_str}',
                                          'select': 'result', 'limit': '1'},
                                  timeout=10)
                if hc.status_code == 200 and hc.json():
                    hist_res = (hc.json()[0] or {}).get('result')
                    if hist_res in (None, 'Pending', ''):
                        _resolved_at = data.get('graded_at') or dt.datetime.now(dt.timezone.utc).isoformat()
                        requests.patch(f'{SB}/rest/v1/daily_best_bet_history',
                                       headers=H_W,
                                       params={'bet_date': f'eq.{date_str}'},
                                       json={'result': _existing,
                                             'resolved_at': _resolved_at},
                                       timeout=15)
                        print(f'  {date_str}: already graded ({_existing}) → history backfilled')
                        return 'already'
            except Exception:
                pass
        print(f'  {date_str}: already graded ({data.get("result")})'); return 'already'
    pick = _extract_pick_from_potd(data, date_str)
    if not pick['game_id'] or not pick['call_market']:
        # 2026-09-29 GUARD: a PARSE FAILURE MUST NOT OVERWRITE A GOOD GRADE.
        #
        # This branch used to write 'no-pick' unconditionally, and a --backfill
        # run over dates the parser cannot read destroyed two correct results
        # on the Receipts calendar:
        #
        #   08-16  "Under 10.5"          Win -> no-pick
        #          (TEX 2 @ ATH 5 = 7 total: a clear Under win)
        #   08-21  "Pittsburgh Pirates RL 1.5"  Win -> Void
        #          (PIT 4 @ LAD 5, lost by 1, RL +1.5 covers)
        #
        # Both had a real `lean` on the calendar — the pick existed, only the
        # parser could not extract a game_id from the cached blob. The published
        # record went 74-55-4 -> 72-55-4 on a run whose whole purpose was to
        # make it MORE complete. Andy's standing rule, and the right one: do not
        # mess with records.
        #
        # 'no-pick' is only honest for a date that has NO pick. If the calendar
        # already holds a terminal result, or the row carries a lean, the
        # parser's inability to read it is a parser problem and the existing
        # grade stands. Reported so it can be fixed, never silently overwritten.
        _prior = _existing_calendar_result(date_str)
        if _prior in ('Win', 'Loss', 'Push', 'Void'):
            print(f'  {date_str}: cannot extract pick (game_id={pick["game_id"]!r}, '
                  f'market={pick["call_market"]!r}) — KEEPING existing grade '
                  f'{_prior!r}, not overwriting')
            return 'unparseable-kept'
        # 2026-10-21: the comment above already states the rule - "'no-pick'
        # is only honest for a date that has NO pick ... or the row carries a
        # lean" - but only the first half was implemented. A date with no
        # prior grade and a perfectly good pick text still got stamped
        # 'no-pick', which is what happened to 'Toronto Raptors -8.5' today.
        # A pick we can SEE but cannot PARSE is a parser defect; leaving the
        # result NULL says "not graded yet", which is true, where 'no-pick'
        # says "we never played", which is false and removes a real result
        # from the denominator.
        _lean_text = (data.get('leanDisplay') or data.get('pick')
                      or data.get('call_text') or data.get('call_side') or '')
        if str(_lean_text).strip():
            print(f'  {date_str}: UNPARSEABLE but a pick IS present '
                  f'({str(_lean_text).strip()!r}) - leaving result NULL, '
                  f'NOT writing no-pick. Fix the parser.', file=sys.stderr)
            return 'unparseable-has-pick'
        print(f'  {date_str}: cannot extract pick (game_id={pick["game_id"]!r}, '
              f'market={pick["call_market"]!r}) - marking as no-pick')
        result_payload = {'result': 'no-pick', 'graded_at': dt.datetime.now(dt.timezone.utc).isoformat()}
    elif pick['call_market'] == 'prop':
        # 2026-09-11: prop-type POTDs (e.g. "Jared Jones Under 15.5 Outs")
        # grade via the sport's *_pipeline_props table where the prop grader
        # already wrote a `result`. Prior version fell through to the totals
        # branch, mis-parsed the line as the player's first name, and left
        # a `no-pick` row on the Receipts calendar even though the prop was
        # graded. 9/10 Jones Under 15.5 Outs (21 actual = Loss) hit exactly
        # this path.
        pres = _grade_prop_via_pipeline(pick['sport'], pick['game_id'],
                                         date_str, pick['prop_info'])
        if pres is None:
            print(f'  {date_str}: prop grade pending / row missing '
                  f'({pick["prop_info"]["player_name"]} {pick["prop_info"]["prop_type"]})')
            return 'pending'
        print(f'  {date_str}: {pick["sport"]} PROP '
              f'{pick["prop_info"]["player_name"]} {pick["prop_info"]["direction"].upper()} '
              f'{pick["prop_info"]["line"]} {pick["prop_info"]["prop_type"]} -> {pres}')
        result_payload = {'result': pres,
                          'graded_at': dt.datetime.now(dt.timezone.utc).isoformat(),
                          'graded_by': 'grade_potd.py (prop path)'}
    else:
        game = _fetch_game_result(
            pick['sport'], pick['game_id'],
            matchup=(data.get('matchup')
                     or ((data.get('game') or {}).get('matchup')
                         if isinstance(data.get('game'), dict) else None)),
            date_str=date_str)
        if not game:
            print(f'  {date_str}: game result missing '
                  f'(sport={pick["sport"]}, gid={pick["game_id"][:16]}) — cannot grade yet')
            return 'pending'
        # Resolve team ML picks to HOME/AWAY
        call_side = pick['call_side']
        if call_side == '__PARSE_TEAM__':
            team = (pick['call_side_team'] or '').lower()
            ht = (game['home_team'] or '').lower()
            at = (game['away_team'] or '').lower()
            # Startswith / contains — team names can vary in length
            if team and (team in ht or ht.startswith(team.split()[0]) or team.startswith(ht.split()[0])):
                call_side = 'HOME'
            elif team and (team in at or at.startswith(team.split()[0]) or team.startswith(at.split()[0])):
                call_side = 'AWAY'
            else:
                print(f'  {date_str}: team ML pick "{pick["call_side_team"]}" '
                      f'does not match home({game["home_team"]}) or away({game["away_team"]})')
                return 'unmatched-team'
        result = _grade_pick(pick['sport'], pick['call_market'], call_side,
                             pick['call_line'], game['home_score'], game['away_score'])
        print(f'  {date_str}: {pick["sport"]} {pick["call_market"].upper()} {call_side} '
              f'{game["away_team"]} @ {game["home_team"]} '
              f'({int(game["away_score"])}-{int(game["home_score"])}) -> {result}')
        result_payload = {'result': result,
                          'graded_at': dt.datetime.now(dt.timezone.utc).isoformat(),
                          'graded_by': 'grade_potd.py'}
    if dry_run:
        print(f'    [DRY] would patch: {result_payload}')
        return 'dry'
    # Patch data JSONB in jerry_cache
    updated_data = {**data, **result_payload}
    r = requests.patch(f'{SB}/rest/v1/jerry_cache',
                       headers=H_W,
                       params={'game_id': f'eq.best_bet_{date_str}'},
                       json={'data': updated_data},
                       timeout=15)
    if r.status_code not in (200, 204):
        print(f'  {date_str}: jerry_cache PATCH failed {r.status_code}: {r.text[:200]}')
        return 'patch-failed'

    # 2026-09-09 DUAL-WRITE FIX. Root cause of "Sept 7 not graded on
    # Receipts calendar" bug — the calendar reads daily_best_bet_history
    # (via app/index.tsx:5498) not jerry_cache. Grader wrote to
    # jerry_cache.data.result but daily_best_bet_history.result stayed
    # 'Pending' forever → calendar showed ungraded cell for a day that
    # jerry_cache knew was a Win.
    # Fix: mirror the grade into daily_best_bet_history so the calendar
    # source of truth stays in sync. Non-fatal — jerry_cache patch above
    # is authoritative; the history patch is calendar convenience.
    # 2026-09-29 PATCH -> UPSERT. The mirror above was a PATCH on
    # bet_date=eq.<date>. When no calendar row existed for that date it matched
    # NOTHING, returned 204, and did nothing — so the grader could never create
    # a missing row, only update one that was already there. Measured
    # 2026-09-29: 5 POTDs in the 45-day window (08-15, 08-17, 08-18, 08-19,
    # 09-28) existed in jerry_cache and had NO calendar row at all, which means
    # they were invisible on the Receipts tab AND absent from the published
    # record's denominator. Same silent-success class as the pick-lock stamp
    # that could not be cleared: a 2xx on a write that matched no row.
    #
    # bet_date is unique (140 rows / 140 distinct, verified) so on_conflict
    # upsert is safe and idempotent. A created row carries the full pick, not a
    # result-only stub, so the calendar cell renders properly rather than
    # showing a graded outcome with no pick attached.
    #
    # NOTE on which surface is authoritative. The older comment above called
    # jerry_cache authoritative and the calendar "convenience". Measured today,
    # that is backwards where it matters: on both dates the two disagreed
    # (08-22, 09-19) the CALENDAR was right and jerry_cache was wrong — 09-19
    # was SEA 3 @ COL 5 = 8 against a close_total of 10.5, a clear Loss on an
    # Over, which jerry_cache had recorded as Void. The calendar is what feeds
    # the public record, so it is the one that has to be correct.
    try:
        result_val = result_payload.get('result')  # 'Win' | 'Loss' | 'Push' | 'Void'
        if result_val:
            _g = (data.get('game') or {}) if isinstance(data.get('game'), dict) else {}
            _score = (data.get('score') or {}) if isinstance(data.get('score'), dict) else {}
            mirror = {
                'bet_date': date_str,
                'result': result_val,
                'resolved_at': result_payload.get('graded_at'),
                'sport': data.get('sport') or row.get('sport'),
                'game': _g.get('matchup') or data.get('matchup'),
                'lean': data.get('leanDisplay'),
                # 2026-11-02: was `_score.get('total') or
                # data.get('confidence')`. On a hand-set POTD `confidence`
                # is a WORD -- the 11-01 payload holds 'lean' -- and
                # sweat_score is numeric, so the whole mirror would have
                # 400'd and the grade would never have landed. Only a real
                # number is eligible.
                'sweat_score': _num(_score.get('total'),
                                    data.get('confidence')),
                'narrative': data.get('narrative'),
            }
            # Never overwrite a good existing value with None. This makes
            # the write PARTIAL, which is how a Guardians grade landed on a
            # Dodgers pick on 2026-10-15 — see _history_identity_ok.
            mirror = {k: v for k, v in mirror.items() if v is not None}

            # IDENTITY GATE: refuse to stamp a result/narrative onto a row
            # that published a DIFFERENT game. Matching on bet_date is not
            # matching on the bet.
            _ok, _why = _history_identity_ok(
                date_str, mirror.get('game') or _g.get('matchup')
                or data.get('matchup'))
            if not _ok:
                # 2026-11-02 . THIS USED TO POP ONLY THREE KEYS.
                # result, narrative and resolved_at were dropped and
                # `sport`, `game`, `lean` and `sweat_score` were left in
                # the payload -- so a grade that had just been judged
                # UNSAFE to apply still rewrote the row's IDENTITY to the
                # game it had mismatched on. A gate that blocks the verdict
                # and lets the pick through is worse than no gate: it
                # produces a row that is internally inconsistent, which is
                # what 11-01 looked like (lean 'MIN +3.5' on game 'Boston
                # Celtics @ Orlando Magic').
                #
                # If the identity does not match, nothing is mirrored.
                print(f'  {date_str}: REFUSING to mirror grade — {_why}')
                print(f'      dropped the WHOLE mirror, identity included: '
                      f'{sorted(k for k in mirror if k != "bet_date")}')
                raise _SkipMirror()
            if not any(k not in ('bet_date',) for k in mirror):
                print(f'  {date_str}: nothing left to mirror after the '
                      f'identity gate')
                raise _SkipMirror()
            hr = requests.post(
                f'{SB}/rest/v1/daily_best_bet_history?on_conflict=bet_date',
                headers=dict(H_W, **{'Prefer': 'resolution=merge-duplicates,'
                                               'return=minimal'}),
                json=[mirror], timeout=15)
            if hr.status_code not in (200, 201, 204):
                print(f'  {date_str}: history mirror failed {hr.status_code}: {hr.text[:120]}')
    except _SkipMirror:
        pass
    except Exception as _e:
        print(f'  {date_str}: history mirror exception {_e}')

    return 'graded'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', help='YYYY-MM-DD (default: yesterday ET)')
    ap.add_argument('--backfill', type=int, default=0,
                    help='Grade last N days (default 0 = single date)')
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    if args.date:
        target = args.date
    else:
        target = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=4, days=1)).strftime('%Y-%m-%d')

    dates = [target]
    if args.backfill:
        base = dt.datetime.strptime(target, '%Y-%m-%d')
        dates = [(base - dt.timedelta(days=i)).strftime('%Y-%m-%d')
                 for i in range(args.backfill)]
    elif not args.date:
        # 2026-10-04: the default was yesterday ONLY, so today's POTD could
        # never be graded on the day it ran. BUF ATS -7 sat 'Pending' on the
        # Receipts calendar hours after BUF won by 3 — a published LOSS the
        # user could see unresolved. Grading today first is safe: an unfinished
        # game returns 'pending' and writes nothing (grade_potd bails when the
        # game result is missing), and the whole function is idempotent.
        dates = [_today_et(), target]

    print(f'=== grade_potd · {len(dates)} date(s) · dry_run={args.dry_run} ===')
    counts = {'graded': 0, 'already': 0, 'pending': 0, 'no-row': 0,
              'dry': 0, 'unmatched-team': 0, 'patch-failed': 0}
    for d in dates:
        r = grade_potd(d, dry_run=args.dry_run)
        counts[r] = counts.get(r, 0) + 1
    print(f'\nSummary: {dict((k,v) for k,v in counts.items() if v > 0)}')


if __name__ == '__main__':
    main()
