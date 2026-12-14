#!/usr/bin/env python3
"""Build the morning factor board locally, so a 6am ET read is usable.

== 2026-12-13 - WHY THIS EXISTS =============================================
ANDY: "say i wake up a 6am and want to get factor and put out picks to users
that i am able to do that with consideration that GH puller and workflows
run late".

Measured at 23:50 ET on 12-13, for the 12-14 slate, BEFORE this script ran:

    2026-12-14:  11 games | open_spread 11/11 | adj_oe 11/11
                          | proj_spread 11/11 | flow 0/11 | align 0/11

So the answer splits in two, and only one half was ever a problem:

  FACTORS ARE ALREADY THERE at 6am.  open_spread, home/away_adj_oe/de and
  projected_spread were written 20:07Z on 12-13 through 01:04Z on 12-14 -
  the evening before the slate. Prices stay fresh independently of GitHub
  because ncaab_odds_pull.py is a step in run_multisport_poller.cmd, which
  Task Scheduler fires every 30 minutes ON THIS MACHINE. The late GitHub
  queue never touched the factor columns.

  MONEY FLOW IS GENUINELY ABSENT at 6am, and it is not a bug and not the
  queue.  pull_scoresandodds.py --date defaults to today_et() and
  court_ice_splits_refresh fires at 15,17,19,21,23,1,3 UTC - so the 01z/03z
  runs correctly capture the PREVIOUS ET day and the first capture of the
  CURRENT slate is the 15:24 UTC one, which is 10:24 ET. At 6am there is
  nothing to read because nothing has been asked for yet.

The remedy is already documented in CLAUDE.md and was measured on 12-13: a
hand pull at ~08:25 ET produced 124 rows over 31 games -> totals 21/29,
spread 7/29, ML 3/29, and 23 of 24 rendered flow lines pre-tip. Andy had to
push back twice that morning to get it pulled. This script is that pull,
plus the board build, in one command so he never has to ask again.

BUT PULLING IT YOURSELF HAS A FLOOR, AND 6AM IS BELOW IT.
Measured by running this exact chain at 00:55 ET on 12-14 for the 12-14
slate. splits_v2 reported a healthy-looking "1302 normalized rows, 1242
upserted, splits_summary written to 29/29 game_contexts" -- and 12-14 has
ELEVEN games, not 29. 29 is 12-13's count. The overlap test CLAUDE.md
prescribes settles it:

    archive game_ids captured in the last hour : 57
      overlap with 2026-12-14 context (11 games):  0
      overlap with 2026-12-13 context (29 games): 29

Zero overlap with the target date and total overlap with yesterday means
the scrape has not REACHED today's slate, and no amount of asking changes
that -- ScoresAndOdds has not published it. The CLAUDE.md pull that worked
was at 08:25 ET, not 06:00. So:

    06:00 ET  factors, prices, line movement, align_status  -> YES
    06:00 ET  money flow                                    -> NO, at source
    ~08:15 ET money flow                                    -> first useful
    10:24 ET  money flow                                    -> the cron's own

Hence --flow-only: a second, cheap pass that adds flow to a board already
built, without touching the slate. A 02:00 run gives any waking hour
everything that exists by then; an 08:15 --flow-only run adds the money once
there is money to add.

AND 02:00, NOT 05:30. Andy asked whether this should run at 2am. It should -
my 05:30 was wrong. Of each slate's final game count, the share already
carrying a line by 02:00 ET:

    12-09  38 games  38 (100%)      12-12  92 games  91 (99%)
    12-11  14 games  14 (100%)      12-13  28 games  28 (100%)

and 12-14's 11-game slate was fully lined by 00:58 ET. There is no thin
slate to wait out, so waiting until 05:30 bought nothing at all. 02:00 also
follows the 01:15 settle, which takes about 5 minutes - one quiet window
does results then board.

WHAT IT DOES NOT PROMISE
NCAAB moneyline flow is genuinely sparse at source - a ~20% median on
completed slates, measured across five slates in CLAUDE.md. A thin ML read
after this runs is ScoresAndOdds not publishing it, not a failed pull. Do
not go hunting a bug there. Spread and total are the ones that should fill.

ORDER IS LOAD-BEARING
Prices before context (the context builder reads the prices it finds), the
flow pull before splits_v2 (which correlates what the pull captured), splits
before align (align reads the correlated rows), and the page LAST so it
renders everything the four steps ahead of it wrote. Build the page first
and it is a picture of the previous day.
============================================================================
"""
from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent

# (script, args, label, required). `required=False` means a failure is
# reported but does not fail the run -- flow is the one step whose source
# can legitimately have nothing to give at 6am.
# ══ 2026-12-14 · EVERY SPORT, AND THEIR INTERFACES DO NOT MATCH ═══════════
# ANDY: "eventually this becomes a all sport active thing - what we're doing
# with ncaab should be the standard for picks of the day and jerry game
# reads for users see".
#
# All five in-season sports already have the whole data chain on disk --
# <sport>_odds_pull.py, <sport>_game_context.py,
# compute_align_status_<sport>.py, pull_externals_<sport>.py. Nothing needs
# porting. What differs is the FLAGS, and assuming they matched is the exact
# mistake that killed 2 of 3 resolvers in settle_tonight (B352):
#
#   context:  ncaab       no date flag at all (builds today)
#             ncaaf/nfl   no date flag (--dry-run only)
#             nba/nhl     --date --days --force-offseason
#   align:    all         --date      (ncaaf/nfl also take --days)
#   board:    ncaab       build_game_snapshot_page.py
#             nba         build_nba_snapshot_page.py
#             ncaaf/nfl/nhl  NONE EXISTS -- see B355
#
# So the table is declarative per sport rather than a name template, and
# test_morning_sport_flags.py asks every script for its real --help and
# asserts each flag here appears in it. A template would look tidier and
# would silently send --date to a script that has none.
#
# CONTEXT_DATE records whether a sport's context builder accepts --date. It
# matters beyond tidiness: a builder with NO date flag always builds TODAY,
# so it cannot be used to prepare a future slate and must not be run
# off-hours against a finished one.
CONTEXT_DATE = {'NCAAB': False, 'NCAAF': False, 'NFL': False,
                'NBA': True, 'NHL': True}

#: Sports whose factor board can be rendered. A sport absent here runs the
#: whole data chain and is SAID to have no board, rather than failing on a
#: script that was never written.
BOARDS = {
    'NCAAB': 'build_game_snapshot_page.py',
    'NBA': 'build_nba_snapshot_page.py',
    'NFL': 'build_nfl_snapshot_page.py',
    'NHL': 'build_nhl_snapshot_page.py',
    'NCAAF': 'build_ncaaf_snapshot_page.py',
}

SPORTS = ('NCAAB', 'NCAAF', 'NFL', 'NBA', 'NHL')


def _steps(sport: str, date: str, out: str) -> list:
    """(script, args, label, required) for one sport, in dependency order."""
    sp = sport.upper()
    ctx_args = ['--date', date] if CONTEXT_DATE.get(sp) else []
    steps = [
        (f'{sp.lower()}_odds_pull.py', [], f'prices ({sp})', True),
        (f'{sp.lower()}_game_context.py', ctx_args,
         f'slate + factor columns ({sp})'
         + ('' if ctx_args else ' -- NO date flag, builds today'), True),
        ('pull_scoresandodds.py', ['--sport', sp, '--date', date],
         f'money flow pull ({sp}) -- the step the cron cannot do before '
         f'10:24 ET', False),
        ('splits_v2_pipeline.py', ['--sport', sp, '--date', date],
         f'correlate flow to games ({sp})', False),
        (f'compute_align_status_{sp.lower()}.py', ['--date', date],
         f'align_status from the flow just pulled ({sp})', False),
    ]
    board = BOARDS.get(sp)
    if board:
        steps.append((board, ['--date', date, '--out', out],
                      f'the factor board ({sp})', True))
    return steps

INSTALL_HELP = r"""
Register the morning board so it is waiting when you wake:

  powershell -ExecutionPolicy Bypass -File register_morning_task.ps1

That creates two tasks, both StartWhenAvailable, so a machine that was off
still builds the board when it comes up rather than skipping the day:

    02:00  build_morning       the full chain
    08:15  build_morning_flow  --flow-only, the money top-up

02:00 because the slate is already there: 99-100% of every measured slate
carried a line by 02:00 ET, and it follows the 01:15 settle in the same
quiet window. The split exists because flow does not arrive with the
factors -- at 02:00 ScoresAndOdds has not published today's games (0 of
today's game_ids, 29 of 29 of yesterday's), and the earliest hand pull that
worked was 08:25 ET.

Inspect or remove:
  schtasks /Query  /TN "SweatLocker\build_morning" /V /FO LIST
  powershell -ExecutionPolicy Bypass -File register_morning_task.ps1 -Remove
""".strip()


