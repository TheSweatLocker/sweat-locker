#!/usr/bin/env python3
"""Assert that the next slate actually HAS the data it cannot ship without.

Opened by B107 (2026-10-20). NCAAF weather was dark in CI for five weeks -
09-26, 10-03 and 10-17, 171 games - and every signal we had said the pipeline
was fine:

  * every cron slot ran: workflow_heartbeat logged start AND end
  * every step was green: the weather step carries continue-on-error, and the
    script returned 1 before doing any work, so Actions showed a pass
  * the table had rows: ncaaf_game_context held all 52 Saturday games

What nobody checked was whether a column that should be full was EMPTY. That
is the gap this closes. ~400 workflow steps carry continue-on-error (140 of
177 in mlb_pipeline.yml alone), so step exit codes cannot be the signal;
heartbeat answers "did the workflow run", which was true throughout.

WHAT IT CHECKS, and why only this

A "dark column" - zero populated rows out of N on a slate that HAS rows - is
the B107 signature and is almost never legitimate. Partial population is NOT
a finding: football context fills in across the week (ncaaf_game_context held
14 of Saturday's 44 games on the Tuesday and closed at 52/52 the week before),
so failing on partials would cry wolf every Tuesday and get muted. So:

    rows == 0 on every forward date   -> WARN  (dead week, or a real outage;
                                                heartbeat covers the latter)
    column 0 of N on the next slate   -> FAIL  (something returned early)
    column k of N, 0 < k < N          -> note  (progressive fill, expected)

It checks THE NEXT SLATE ONLY - the nearest game_date at or after today that
has rows - because that is the one date where everything should already be
populated, which keeps the test sharp enough to act on.

Weather is asserted on OUTDOOR rows only, read from each sport's own column
(`roof` on NFL, `dome` on NCAAF), because a dome legitimately has no forecast
and MLB/NHL/NBA have no weather columns at all.

COLUMNS ARE DISCOVERED, NOT DECLARED. Every explicit select in this repo that
named a column which did not exist returned 400, which the callers read as
"no data" - the trap in feedback_explicit_select_silent_blanks, hit again on
kickoff_utc and close_spread this month. So this reads one row with `select=*`,
intersects the candidate list with what is really there, and reports what it
could not check instead of guessing. A phantom column here would make the
guard itself the outage.

COVERAGE, as well as population (added 2026-10-20, second pass). Population
alone could not tell that the right NUMBER of rows exist, so a slate missing
half its games read clean. Each sport's next slate is now counted against an
INDEPENDENT upstream schedule:

    MLB      statsapi.mlb.com          keyless
    NHL      api-web.nhle.com          keyless
    NFL      the Odds API              ODDS_API_KEY
    NCAAF    the Odds API              ODDS_API_KEY
    NBA      the Odds API              ODDS_API_KEY
    NCAAB    the Odds API              ODDS_API_KEY

    context 0 rows while upstream has games  -> FAIL  (wiring error, not a
                                                       finding - the builder
                                                       did not run)
    context short of upstream                -> WARN with both counts
    upstream unavailable                     -> say so; population still runs

That upgrades the old "no rows in the window" WARN into a FAIL when the
upstream says there was a slate to build, which is the one case where an empty
table is never acceptable.

UFC IS CHECKED DIFFERENTLY, because it has no context table at all - only
ufc_fight_results, which holds resolved fights. Its product is the read, so
the next card's jerry_reads rows are asserted instead. Price is deliberately
NOT asserted there: all 8 forward reads on the 10-24 card are call_market
'pass', and a pass legitimately carries no side and no price. Asserting it
would fail on correct behaviour. (The 8-of-8 pass rate is itself worth a look
and belongs to B83, not here.)

STILL NOT PROVEN: that the upstream itself is right, and that a row's VALUES
are correct rather than merely present. A wrong close_spread passes every check
in this file.

Usage:
  python assert_slate_freshness.py              # every in_season sport
  python assert_slate_freshness.py --sport NCAAF
  python assert_slate_freshness.py --warn-only  # never exit non-zero
"""
import argparse
import os
import sys
import datetime as dt
from pathlib import Path

if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

_env = Path(__file__).parent / '.env'
if _env.exists():
    for line in _env.read_text().split('\n'):
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            os.environ.setdefault(k.strip(), v.strip())

import re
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

SB = os.environ['SUPABASE_URL']
SB_KEY = os.environ['SUPABASE_KEY']
H = {'apikey': SB_KEY, 'Authorization': f'Bearer {SB_KEY}'}

# How far ahead to look for the next slate. Football is weekly, so a Tuesday
# run must be able to see Saturday; the daily sports should always have
# something within a couple of days.
# 2026-10-20, and the reasoning is worth keeping because the first two
# attempts were both wrong. MLB started at 3 days and reported "no rows in the
# next 3 days", which was true and nearly misleading - the ALCS ended 10-19 and
# the WORLD SERIES opens 10-23, a gap no 3-day window sees across. Raising it
# to 6 did not help either: MLB has no rows at 6 days out and SHOULD NOT. The
# builder is same-day by construction (game_context.py takes the ET window
# ending 03:59Z tomorrow), so the World Series rows appear on 10-23 itself.
# A horizon longer than the builder's reach manufactures a permanent warning,
# which is how a check gets muted. So MLB is 2 - today plus the late-night
# roll - and the football horizons stay long because football IS built a week
# out.
HORIZON_DAYS = {'NFL': 9, 'NCAAF': 9, 'NCAAB': 9,
                'MLB': 2, 'NHL': 3, 'NBA': 3}

