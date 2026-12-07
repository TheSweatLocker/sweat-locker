#!/usr/bin/env python3
"""The ladder must report the reason the GATE gave, never infer one.

== WHY (2026-12-07) ========================================================
The ladder parked and the scan printed `tier<LEAN/PRIME/STRONG: 19`. That
tally was computed by _relaxed_scan from pp['tier'], not reported by
check_qualifier, and its first branch is not even a refusal on its own --
the gate admits on tier OR on rank. On the 12-06 slate the real split was:

    26 of 59   rank UNAVAILABLE (no score written by any writer)
    13 of 59   a measured rank below 65
     2         price past the -250 compounding juice cap
     2         price floor
     1         no price stored
     1         coherence (projection does not cover the number)
     1         1 of 5 gates

None of which the old tally could name. This test pins the instrument so a
future edit cannot quietly go back to guessing.

WHY THIS IS AST-BASED AND NOT A STRING SCAN. A test that forbids a literal
will read its own explanatory comment as the defect -- that has happened
twice in this repo in one day. Every structural check here walks the parse
tree, and the two string checks run on COMMENT-STRIPPED source with a
self-test proving the stripper strips.
"""
from __future__ import annotations
import ast
import io
import sys
import tokenize
from pathlib import Path

HERE = Path(__file__).resolve().parent
LADDER = HERE / 'steam_room_ladder.py'


def strip_comments(src: str) -> str:
    """Remove comments but KEEP string tokens.

    A stripper that also drops STRING tokens removes the payload: the thing
    being searched for usually IS a string literal. Learned the hard way on
    the void-PATCH detector the day before this file was written.
    """
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT:
                continue
            out.append(tok)
    except tokenize.TokenError:
        return src
    return tokenize.untokenize(out)


def func(tree: ast.AST, name: str) -> ast.FunctionDef:
    for n in ast.walk(tree):
        if isinstance(n, ast.FunctionDef) and n.name == name:
            return n
    raise AssertionError(f'{name} not found')


def own_body(fn: ast.FunctionDef):
    """Nodes belonging to fn itself, excluding any NESTED function.

    check_qualifier contains `_mcp`, a probability lookup whose `return None`
    means "this key is absent", not "refused". Counting it would force a
    label onto a node that is not an exit.
    """
    nested = {id(x) for f in ast.walk(fn)
              if isinstance(f, ast.FunctionDef) and f is not fn
              for x in ast.walk(f)}
    return [n for n in ast.walk(fn) if id(n) not in nested]


def bare_none_returns(fn: ast.FunctionDef) -> list[int]:
    out = []
    for n in own_body(fn):
        if (isinstance(n, ast.Return) and isinstance(n.value, ast.Constant)
                and n.value.value is None):
            out.append(n.lineno)
    return out


def refuse_calls(fn: ast.FunctionDef) -> int:
    c = 0
    for n in own_body(fn):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == '_refuse'):
            c += 1
    return c


def main() -> int:
    src = LADDER.read_text(encoding='utf-8')
    tree = ast.parse(src)
    clean = strip_comments(src)
    checks = []

    # the recorder exists and resets
    for nm in ('_refuse', 'last_refusal'):
        try:
            func(tree, nm)
            checks.append((True, f'{nm}() is defined'))
        except AssertionError:
            checks.append((False, f'{nm}() is MISSING'))

    for nm in ('check_qualifier', 'check_prop_qualifier'):
        fn = func(tree, nm)
        bare = bare_none_returns(fn)
        checks.append((not bare,
                       f'{nm} has no unlabelled `return None` exit'
                       + (f' (found at lines {bare})' if bare else '')))
        n_ref = refuse_calls(fn)
        checks.append((n_ref >= 5,
                       f'{nm} routes {n_ref} refusals through _refuse()'))
        # must clear the slot on entry, or a stale reason is attributed
        # to the next pick
        resets = [n for n in own_body(fn)
                  if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == '_LAST_REFUSAL'
                          for t in n.targets)]
        checks.append((bool(resets),
                       f'{nm} resets _LAST_REFUSAL on entry'))

    # the scans must READ the reason, not re-derive it
    checks.append(('last_refusal()' in clean,
                   'the scans call last_refusal() for the tally'))
    checks.append((clean.count('last_refusal()') >= 2,
                   'BOTH the standard scan and the relaxed scan read it'))
    checks.append(("_rej[f'tier<" not in clean,
                   'the relaxed scan no longer infers a tier refusal'))

    # the standard scan must report at all (it was wholly silent)
    checks.append(('_rej_main' in clean,
                   'the standard scan keeps its own refusal tally'))
    # zero prop supply must be stated, not a silent continue
    checks.append(('prop path contributed nothing' in clean,
                   'a sport with no playbook PRIME/STRONG rows says so'))

    # thresholds unchanged: this work is the instrument, not the policy
    for const, val in (('LADDER_TIER_MIN', "{'PRIME', 'STRONG'}"),
                       ('LADDER_RANK_MIN', '65.0'),
                       ('LADDER_ABS_JUICE_CAP', '-250'),
                       ('LADDER_MIN_GATES', '3'),
                       ('LADDER_PRICE_FLOOR', '-131')):
        found = None
        for n in ast.walk(tree):
            if (isinstance(n, ast.Assign) and len(n.targets) == 1
                    and isinstance(n.targets[0], ast.Name)
                    and n.targets[0].id == const):
                found = ast.get_source_segment(src, n.value)
        checks.append((found is not None and found.strip() == val,
                       f'{const} is still {val} (got {found})'))

    bad = [m for ok, m in checks if not ok]
    for ok, m in checks:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} checks pass')
    return 1 if bad else 0


def self_test() -> int:
    checks = []
    # the stripper must actually strip, and must NOT eat strings
    src = 'x = 1  # tier<PRIME marker\ny = "tier<PRIME keep"\n'
    out = strip_comments(src)
    checks.append(('# tier<PRIME marker' not in out,
                   'stripper removes a comment'))
    checks.append(('tier<PRIME keep' in out,
                   'stripper KEEPS string payloads'))
    # bare-None detection
    t = ast.parse('def f():\n    if 1: return None\n    return 2\n')
    checks.append((bare_none_returns(func(t, 'f')) == [2],
                   'detects a bare `return None`'))
    t2 = ast.parse('def f():\n    return _refuse("why")\n')
    checks.append((bare_none_returns(func(t2, 'f')) == [],
                   'a labelled refusal is not flagged'))
    checks.append((refuse_calls(func(t2, 'f')) == 1,
                   'counts a _refuse call'))
    # a NESTED function's `return None` must not be attributed to the parent
    t3 = ast.parse('def f():\n'
                   '    def g():\n'
                   '        return None\n'
                   '    return _refuse("x")\n')
    checks.append((bare_none_returns(func(t3, 'f')) == [],
                   'a nested helper\'s `return None` is excluded (that is _mcp)'))
    checks.append((bare_none_returns(func(t3, 'g')) == [3],
                   'and is still found when g itself is examined'))
    bad = [m for ok, m in checks if not ok]
    for ok, m in checks:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} self-test checks pass')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(self_test() if '--self-test' in sys.argv else main())
