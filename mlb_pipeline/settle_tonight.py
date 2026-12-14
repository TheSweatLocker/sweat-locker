#!/usr/bin/env python3
"""Settle tonight's card end to end, from any trigger that is not GitHub's.

== 2026-12-13 · WHY THIS EXISTS =========================================
ANDY: "figure out why the poller isnt working as it should with espn
should be easy pulling box scores" -> "then external trigger".

The ESPN pull is not broken. Hand-run on 12-13 it returned 36 events, 27
finals, 27/27 matched to stored rows. What is broken is WHEN GitHub runs
it. `ncaab_pipeline.yml:18-45` already measured, over 116 firings of
`workflow_heartbeat` since 11-01, that every scheduled slot lands 5-8h
after its nominal time (median 6.95h, p90 11.39h, max 22.16h) and that
the delay is a PER-DAY systemic queue offset, not per-slot noise --
within-day spread across slots is a tight 2.62h while the day's MINIMUM
lateness ranges 0.22h to 19.89h. Only 1 of 34 days had any slot land
within 3h. Its own conclusion: "firing the same hours more often buys
nothing -- every slot inherits that day's queue."

Confirmed still live on 12-13: the `23 11 * * *` slot, nominal 06:23 ET,
fired at 02:38 UTC -- 21:38 ET, 15.3 hours late. So the last resolver
pass of the day lands around the time the slate is still finishing, and
the next lands mid-afternoon tomorrow. On 12-13 that left Andy's card
reading 4-3 with 7 pending at 21:30 ET while he watched the games end.

WHAT THIS IS NOT. It is NOT a claim that `workflow_dispatch` is faster.
That is widely said of GitHub and it may well be true, but it is NOT
measured here and must not be assumed: `workflow_heartbeat.meta` is NULL
on every row so it records no trigger type, and there is no `gh` CLI or
API token on this machine to ask GitHub directly. So this script does not
depend on GitHub at all -- it talks to ESPN and Supabase directly, which
is all the work actually requires.

WHAT IT DOES, in the order the chain requires:
  1. resolve_<sport>_results.py   finals from ESPN -> <sport>_game_results
  2. grade_public_receipts.py     receipts graded from those finals
  3. reconcile_card_recap_to_receipts.py
                                  Sweat Card AND Sharp payloads mirrored
                                  from the graded receipts
Step 3 must come last: the card grades FROM receipts, so running it
before step 2 reports "none resolvable" -- which is exactly what happened
by hand on 12-13 before the chain was run in order.

IDEMPOTENT. Every step re-patches the same values on a second run; the
resolver is verified idempotent in ncaab_pipeline.yml's own note (38/38
matched on a hand run). Safe to fire as often as you like.

TRIGGER-AGNOSTIC ON PURPOSE. Windows Task Scheduler, cron, a Supabase
Edge Function shelling out, or a GitHub workflow_dispatch all work -- the
script has no opinion. See --install-help for the Task Scheduler command,
which is the one trigger that needs nothing but this machine.

Usage:
    python settle_tonight.py                     # tonight, all sports
    python settle_tonight.py --sports NCAAB      # one sport
    python settle_tonight.py --days-back 2
    python settle_tonight.py --dry-run
    python settle_tonight.py --install-help
"""
from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: Sports with an ESPN-backed resolver on disk, and HOW EACH ONE IS WINDOWED.
#: A sport absent here has no resolver to run and is SAID to be skipped
#: rather than silently dropped.
#:
#: == 2026-12-13 - THE RESOLVERS DO NOT SHARE A WINDOW FLAG =================
#: The first version of this file passed `--days-back N` to all three. Only
#: NCAAB has that flag:
#:
#:     resolve_ncaab_results.py   --date --days-back --dry-run --skip-external
#:     resolve_ncaaf_results.py   --season --dry-run --skip-external
#:     resolve_nfl_results.py     --season --force-regrade --dry-run
#:
#: so NCAAF and NFL died on `unrecognized arguments: --days-back 1`, exit 2,
#: on the first real scheduled run -- 2 of 3 sports never resolved.
#:
#: **--dry-run could not have caught this.** `_run` prints the command and
#: returns 0 without executing, so the dry run rendered a command line that
#: argparse would have rejected and called it fine. A dry run proves the
#: plan, never the interface. That is why the real task was run once on
#: registration instead of trusting the dry run -- see B352.
#:
#: Football resolvers take a SEASON, not a day window, because their
#: scoreboard is week-indexed; they re-resolve the current season's
#: unsettled games every run, so they need no window at all here.
RESOLVER_WINDOW = {
    'NCAAB': lambda days: ['--days-back', str(days)],
    'NCAAF': lambda days: [],
    'NFL': lambda days: [],
}

