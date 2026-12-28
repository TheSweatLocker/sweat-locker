#!/usr/bin/env python3
"""Fill a sport's context close lines from line_history.

Sports: NBA, NHL, NCAAB, NCAAF.  `--refresh-stale` additionally CORRECTS a
close that is already populated but whose game has not kicked off; see the
NCAAF block in SPORTS for why that mode had to exist.  `--self-test` proves
the refresh decision and the pre-kickoff guard without touching data.

== WHY (2026-10-28) =======================================================
R10 asked why some NBA games carry no ctx close line. Measured answer:

    nba_game_context rows up to today            135
    missing close_spread                          65
      of those, dated before the 10-21 opener     60   <- PRESEASON
      regular season                               5

So 60 of 65 are preseason and are not a defect at all; books barely line
those games and nothing downstream should be reading them (see
project_situational_records_include_preseason_playoffs_1022 for what
counting preseason has already cost us). The real gap is 5 games, and
4 of the 5 are Clippers games:

    2026-10-21  Sacramento Kings @ LA Clippers        401909842
    2026-10-23  LA Clippers @ Los Angeles Lakers      401909851
    2026-10-25  LA Clippers @ Oklahoma City Thunder   401909865
    2026-10-28  Los Angeles Lakers @ LA Clippers      401909892
    2026-10-23  Chicago Bulls @ Milwaukee Bucks       401909848  (not Clippers)

That is the same root cause as this morning's phantom-row work: the Odds
API says "Los Angeles Clippers" and everything else says "LA Clippers", so
`_canonical_id` found no schedule match and odds_pull_core MINTED an id.
line_history is keyed on whatever id the puller used, so every quote for
those games is filed under e.g.
`nba_20261028_Los_Angeles_Lakers_Los_Angeles_Clippers` and joins to
nothing. That is R12.

THE ALIAS FIX IS ALREADY LIVE AND VERIFIED. Commit 5717af94 added
name_aliases for the Clippers, and the switchover is visible in the data
for tonight's game:

    minted id   first 2026-10-27T23:26:19   last 2026-10-28T13:26:21
    ESPN id     first 2026-10-28T16:26:22   last 2026-10-28T21:26:23

Two consecutive polls, writes moved. So this script is not a workaround for
a live bug; it recovers the rows stranded before the fix landed.

IT DOES NOT REPOINT line_history. Rewriting the game_id on historical
quotes would edit the audit trail of what we saw and when, in order to fix
a derived table. Instead it joins on `matchup` + the capture batch, which
are stored on every quote and are id-independent, and writes only the
derived close_* columns on nba_game_context.

CONSENSUS DISCIPLINE. A median across books that disagree can invent a line
no book ever posted - a median of an even +/-1.5 split is 0.0, and a fake
line makes a fake price (feedback_consensus_line_must_be_posted). So the
line is the MODAL posted line among the latest quotes, and the price is the
median only among the books posting THAT line.

SIGN. nba close_spread is HOME-perspective and negative when home is
favoured (measured corr(close_spread, home margin) = -0.517 on n=2,449).

    python fill_nba_ctx_close_from_line_history.py
    python fill_nba_ctx_close_from_line_history.py --apply
"""
from __future__ import annotations
import argparse
import collections
import datetime as dt
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def _env(path):
    out = {}
    try:
        for line in open(path, encoding='utf-8', errors='replace'):
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