#: How far ahead each builder actually WRITES rows. A missing row beyond this
#: is not a gap — it is work that has not happened yet, and must not be
#: reported as a failure. MLB is 0 because game_context.py takes the ET window
#: ending 03:59Z tomorrow; football genuinely builds a week out.
BUILD_HORIZON = {'NFL': 9, 'NCAAF': 9, 'NCAAB': 9,
                 'MLB': 0, 'NHL': 3, 'NBA': 3}

# Candidate columns per sport. Intersected with the live schema before use.
#   market   — the number every published pick is priced against
#   engine   — what the engine decided
#   weather  — outdoor football only
CHECKS = {
    'market': ['close_spread', 'close_total'],
    'engine': ['primary_play', 'sweat_score', 'projected_spread',
               'projected_total'],
    'weather': ['temp', 'wind'],
}
# Sports with no weather columns at all — asserting them would be a false fail.
NO_WEATHER = {'MLB', 'NHL', 'NBA', 'NCAAB'}

# ══ 2026-10-20 · A STARTED GAME IS NOT A FINDING ══
# First run of this script flagged NCAAF temp 0/3 on today's slate. It was a
# FALSE POSITIVE and worth more than the catch: those three games had already
# kicked off, and the weather puller's window is `kickoff_utc >= now`, so a
# game in progress is correctly excluded from it. Nothing can fix a started
# game's row, so asserting on one only teaches us to ignore this script.
# Where the sport has a start-time column, rows that have already begun are
# dropped and the next slate is taken from what is left.
# 2026-11-27 · NCAAB NAMED IT `game_time_et` AND HAD NO `kickoff_utc` AT ALL.
# `ncaab_game_context` answers 400/42703 for kickoff_utc (117 columns, none of
# them that one), so the schema intersection below set tcol=None and NCAAB
# silently lost its started-game filter — the filter this whole block exists
# to provide. A configured-but-absent name is now a FINDING, not a skip; see
# `_time_col_for`. The column stores UTC despite the `_et` suffix (a row with
# game_date 2026-11-27 carries game_time_et 2026-11-28T04:30, and 04:30 is
# not a possible ET tip), which is exactly what the `t > now` compare wants.
TIME_COL = {'NFL': 'kickoff_utc', 'NCAAF': 'kickoff_utc',
            'NCAAB': 'game_time_et', 'NHL': 'commence_time'}

TABLE = {s: f'{s.lower()}_game_context'
         for s in ('MLB', 'NFL', 'NCAAF', 'NHL', 'NBA', 'NCAAB')}

ODDS_KEY = (os.environ.get('ODDS_API_KEY')
            or os.environ.get('THE_ODDS_API_KEY') or '')
ODDS_SPORT = {'NFL': 'americanfootball_nfl', 'NCAAF': 'americanfootball_ncaaf',
              'NBA': 'basketball_nba', 'NCAAB': 'basketball_ncaab'}
_odds_cache: dict = {}


def _et_date_of(iso: str) -> str:
    """ET calendar date of a UTC timestamp. Fixed -4 is WRONG after Nov 1 and
    a zone-aware conversion needs no extra dependency, so do it properly -
    the NCAAF slot chips shipped that exact bug today (327743af)."""
    try:
        t = dt.datetime.fromisoformat(str(iso).replace('Z', '+00:00'))
    except ValueError:
        return ''
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return t.astimezone(ZoneInfo('America/New_York')).date().isoformat()
    except Exception:
        return t.date().isoformat()


def upstream_count(sport: str, day: str):
    """How many games the OUTSIDE WORLD says exist on `day`.

    Returns an int, or None when the source is unavailable - None must never
    be read as zero, which is the whole reason this returns None rather than 0.
    """
    try:
        if sport == 'MLB':
            r = requests.get('https://statsapi.mlb.com/api/v1/schedule',
                             params={'sportId': '1', 'date': day}, timeout=30)
            if r.status_code != 200:
                return None
            return sum(len(d.get('games') or [])
                       for d in (r.json().get('dates') or []))

        if sport == 'NHL':
            r = requests.get(f'https://api-web.nhle.com/v1/schedule/{day}',
                             timeout=30)
            if r.status_code != 200:
                return None
            for wk in (r.json().get('gameWeek') or []):
                if str(wk.get('date')) == day:
                    return len(wk.get('games') or [])
            return 0

        key = ODDS_SPORT.get(sport)
        if not key or not ODDS_KEY:
            return None
        if key not in _odds_cache:
            # One call per sport per run, reused across dates.
            r = requests.get(
                f'https://api.the-odds-api.com/v4/sports/{key}/odds',
                params={'apiKey': ODDS_KEY, 'regions': 'us',
                        'markets': 'spreads', 'oddsFormat': 'american'},
                timeout=60)
            _odds_cache[key] = r.json() if r.status_code == 200 else None
        ev = _odds_cache[key]
        if ev is None or not isinstance(ev, list):
            return None
        return sum(1 for e in ev
                   if _et_date_of(e.get('commence_time')) == day)
    except Exception:                                       # noqa: BLE001
        return None


def et_today() -> dt.date:
    return (dt.datetime.now(dt.timezone.utc)
            - _et_shift_dst()).date()


def live_columns(table: str) -> set:
    """What this table ACTUALLY has. See the module docstring on why."""
    r = requests.get(f'{SB}/rest/v1/{table}', headers=H,
                     params={'select': '*', 'limit': '1'}, timeout=30)
    if r.status_code != 200:
        return set()
    rows = r.json()
    return set(rows[0].keys()) if rows else set()


