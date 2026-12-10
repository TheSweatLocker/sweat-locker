#!/usr/bin/env python3
"""A literal BACKSLASH-n is not a line continuation.

WHY (2026-12-10)
----------------
Commit 366e3de9 "The bypass never bypassed anything" wrapped the
apply_pick_gates_post_pass step in run_step.sh so a non-zero exit would be
recorded in the DB instead of vanishing behind `continue-on-error`. In two
of the five files it touched the continuation was written as a LITERAL
two-character backslash-n on one physical line instead of a real newline:

    bash ".../run_step.sh" \n            --label "...(NFL)" \n            python ...

bash reads backslash-n as an escaped `n`, i.e. the plain letter. So
run_step.sh was handed this argv:

    [1] n   [2] --label   [3] ...(NFL)   [4] n   [5] python   ...

argv[1] is a bare `n`, and the command to run starts with another `n`. The
step exited 2 on every NFL run from 2026-12-06 19:16 ET and on every NCAAF
run, 4 days, and because the step carries `continue-on-error: true` the
pipeline went green each time. The wrapper did its job -- the failure was
sitting in workflow_heartbeat as `step_failed` -- but what it recorded was
the WRAPPER failing to parse, never the pass's own verdict, so the gate
chain had no post-build re-apply on either sport.

NBA, NCAAB and NHL got real newlines in the same commit and were fine. One
defect, two files, invisible on read because the line LOOKS like the others
until you count the backslashes.

THE SHAPE, and why this test is narrow: a backslash-n used as a
continuation is surrounded by whitespace -- ` \n ` -- whereas a legitimate
one lives inside a quoted string next to its text (`print('\nNO
HEARTBEAT')`). Matching only the whitespace-delimited form flags the defect
and leaves the four real Python newlines in watchdog_independent.yml alone.

Exit 1 = a workflow carries the broken shape.
"""
from __future__ import annotations

import pathlib
import re
import sys

BS = chr(92)
#: backslash-n with whitespace on BOTH sides -- the continuation shape.
WS = '[ ' + chr(9) + ']'
PAT = re.compile(WS + '[' + BS + BS + ']' + 'n' + WS)

HERE = pathlib.Path(__file__).resolve().parent
WF = HERE.parent / '.github' / 'workflows'


def main() -> int:
    if not WF.is_dir():
        print('no .github/workflows directory -- nothing to check')
        return 0
    files = sorted(WF.glob('*.yml')) + sorted(WF.glob('*.yaml'))
    if not files:
        print('no workflow files found -- nothing to check')
        return 0

    bad: list = []
    for f in files:
        text = f.read_text(encoding='utf-8', errors='replace')
        for i, line in enumerate(text.split(chr(10)), start=1):
            if PAT.search(line):
                bad.append((f.name, i, line.strip()[:150]))

    print('scanned %d workflow file(s)' % len(files))
    if bad:
        print()
        print('FAIL: literal %sn used as a line continuation -- bash reads it' % BS)
        print('      as the letter "n" and passes it as an argument:')
        print()
        for name, i, line in bad:
            print('  %s:%d' % (name, i))
            print('      %s' % line)
        print()
        print('Replace each with a real backslash-newline, as nba_pipeline.yml')
        print('and ncaab_pipeline.yml already do.')
        return 1

    print('OK: no workflow uses a literal %sn as a line continuation' % BS)
    return 0


if __name__ == '__main__':
    sys.exit(main())