_E = _env(os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env'))
URL = _E.get('SUPABASE_URL') or os.environ.get('SUPABASE_URL')
KEY = (_E.get('SUPABASE_SERVICE_ROLE_KEY') or _E.get('SUPABASE_KEY')
       or os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
       or os.environ.get('SUPABASE_KEY'))
if not URL or not KEY:
    sys.exit('missing SUPABASE_URL / SUPABASE_KEY')
BASE = URL.rstrip('/') + '/rest/v1/'
HDR = {'apikey': KEY, 'Authorization': 'Bearer ' + KEY,
       'Content-Type': 'application/json'}
#: NBA's first regular-season date. Earlier ctx rows are preseason and are
#: deliberately left alone rather than filled.
# ══ 2026-11-02 · GENERALISED TO NHL, AND PUT ON A SCHEDULE ═════════════
# This started as a one-off recovery for 5 NBA games stranded by the
# Clippers alias bug (see WHY above). It is now the thing that keeps the
# morning card from composing blind, because the real gap is not historical.
#
# MEASURED 2026-11-02 05:00 ET. Every NBA context row for TODAY carried a
# NULL close_spread and close_total -- all 15 of them -- while line_history
# held 19,094 NBA quotes covering all 15 games, newest capture 10:26Z, and
# 15 of 15 joined on game_id. The data was there and the column was empty.
#
# WHY: nba_game_context.py fills close_spread from a LIVE Odds API call at
# run time (nba_game_context.py:208). So the lines can only appear when the
# pipeline runs -- and that is far too late:
#
#   stage                                     lands (UTC)      ET
#   daily_card composes + locks the card      09:18-11:41   04:18-06:41
#   Sweat Card HARD LOCK                            --         12:00
#   nba_pipeline fills NBA ctx + reads        16:53-17:52   11:53-12:52
#   nhl_pipeline                              17:10-17:52   12:10-12:52
#
# Measured cron delay for those pipelines, 23 and 22 observed runs:
# nba 0 12 * * * -> min 3.0h, median 4.9h, max 9.0h; nhl 5 12 * * * ->
# min 3.3h, median 5.1h, max 9.1h. A single cron cannot be aimed through
# that, which is why this runs OFTEN instead of early -- the same reasoning
# as .github/workflows/the_fade.yml. Delay moves a schedule's phase, not
# its frequency.
#
# So NBA market data lands roughly six hours after the card that should
# carry it was already built and frozen. Andy, 11-01: "your nba picks have
# been solid sio far when hand ucrated" -- hand-curated is the only way an
# NBA play has been able to reach a card at all.
#
# It fills NULLS ONLY (the `never overwrite something already stored` line
# below), so it cannot fight the pipeline: whichever runs first wins and the
# other is a no-op. line_history is polled continuously and costs no Odds
# API quota.
SPORTS = {
    'NBA': {'table': 'nba_game_context', 'kickoff': 'commence_time_utc',
            # the 10-21 opener. Earlier rows are PRESEASON and books barely
            # line them -- 60 of 65 historical NULLs were preseason and are
            # not a defect (project_situational_records_include_preseason_playoffs_1022).
            'season_open': '2026-10-21'},
    'NHL': {'table': 'nhl_game_context', 'kickoff': 'commence_time',
            'season_open': '2026-10-07',
            # nhl_game_context has NO close_spread_home_price /
            # close_spread_away_price. Naming them in an explicit select
            # returns 42703 and the read comes back EMPTY, which reads as
            # "no rows to fill" rather than as an error
            # (feedback_explicit_select_silent_blanks -- third time in two
            # days). So the optional columns are declared per sport and the
            # select is built from what the table has.
            'no_cols': ('close_spread_home_price',
                        'close_spread_away_price')},
    # ══ 2026-11-02 · NCAAB JOINS ON (DATE + RESOLVED TEAMS) ═══════════════
    # Its ids CANNOT join. line_history mints a composed string
    # ('ncaab_20261103_Milwaukee_USC'); ncaab_game_context stores an
    # md5-style hash ('aba48d8d67ce2a195effdea02236b8f0'). Nothing bridges
    # those but the teams and the day.
    #
    # On 11-02 I wrote that bridging them "needs a team-name alias layer"
    # and that building one by guess was the risk. The layer already
    # existed: ncaab_team_aliases, 365 rows, 361 with odds_api_name AND
    # espn_id, built deliberately as "a PERMANENT lookup table -- not
    # runtime fuzzy matching". ncaab_team_resolver reads it and now covers
    # 244 of 244 ctx names and 150 of 150 line_history names.
    #
    # The join was still dead for a second reason, which was the real one:
    # ncaab_game_context filed every row under the JOB RUN DATE
    # (today_et()), so 136 of 138 rows sat on the wrong day. Measured over
    # the 78 distinct NCAAB games line_history holds:
    #       before the date repair   1 of 78 matched a ctx row
    #       after                   75 of 78
    # The 3 misses are two games ctx does not carry and one where the feeds
    # disagree on the tip date. Neither is a name failure.
    'NCAAB': {'table': 'ncaab_game_context', 'kickoff': 'game_time_et',
              # 2026-27 opens 11-01. There is no NCAAB preseason to exclude.
              'season_open': '2026-11-01',
              # This table has NONE of the four price columns. Naming one in
              # an explicit select returns 42703 and the read comes back
              # EMPTY, which reads as "no rows to fill"
              # (feedback_explicit_select_silent_blanks).
              'no_cols': ('close_spread_home_price',
                          'close_spread_away_price',
                          'close_total_over_price',
                          'close_total_under_price'),
              'join': 'alias'},
    # ══ 2026-12-28 · NCAAF, AND WHY ADDING IT IS NOT ONE LINE ═══════════
    # Andy, after spotting a wrong Army spread on the factor doc: "add
    # NCAAF to fill_ctx_close_from_line_history".
    #
    # THE DEFECT IT IS BEING ADDED FOR IS NOT A NULL. ncaaf_game_context
    # is missing close_spread on **0 of 986 rows**. The 12-28 Army @
    # Virginia Tech error was a close written 2026-12-26T17:38Z and never
    # refreshed: the doc served VT -2.0 while eleven books had Army -6.5,
    # the favourite on the other side. This pass only ever targeted rows
    # where close_spread IS NULL, so adding the sport alone would have
    # reported "0 targets, nothing to do" and fixed nothing
    # ([[feedback_a_threshold_on_the_read_path_is_not_a_gate]]). That is
    # what --refresh-stale is for; see its block in main().
    #
    # SIGN, measured before writing anything, on the agreement between
    # close_spread's sign and which side the moneyline makes favourite:
    #
    #     NFL     n=  311    0.6% home-handicap   -> POSITIVE = home fav
    #     NCAAF   n=  926   99.5% home-handicap   -> NEGATIVE = home fav
    #     NCAAB   n= 1949   99.2% home-handicap
    #     NBA     n=  480   99.4% home-handicap
    #     NHL     n=  619   98.1% home-handicap
    #
    # So NCAAF signs the spread like NCAAB and NFL is the lone exception,
    # even though NCAAF names every column the NFL way
    # ([[feedback_ncaaf_signs_the_spread_like_ncaab]]). The existing
    # store-as-posted logic is therefore CORRECT for NCAAF unchanged, and
    # the spread-vs-moneyline contradiction guard below protects it.
    #
    # NO join mode is needed: the default path tries game_id FIRST and
    # NCAAF ids match exactly (55 of the 57 ids line_history holds are in
    # ctx). The matchup fallback would fail here -- line_history stores
    # 'Army Black Knights @ Virginia Tech Hokies' against ctx's 'Army' and
    # 'Virginia Tech' -- so game_id is doing the work, not the fallback.
    # The `&` in 'Texas A&M' (18 ctx ids) is safe through req(): urlencode
    # escapes it to %26. The documented ampersand bug was a hand-built
    # in.() chunk, which this does not use.
    'NCAAF': {'table': 'ncaaf_game_context', 'kickoff': 'kickoff_utc',
              # earliest ctx row is 2026-08-29; no NCAAF preseason to skip
              'season_open': '2026-08-29',
              # NCAAF has ONLY close_home_ml / close_away_ml. Naming
              # home_ml_close in the select returns 42703 and the read
              # comes back EMPTY, which reads as "no rows to fill"
              # (feedback_explicit_select_silent_blanks). Measured per
              # table: NBA has only home_ml_close, NCAAF only
              # close_home_ml, NHL and NCAAB carry both.
              'ml_cols': ('close_home_ml', 'close_away_ml')},
}

#: The ML column names most of these tables use. NCAAF overrides it.
#: Declared because the script READS these, WRITES these, and compares
#: them against the spread's sign -- three places that must agree.
ML_COLS_DEFAULT = ('home_ml_close', 'away_ml_close')

SEASON_OPEN = '2026-10-21'          # rebound per --sport in main()
#: ET calendar day. A UTC "today" is tomorrow in ET for 4-5 hours a night
#: (feedback_window_from_runner_clock_is_a_day_ahead).
TODAY = (dt.datetime.now(dt.timezone.utc)
         - dt.timedelta(hours=4)).date().isoformat()
#: line_history.matchup is the RAW Odds API string, so it is un-aliased even
#: on rows written after the alias fix - the alias is applied when deriving
#: the game_id, not when storing the matchup. ctx stores the canonical name.
#: So the lookup has to try both spellings or it finds nothing, which is
#: exactly how the first run of this script reported 4 of 5 games as having
#: "no line_history under ANY id" while 400 quotes sat there.
MATCHUP_ALIASES = {
    'LA Clippers': ['Los Angeles Clippers'],
}


#: How far a stored close may sit from the book consensus before
#: --refresh-stale calls it stale. Half a point: anything smaller is the
#: normal disagreement between books that `_consensus` already resolves,
#: and rewriting on it would churn the column every run.
STALE_TOL = 0.5


def _as_utc(v):
    """A stored timestamp as an aware UTC datetime, or None.

    None on anything unparseable, and callers treat None as STARTED. A
    timestamp this cannot read must never be the reason a post-kickoff row
    gets rewritten.
    """
    if not v:
        return None
    t = str(v).strip().replace('Z', '+00:00')
    try:
        d = dt.datetime.fromisoformat(t)
    except ValueError:
        try:
            d = dt.datetime.fromisoformat(t[:19])
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def refresh_keep(row, fill, ml_cols):
    """Which of `fill`'s values may overwrite an already-populated row.

    Pulled out as a pure function so it can be PROVEN rather than only
    observed on a night when the line happens to have moved. The live path
    could otherwise only be exercised by writing a knowingly wrong value to
    a real game row, which is not a test, it is damage.

    Rules:
      * a NULL column is always filled (that is the original behaviour)
      * a populated close_spread / close_total is replaced only on a move
        of at least STALE_TOL -- below that it is book-to-book noise
        `_consensus` has already resolved, and rewriting on it would churn
        the column on every run
      * a price or moneyline moves ONLY alongside its own line. A fresh
        price beside a stale handicap is two numbers describing different
        markets -- the 12-28 Army row sat at -109/-101 against a line that
        had moved a full point ([[feedback_a_label_is_not_a_market]])
      * nothing else is ever overwritten
    """
    ml_h, ml_a = ml_cols
    keep = {}
    for k, v in fill.items():
        cur = row.get(k)
        if cur is None:
            keep[k] = v
        elif k in ('close_spread', 'close_total'):
            try:
                if abs(float(v) - float(cur)) >= STALE_TOL:
                    keep[k] = v
            except (TypeError, ValueError):
                pass
    if 'close_spread' in keep:
        for k in ('close_spread_home_price', 'close_spread_away_price',
                  ml_h, ml_a):
            if k in fill:
                keep[k] = fill[k]
    if 'close_total' in keep:
        for k in ('close_total_over_price', 'close_total_under_price'):
            if k in fill:
                keep[k] = fill[k]
    return keep


def req(method, path, params=None, body=None, extra=None):
    """GET/PATCH PostgREST. A list VALUE means two filters on one column.

    == 2026-12-16 . EVERY DATE-CAPPED READ WAS A 400 =====================
    The per-matchup read caps `captured_at` with a window, and expresses it
    as a LIST -- `['gte.2026-09-25', 'lt.2026-10-10']`. `urlencode` without
    `doseq` stringifies that list, so the wire carried

        captured_at=%5B%27gte.2026-09-25%27,+%27lt.2026-10-10%27%5D

    and PostgREST answered **400 PGRST100: unexpected "[" expecting "not"
    or operator**. Reproduced on the live API, both ways, before changing
    anything. That is every NHL/NBA/MLB per-matchup read with a date cap --
    on the 12-16 run, both NHL targets failed with exactly that 400 and the
    pass then reported "no line_history under ANY id for that matchup",
    which reads as an empty feed rather than a malformed query.

    `doseq=True` emits `captured_at=gte.X&captured_at=lt.Y`, which
    PostgREST ANDs. Verified live: the window binds (an impossible window
    returns 0 rows rather than everything) and a plain string value is
    encoded exactly as before.
    """
    u = BASE + path
    if params:
        u += '?' + urllib.parse.urlencode(params, safe='.,()*:', doseq=True)
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(u, data=data, method=method)
    for k, v in HDR.items():
        r.add_header(k, v)
    for k, v in (extra or {}).items():
        r.add_header(k, v)
    try:
        with urllib.request.urlopen(r, timeout=90) as resp:
            raw = resp.read().decode('utf-8', 'replace')
            return (json.loads(raw) if raw.strip() else None), resp.status
    except urllib.error.HTTPError as e:
        return e.read().decode('utf-8', 'replace')[:200], e.code


def paged(table, select, order, **filt):
    out, off = [], 0
    while True:
        p = {'select': select, 'order': order, 'limit': '1000',
             'offset': str(off)}
        p.update(filt)
        rows, st = req('GET', table, p)
        if not isinstance(rows, list):
            sys.exit('read of %s failed (%s): %s'
                     % (table, st, str(rows)[:160]))
        out += rows
        if len(rows) < 1000:
            return out
        off += 1000


def _f(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def _consensus(quotes, side):
    """(line, price, n_books, n_at_line) from the latest quotes for one side.

    Modal line first, then the median price among only the books posting it.
    """
    qs = [q for q in quotes if str(q.get('side') or '').lower() == side]
    if not qs:
        return None, None, 0, 0
    lines = [_f(q.get('line')) for q in qs if _f(q.get('line')) is not None]
    line = None
    if lines:
        line = collections.Counter(lines).most_common(1)[0][0]
        at = [q for q in qs if _f(q.get('line')) == line]
    else:
        at = qs                      # ml has no line
    prices = [_f(q.get('price')) for q in at if _f(q.get('price')) is not None]
    if not prices:
        return line, None, len(qs), len(at)
    return line, int(round(statistics.median(prices))), len(qs), len(at)


def run_sport(sport: str, a) -> int:
    """Fill one sport's context close lines. Returns 0 on success."""
    CFG = SPORTS[sport]
    season_open = CFG['season_open']
    print('=' * 94)
    print('FILL %s CLOSE LINES FROM line_history  (%s)'
          % (CFG['table'], 'APPLY' if a.apply else 'DRY RUN'))
    print('=' * 94)

    ML_H, ML_A = CFG.get('ml_cols') or ML_COLS_DEFAULT
    _kick = CFG.get('kickoff')
    _cols = ['game_id', 'game_date', 'home_team', 'away_team',
             'close_spread', 'close_total', ML_H, ML_A,
             'close_spread_home_price', 'close_spread_away_price',
             'close_total_over_price', 'close_total_under_price']
    # --refresh-stale needs the kickoff instant to prove a row is pre-game.
    # `kickoff` was declared per sport since this file was written and read
    # NOWHERE -- a config key with no reader is not a setting
    # ([[feedback_a_threshold_on_the_read_path_is_not_a_gate]]).
    if _kick and _kick not in _cols:
        _cols.append(_kick)
    _absent = set(CFG.get('no_cols') or ())
    ctx = paged(CFG['table'],
                ','.join(c for c in _cols if c not in _absent),
                'game_date.asc')
    if not ctx:
        # 0 rows here is a WIRING ERROR, not an empty slate
        # (feedback_zero_rows_is_a_wiring_error).
        print('  !! read 0 rows from %s — treating as a FAILURE, not as '
              '"nothing to do"' % CFG['table'])
        return 1
    pre = [c for c in ctx if c.get('close_spread') is None
           and str(c['game_date'])[:10] < season_open]
    # A game that has not been played yet has no CLOSING line, by definition.
    # ctx carries the forward schedule, so the first version of this counted
    # 24 "targets" when only 5 were real and the rest simply had not closed.
    future = [c for c in ctx if c.get('close_spread') is None
              and str(c['game_date'])[:10] > TODAY]
    targets = [c for c in ctx if c.get('close_spread') is None
               and season_open <= str(c['game_date'])[:10] <= TODAY]
    refresh = []
    # ══ 2026-12-28 · A STALE CLOSE IS NOT A MISSING CLOSE ════════════════
    # Everything above asks "is the column NULL". The 12-28 NCAAF error was
    # a column that was POPULATED and two days old, which this pass could
    # not see at all. --refresh-stale adds rows whose game has NOT STARTED:
    # before kickoff there is no closing line yet, so updating one is
    # correcting an in-progress number rather than rewriting history.
    #
    # POST-KICKOFF IS NEVER TOUCHED, in either mode. That is the whole
    # point of the guard -- close_* has already been overwritten after a
    # kickoff once in this repo and it silently re-graded settled picks
    # ([[feedback_widening_a_window_needs_the_keys_own_date]]). A row with
    # no readable kickoff instant is treated as STARTED and skipped: the
    # safe default for "cannot prove pre-game" is to leave it alone.
    if getattr(a, 'refresh_stale', False):
        _now = dt.datetime.now(dt.timezone.utc)
        _nokick = 0
        for c in ctx:
            if c.get('close_spread') is None:
                continue
            if not (season_open <= str(c['game_date'])[:10] <= TODAY):
                continue
            kt = _as_utc(c.get(_kick) if _kick else None)
            if kt is None:
                _nokick += 1
                continue
            if _now < kt:
                refresh.append(c)
        print('  --refresh-stale: %d populated pre-kickoff row(s) eligible'
              % len(refresh))
        if _nokick:
            print('    (%d row(s) skipped: no readable %s, so pre-game '
                  'cannot be proven)' % (_nokick, _kick))
        targets = targets + refresh
    # `targets` may now carry refresh rows, which are POPULATED. Counting
    # them here printed "missing close_spread: 1" on a table with zero
    # missing -- a number that contradicts the very next line.
    print('  ctx rows: %d   missing close_spread: %d'
          % (len(ctx), len(pre) + len(targets) - len(refresh) + len(future)))
    print('  of those, PRESEASON (before %s): %d - left alone by design'
          % (season_open, len(pre)))
    print('  of those, NOT YET PLAYED (after %s): %d - nothing has closed'
          % (TODAY, len(future)))
    print('  regular-season played targets: %d%s'
          % (len(targets) - len(refresh),
             ('  (+ %d pre-kickoff refresh)' % len(refresh)) if refresh
             else ''))
    if not targets:
        return 0

    # ══ 2026-12-16 · line_history IS A ROLLING WINDOW, NOT AN ARCHIVE ═════
    # This pass exited 1 on NCAAB every day for a week with
    #   "line_history returned 0 NCAAB quotes since 2026-11-01 —
    #    WIRING ERROR, not an empty board."
    # The read was fine. The data does not exist. Measured on the live
    # table, every in-season sport, 2026-12-16:
    #
    #     sport   oldest captured_at        earliest commence_time
    #     NCAAB   2026-12-02T20:06:27Z      2026-12-02T23:00:00Z
    #     NHL     2026-12-02T20:05:16Z      2026-12-03T00:40:00Z
    #     NBA     2026-12-02T20:05:31Z      2026-12-03T00:10:00Z
    #
    # and `commence_time` in November returns **0 rows on all three**. So
    # every NCAAB target from `season_open` (11-01) through 12-01 is
    # unreachable from this source and always will be -- 163 of them.
    #
    # Calling that a wiring error is the same mistake as scoring a pick-lock
    # refusal as a BLOCKED write: a refusal the system is built to give,
    # read as proof the system is broken. The remedy is not to widen the
    # read, it is to know where the floor is
    # ([[feedback_zero_rows_is_a_wiring_error]] still holds -- for rows
    # INSIDE the window, which is what the gate below now tests).
    _lh_floor = None
    _fl, _fst = req('GET', 'line_history',
                    {'select': 'commence_time', 'sport': 'eq.%s' % sport,
                     'order': 'commence_time.asc', 'limit': '1'})
    if isinstance(_fl, list) and _fl:
        _lh_floor = str(_fl[0].get('commence_time') or '')[:10] or None
    elif isinstance(_fl, list):
        # Genuinely no rows for this sport AT ALL. That IS a wiring error:
        # the poller writes every in-season sport continuously.
        print('  !! line_history holds ZERO %s rows in any window — WIRING '
              'ERROR, not a retention boundary.' % sport, file=sys.stderr)
        return 1
    else:
        print('  !! could not read the line_history floor for %s (%s) — '
              'not guessing it' % (sport, _fst), file=sys.stderr)
        return 1

    # A game commencing before the floor cannot have a quote in the table.
    # The floor is on commence_time, the same column the discovery read
    # filters on, so this is the SAME boundary and not a second guess.
    _out = [c for c in targets if str(c['game_date'])[:10] < _lh_floor]
    targets = [c for c in targets if str(c['game_date'])[:10] >= _lh_floor]
    if _out:
        print('  of those, OUTSIDE line_history retention (before %s): %d '
              '- unreachable from this source, not a defect'
              % (_lh_floor, len(_out)))
        _od = sorted({str(c['game_date'])[:10] for c in _out})
        print('     dates: %s%s'
              % (', '.join(_od[:8]), ' ...' if len(_od) > 8 else ''))
    print('  targets INSIDE the retention window: %d' % len(targets))
    if not targets:
        print('  nothing this source can fill. The gap is real and is '
              'recorded above; it needs a different source (ctx close '
              'columns, or the results table), not a wider read here.')
        return 0

    # Queried PER MATCHUP, not as one scan. An unfiltered NBA read of
    # line_history is cancelled server-side (57014: statement timeout) - the
    # table holds hundreds of thousands of quotes - and a timeout that
    # returns partial rows would silently price a game off a handful of
    # books. Five small filtered reads instead of one that cannot finish.
    by_match = collections.defaultdict(list)
    _sel = ('game_id,matchup,commence_time,market,side,line,price,book,'
            'captured_at')

    # ── alias-join sports (NCAAB) ────────────────────────────────────────
    # One bulk read indexed by (ET play date, canonical home, canonical
    # away), because neither the id nor the raw matchup string can be
    # matched for this sport. Built once per run, not per game.
    _alias_idx = {}
    if CFG.get('join') == 'alias':
        try:
            from ncaab_team_resolver import resolve, resolve_matchup
            from sweat_dates import et_date_of
        except ImportError as _e:
            print('  !! ncaab_team_resolver unavailable (%s) — cannot join '
                  'this sport by name. Failing rather than reporting an '
                  'empty slate.' % _e)
            return 1
        # PAGED, not one big limit. A plain limit=100000 comes back as
        # exactly 1000 rows -- PostgREST caps the page server-side -- and
        # the first cut of this indexed 41 of the 78 games from that
        # truncated read, then reported "quotes found: 0" as though the
        # board were empty (feedback_never_measure_from_truncated_output).
        # ══ 2026-11-16 · THIS SCAN GREW ALL SEASON AND THEN TIMED OUT ══
        # It was ONE read filtered `commence_time >= season_open`, which
        # widens every day the season runs. line_history holds hundreds of
        # thousands of quotes, so Postgres started cancelling it:
        #
        #   57014: canceling statement due to statement timeout
        #
        # 8 of the last 67 CI step failures, each after ~778s, and because
        # `paged` calls sys.exit on a failed read it took the whole
        # `--sport ALL` run down with it -- NBA and NHL included.
        #
        # NARROWING THE WINDOW IS NOT THE FIX, AND I TRIED TWO WRONG ONES
        # FIRST, so the measurements are here to stop a third.
        #
        #   * A 7-day slice still holds 333,898 NCAAB quotes. The window was
        #     never the problem: the FIRST page of every shape returns in
        #     0.4s. What dies is DEEP OFFSET PAGING -- `paged` walks
        #     offset=0,1000,... and Postgres rescans every skipped row, so
        #     cost grows with depth (0.4s at 20,000, 2.5s at 50,000,
        #     cancelled beyond) and a week needs 334 pages.
        #   * Keyset paging on `id` is correct (unique, no ties to skip) but
        #     `id` is NOT INDEXED here: order=id.desc costs 2.8s on page one
        #     and fails deeper, while order=captured_at.desc costs 0.5s.
        #     Keyset on captured_at is the fast path and is WRONG on its
        #     own, because quotes are written in batches sharing a
        #     timestamp, so a `lt.<cursor>` boundary silently drops every
        #     row tying with the last of a page.
        #
        # THE REAL POINT IS THAT WE NEVER NEEDED THE WHOLE DAY. One date
        # holds 104,890 quotes across 3 markets and 5 books -- about 30 rows
        # per game per capture, polled every ~25 minutes -- and the closing
        # consensus only needs each game's LAST capture. So instead of
        # reading the day and indexing it, DISCOVER each game's feed id from
        # the newest captures (a couple of pages covers a date, because one
        # capture batch carries every game on the board) and then read each
        # target game on its own `game_id`, limit 400 -- exactly the pattern
        # the non-alias branch below has always used.
        #
        # Discovery stops as soon as every target game for that date has
        # been located, and a date that cannot be fully located is REPORTED
        # per game rather than silently half-filled.
        # 4 PAGES, NOT 40, AND THE NUMBER IS MEASURED. A date holds ~105k
        # quotes over ~58 capture batches, so ONE batch is ~1,800 rows and
        # two full batches fit in 4 pages. A capture batch carries every
        # game the books have on the board, so a target absent from the two
        # newest batches for its own date WAS NEVER LINED -- it is not
        # hiding deeper in the day.
        #
        # Verified against the data rather than assumed: ctx holds
        # 'Toledo @ Michigan St.' on 11-05 and line_history's Toledo rows
        # for that date are 'Toledo Rockets @ Detroit Mercy Titans'. The
        # teams are in the feed; THOSE GAMES ARE NOT. 152 of the 154 NCAAB
        # targets are like that -- early-season non-conference games the
        # books do not post -- which is exactly what this script's own NBA
        # note already concluded ("60 of 65 are preseason and are not a
        # defect at all; books barely line those games").
        #
        # The first version of this cap was 40 and spent 407 pages per run
        # to locate 2 games. An unlined game is COVERAGE, not a defect, and
        # a nightly step must not grind for it.
        _DISC_PAGE_CAP = 4
        _by_date: dict = {}
        for c in targets:
            _by_date.setdefault(str(c['game_date'])[:10], []).append(c)
        _slug_of: dict = {}               # (date, home, away) -> feed game_id
        _disc_pages = 0
        for _date in sorted(_by_date):
            _need = set()
            for c in _by_date[_date]:
                _ch, _ca = resolve(c.get('home_team')), resolve(c.get('away_team'))
                if _ch and _ca:
                    _need.add((_ch, _ca))
            if not _need:
                continue
            _cur, _dp = None, 0
            while _need and _dp < _DISC_PAGE_CAP:
                # commence_time is UTC and the target date is ET, so an
                # evening game commences AFTER 00:00Z the next day. A
                # 00:00Z..00:00Z window on the ET date therefore misses
                # every night game -- my first cut did exactly that and
                # reported 0 of 154 games "not found", which is the shape
                # of a wiring error, not a finding
                # ([[feedback_zero_rows_is_a_wiring_error]],
                # [[feedback_a_window_from_runner_clock_is_a_day_ahead]]).
                # The window spans the ET date generously and `et_date_of`
                # below decides what actually belongs to it -- the same
                # function the original index used, for the same reason.
                _p = {'select': 'game_id,matchup,commence_time,captured_at',
                      'sport': 'eq.%s' % sport, 'order': 'captured_at.desc',
                      'limit': '1000',
                      'commence_time': 'gte.%sT00:00:00Z' % _date,
                      'and': '(commence_time.lt.%sT12:00:00Z)'
                             % (dt.date.fromisoformat(_date)
                                + dt.timedelta(days=1)).isoformat()}
                if _cur is not None:
                    _p['captured_at'] = 'lt.%s' % _cur
                # 2026-11-17 - RETRY THE DISCOVERY READ, AND FAIL ON STDERR.
                # The season-wide scan is gone (778s -> 21s), but this read
                # still 500s with 57014 now and then: it is CONTENTION on a
                # shared table, not depth, and it took the whole NCAAB sport
                # down on the 03:06Z run after succeeding on the one before.
                # A transient that aborts a nightly step is a retry, not a
                # finding. Second and third attempts halve the page as well,
                # because a smaller statement is likelier to land under load.
                #
                # And the abort goes to STDERR. run_step.sh's non-detector
                # branch captures stderr ONLY -- deliberately, so the other
                # ~100 steps keep line buffering -- so a fatal printed to
                # stdout records stderr_tail = '' and is undiagnosable from
                # the DB, which is exactly what the 21s failure row looked
                # like this morning. A fatal belongs on stderr.
                _part, _st = None, None
                for _try, _wait in ((0, 0), (1, 2), (2, 5)):
                    if _wait:
                        time.sleep(_wait)
                        _p['limit'] = '400'
                    _part, _st = req('GET', 'line_history', _p)
                    if isinstance(_part, list):
                        break
                    print('  .. line_history discovery %s attempt %d/3 (%s)'
                          % (_date, _try + 1, _st))
                if not isinstance(_part, list):
                    print('  !! line_history discovery failed for %s (%s) '
                          'after 3 attempts - ABORTING this sport rather '
                          'than pricing off a partial quote set'
                          % (_date, _st), file=sys.stderr)
                    return 1
                if not _part:
                    break
                for _q in _part:
                    if et_date_of(_q.get('commence_time')) != _date:
                        continue
                    _a, _h = resolve_matchup(_q.get('matchup'))
                    if not _a or not _h:
                        continue
                    _k = (_h, _a)
                    if _k in _need:
                        _slug_of[(_date, _h, _a)] = _q.get('game_id')
                        _need.discard(_k)
                _cur = _part[-1]['captured_at']
                _dp += 1
                _disc_pages += 1
                if len(_part) < 1000:
                    break
            if _need:
                print('  %s: %d of %d target game(s) NOT LINED by any book '
                      'in the feed (checked the %d newest capture page(s)) '
                      '- coverage, not a defect'
                      % (_date, len(_need), len(_by_date[_date]), _dp))
        print('  [alias join] located %d of %d target game(s) in '
              'line_history using %d discovery page(s)'
              % (len(_slug_of), len(targets), _disc_pages))

        # Now one small, indexed read per located game.
        _lh = []
        for (_date, _h, _a), _slug in _slug_of.items():
            _part, _st = req('GET', 'line_history',
                             {'select': _sel, 'sport': 'eq.%s' % sport,
                              'game_id': 'eq.%s' % _slug,
                              'order': 'captured_at.desc', 'limit': '400'})
            if not isinstance(_part, list):
                print('  !! read for %s failed (%s) - skipped' % (_slug, _st))
                continue
            _lh += _part
        print('  line_history per-game read: %d quote(s) over %d game(s)'
              % (len(_lh), len(_slug_of)))
        if not _lh:
            print('  !! line_history returned 0 %s quotes since %s — WIRING '
                  'ERROR, not an empty board.' % (sport, season_open))
            return 1
        _unres = 0
        for _q in _lh:
            _a, _h = resolve_matchup(_q.get('matchup'))
            if not _a or not _h:
                _unres += 1
                continue
            _d = et_date_of(_q.get('commence_time'))
            if not _d:
                continue
            _alias_idx.setdefault((_d, _h, _a), []).append(_q)
        print('  [alias join] %d quotes -> %d games indexed by (date, home, '
              'away); %d quotes whose teams did not resolve'
              % (len(_lh), len(_alias_idx), _unres))

    for c in targets:
        aw, hm = c.get('away_team'), c.get('home_team')
        key = ('%s @ %s' % (aw, hm)).strip().lower()
        cands = []
        for _aw in [aw] + MATCHUP_ALIASES.get(str(aw), []):
            for _hm in [hm] + MATCHUP_ALIASES.get(str(hm), []):
                cands.append('%s @ %s' % (_aw, _hm))
        if CFG.get('join') == 'alias':
            # The ctx names go through the SAME resolver as the feed names,
            # so a ctx row spelled 'Georgia St Panthers' and a quote spelled
            # 'Georgia State Panthers' land on one key. A name that does not
            # resolve is SKIPPED, never guessed: a wrong team is a wrong
            # game, and a wrong game is a wrong line on a published pick.
            _ch, _ca = resolve(hm), resolve(aw)
            if not _ch or not _ca:
                print('  %s  %s @ %s — team name does not resolve against '
                      'ncaab_team_aliases (home=%r away=%r). Skipped; add '
                      'the spelling to alt_names on the canonical row.'
                      % (str(c['game_date'])[:10], aw, hm, _ch, _ca))
                continue
            _hit = _alias_idx.get((str(c['game_date'])[:10], _ch, _ca))
            if _hit:
                by_match[key] += _hit
            continue

        # 2026-11-02: GAME_ID FIRST. The matchup join below was written for
        # games whose id had been MINTED wrong, where the id joins to
        # nothing. That is the historical case. For a current slate the id
        # is the reliable key -- measured today, 15 of 15 NBA context rows
        # for 11-02 join line_history on game_id -- and it cannot be fooled
        # by two feeds spelling a team differently, which is what the alias
        # table below exists to paper over.
        rows, st = req('GET', 'line_history',
                       {'select': _sel, 'sport': 'eq.%s' % sport,
                        'game_id': 'eq.%s' % c.get('game_id'),
                        'order': 'captured_at.desc', 'limit': '400'})
        if isinstance(rows, list) and rows:
            by_match[key] += rows
            continue
        # == 2026-11-28 . BOUND THE UNINDEXED FALLBACK BY DATE ==========
        # MEASURED via get_io_audit: this shape was the SECOND largest read
        # in the database -- 285.25 GiB over 1,226 calls, mean 2,503ms, about
        # 238 MB per call. `matchup` carries no index, so `sport` + `matchup`
        # walks every row the sport has; the sibling reads above filter
        # `game_id` and are served by an index. This runs from
        # pregame_lines.yml every two hours, once per candidate SPELLING per
        # game, so one game can issue several whole-sport walks.
        #
        # AND IT WAS A CORRECTNESS BUG. `matchup` is only 'Away @ Home',
        # which REPEATS whenever two teams meet again -- a conference rematch,
        # or the same fixture next season. Unbounded, `order=captured_at.desc`
        # + `limit=400` silently returns the most recent meeting's quotes,
        # which for any historical fill is the WRONG GAME's prices. Bounding
        # on the row's own game_date fixes that and lets the
        # (sport, captured_at) index cut the scan.
        #
        # The window is deliberately wide (10 days before, 2 after): quotes
        # open well before tip and settle just after, and line_history keeps
        # 14 days, so for a current slate this excludes nothing that exists.
        # A row whose game_date will not parse keeps the OLD unbounded query
        # rather than risking a silently narrowed window.
        # The lookback is PER SPORT, sized off the measured spread of
        # (commence_time - captured_at) over 25,000 recent quotes:
        #
        #   sport    p99    max        a window must cover the MAX, not the
        #   NCAAB   1.07   1.11        median, or it silently drops the
        #   NHL     1.02   1.04        earliest quotes for a game.
        #   NBA     7.26   7.26
        #   NFL     9.16   9.18
        #   NCAAF   6.98  13.90
        #
        # One constant cannot serve both: 1 day is right for NCAAB/NHL and
        # loses most NFL/NCAAF/NBA quotes, while 10 days keeps the scan slow
        # for the sports that do not need it. Measured on a real NCAAB
        # matchup, same 92 rows at every width: 10d 6.52s, 2d 1.54s,
        # 1d 0.39s. Each value below covers that sport's measured MAX with
        # margin.
        _LOOKBACK_D = {'NCAAB': 3, 'NHL': 3, 'NBA': 10, 'NFL': 14,
                       'NCAAF': 16, 'MLB': 14}
        _cap = None
        try:
            _gd = dt.date.fromisoformat(str(c['game_date'])[:10])
            _back = _LOOKBACK_D.get(str(sport).upper(), 16)
            _cap = ['gte.%s' % (_gd - dt.timedelta(days=_back)).isoformat(),
                    'lt.%s' % (_gd + dt.timedelta(days=2)).isoformat()]
        except (KeyError, TypeError, ValueError):
            _cap = None

        for cand in cands:
            _p = {'select': _sel, 'sport': 'eq.%s' % sport,
                  'matchup': 'eq.%s' % cand,
                  'order': 'captured_at.desc', 'limit': '400'}
            if _cap:
                _p['captured_at'] = _cap
            rows, st = req('GET', 'line_history', _p)
            if not isinstance(rows, list):
                print('  !! line_history read failed for %r (%s)' % (cand, st))
                continue
            if rows:
                by_match[key] += rows
                if cand.strip().lower() != key:
                    print('     (matched on the alias spelling %r)' % cand)
    print('  matchups queried: %d   quotes found: %d'
          % (len(targets), sum(len(v) for v in by_match.values())))

    plans = []
    for c in targets:
        key = ('%s @ %s' % (c.get('away_team'),
                            c.get('home_team'))).strip().lower()
        qs = by_match.get(key) or []
        print('')
        print('  %s  %s @ %s   id=%s'
              % (str(c['game_date'])[:10], c.get('away_team'),
                 c.get('home_team'), c.get('game_id')))
        if not qs:
            print('     no line_history under ANY id for that matchup - skipped')
            continue
        ids = sorted({str(q['game_id']) for q in qs})
        print('     %d quotes across %d id(s): %s'
              % (len(qs), len(ids), [i[:46] for i in ids]))
        # the last capture BATCH, not one row: one poll writes many books
        batch_t = max(str(q['captured_at']) for q in qs)
        batch = [q for q in qs if str(q['captured_at']) == batch_t]
        if len(batch) < 3:
            day = batch_t[:10]
            batch = [q for q in qs if str(q['captured_at'])[:10] == day] or qs
        fill = {}
        sp = [q for q in batch if str(q.get('market')) == 'spread']
        hl, hp, nb, nat = _consensus(sp, 'home')
        _al, awp, _nb2, _n2 = _consensus(sp, 'away')
        if hl is not None:
            # ══ 2026-11-02 · THIS WAS `hl if hl < 0 else -hl` ═══════════
            # i.e. -abs(hl), which forces the spread NEGATIVE on every
            # game. The comment it carried -- "negative when home is
            # favoured" -- is a description of the CONVENTION, and it was
            # implemented as if it were a rule that the number is always
            # negative. A home DOG at +5.5 was therefore stored as -5.5:
            # the right magnitude attached to the wrong team.
            #
            # Caught the same hour it was applied, by cross-checking the
            # stored spread against the moneyline favourite: 3 of 15 NBA
            # games for 11-02 said home favoured by the spread and home
            # DOG by the price (TOR @ LAC, DET @ CHA, ATL @ IND -- all
            # three home dogs). A magnitude cannot express a side
            # (feedback_magnitude_cannot_express_a_side).
            #
            # The convention, measured on 89 games where the pipeline had
            # already populated the column: ctx close_spread == the
            # HOME-SIDE line exactly as line_history posts it, 45 exact
            # against 2 for the negation, the rest line movement. NHL is
            # the same, 13 of 14. So it is stored as posted, signed.
            fill['close_spread'] = hl
            if hp is not None:
                fill['close_spread_home_price'] = hp
            if awp is not None:
                fill['close_spread_away_price'] = awp
            print('     spread: %d book(s), %d at the modal line %s  '
                  '-> close_spread %s (home px %s / away px %s)'
                  % (nb, nat, hl, fill['close_spread'], hp, awp))
        to = [q for q in batch if str(q.get('market')) == 'total']
        tl, op, nb, nat = _consensus(to, 'over')
        _tl2, up, _n3, _n4 = _consensus(to, 'under')
        if tl is not None:
            fill['close_total'] = tl
            if op is not None:
                fill['close_total_over_price'] = op
            if up is not None:
                fill['close_total_under_price'] = up
            print('     total : %d book(s), %d at the modal line %s  '
                  '-> close_total %s (over %s / under %s)'
                  % (nb, nat, tl, tl, op, up))
        ml = [q for q in batch if str(q.get('market')) == 'ml']
        _x, hml, nb, _n = _consensus(ml, 'home')
        _y, aml, _n5, _n6 = _consensus(ml, 'away')
        if hml is not None:
            fill[ML_H] = hml
        if aml is not None:
            fill[ML_A] = aml
        if hml is not None or aml is not None:
            print('     ml    : %d book(s) -> home %s / away %s'
                  % (nb, hml, aml))
        # ══ 2026-11-02 · THE SPREAD AND THE PRICE MUST NAME THE SAME
        # FAVOURITE. The -abs() bug above was invisible in this script's own
        # output -- every line printed looked like a plausible spread. What
        # exposed it was asking a SECOND source the same question: the
        # moneyline. A row where the spread says the home team is favoured
        # and the price says it is the dog is internally contradictory and
        # must not be written, whatever produced it.
        _cs = fill.get('close_spread')
        _mh = fill.get(ML_H)
        _ma = fill.get(ML_A)
        if _cs is not None and _mh is not None and _ma is not None:
            if (float(_cs) < 0) != (float(_mh) < float(_ma)):
                print('     !! REFUSED: spread %+g says home %s but the '
                      'moneyline (%s / %s) says home %s -- not writing a '
                      'self-contradictory row'
                      % (_cs, 'favoured' if float(_cs) < 0 else 'dog',
                         _mh, _ma,
                         'favoured' if float(_mh) < float(_ma) else 'dog'))
                continue

        # a column this table does not have would 400 the whole PATCH
        fill = {k: v for k, v in fill.items() if k not in _absent}
        # never overwrite something already stored -- unless this row was
        # selected by --refresh-stale, in which case the whole point is that
        # the stored value is wrong. Even then only a MATERIAL move counts:
        # under STALE_TOL this is book-to-book noise `_consensus` has
        # already resolved, and rewriting on it churns the column every run.
        if any(c is r for r in refresh):
            _keep = refresh_keep(c, fill, (ML_H, ML_A))
            if _keep:
                print('     REFRESH: stored spread %s total %s -> book %s / %s'
                      % (c.get('close_spread'), c.get('close_total'),
                         fill.get('close_spread', 'unchanged'),
                         fill.get('close_total', 'unchanged')))
            fill = _keep
        else:
            fill = {k: v for k, v in fill.items() if c.get(k) is None}
        if not fill:
            print('     nothing to fill')
            continue
        print('     WILL WRITE (from the %s batch): %s'
              % (batch_t[:19], sorted(fill)))
        plans.append((str(c['game_id']), fill))

    print('')
    print('  rows to patch: %d' % len(plans))
    if not a.apply:
        print('  DRY RUN - nothing written. Re-run with --apply.')
        return 0

    ok = fail = 0
    for gid, fill in plans:
        _x, st = req('PATCH', CFG['table'],
                     {'game_id': 'eq.%s' % gid}, fill,
                     {'Prefer': 'return=minimal'})
        if st in (200, 204):
            ok += 1
        else:
            fail += 1
            print('  !! patch failed for %s (%s): %s'
                  % (gid, st, str(_x)[:140]))
    print('  patched %d, failed %d' % (ok, fail))

    # A 204 is not a write - read the values back.
    back = paged(CFG['table'],
                 'game_id,game_date,close_spread,close_total',
                 'game_date.asc', game_date='gte.%s' % season_open)
    still = [b for b in back if b.get('close_spread') is None]
    print('  regular-season ctx rows still missing close_spread: %d of %d'
          % (len(still), len(back)))
    for b in still:
        print('     %s %s' % (str(b['game_date'])[:10], b['game_id']))
    return 0




def self_test():
    """Prove the refresh decision, and the pre-kickoff guard, by case."""
    ok = [0, 0]

    def chk(label, cond, detail=''):
        ok[1] += 1
        if cond:
            ok[0] += 1
            print('  ok   %s' % label)
        else:
            print('  FAIL %s' % label)
            if detail:
                print('       %s' % detail)

    ML = ('close_home_ml', 'close_away_ml')
    # the real 12-28 Army numbers: stored two days stale, books a point away
    stale = {'close_spread': -2.0, 'close_total': 46.5,
             'close_spread_home_price': -109, 'close_away_ml': 108}
    book = {'close_spread': 5.5, 'close_total': 40.5,
            'close_spread_home_price': -110, 'close_spread_away_price': -110,
            'close_home_ml': 202, 'close_away_ml': -250,
            'close_total_over_price': -108, 'close_total_under_price': -108}
    got = refresh_keep(stale, book, ML)
    chk('a stale spread IS corrected', got.get('close_spread') == 5.5, str(got))
    chk('a stale total IS corrected', got.get('close_total') == 40.5, str(got))
    chk('the spread price follows its own line',
        got.get('close_spread_home_price') == -110
        and got.get('close_spread_away_price') == -110, str(got))
    chk('the moneyline follows the spread',
        got.get('close_home_ml') == 202 and got.get('close_away_ml') == -250,
        str(got))
    chk('the total prices follow the total',
        got.get('close_total_over_price') == -108, str(got))

    # A FULLY POPULATED row. The first versions of these three cases left
    # the price keys OUT, which in this table means NULL -- and a NULL is
    # filled by design, so they failed against correct code. A test that
    # does not model the row shape it is asserting about is testing
    # something else ([[feedback_measure_the_rule_you_are_coding]]).
    full = {'close_spread': -12.5, 'close_total': 50.5,
            'close_spread_home_price': -110, 'close_spread_away_price': -110,
            'close_total_over_price': -110, 'close_total_under_price': -110,
            'close_home_ml': -445, 'close_away_ml': 350}
    same = refresh_keep(full, {'close_spread': -12.5, 'close_total': 50.5,
                               'close_spread_home_price': -110}, ML)
    chk('an UNCHANGED line writes nothing (no churn)', same == {}, str(same))

    tiny = refresh_keep(full, {'close_spread': -12.25,
                               'close_total': 50.5}, ML)
    chk('a sub-tolerance move (0.25) writes nothing', tiny == {}, str(tiny))

    edge = refresh_keep({'close_spread': -12.5}, {'close_spread': -13.0}, ML)
    chk('a move of exactly STALE_TOL DOES write',
        edge.get('close_spread') == -13.0, str(edge))

    nul = refresh_keep({'close_spread': None, 'close_total': 50.5},
                       {'close_spread': -7.5, 'close_total': 50.5}, ML)
    chk('a NULL column is still filled outright',
        nul.get('close_spread') == -7.5 and 'close_total' not in nul, str(nul))

    orph = refresh_keep(full, {'close_spread': -12.5,
                               'close_spread_home_price': -130}, ML)
    chk('a POPULATED price does NOT move while its line stands still',
        orph == {}, str(orph))

    # ...but a MISSING price beside a line that already agrees IS filled:
    # the quote it came from posted that very line, so the two describe the
    # same market. This is the original fill-a-NULL behaviour and the
    # refresh mode must not regress it.
    gap = dict(full)
    gap['close_spread_home_price'] = None
    gapres = refresh_keep(gap, {'close_spread': -12.5,
                                'close_spread_home_price': -110}, ML)
    chk('a NULL price IS filled even when the line has not moved',
        gapres == {'close_spread_home_price': -110}, str(gapres))

    junk = refresh_keep({'close_spread': 'n/a'}, {'close_spread': -3.0}, ML)
    chk('an unparseable stored value is left alone, not overwritten',
        junk == {}, str(junk))

    # the pre-kickoff guard
    chk('_as_utc reads a Z timestamp',
        _as_utc('2026-12-28T19:00:00Z') is not None)
    chk('_as_utc reads an offset timestamp',
        _as_utc('2026-12-28T19:00:00+00:00') is not None)
    chk('_as_utc on junk is None -> caller treats the row as STARTED',
        _as_utc('not a time') is None and _as_utc(None) is None)
    chk('_as_utc returns an AWARE datetime (a naive one would raise on '
        'comparison with now)',
        _as_utc('2026-12-28T19:00:00').tzinfo is not None)

    # the sign convention this sport depends on, stated as a check
    chk('NCAAF is NOT configured with an NFL-style sign flip',
        'sign' not in SPORTS['NCAAF'] and 'invert' not in SPORTS['NCAAF'],
        'close_spread is stored as posted on the home side for NCAAF '
        '(99.5% agreement with the moneyline favourite, n=926)')
    chk('NCAAF declares its own ML columns',
        SPORTS['NCAAF']['ml_cols'] == ('close_home_ml', 'close_away_ml'))
    chk('NCAAF declares a kickoff column, and it is READ',
        bool(SPORTS['NCAAF'].get('kickoff')))

    print('%d/%d self-test checks pass' % (ok[0], ok[1]))
    return 0 if ok[0] == ok[1] else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--sport', default='ALL',
                    choices=sorted(SPORTS) + ['ALL'])
    ap.add_argument('--self-test', action='store_true',
                    help='prove the refresh decision and the pre-kickoff '
                         'guard by case; touches no data')
    ap.add_argument('--refresh-stale', action='store_true',
                    help='also correct a close that is already populated '
                         'but whose game has NOT started. Post-kickoff rows '
                         'are never touched in either mode.')
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    sports = sorted(SPORTS) if a.sport == 'ALL' else [a.sport]
    rc = 0
    for sp in sports:
        rc |= run_sport(sp, a)
    return rc

if __name__ == '__main__':
    sys.exit(main())
