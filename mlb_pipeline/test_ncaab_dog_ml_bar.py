#!/usr/bin/env python3
"""NCAAB must not SELECT an underdog moneyline, in either writer.

== WHY (2026-12-07) ========================================================
B309 recorded NCAAB ml at -13.90% and attributed it to "the heavy-favourite
trap, priced", citing a 62.3% hit rate. That hit rate counted UNPRICED legs
while the ROI counted only priced ones. At matched denominators NCAAB ml
hits 53.7% (n$=443) and the favourites are fine; the losing cell is the DOG
moneyline:

    price -250..-201   n$= 72   +2.67%   inside 2SE
    price -150..-101   n$=147  -12.51%   inside 2SE
    price dog/even +   n$= 62  -54.97%   CLEARS 2SE (13-49, 2SE 22.44)

Robustness, all of it: first half -49.94% and second half -60.00%, both
clearing; Nov -51.29% clearing and Dec -68.85%, so not the cold early
season; +101..+200 n$=47 at -44.85% clearing; +201 or longer 0-12 at -100%.
58 of 62 shipped on `game_read`.

WHAT THIS PINS
  1. ML_DOG_MIN exists and is -100.0.
  2. BOTH writers enforce it -- the bespoke selection AND the ensemble
     override merge. The favourite cap had to be added to the second writer
     separately once already; that file's own comment says "a gate written
     for one writer is not enforced".
  3. The ensemble branch ACTS, not just logs: it sets `_top = None`. A gate
     that prints and returns is the defect class this bar was found inside.
  4. It REFUSES, it does not flip. No branch may rewrite side/label, because
     a negative cell is not an invitation to take the other side.
  5. ML_JUICE_MAX is -200.0 (tightened from -300.0 on 2026-12-17 by
     Andy's "make it -200 everywhere"; this case pins the NEW number
     so a drift back to -300 still fails).
"""
from __future__ import annotations
import ast
import io
import sys
import tokenize
from pathlib import Path

SRC = Path(__file__).resolve().parent / 'ncaab_resolve_primary_play.py'


def strip_comments(src: str) -> str:
    """Drop comments, KEEP strings -- the payload is usually a literal."""
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src).readline):
            if tok.type == tokenize.COMMENT:
                continue
            out.append(tok)
    except tokenize.TokenError:
        return src
    return tokenize.untokenize(out)


def const(tree, name):
    for n in ast.walk(tree):
        if (isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
                and n.targets[0].id == name
                and isinstance(n.value, ast.Constant)):
            return n.value.value
        if (isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
                and n.targets[0].id == name
                and isinstance(n.value, ast.UnaryOp)
                and isinstance(n.value.op, ast.USub)
                and isinstance(n.value.operand, ast.Constant)):
            return -n.value.operand.value
    return None


def dog_comparisons(tree):
    """Every `<expr> > ML_DOG_MIN` comparison in the file, with its line."""
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Compare):
            continue
        if not (len(n.ops) == 1 and isinstance(n.ops[0], ast.Gt)):
            continue
        for c in n.comparators:
            if isinstance(c, ast.Name) and c.id == 'ML_DOG_MIN':
                out.append(n.lineno)
    return out


def branch_sets_top_none(tree) -> bool:
    """Does an `if ... > ML_DOG_MIN` branch assign `_top = None` in its body?"""
    for n in ast.walk(tree):
        if not isinstance(n, ast.If):
            continue
        if not dog_comparisons(ast.Module(body=[ast.Expr(value=n.test)],
                                          type_ignores=[])):
            continue
        for st in ast.walk(ast.Module(body=n.body, type_ignores=[])):
            if (isinstance(st, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == '_top'
                            for t in st.targets)
                    and isinstance(st.value, ast.Constant)
                    and st.value.value is None):
                return True
    return False


def main() -> int:
    src = SRC.read_text(encoding='utf-8')
    tree = ast.parse(src)
    clean = strip_comments(src)
    checks = []

    v = const(tree, 'ML_DOG_MIN')
    checks.append((v == -100.0, f'ML_DOG_MIN is -100.0 (got {v})'))
    j = const(tree, 'ML_JUICE_MAX')
    checks.append((j == -200.0, f'ML_JUICE_MAX is -200.0 (got {j})'))

    cmps = dog_comparisons(tree)
    checks.append((len(cmps) >= 2,
                   f'both writers test ML_DOG_MIN (found {len(cmps)} at {cmps})'))

    checks.append((branch_sets_top_none(tree),
                   'the ensemble dog branch sets _top = None (acts, not just logs)'))

    # the bespoke path must route through ml_blocked, which gates selection
    checks.append(('_ml_dog_blocked' in clean,
                   'the bespoke path computes a dog block'))
    checks.append(('ml_blocked = True' in clean,
                   'and feeds it into ml_blocked, which gates ML selection'))

    # it must REFUSE, never flip a side
    flips = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.If):
            continue
        if not dog_comparisons(ast.Module(body=[ast.Expr(value=n.test)],
                                          type_ignores=[])):
            continue
        for st in ast.walk(ast.Module(body=n.body, type_ignores=[])):
            if isinstance(st, ast.Assign):
                for t in st.targets:
                    if (isinstance(t, ast.Subscript)
                            and isinstance(t.slice, ast.Constant)
                            and t.slice.value in ('side', 'label', 'type')):
                        flips.append(st.lineno)
    checks.append((not flips,
                   f'no dog branch rewrites side/label/type{f" (line {flips})" if flips else ""}'))

    bad = [m for ok, m in checks if not ok]
    for ok, m in checks:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} checks pass')
    return 1 if bad else 0


def self_test() -> int:
    checks = []
    out = strip_comments('x = 1  # ML_DOG_MIN here\ny = "ML_DOG_MIN keep"\n')
    checks.append(('# ML_DOG_MIN here' not in out, 'stripper removes comments'))
    checks.append(('ML_DOG_MIN keep' in out, 'stripper keeps strings'))

    t = ast.parse('ML_DOG_MIN = -100.0\n')
    checks.append((const(t, 'ML_DOG_MIN') == -100.0,
                   'reads a negative float constant'))

    t2 = ast.parse('if p > ML_DOG_MIN:\n    _top = None\n')
    checks.append((len(dog_comparisons(t2)) == 1, 'finds the comparison'))
    checks.append((branch_sets_top_none(t2), 'sees the acting assignment'))

    t3 = ast.parse('if p > ML_DOG_MIN:\n    print("no")\n')
    checks.append((not branch_sets_top_none(t3),
                   'a branch that only logs FAILS the acting check'))

    t4 = ast.parse('if p > OTHER:\n    _top = None\n')
    checks.append((dog_comparisons(t4) == [],
                   'an unrelated comparison is not counted'))

    bad = [m for ok, m in checks if not ok]
    for ok, m in checks:
        print(('  ok   ' if ok else '  FAIL ') + m)
    print(f'{len(checks) - len(bad)}/{len(checks)} self-test checks pass')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(self_test() if '--self-test' in sys.argv else main())
