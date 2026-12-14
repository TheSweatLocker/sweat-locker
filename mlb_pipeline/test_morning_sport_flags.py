#!/usr/bin/env python3
"""Every flag build_morning sends is one that script actually accepts.

== 2026-12-14 - WHY THIS TEST EXISTS =======================================
settle_tonight.py sent `--days-back` to all three resolvers because the name
pattern matched; only NCAAB had the flag, and NCAAF and NFL died with exit 2
on the first real run (B352). build_morning.py now spans five sports whose
interfaces differ MORE, not less:

    context:  ncaab      no date flag at all
              ncaaf/nfl  no date flag
              nba/nhl    --date --days --force-offseason
    align:    all        --date   (ncaaf/nfl also --days)

A name template over those would look tidy and would silently send --date to
a script that has none. So this asks every script build_morning would run
for its REAL --help and asserts each flag appears in it.

`--dry-run` cannot do this job: _run() prints the command and returns 0
without executing, so a dry run proves the ORDER of the steps and never the
INTERFACE of any one of them.
============================================================================
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import build_morning as B  # noqa: E402

FAIL = []
_HELP = {}


def check(name: str, ok: bool, detail: str = '') -> None:
    print(f'  {"PASS" if ok else "FAIL"}  {name}' + (f'  -- {detail}' if detail else ''))
    if not ok:
        FAIL.append(name)


def uses_argparse(script: str) -> bool:
    """Whether the script HAS a --help to ask for.

    == 2026-12-14 - A TEST MUST NOT RUN THE PIPELINE ======================
    The first version of this test invoked `--help` on every script. That is
    safe for an argparse script, which prints usage and exits. It is NOT
    safe for ncaab_game_context.py, which has no argparse at all -- its only
    flag handling is `if "--self-test" in sys.argv` at line 2028, so every
    other argument falls through and the script BUILDS THE SLATE. Running
    this test therefore executed a real context build against live tables.
    No harm came of it (it rebuilt the current day, which is what it would
    have done at 02:00 anyway), but a test with a write side effect is a
    test you cannot run freely, which defeats the point of having it.

    So: read the source for argparse first, and for a script that has none,
    assert we send it no flags rather than invoking it to find out.
    """
    src = (HERE / script).read_text(encoding='utf-8', errors='replace')
    return 'add_argument(' in src


def help_flags(script: str) -> set:
    if script in _HELP:
        return _HELP[script]
    if not uses_argparse(script):
        _HELP[script] = set()
        return set()
    p = subprocess.run([sys.executable, script, '--help'], cwd=str(HERE),
                       text=True, capture_output=True, timeout=300)
    out = set() if p.returncode != 0 else set(
        re.findall(r'--[a-z][a-z0-9-]*', p.stdout or ''))
    _HELP[script] = out
    return out


def main() -> int:
    print('=== build_morning per-sport interfaces ===')

    check('CONTEXT_DATE covers every SPORTS entry',
          set(B.SPORTS) == set(B.CONTEXT_DATE),
          f'diff {set(B.SPORTS) ^ set(B.CONTEXT_DATE)}')
    check('every BOARDS key is a known sport',
          set(B.BOARDS) <= set(B.SPORTS),
          f'extra {set(B.BOARDS) - set(B.SPORTS)}')

    for sport in B.SPORTS:
        print(f'  -- {sport} --')
        for script, args, _label, _req in B._steps(sport, '2026-12-14', 'o.html'):
            if not (HERE / script).exists():
                check(f'{sport}: {script} on disk', False)
                continue
            sent = [x for x in args if x.startswith('--')]
            if not uses_argparse(script):
                check(f'{sport}: {script} has no argparse, so we send it '
                      f'no flags', not sent, f'we send {sent}')
                continue
            accepts = help_flags(script)
            check(f'{sport}: {script} --help parses', bool(accepts))
            if not accepts:
                continue
            for flag in sent:
                check(f'{sport}: {script} accepts {flag}', flag in accepts,
                      f'accepts {sorted(accepts - {"--help"})}')

    # The CONTEXT_DATE claim must match reality, not just be self-consistent.
    print('  -- CONTEXT_DATE against each builder\'s real --help --')
    for sport in B.SPORTS:
        script = f'{sport.lower()}_game_context.py'
        if not (HERE / script).exists():
            check(f'{sport}: {script} on disk', False)
            continue
        if not uses_argparse(script):
            check(f'{sport}: {script} has no argparse, so CONTEXT_DATE must '
                  f'be False', B.CONTEXT_DATE[sport] is False,
                  f'CONTEXT_DATE={B.CONTEXT_DATE[sport]}')
            continue
        accepts = help_flags(script)
        if not accepts:
            check(f'{sport}: {script} --help parses', False)
            continue
        check(f'{sport}: CONTEXT_DATE says {B.CONTEXT_DATE[sport]} and --help agrees',
              ('--date' in accepts) == B.CONTEXT_DATE[sport],
              f'--date in help: {"--date" in accepts}')

    # A sport with no board must still produce its data steps, and must not
    # silently emit a board step for a script that was never written.
    for sport in B.SPORTS:
        steps = B._steps(sport, '2026-12-14', 'o.html')
        scripts = [s for s, *_ in steps]
        check(f'{sport}: has the 5 data steps', len(scripts) >= 5, str(len(scripts)))
        if sport in B.BOARDS:
            check(f'{sport}: board step present', B.BOARDS[sport] in scripts)
        else:
            check(f'{sport}: NO board step emitted',
                  not any('snapshot_page' in s for s in scripts), str(scripts))

    # flow steps must be identifiable by the same rule main() uses to skip them
    for sport in B.SPORTS:
        steps = B._steps(sport, '2026-12-14', 'o.html')
        flow = [s for s, *_ in steps
                if s in ('pull_scoresandodds.py', 'splits_v2_pipeline.py')
                or s.startswith('compute_align_status_')]
        check(f'{sport}: exactly 3 flow steps for --flow-only/--skip-flow',
              len(flow) == 3, str(flow))

    print(f'\n{"ALL PASS" if not FAIL else f"{len(FAIL)} FAILED: {FAIL}"}')
    return 1 if FAIL else 0


if __name__ == '__main__':
    raise SystemExit(main())
