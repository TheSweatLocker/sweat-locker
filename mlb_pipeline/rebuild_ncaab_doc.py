"""Build the NCAAB factor doc end to end, in the order that actually works.

== 2026-12-27 · WHY THIS EXISTS ========================================
CLAUDE.md says "run it, don't rediscover it", and Andy has twice called the
rediscovery itself the defect. The NCAAB doc chain was still being typed out
by hand every morning, and two steps got skipped the night of 12-27:

  * `enrich_team_form_universal --date <d>` -- the nightly enrichment
    defaults to `days_ahead 0`, so it never reaches the slate being built.
    54 of 132 context columns were empty without it (team form, h2h,
    season ATS, bart_em, lens_panel, mc_probabilities, panel predictions).

  * `pull_externals_ncaab` -- whose LAST step is compute_align_status_ncaab,
    the thing that writes `oddscrowd_snapshot`. The doc reads that column,
    NOT `splits_summary`, so skipping it renders a board with no money flow
    even when the splits are already captured.

Neither omission announces itself: the page builds, looks complete, and is
simply missing its two highest-value boxes.

ORDER MATTERS and is not alphabetical:
  1. odds      -> prices onto the context rows
  2. context   -> engine scores, projections, the slate itself
  3. enrich    -> team form for THIS date (must be told the date)
  4. externals -> splits + money flow, ending in compute_align_status
  5. build     -> the HTML

Publishing is deliberately NOT automated. The doc is handed to Andy as a
claude.ai artifact link and a local *_board_*.html path is not the
deliverable, so the publish stays a judged step.

CLI
  python rebuild_ncaab_doc.py                 # today ET
  python rebuild_ncaab_doc.py --date 2026-12-28
  python rebuild_ncaab_doc.py --date 2026-12-28 --skip-odds
  python rebuild_ncaab_doc.py --dry-run       # print the plan, run nothing

EXIT
  0  every step exited 0
  1  at least one step failed -- the step name and its code are printed, and
     the build still runs so you can see how much landed
"""
from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent


def _today_et() -> str:
    # ET is UTC-5 in December. The slate date is the ET date, and a doc built
    # after 19:00 ET would read tomorrow's if this used UTC.
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).date().isoformat()


def _run(label: str, argv: list, dry: bool) -> int:
    print(f'\n{"=" * 70}\n  {label}\n{"=" * 70}')
    print(f'  $ python {" ".join(argv)}')
    if dry:
        print('  [DRY RUN] not executed')
        return 0
    p = subprocess.run([sys.executable, '-B', *argv], cwd=str(HERE))
    if p.returncode != 0:
        print(f'  !! {label} exited {p.returncode}')
    return p.returncode


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', default=None, help='YYYY-MM-DD (default today ET)')
    ap.add_argument('--out', default=None, help='output html path')
    ap.add_argument('--skip-odds', action='store_true',
                    help='skip the odds pull (it burns Odds API credits; skip '
                         'when a poller has already run this hour)')
    ap.add_argument('--skip-externals', action='store_true',
                    help='skip the splits scrape. Use only when money flow is '
                         'already stored -- NOT to "save time" in the morning, '
                         'which is exactly when it has not run yet')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    date = a.date or _today_et()
    out = a.out or f'_ncaab_board_{date}.html'
    print(f'=== rebuild NCAAB factor doc · {date} ===')

    failures = []
    steps = []
    if not a.skip_odds:
        steps.append(('1. odds (prices onto context)', ['ncaab_odds_pull.py']))
    steps.append(('2. context (engine, projections, slate)',
                  ['ncaab_game_context.py']))
    # --date is REQUIRED here. Without it this enriches today and leaves the
    # target slate's form columns NULL, which is how 54 columns went empty.
    steps.append((f'3. team form for {date} (NOT today -- the slate date)',
                  ['enrich_team_form_universal.py', '--sport', 'NCAAB',
                   '--date', date]))
    if not a.skip_externals:
        steps.append(('4. externals + money flow (ends in '
                      'compute_align_status_ncaab, which writes the column '
                      'the doc reads)',
                      ['pull_externals_ncaab.py', '--date', date]))

    for label, argv in steps:
        if _run(label, argv, a.dry_run) != 0:
            failures.append(label)

    rc = _run(f'5. build the page -> {out}',
              ['build_game_snapshot_page.py', '--date', date, '--out', out],
              a.dry_run)
    if rc != 0:
        failures.append('5. build')

    print(f'\n{"=" * 70}')
    if failures:
        print(f'  {len(failures)} step(s) FAILED:')
        for fl in failures:
            print(f'    - {fl}')
        print('  The page may still have built. Check its own stdout above '
              'for how many games, how much money flow and how many\n'
              '  per-book prices actually landed before trusting it.')
    else:
        print('  all steps OK')
    print(f'  page: {out}')
    print('  NOT PUBLISHED. Hand Andy the claude.ai artifact link, never '
          'this path.')
    print('=' * 70)
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