def in_season_sports() -> list:
    r = requests.get(f'{SB}/rest/v1/sport_registry', headers=H,
                     params={'select': 'sport,state'}, timeout=30)
    if r.status_code != 200:
        print(f'  ⚠ sport_registry {r.status_code} — checking all sports')
        return sorted(TABLE)
    return [str(x['sport']) for x in r.json()
            if str(x.get('state') or '').lower() == 'in_season'
            and (str(x.get('sport')) in TABLE
                 or str(x.get('sport')) == 'UFC')]


def outdoor(row: dict) -> bool:
    """True when this venue should have a forecast."""
    if row.get('dome') is True:
        return False
    roof = str(row.get('roof') or '').lower()
    if roof in ('dome', 'closed', 'indoor', 'indoors', 'retractable-closed'):
        return False
    return True


def _time_col_for(sport: str, cols: set) -> tuple:
    """The start-time column to filter started games by, and a problem string
    when one is CONFIGURED BUT ABSENT from the live schema.

    2026-11-27: this used to be `if tcol and tcol in cols: ... else: tcol=None`.
    That is fail-quiet in the one direction that matters. NCAAB was configured
    as `kickoff_utc`, `ncaab_game_context` has no such column, so tcol went
    None and every started NCAAB game stayed in the pool it was meant to be
    filtered out of - the guard kept running and quietly stopped guarding
    ([[feedback_absent_key_makes_a_gate_dead]]). A sport with NO entry in
    TIME_COL is a different thing and stays silent: that is a declared gap,
    not drift.
    """
    tcol = TIME_COL.get(sport)
    if not tcol:
        return None, None
    if tcol in cols:
        return tcol, None
    return None, (f'{sport}: TIME_COL names {tcol!r} but {TABLE[sport]} has '
                  f'no such column — started games are NOT being excluded. '
                  f'Fix the name in TIME_COL; do not leave it absent.')


def check_time_col_config(sports: list) -> list:
    """Every TIME_COL name must exist on that sport's context table.

    Run as its own pass rather than inside check_sport: check_sport has four
    early returns (dead week, no rows, slate entirely underway) and a config
    fault reported from the bottom of it is lost down any of them. A guard's
    own configuration is not slate-dependent, so it is not checked on the
    slate's path.
    """
    out = []
    for sport in sports:
        if sport not in TABLE:
            continue
        cols = live_columns(TABLE[sport])
        if not cols:
            continue                      # unreadable table is its own finding
        _, problem = _time_col_for(sport, cols)
        if problem:
            out.append(problem)
    return out


