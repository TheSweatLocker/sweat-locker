#!/usr/bin/env python3
"""The opposite-sides check must not count a VOIDED receipt.

== WHY (2026-12-06) =======================================================
`check_cross_surface_opposite_sides` fired CRITICAL 60 times in a week --
121 since 11-21 -- and it was ONE real finding re-notified on every run:
Orlando Magic @ Cleveland Cavaliers published on both sides (fade `Orlando
Magic +1.5` -110 at 13:17Z against sweat_card `Cleveland Cavaliers ML`
-134 at 14:22Z, receipts 5545826 and 5545830).

The finding was real. The repetition was the bug. A published receipt's
line is IMMUTABLE -- a PATCH of pick_line returns 200 and keeps the old
value ([[feedback_a_published_receipts_line_is_immutable]]) -- so the only
remedy for both sides published is to VOID one. But the check never
SELECTED `result`, so the one action that resolves it could not clear it,
and the CRITICAL re-fired every run for the rest of the ET day.

Worse, `published_positions` -- the COMPOSITION GUARD this check is
deliberately paired with, so that "a detector and the gate that answers it
can never disagree about what a label says" -- has always filtered
`result=is.null`. The gate stopped counting a voided side; the detector
kept counting it. The same disagreement that note warns about, in the
other column.

== WHAT THIS SUITE DEFENDS ================================================
Two things, and the second is the one that bites:

  1. `result` is in the select and VOID rows are skipped.
  2. The skip is in PYTHON, not `result=not.in.(VOID)`. NOT IN is NULL for
     a NULL result, so the server-side form would silently drop every
     UNGRADED receipt -- the live slate, the only rows that matter before
     tip. That would turn a noisy detector into a blind one, which is
     strictly worse ([[feedback_a_null_never_reaches_a_gate]]).

And only VOID is excluded: this check runs on past dates too, so dropping
graded rows the way the pre-publish gate does would blind it to history.

    python test_opposite_sides_excludes_void.py
    python test_opposite_sides_excludes_void.py --self-test
"""
from __future__ import annotations
import argparse
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / 'consistency_watchdog.py'
POS = Path(__file__).resolve().parent / 'published_positions.py'

_fails: list[str] = []


def ck(cond: bool, label: str) -> None:
    print(('  ok   ' if cond else '  FAIL ') + label)
    if not cond:
        _fails.append(label)


def extract_check(src: str) -> str:
    """The body of check_cross_surface_opposite_sides, by indentation.

    Scoped deliberately: `result` and VOID appear all over this 1,700-line
    file, so a whole-file `in` check would pass on another function's
    code and prove nothing about this one.
    """
    m = re.search(r'^def check_cross_surface_opposite_sides\b', src, re.M)
    if not m:
        return ''
    rest = src[m.start():]
    nxt = re.search(r'^(?:def |CHECKS\s*=)', rest[1:], re.M)
    return rest[:nxt.start() + 1] if nxt else rest