RESOLVERS = {
    'NCAAB': 'resolve_ncaab_results.py',
    'NCAAF': 'resolve_ncaaf_results.py',
    'NFL': 'resolve_nfl_results.py',
}

INSTALL_HELP = r"""
Register this as a nightly Windows task (runs whether or not anyone is
logged in is NOT assumed -- it runs when the machine is on and the user is
logged in, which is the honest limitation of this trigger):

  schtasks /Create /TN "SweatLocker settle tonight" /SC DAILY /ST 01:15 ^
    /TR "cmd /c cd /d C:\Users\gomez\SweatShop\mlb_pipeline && C:\Python314\python.exe settle_tonight.py >> _settle_tonight.log 2>&1"

01:15 ET is chosen because the latest NCAAB tip-offs (10pm ET on the west
coast) are final by roughly 00:45 ET. Add a second slot at 23:30 if you
want the early and mid windows graded before bed:

  schtasks /Create /TN "SweatLocker settle evening" /SC DAILY /ST 23:30 ^
    /TR "cmd /c cd /d C:\Users\gomez\SweatShop\mlb_pipeline && C:\Python314\python.exe settle_tonight.py >> _settle_tonight.log 2>&1"

Inspect or remove:
  schtasks /Query  /TN "SweatLocker settle tonight"
  schtasks /Delete /TN "SweatLocker settle tonight" /F

THE LIMITATION, stated plainly: this trigger depends on this machine being
on. It is the only external trigger that needs no new secret and no new
service. A trigger that survives the machine being off needs either a
GitHub token (to call workflow_dispatch) or the resolver reimplemented in
a Supabase Edge Function -- neither of which is built here.
"""


def _et_today() -> dt.date:
    """ET date. UTC-5; the ET offset is -4 under DST but the resolvers take
    a window, so an hour's drift cannot drop a date."""
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).date()


def _run(cmd: list, label: str, dry: bool) -> int:
    print(f'\n--- {label} ---')
    print(f'    $ {" ".join(cmd)}')
    if dry:
        print('    [DRY RUN] not executed')
        return 0
    try:
        p = subprocess.run(cmd, cwd=str(HERE), text=True,
                           capture_output=True, timeout=1800)
    except subprocess.TimeoutExpired:
        print(f'    !! {label} TIMED OUT after 30min')
        return 1
    tail = [x for x in (p.stdout or '').splitlines() if x.strip()][-12:]
    for line in tail:
        print(f'    {line}')
    if p.returncode != 0:
        err = [x for x in (p.stderr or '').splitlines() if x.strip()][-6:]
        for line in err:
            print(f'    !! {line}')
        print(f'    !! {label} exited {p.returncode}')
    return p.returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--sports', default=','.join(RESOLVERS),
                    help='comma-separated; default every sport with a resolver')
    ap.add_argument('--days-back', type=int, default=1)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--install-help', action='store_true')
    a = ap.parse_args()
    if a.install_help:
        print(INSTALL_HELP)
        return 0

    today = _et_today().isoformat()
    want = [s.strip().upper() for s in a.sports.split(',') if s.strip()]
    print(f'=== settle tonight · {today} ET · sports={want}'
          f'{" · DRY RUN" if a.dry_run else ""} ===')
    print(f'    started {dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z')

    bad = 0
    # 1. finals
    for sp in want:
        script = RESOLVERS.get(sp)
        if not script:
            print(f'\n--- {sp}: no resolver on disk, skipped '
                  f'(add it to RESOLVERS) ---')
            continue
        if not (HERE / script).exists():
            print(f'\n--- {sp}: {script} missing, skipped ---')
            bad += 1
            continue
        window = RESOLVER_WINDOW.get(sp, lambda days: [])(a.days_back)
        bad += _run([sys.executable, script] + window
                    + (['--dry-run'] if a.dry_run else []),
                    f'{sp} finals from ESPN', a.dry_run)

    # 2. receipts, from those finals
    bad += _run([sys.executable, 'grade_public_receipts.py',
                 '--days', str(a.days_back + 1)]
                + (['--dry-run'] if a.dry_run else []),
                'grade public_receipts', a.dry_run)

    # 3. card payloads, from the graded receipts. LAST, by necessity: the
    #    card grades FROM receipts, so before step 2 it reports
    #    "none resolvable".
    bad += _run([sys.executable, 'reconcile_card_recap_to_receipts.py',
                 '--days', str(a.days_back + 1)]
                + ([] if a.dry_run else ['--apply']),
                'mirror grades onto Sweat Card + Sharp', False)

    print(f'\n=== settle tonight: {"OK" if bad == 0 else f"{bad} step(s) failed"}'
          f' · finished {dt.datetime.now(dt.timezone.utc).isoformat()[:19]}Z ===')
    return 0 if bad == 0 else 1


if __name__ == '__main__':
    raise SystemExit(main())