def check_sport(sport: str) -> tuple:
    """Returns (fails, notes) — fails are dark columns on the next slate."""
    table = TABLE[sport]
    cols = live_columns(table)
    if not cols:
        return [], [f'{sport}: {table} is empty or unreadable — nothing to '
                    f'assert (heartbeat covers a dead pipeline)']

    wanted = ['game_date']
    for group, names in CHECKS.items():
        if group == 'weather' and sport in NO_WEATHER:
            continue
        wanted += [c for c in names if c in cols]
    for c in ('dome', 'roof'):
        if c in cols:
            wanted.append(c)
    tcol, _ = _time_col_for(sport, cols)
    if tcol:
        wanted.append(tcol)
    wanted = list(dict.fromkeys(wanted))

    today = et_today()
    horizon = today + dt.timedelta(days=HORIZON_DAYS.get(sport, 7))
    r = requests.get(f'{SB}/rest/v1/{table}', headers=H, params=[
        ('select', ','.join(wanted)),
        ('game_date', f'gte.{today.isoformat()}'),
        ('game_date', f'lte.{horizon.isoformat()}'),
        ('order', 'game_date.asc'),
        ('limit', '1000'),
    ], timeout=60)
    if r.status_code != 200:
        # A 400 here means a name in `wanted` is not real, which cannot happen
        # now that they are intersected with the live schema — so it is worth
        # shouting about rather than swallowing.
        return ([f'{sport}: context fetch {r.status_code} — {r.text[:160]}'],
                [])

    rows = r.json()
    fails, notes = [], []
    if not rows:
        # ══ 2026-10-20 · ASK THE OUTSIDE WORLD BEFORE SHRUGGING ══
        # This used to be an unconditional WARN, which cannot tell a genuine
        # dead week (MLB between the ALCS and the World Series) from a builder
        # that never ran. Now the upstream schedule decides, and an empty table
        # against a real slate is a FAIL: 0 rows read is a wiring error, not a
        # finding.
        # ══ 2026-10-21 · PROBE ONLY AS FAR AS THE BUILDER REACHES ══
        # First run of the coverage branch reported "MLB has NO rows for
        # 2026-10-23, upstream lists 1 game" — World Series Game 1. True, and
        # a FALSE ALARM: game_context.py is same-day by construction, so a
        # game two days out is not missing, it is not built yet. Left as-is
        # this would have fired every day until the Series started, which is
        # how a check earns a mute.
        #
        # HORIZON_DAYS says how far to LOOK for a slate; BUILD_HORIZON says
        # how far the builder actually WRITES. Only the second is grounds for
        # calling a gap a failure.
        hz = min(HORIZON_DAYS.get(sport, 7), BUILD_HORIZON.get(sport, 7))
        for i in range(hz + 1):
            d = (today + dt.timedelta(days=i)).isoformat()
            up = upstream_count(sport, d)
            if up:
                return ([f'{sport}: {table} has NO rows for {d}, but the '
                         f'upstream schedule lists {up} game(s) — the context '
                         f'builder did not run'], notes)
            if up is None:
                notes.append(f'{sport}: upstream schedule unavailable for {d}'
                             ' — cannot confirm a dead week')
                break
        return [], notes + [
            f'{sport}: no rows in the next {hz} days, and the upstream '
            f'schedule agrees there are no games — dead week']

    rows_all = list(rows)       # before the started-game filter, for coverage
    slate_underway = False

    # Drop anything already underway — see the TIME_COL note above.
    if tcol:
        now = dt.datetime.now(dt.timezone.utc)
        kept = []
        for x in rows:
            raw = str(x.get(tcol) or '')
            if not raw:
                kept.append(x)          # no time to judge by; keep it
                continue
            try:
                t = dt.datetime.fromisoformat(raw.replace('Z', '+00:00'))
                if t.tzinfo is None:
                    t = t.replace(tzinfo=dt.timezone.utc)
            except ValueError:
                kept.append(x)
                continue
            if t > now:
                kept.append(x)
        started = len(rows) - len(kept)
        slate_underway = started > 0
        rows = kept
        if started:
            notes.append(f'{sport}: {started} game(s) already underway — '
                         f'excluded, their rows can no longer be written')
        if not rows:
            return [], notes + [f'{sport}: every game in the window has '
                                f'started — nothing to assert']

    # The NEXT SLATE only: the nearest date that has rows. Later dates are
    # legitimately half-built (see the docstring).
    slate_date = min(str(x['game_date']) for x in rows)
    slate = [x for x in rows if str(x['game_date']) == slate_date]

    notes.append(f'{sport}: next slate {slate_date}, {len(slate)} games')

    # ══ COVERAGE · ONLY WHERE THE TWO SIDES ARE COMPARABLE ══
    # First version reported NHL "3/11 SHORT 8" and NBA "3/2", both artefacts
    # of mixing two different populations:
    #
    #   our side      had started games REMOVED (correctly - a started game's
    #                 row can no longer be written, so population must ignore
    #                 it)
    #   upstream      counts the whole day for MLB/NHL, and for the Odds API
    #                 DROPS games once they begin
    #
    # So on a day already underway the comparison is meaningless in both
    # directions, and a number nobody can act on is worse than no number.
    # Coverage therefore runs only on a slate where nothing has started, and
    # counts every row we hold for that date (rows_all), not the filtered
    # slate. On an untouched future date the two sides mean the same thing.
    held = sum(1 for x in rows_all if str(x['game_date']) == slate_date)
    # And the same caution where we CANNOT tell what has started: MLB and NBA
    # context carry no start-time column at all, so on today's date there is
    # no way to know which games are in progress - and the Odds API has
    # already dropped the ones that are. NBA read "3/2 upstream" for exactly
    # that reason. Coverage on a future date is unaffected and is the case
    # that matters, since that is where a builder gap shows up.
    if slate_date == et_today().isoformat() and (slate_underway or not tcol):
        why = ('slate already underway' if slate_underway
               else 'no start-time column, so in-progress games cannot be '
                    'identified')
        notes.append(f'    coverage           {why} — not comparable, skipped')
    else:
        up = upstream_count(sport, slate_date)
        if up is None:
            notes.append('    coverage           upstream unavailable — '
                         'population only')
        elif up == 0:
            notes.append(f'    coverage           upstream lists 0 while we '
                         f'hold {held} — check for a game it has dropped')
        elif held < up:
            notes.append(f'    coverage           {held}/{up} upstream  '
                         f'SHORT {up - held}')
        else:
            notes.append(f'    coverage           {held}/{up} upstream  ok')

    for group, names in CHECKS.items():
        if group == 'weather' and sport in NO_WEATHER:
            continue
        for col in names:
            if col not in cols:
                notes.append(f'    {col:<18} not a column on {table} — skipped')
                continue
            pool = [x for x in slate if outdoor(x)] if group == 'weather' \
                else slate
            if not pool:
                notes.append(f'    {col:<18} no outdoor games on this slate')
                continue
            n = sum(1 for x in pool if x.get(col) not in (None, ''))
            mark = 'ok  ' if n == len(pool) else ('DARK' if n == 0 else 'part')
            notes.append(f'    {col:<18} {n:3d}/{len(pool):<3d} {mark}')
            if n == 0:
                fails.append(
                    f'{sport} {slate_date}: {col} is 0 of {len(pool)} — '
                    f'a column that should be full is EMPTY')
    return fails, notes


#: Where each sport's SCHEDULE lives — the list of games that exist,
#: independent of whether we have built context for them. For football this
#: is the results table: rows are created when the schedule is imported and
#: scores arrive later, so a future game is present with NULL scores.
SCHEDULE_TABLE = {'NFL': 'nfl_game_results', 'NCAAF': 'ncaaf_game_results',
                  'NBA': 'nba_game_results', 'NHL': 'nhl_game_results',
                  'NCAAB': 'ncaab_game_results', 'MLB': 'mlb_game_results'}

