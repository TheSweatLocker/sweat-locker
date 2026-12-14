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
def _steps(date: str, out: str) -> list:
    return [
        ('ncaab_odds_pull.py', [], 'prices (NCAAB)', True),
        ('ncaab_game_context.py', [], 'slate + factor columns', True),
        ('pull_scoresandodds.py', ['--sport', 'NCAAB', '--date', date],
         'money flow pull -- the step the cron cannot do before 10:24 ET', False),
        ('splits_v2_pipeline.py', ['--sport', 'NCAAB', '--date', date],
         'correlate flow to games', False),
        ('compute_align_status_ncaab.py', ['--date', date],
         'align_status from the flow just pulled', False),
        ('build_game_snapshot_page.py', ['--date', date, '--out', out],
         'the factor board', True),
    ]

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


def coverage(date: str) -> None:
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
    try:
        r = requests.get(
            f'{url}/rest/v1/ncaab_game_context',
            headers={'apikey': key, 'Authorization': f'Bearer {key}'},
            params={'select': 'game_id,open_spread,home_adj_oe,projected_spread,'
                              'oddscrowd_snapshot,align_status,updated_at',
                    'game_date': f'eq.{date}', 'limit': '400'}, timeout=90)
        r.raise_for_status()
        rows = r.json()
    except Exception as e:                       # noqa: BLE001
        print(f'\n    (coverage check failed: {type(e).__name__}: {e})')
        return
    n = len(rows)
    if not n:
        print(f'\n=== coverage {date}: 0 context rows -- the slate is not built')
        return
    def got(k):
        return sum(1 for x in rows if x.get(k) is not None)
    flow = sum(1 for x in rows if x.get('oddscrowd_snapshot'))
    print(f'\n=== coverage {date} as of '
          f'{dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z ===')
    print(f'    games            {n}')
    print(f'    open_spread      {got("open_spread")}/{n}')
    print(f'    adj_oe           {got("home_adj_oe")}/{n}')
    print(f'    projected_spread {got("projected_spread")}/{n}')
    print(f'    money flow       {flow}/{n}'
          + ('   <- NCAAB ML is ~20% at SOURCE; spread/total are the ones to read'
             if flow else
             '   <- nothing captured yet; say the time you read it, not a cause'))
    print(f'    align_status     {got("align_status")}/{n}')


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='ET date; default today')
    ap.add_argument('--out', default=None,
                    help='factor board path; default ncaab_board_<date>.html')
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
    out = a.out or str(HERE / f'ncaab_board_{date}.html')
    print(f'=== morning board · {date} ET'
          f'{" · DRY RUN" if a.dry_run else ""} ===')
    print(f'    started {dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z')

    hard = 0
    soft = []
    for script, args, label, required in _steps(date, out):
        if a.skip_flow and script in ('pull_scoresandodds.py',
                                      'splits_v2_pipeline.py',
                                      'compute_align_status_ncaab.py'):
            print(f'\n--- {label} ---\n    [--skip-flow] not executed')
            continue
        if (a.skip_context or a.flow_only) and script in (
                'ncaab_odds_pull.py', 'ncaab_game_context.py'):
            flag = '--flow-only' if a.flow_only else '--skip-context'
            print(f'\n--- {label} ---\n    [{flag}] not executed')
            continue
        rc = _run(script, args, label, a.dry_run)
        if rc:
            if required:
                hard += 1
            else:
                soft.append(script)

    if not a.dry_run:
        coverage(date)

    if soft:
        print(f'\n    flow step(s) non-zero: {", ".join(soft)} -- the board still'
              f' built; read the coverage line above for what landed')
    print(f'\n=== morning board: {"OK" if hard == 0 else f"{hard} required step(s) failed"}'
          f' · {out}'
          f' · finished {dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z ===')
    return 0 if hard == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