def _et_today() -> dt.date:
    """ET date. UTC-5; EST all basketball season, and an hour's drift at
    02:00 cannot cross a date boundary -- 02:00 ET is 07:00 UTC, so the ET
    and UTC dates agree at that hour either way."""
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).date()


def _run(script: str, args: list, label: str, dry: bool) -> int:
    print(f'\n--- {label} ---')
    print(f'    $ {script} {" ".join(args)}'.rstrip())
    if not (HERE / script).exists():
        print(f'    !! {script} not on disk')
        return 1
    if dry:
        print('    [DRY RUN] not executed')
        return 0
    try:
        p = subprocess.run([sys.executable, script] + args, cwd=str(HERE),
                           text=True, capture_output=True, timeout=1800)
    except subprocess.TimeoutExpired:
        print(f'    !! {label} TIMED OUT after 30min')
        return 1
    for line in [x for x in (p.stdout or '').splitlines() if x.strip()][-12:]:
        print(f'    {line}')
    if p.returncode != 0:
        for line in [x for x in (p.stderr or '').splitlines() if x.strip()][-6:]:
            print(f'    !! {line}')
        print(f'    !! {label} exited {p.returncode}')
    return p.returncode


def coverage(sport: str, date: str) -> None:
    """Say what the board actually holds, per column, at this minute.

    The point is to never again report a column empty from a morning read
    without saying WHICH capture was read and when. Prints counts or the
    reason it cannot -- it never guesses a cause.
    """
    try:
        import os
        import requests
        from dotenv import load_dotenv
        load_dotenv()
        url = os.environ['SUPABASE_URL'].rstrip('/')
        key = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY')
               or os.environ['SUPABASE_KEY'])
    except Exception as e:                       # noqa: BLE001
        print(f'\n    (coverage check skipped: {type(e).__name__}: {e})')
        return
    # ══ 2026-12-14 · DO NOT NAME THE COLUMNS, ASK FOR THEM ════════════════
    # The first version selected open_spread, home_adj_oe and
    # projected_spread by name. Those are NCAAB's names. Football names its
    # columns the other way ([[feedback_football_and_the_rest_name_columns_
    # differently]]), so on NFL/NCAAF that select 400s on a nonexistent
    # column and the whole coverage read-out collapses into one swallowed
    # "coverage check failed" line -- a report that reads as "I checked and
    # there is nothing" when nothing was checked at all. So: select *, then
    # report only the candidate columns the table ACTUALLY has, and name
    # which ones were absent instead of pretending they were empty.
    try:
        r = requests.get(
            f'{url}/rest/v1/{sport.lower()}_game_context',
            headers={'apikey': key, 'Authorization': f'Bearer {key}'},
            params={'select': '*', 'game_date': f'eq.{date}',
                    'limit': '400'}, timeout=120)
        r.raise_for_status()
        rows = r.json()
    except Exception as e:                       # noqa: BLE001
        print(f'\n    (coverage check failed: {type(e).__name__}: {e})')
        return
    n = len(rows)
    if not n:
        print(f'\n=== coverage {sport} {date}: 0 context rows'
              f' -- the slate is not built')
        return
    have = set(rows[0].keys())

    def got(k):
        return sum(1 for x in rows if x.get(k) is not None)

    flow_col = 'oddscrowd_snapshot' if 'oddscrowd_snapshot' in have else None
    flow = sum(1 for x in rows if x.get(flow_col)) if flow_col else None
    print(f'\n=== coverage {sport} {date} as of '
          f'{dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z ===')
    print(f'    games            {n}')
    missing = []
    for label, col in (('spread', 'open_spread'), ('total', 'open_total'),
                       ('adj_oe', 'home_adj_oe'),
                       ('projected_spread', 'projected_spread'),
                       ('projected_total', 'projected_total')):
        if col in have:
            print(f'    {label:16} {got(col)}/{n}')
        else:
            missing.append(col)
    if flow_col is None:
        print(f'    money flow       (no {sport.lower()}_game_context'
              f'.oddscrowd_snapshot column)')
    else:
        print(f'    money flow       {flow}/{n}'
              + (('   <- NCAAB ML is ~20% at SOURCE; spread/total are the ones'
                  ' to read' if sport.upper() == 'NCAAB' else '')
                 if flow else
                 '   <- nothing captured yet; say the time you read it, not a'
                 ' cause'))
    if 'align_status' in have:
        print(f'    align_status     {got("align_status")}/{n}')
    else:
        missing.append('align_status')
    if missing:
        print(f'    (not columns of this table, so NOT reported as empty: '
              f'{", ".join(missing)})')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='ET date; default today')
    ap.add_argument('--sports', default='NCAAB',
                    help='comma-separated. Default NCAAB -- the sport this was '
                         'measured on. Pass e.g. NCAAB,NBA,NHL,NFL,NCAAF to run '
                         'the chain for each; every one has the scripts, but '
                         'only NCAAB and NBA have a board to render (B355).')
    ap.add_argument('--out', default=None,
                    help='factor board path; honoured only for a single sport, '
                         'else <sport>_board_<date>.html each')
    ap.add_argument('--skip-flow', action='store_true',
                    help='board only, no ScoresAndOdds pull')
    ap.add_argument('--flow-only', action='store_true',
                    help='pull flow and re-render the board, without touching '
                         'the slate. For the ~08:15 ET top-up: at 06:00 the '
                         'source has not published today yet (measured -- 0 of '
                         "today's game_ids, 29 of 29 of yesterday's), so the "
                         'money arrives after the board does.')
    ap.add_argument('--skip-context', action='store_true',
                    help='do not rebuild the slate. ncaab_game_context.py takes '
                         'NO date flag -- it always builds today -- so running '
                         'this chain late in the evening would rebuild a slate '
                         'whose games have finished and disturb its close '
                         'prices. At 02:00 that is not a risk -- the ET and UTC '
                         'dates agree -- and the default '
                         'is correct; use this when running it by hand off-hours '
                         'for a FUTURE date.')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--install-help', action='store_true')
    a = ap.parse_args()
    if a.install_help:
        print(INSTALL_HELP)
        return 0

    date = a.date or _et_today().isoformat()
    want = [s.strip().upper() for s in a.sports.split(',') if s.strip()]
    unknown = [s for s in want if s not in SPORTS]
    if unknown:
        print(f'!! unknown sport(s): {unknown}. known: {list(SPORTS)}')
        return 2
    print(f'=== morning board · {date} ET · sports={want}'
          f'{" · DRY RUN" if a.dry_run else ""} ===')
    print(f'    started {dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z')

    hard = 0
    soft = []
    boards = []
    for sport in want:
        out = (a.out if (a.out and len(want) == 1)
               else str(HERE / f'{sport.lower()}_board_{date}.html'))
        print(f'\n########## {sport} ##########')
        for script, args, label, required in _steps(sport, date, out):
            flow_step = script in ('pull_scoresandodds.py',
                                   'splits_v2_pipeline.py') or \
                script.startswith('compute_align_status_')
            slate_step = script.endswith('_odds_pull.py') or \
                script.endswith('_game_context.py')
            if a.skip_flow and flow_step:
                print(f'\n--- {label} ---\n    [--skip-flow] not executed')
                continue
            if (a.skip_context or a.flow_only) and slate_step:
                flag = '--flow-only' if a.flow_only else '--skip-context'
                print(f'\n--- {label} ---\n    [{flag}] not executed')
                continue
            rc = _run(script, args, label, a.dry_run)
            if rc:
                if required:
                    hard += 1
                else:
                    soft.append(f'{sport}:{script}')
        if sport in BOARDS:
            boards.append(out)
        else:
            print(f'\n--- the factor board ({sport}) ---'
                  f'\n    NO BOARD EXISTS for {sport} -- the data chain above '
                  f'ran and landed; only the render is missing (B355)')
        if not a.dry_run:
            coverage(sport, date)

    if soft:
        print(f'\n    flow step(s) non-zero: {", ".join(soft)} -- the data chain'
              f' still ran; read the coverage lines above for what landed')
    print(f'\n=== morning board: {"OK" if hard == 0 else f"{hard} required step(s) failed"}'
          + (f' · {", ".join(boards)}' if boards else ' · no board rendered')
          + f' · finished {dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z ===')
    return 0 if hard == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