#: The kickoff column ON THE SCHEDULE TABLE, which is not always the one the
#: context table uses. Measured: ncaaf_game_results has kickoff_utc,
#: nfl_game_results has gametime, nba_game_results has NEITHER.
#:
#: This distinction is the difference between a useful check and a muted
#: one. The first version filtered by game_date over a 30-hour window, and a
#: 30-hour window expressed in DATES swallows a whole extra day: run late on
#: a Thursday it reported "35 games missing context" because it had pulled in
#: all of Saturday. That is precisely the cry-wolf this file's header warns
#: about, and it would have been muted within a week.
#:
#: With a real timestamp the window is a real 30 hours. Without one the sport
#: is limited to TODAY's date only, which is the most that can be claimed
#: honestly - better to under-report than to train anyone to ignore this.
SCHEDULE_TIME_COL = {'NCAAF': 'kickoff_utc', 'NFL': 'gametime'}

#: How close to kickoff a missing context row stops being "fills in later".
IMMINENT_HOURS = 30


def check_imminent_context_gap(sport: str) -> tuple:
    """A game starting TODAY with no context row is a miss, not a partial.

    ══ 2026-10-22 · WHY THIS EXISTS ALONGSIDE THE PARTIAL-FILL EXCUSE ══
    The header of this file says, correctly, that partial population is not
    a finding — football context fills in across the week, so failing on
    14-of-44 would cry wolf every Tuesday and get muted.

    That reasoning is right for a Saturday three days out and WRONG for
    tonight. Andy, 2026-10-22: "App state game tonight college football has
    no data". Measured at that moment:

        ESPN FBS 2026-10-22        3 games  (JMU @ APP, LIB @ KENN, ECU @ MEM)
        ncaaf_game_results         3 games  — all three present
        ncaaf_game_context         1 row    — two missing, one in progress

    Over the horizon the gap was 16 context rows against 76 scheduled games,
    while a dry run of the builder produced 76. So every input was present
    (results rows last touched 10-18), the builder could handle all of them,
    and the scheduled run simply did not finish its write. Nothing failed
    red: that is feedback_green_step_that_writes_nothing, and the existing
    partial-fill excuse is exactly what let it through this checker.

    So the rule is not "is coverage complete" — it is "is any game about to
    start that we never built". A game inside IMMINENT_HOURS has run out of
    week to fill in.

    Already-started games are excluded for the same reason the weather check
    excludes them: nothing can fix a row for a game in progress, and
    asserting on one only teaches us to ignore this script.
    """
    tbl = TABLE.get(sport)
    sched = SCHEDULE_TABLE.get(sport)
    if not tbl or not sched:
        return [], [f'{sport}: no schedule table mapped — imminent check skipped']

    now = dt.datetime.now(dt.timezone.utc)
    tcol = SCHEDULE_TIME_COL.get(sport)
    cutoff = now + dt.timedelta(hours=IMMINENT_HOURS)
    # Fetch by date (indexed, cheap) then narrow by real kickoff below.
    hi = (cutoff.date().isoformat() if tcol else now.date().isoformat())
    lo = now.date().isoformat()

    def _rows(t):
        out = []
        r = requests.get(f'{SB}/rest/v1/{t}', headers=H,
                         params={'select': '*',
                                 'and': f'(game_date.gte.{lo},game_date.lte.{hi})',
                                 'limit': '1000'}, timeout=60)
        if r.status_code == 200 and isinstance(r.json(), list):
            out = r.json()
        return out

    try:
        scheduled = _rows(sched)
        built = _rows(tbl)
    except Exception as e:                                     # noqa: BLE001
        return ([f'{sport}: imminent check UNVERIFIED ({type(e).__name__})'],
                [f'{sport}: imminent context check could not run'])

    if not scheduled:
        return [], [f'{sport}: no games scheduled in the next '
                    f'{IMMINENT_HOURS}h — nothing to check']

    # ══ 2026-10-29 · THE TWO SIDES ARE KEYED DIFFERENTLY ON NFL ═════════
    # This matched schedule.game_id against context.game_id, and on NFL
    # those are two different keyspaces:
    #
    #   nfl_game_results.game_id   '20261029_CAR_GB'
    #   nfl_game_context.game_id   'ab2865e9f2d4b012de8bc6fb6de11a7c'
    #
    # So the check reported CAR @ GB as having no context while the row was
    # right there, carrying close_spread 3.0 and primary_play 'GB ML'. It
    # failed the whole NFL weekly run with
    #   "*** DARK COLUMNS OR STALE FEEDS *** ... the builder did not finish
    #    its write"
    # on a slate the builder had built correctly, three lines after printing
    # primary_play 1/1 ok — the checker contradicting itself in one output.
    #
    # Same family as project_nfl_game_id_mismatch_911, and exactly the
    # reason football_game_id_alias exists. A false CRITICAL is expensive
    # twice: it hides real misses, and a step that is red when nothing is
    # wrong stops being read at all
    # (feedback_a_detector_must_know_the_intentional_case).
    #
    # So identity is matched on what both sides genuinely agree on —
    # (game_date, away, home) — in ADDITION to the id, never instead of it.
    def _ident(g):
        d = str(g.get('game_date') or '')
        h = re.sub(r'[^a-z0-9]', '', str(g.get('home_team') or '').lower())
        a = re.sub(r'[^a-z0-9]', '', str(g.get('away_team') or '').lower())
        return f'{d}|{a}@{h}' if (d and h and a) else None

    have = {str(g.get('game_id')) for g in built if g.get('game_id')}
    have_ident = {i for i in (_ident(g) for g in built) if i}
    missing, in_window = [], 0
    for g in scheduled:
        # Narrow to a REAL 30 hours where the schedule carries a kickoff.
        if tcol:
            raw = g.get(tcol)
            if not raw:
                continue
            try:
                ko = dt.datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
                if ko.tzinfo is None:
                    ko = ko.replace(tzinfo=dt.timezone.utc)
            except ValueError:
                continue
            if ko < now or ko > cutoff:
                continue              # under way, or still has time to fill
        in_window += 1
        if str(g.get('game_id')) in have:
            continue
        # id miss is not proof of absence — see the keyspace note above.
        _id = _ident(g)
        if _id and _id in have_ident:
            continue
        # A game that already has a score is finished; a started game cannot
        # be fixed and must not be asserted on.
        if g.get('home_score') is not None or g.get('away_score') is not None:
            continue
        missing.append(g)

    if not in_window:
        return [], [f'{sport}: no unstarted games within {IMMINENT_HOURS}h']
    notes = [f'{sport}: {in_window} unstarted game(s) within '
             f'{IMMINENT_HOURS}h · {in_window - len(missing)} with context · '
             f'{len(missing)} MISSING'
             + ('' if tcol else '  (date-only window — no kickoff column)')]
    if not missing:
        return [], notes
    for g in missing[:8]:
        notes.append(f'    no context: {g.get("game_date")} '
                     f'{g.get("away_team")} @ {g.get("home_team")}')
    fails = [f'{sport}: {len(missing)} game(s) start within {IMMINENT_HOURS}h '
             f'with NO context row — the builder did not finish its write']
    return fails, notes

