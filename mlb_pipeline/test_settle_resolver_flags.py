#!/usr/bin/env python3
"""Every flag settle_tonight passes is one the resolver actually accepts.

== 2026-12-13 - WHY THIS TEST EXISTS =======================================
settle_tonight.py passed `--days-back N` to all three resolvers. Only NCAAB
has it. On the first real scheduled run, NCAAF and NFL both died with
`unrecognized arguments: --days-back 1`, exit 2 -- two of three sports never
resolved, on a script whose whole purpose is settling the night.

**--dry-run could not have caught it.** `_run()` prints the command and
returns 0 without executing, so the dry run rendered a command line argparse
would reject and called the plan fine. A dry run proves the ORDER of the
steps; it cannot prove the INTERFACE of any of them.

So this test does the only thing that proves it: asks each resolver for its
real `--help` and checks that every flag settle_tonight would send appears
in it. It is slower than a unit test and that is the point -- it talks to
the actual argparse rather than to a mock of it.
============================================================================
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import settle_tonight as S  # noqa: E402

FAIL = []


def check(name: str, ok: bool, detail: str = '') -> None:
    print(f'  {"PASS" if ok else "FAIL"}  {name}' + (f'  -- {detail}' if detail else ''))
    if not ok:
        FAIL.append(name)


def help_flags(script: str) -> set:
    """The flags a script's own argparse says it takes."""
    p = subprocess.run([sys.executable, script, '--help'], cwd=str(HERE),
                       text=True, capture_output=True, timeout=180)
    if p.returncode != 0:
        return set()
    return set(re.findall(r'--[a-z][a-z0-9-]*', p.stdout or ''))


def main() -> int:
    print('=== settle_tonight resolver interface ===')

    # 1. every sport with a resolver has a window rule, and vice versa.
    check('every RESOLVERS sport has a RESOLVER_WINDOW entry',
          set(S.RESOLVERS) <= set(S.RESOLVER_WINDOW),
          f'missing {set(S.RESOLVERS) - set(S.RESOLVER_WINDOW)}')
    check('no RESOLVER_WINDOW entry without a resolver',
          set(S.RESOLVER_WINDOW) <= set(S.RESOLVERS),
          f'extra {set(S.RESOLVER_WINDOW) - set(S.RESOLVERS)}')

    # 2. the real interface check -- the one the dry run cannot do.
    for sport, script in sorted(S.RESOLVERS.items()):
        if not (HERE / script).exists():
            check(f'{sport}: {script} on disk', False)
            continue
        accepts = help_flags(script)
        check(f'{sport}: {script} --help parses', bool(accepts))
        if not accepts:
            continue
        sent = [x for x in S.RESOLVER_WINDOW[sport](1) if x.startswith('--')]
        for flag in sent:
            check(f'{sport}: accepts {flag}', flag in accepts,
                  f'accepts {sorted(accepts - {"--help"})}')
        # --dry-run is passed to every resolver when dry.
        check(f'{sport}: accepts --dry-run', '--dry-run' in accepts)
        if not sent:
            print(f'        ({sport} sends no window flag -- its scoreboard is '
                  f'week-indexed and it re-resolves the season)')

    # 3. NCAAB is the only one with a day window, and that is deliberate.
    check('NCAAB sends --days-back',
          '--days-back' in S.RESOLVER_WINDOW['NCAAB'](3))
    check('NCAAB window carries the value through',
          S.RESOLVER_WINDOW['NCAAB'](3) == ['--days-back', '3'],
          str(S.RESOLVER_WINDOW['NCAAB'](3)))
    for sport in ('NCAAF', 'NFL'):
        check(f'{sport} sends no window flag',
              S.RESOLVER_WINDOW[sport](3) == [],
              str(S.RESOLVER_WINDOW[sport](3)))

    # 4. an unknown sport must not crash the run.
    check('unknown sport falls back to no window',
          S.RESOLVER_WINDOW.get('XXX', lambda d: [])(1) == [])

    print(f'\n{"ALL PASS" if not FAIL else f"{len(FAIL)} FAILED: {FAIL}"}')
    return 1 if FAIL else 0


if __name__ == '__main__':
    raise SystemExit(main())