def main() -> int:
    src = SRC.read_text(encoding='utf-8', errors='replace')
    body = extract_check(src)
    print(f'\n== check_cross_surface_opposite_sides ({len(body.splitlines())} lines) ==')
    ck(bool(body), 'the check was located in consistency_watchdog.py')

    # 1 -- result is actually requested ON THE RECEIPTS READ.
    # The first `'select':` in this function is the GAMES query
    # (game_id,home_team,away_team), which my first pass matched -- so the
    # select is located from the public_receipts URL, not by position.
    recv = body.split('public_receipts')
    sel = re.search(r"'select':\s*((?:'[^']*'\s*)+)", recv[1]) if len(recv) > 1 else None
    sel_txt = sel.group(1) if sel else ''
    ck(len(recv) > 1, 'the public_receipts read was located')
    ck('result' in sel_txt,
       f'`result` is in the receipts select  [{" ".join(sel_txt.split())[:70]}]')
    for col in ('surface', 'sport', 'pick_label', 'audit'):
        ck(col in sel_txt, f'select still carries `{col}`')

    # 2 -- the skip exists, in python
    ck(re.search(r"str\(x\.get\('result'\).*?\)\.upper\(\)\s*==\s*'VOID'", body)
       is not None,
       'VOID rows are skipped in python on the receipt loop')
    ck('continue' in body.split("== 'VOID'")[1][:60] if "== 'VOID'" in body else False,
       'and the skip is a `continue`, not a flag that goes unused')

    # 3 -- NOT the server-side form that would eat the live slate
    # Read CODE, not prose: the note above the fix explains why the
    # server-side form is wrong, so it names the thing it forbids -- and a
    # bare `in body` check read the explanation as the defect. Same trap as
    # the dog-floor check. The stripper is imported rather than re-copied,
    # and is self-tested in test_mlb_offseason_gate.
    try:
        from test_mlb_offseason_gate import strip_py_comments_and_docstrings
    except ImportError:                                      # pragma: no cover
        strip_py_comments_and_docstrings = None
    ck(strip_py_comments_and_docstrings is not None,
       'the comment stripper imported (absence checks are meaningless '
       'without it)')
    body_code = (strip_py_comments_and_docstrings(body)
                 if strip_py_comments_and_docstrings else body)
    ck('not.in.' not in body_code,
       'no `result=not.in.(VOID)` filter (would drop every UNGRADED row)')
    ck("'result': 'is.null'" not in body_code,
       'no `result=is.null` either -- that is the pre-publish gate\'s rule '
       'and would blind this check on past dates')

    # 4 -- the pairing it must agree with still reads live rows only
    pos = POS.read_text(encoding='utf-8', errors='replace')
    ck("'result': 'is.null'" in pos,
       'published_positions still filters to live rows (the asymmetry this '
       'fix closes is real, not imagined)')

    # 5 -- the surface set is still shared, not re-copied
    ck('from published_positions import PLAY_SURFACES' in src,
       'the play-surface set is still imported, not a local literal')

    print()
    if _fails:
        print(f'{len(_fails)} FAILURE(S):')
        for f in _fails:
            print(f'  - {f}')
        return 1
    print('ALL PASS')
    return 0


def self_test() -> int:
    """extract_check must isolate ONE function, or every check above is
    answered by unrelated code elsewhere in a 1,700-line file."""
    sample = (
        "def other_thing():\n"
        "    params = {'select': 'result'}\n"
        "    return 1\n"
        "\n"
        "def check_cross_surface_opposite_sides(date):\n"
        "    x = {'select': 'surface,sport'}\n"
        "    return x\n"
        "\n"
        "def after():\n"
        "    y = 'not.in.(VOID)'\n"
        "    return y\n"
    )
    body = extract_check(sample)
    ck('check_cross_surface_opposite_sides' in body, 'found the target def')
    ck('other_thing' not in body, 'excludes the function BEFORE it')
    ck('after' not in body and 'not.in.(VOID)' not in body,
       'excludes the function AFTER it -- so a sibling cannot answer a check')
    ck(extract_check('def nothing():\n    pass\n') == '',
       'returns empty when the target is absent (fails loud, not vacuous)')
    # a real VOID-skip shape is recognised; a bare mention is not
    good = ("def check_cross_surface_opposite_sides(d):\n"
            "    for x in rows:\n"
            "        if str(x.get('result') or '').upper() == 'VOID':\n"
            "            continue\n")
    bad = ("def check_cross_surface_opposite_sides(d):\n"
           "    # VOID receipts are a problem\n"
           "    pass\n")
    pat = r"str\(x\.get\('result'\).*?\)\.upper\(\)\s*==\s*'VOID'"
    ck(re.search(pat, extract_check(good)) is not None, 'matches a real skip')
    ck(re.search(pat, extract_check(bad)) is None,
       'a comment mentioning VOID does NOT satisfy the check')
    print()
    if _fails:
        print(f'{len(_fails)} SELF-TEST FAILURE(S)')
        for f in _fails:
            print(f'  - {f}')
        return 1
    print('SELF-TEST OK (6 checks)')
    return 0


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--self-test', action='store_true')
    args = ap.parse_args()
    sys.exit(self_test() if args.self_test else main())