def check_ufc() -> tuple:
    """UFC has no *_game_context. Its product is the read, so assert the read.

    ufc_fight_results holds RESOLVED fights only (0 forward rows), so there is
    no slate table to check. jerry_reads is what ships, and what a user sees.

    PRICE IS NOT ASSERTED, deliberately. All 8 forward reads on the 10-24 card
    are call_market 'pass', and a pass carries no side and no price by design -
    asserting it would fail on correct behaviour. The pass RATE is reported
    because 8 of 8 is worth a human look (B83), but it is a note, not a fail.
    """
    today = et_today()
    r = requests.get(f'{SB}/rest/v1/jerry_reads', headers=H, params=[
        ('select', 'game_date,game_id,short_read,call_market,conviction'),
        ('sport', 'eq.UFC'),
        ('game_date', f'gte.{today.isoformat()}'),
        ('order', 'game_date.asc'),
        ('limit', '200'),
    ], timeout=60)
    if r.status_code != 200:
        return ([f'UFC: jerry_reads fetch {r.status_code} — {r.text[:160]}'],
                [])
    rows = r.json()
    if not rows:
        return [], ['UFC: no forward reads — no card inside the window, or '
                    'the read generator has not run (no upstream card feed '
                    'wired, so this cannot be told apart yet)']

    card_date = min(str(x['game_date']) for x in rows)
    card = [x for x in rows if str(x['game_date']) == card_date]
    notes = [f'UFC: next card {card_date}, {len(card)} fights with reads']
    fails = []
    for col in ('short_read', 'call_market', 'conviction'):
        n = sum(1 for x in card if x.get(col) not in (None, ''))
        mark = 'ok  ' if n == len(card) else ('DARK' if n == 0 else 'part')
        notes.append(f'    {col:<18} {n:3d}/{len(card):<3d} {mark}')
        if n == 0:
            fails.append(f'UFC {card_date}: {col} is 0 of {len(card)} — a '
                         f'column that should be full is EMPTY')
    passes = sum(1 for x in card
                 if str(x.get('call_market') or '').lower() == 'pass')
    notes.append(f'    passes             {passes:3d}/{len(card):<3d} '
                 + ('— the engine has no opinion on this card (B83)'
                    if passes == len(card) else ''))
    return fails, notes


#: Feeds that silently going quiet would not show up as a missing COLUMN.
#: (table, timestamp column, max age in hours, sport or None for cross-sport)
#:
#: Ages are deliberately generous — roughly twice the expected cadence — so a
#: late cron does not trip this. It fires on a feed that has genuinely stopped,
#: which is the only thing it is for.
_FEEDS = [
    ('nba_injuries',       'updated_at',       40, 'NBA'),
    ('nfl_injuries',       'updated_at',       72, 'NFL'),
    ('ncaaf_injuries',     'updated_at',       72, 'NCAAF'),
    ('nba_team_stats',     'updated_at',       72, 'NBA'),
    ('line_snapshot',      'snapshot_ts',      40, None),
    ('team_stats_rolling', 'refreshed_at',     72, None),
    ('jerry_reads',        'generated_at',     40, None),
    ('signal_registry',    'last_computed_at', 72, None),
    ('external_picks',     'pulled_at',        60, None),
    # == 2026-12-11 . THE MONEY-FLOW SCRAPERS WERE NEVER ON THIS LIST =====
    # cleatz_signals took its last row on 2026-11-03 and nobody noticed for
    # 38 DAYS, across five scheduled workflows. The scraper even printed a
    # 🚨 SCRAPER_ZERO canary on every run -- but it printed and exited 0,
    # and a canary nothing greps is not a detector.
    #
    # This is the list that would have caught it, and the reason it did not
    # is simply that neither fade-family table was ever added. fadereport
    # is the live one -- NHL/NBA/NFL/NCAAF money flow runs on it -- so it
    # is the one worth guarding.
    #
    # Checked here against the TABLE rather than as an exit code on the
    # scraper, because a single run legitimately parses 0: measured at
    # 00:00 ET, healthy fadereport returns 0 for NHL/NBA/NCAAB because the
    # slate is over for the night. "0 this run" is ambiguous; "nothing for
    # 40 hours" is not ([[feedback_validate_a_gate_at_the_hour_it_runs]]).
    #
    # cleatz_signals is deliberately NOT listed: it is retired
    # (pull_status.RETIRED_SOURCES), so a freshness check on it could never
    # pass again, and a detector that can never pass is noise rather than a
    # guard ([[feedback_a_detector_on_an_out_of_season_sport.md]]). Add it
    # back in the same commit that revives the source.
    ('fadereport_signals', 'fetched_at',       40, None),
]


# ══ 2026-12-12 · B30 · A ROLLING REFRESH HIDES A ROTTING TABLE ══
#
# check_feed_recency below reads `order={col}.desc&limit=1` — the NEWEST
# row. That is the right question for an append feed, and the WRONG one for
# a per-entity snapshot table that is refreshed a slice at a time.
#
# ufc_fighter_stats is one row per fighter. ufc_pipeline.yml only ever ran
# `ufc_espn_enrich.py --today`, which by design touches the ~22-30 fighters
# on that week's card, and `--backfill-all` was scheduled nowhere. Result,
# measured 2026-12-12: 4,144 of 4,478 rows (92.5%) last written 2026-04,
# 311 fighters with 347 unrecorded fights, and 101 of the 301 fighters
# carded since 2026-08-01 showing a WRONG W-L record in the app — it had
# Israel Adesanya at 24-6 while he was 0-1 since 2026-12-04.
#
# A max-age check on the newest row would have passed every single week,
# because the weekly --today run kept that one row fresh. So this asks
# about the OLDEST end instead: what FRACTION of the table is stale.
#
# Same family as the note in _FEEDS about the money-flow scrapers never
# being listed. Population is not freshness, and freshness at the head is
# not freshness.
# ── 2026-12-12, same day, CORRECTED ──────────────────────────────────
# The first version of this check measured the WHOLE table and would have
# failed forever. `ufc_espn_enrich.py --backfill-all` does not rebuild all
# 4,478 rows: it walks ESPN's ACTIVE UFC athlete index, which is ~345
# fighters. Verified by running it — 341 rows moved to 2026-12 and 4,120
# stayed at 2026-04. Those 4,120 are retired fighters ESPN's index does not
# carry, so no schedule can ever refresh them and a threshold on the whole
# table is unreachable by construction.
#
# Measured right after the refresh:
#   whole table                       4,133/4,462 = 92.6% older than 45d
#   fighters carded in last 180 days     13/301   =  4.3% older than 45d
#
# Only the second number is actionable, and it is the one that caused the
# user-visible bug (101 of 301 carded fighters showing a wrong W-L record).
# So the check is SCOPED to fighters who have actually appeared on a card.
# An unreachable threshold is noise, not a guard — the same reason
# cleatz_signals is deliberately absent from _FEEDS above.
_SNAPSHOTS = [
    # (table, ts col, stale after N days, max stale fraction, sport, scope)
    # scope='carded' restricts to fighters in ufc_picks within SCOPE_DAYS.
    # sport=None so it is checked year-round: UFC has no off-season.
    ('ufc_fighter_stats', 'updated_at', 45, 0.25, None, 'carded'),
]
SCOPE_DAYS = 180


def _carded_fighter_urls() -> set:
    """fighter_urls that appeared on a UFC card inside SCOPE_DAYS."""
    cut = (dt.date.today() - dt.timedelta(days=SCOPE_DAYS)).isoformat()
    urls, page = set(), 1000
    for off in range(0, 20000, page):
        r = requests.get(f'{SB}/rest/v1/ufc_picks', headers=H,
                         params={'select': 'fighter_a_url,fighter_b_url',
                                 'event_date': f'gte.{cut}',
                                 'limit': str(page), 'offset': str(off)},
                         timeout=30)
        if r.status_code not in (200, 206):
            return set()
        rows = r.json()
        for x in rows:
            for k in ('fighter_a_url', 'fighter_b_url'):
                if x.get(k):
                    urls.add(x[k])
        if len(rows) < page:
            break
    return urls


def check_snapshot_coverage(in_season: list) -> tuple:
    """Per-entity snapshot tables: how much of the table is stale.

    A table refreshed one slice at a time can look current at the head for
    months while most rows rot. Measures the stale FRACTION, not the newest
    write. See the _SNAPSHOTS comment for the B30 measurements.
    """
    now = dt.datetime.now(dt.timezone.utc)
    fails, notes = [], []
    for table, col, days, max_frac, sport, scope in _SNAPSHOTS:
        if sport and sport not in in_season:
            continue
        cutoff = (now - dt.timedelta(days=days)).isoformat()
        keep = _carded_fighter_urls() if scope == 'carded' else None
        if scope == 'carded' and not keep:
            notes.append(f'    {table:<20} no carded fighters in '
                         f'{SCOPE_DAYS}d — cannot scope, skipped')
            continue
        rows, page = [], 1000
        for off in range(0, 20000, page):
            r = requests.get(f'{SB}/rest/v1/{table}', headers=H,
                             params={'select': f'fighter_url,{col}',
                                     'limit': str(page), 'offset': str(off)},
                             timeout=40)
            if r.status_code not in (200, 206):
                notes.append(f'    {table:<20} HTTP {r.status_code} on {col} '
                             f'— cannot check, fix _SNAPSHOTS')
                rows = None
                break
            chunk = r.json()
            rows.extend(chunk)
            if len(chunk) < page:
                break
        if rows is None:
            continue
        if keep is not None:
            rows = [x for x in rows if x.get('fighter_url') in keep]
        if not rows:
            notes.append(f'    {table:<20} empty after scoping')
            continue
        n_old = sum(1 for x in rows if (x.get(col) or '') < cutoff)
        frac = n_old / len(rows)
        mark = 'ok  ' if frac <= max_frac else 'STALE'
        lbl = f'{table} ({scope})' if scope else table
        notes.append(f'    {lbl:<28} {100*frac:5.1f}% older than {days}d '
                     f'({n_old}/{len(rows)}, limit {100*max_frac:.0f}%)  {mark}')
        if frac > max_frac:
            fails.append(f'{table}: {100*frac:.1f}% of {scope or "all"} rows '
                         f'({n_old}/{len(rows)}) last written over {days}d ago, '
                         f'limit {100*max_frac:.0f}% — the weekly '
                         f'--backfill-all step is not running (B30)')
    return fails, notes


def check_feed_recency(in_season: list) -> tuple:
    """Has each feed table been WRITTEN recently enough to be trusted.

    ══ 2026-10-21 · POPULATION IS NOT FRESHNESS ══
    The slate check above proves the rows present are filled in. It cannot
    prove they are CURRENT, and that gap has now cost twice:

      * nba_injuries went SEVEN DAYS stale while nba_pipeline ran daily, so
        the card rendered "won't play in Thursday's PRESEASON game" under a
        regular-season matchup. Every ctx column it feeds was populated, so
        nothing upstream noticed.
      * NCAAF weather was dark in CI for five weeks (B107) for the same
        reason — the step was green, the table had rows, the rows were old.

    Both were invisible because the workflow steps carry continue-on-error AND
    do not run through run_step.sh, so a failure writes no step_failed
    heartbeat either. A sweep found 311 steps with that exact shape. Fixing
    311 steps is not the answer; asking whether the OUTPUT moved is, because
    one check covers every one of them and every one added later.

    Only in-season sports are asserted — an NHL feed in July is correctly
    quiet, and a check that fires all summer gets muted by August.
    """
    now = dt.datetime.now(dt.timezone.utc)
    fails, notes = [], []
    for table, col, max_h, sport in _FEEDS:
        if sport and sport not in in_season:
            continue
        r = requests.get(f'{SB}/rest/v1/{table}', headers=H,
                         params={'select': col, 'order': f'{col}.desc',
                                 'limit': '1'}, timeout=30)
        if r.status_code != 200:
            # A 404/400 here means the table or the column is not what this
            # list claims. That is a defect in the list, and silently skipping
            # it is how the list rots — say so.
            notes.append(f'    {table:<20} HTTP {r.status_code} on {col} '
                         f'— cannot check, fix _FEEDS')
            continue
        rows = r.json()
        if not rows or not rows[0].get(col):
            notes.append(f'    {table:<20} empty — nothing written ever')
            continue
        raw = str(rows[0][col])
        try:
            t = dt.datetime.fromisoformat(raw.replace('Z', '+00:00'))
            if t.tzinfo is None:
                t = t.replace(tzinfo=dt.timezone.utc)
        except ValueError:
            notes.append(f'    {table:<20} unparseable timestamp {raw[:24]}')
            continue
        age = (now - t).total_seconds() / 3600.0
        mark = 'ok  ' if age <= max_h else 'STALE'
        notes.append(f'    {table:<20} {age:7.1f}h old  (limit {max_h}h)  {mark}')
        if age > max_h:
            fails.append(f'{table}: last written {age:.0f}h ago, limit {max_h}h '
                         f'— the step that writes it is failing silently')
    return fails, notes


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument('--sport')
    p.add_argument('--warn-only', action='store_true',
                   help='report but always exit 0')
    a = p.parse_args()

    print('== slate freshness ==')
    sports = [a.sport.upper()] if a.sport else in_season_sports()
    print(f'  checking: {", ".join(sports)}\n')

    all_fails = check_time_col_config(sports)
    for _p in all_fails:
        print(_p)
    if all_fails:
        print()

    for s in sports:
        if s not in TABLE and s != 'UFC':
            print(f'{s}: no context table mapped — skipped')
            continue
        fails, notes = check_ufc() if s == 'UFC' else check_sport(s)
        for line in notes:
            print(line)
        all_fails += fails
        if s != 'UFC':
            ifails, inotes = check_imminent_context_gap(s)
            for line in inotes:
                print(line)
            all_fails += ifails
        print()

    # Feeds: population above proves rows are filled, this proves they moved.
    print('feed recency')
    _ffails, _fnotes = check_feed_recency(sports)
    for line in _fnotes:
        print(line)
    all_fails += _ffails
    print()

    # Snapshots: and this proves the whole table moved, not just its head.
    print('snapshot coverage')
    _sfails, _snotes = check_snapshot_coverage(sports)
    for line in _snotes:
        print(line)
    all_fails += _sfails
    print()

    if all_fails:
        print('*** DARK COLUMNS OR STALE FEEDS — something is failing green ***')
        for f in all_fails:
            print(f'  {f}')
        print('\n  This is the B107 shape. Check the step that writes that '
              'column: it almost certainly exited before doing any work while '
              'continue-on-error kept the run green.')
        return 0 if a.warn_only else 1

    print('all checked columns populated on each next slate')
    return 0


if __name__ == '__main__':
    sys.exit(main())
